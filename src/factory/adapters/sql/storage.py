"""The `sqlite` and `postgres` Storage adapters (spec Section 3.2)."""

from __future__ import annotations

import fcntl
import hashlib
import os
import socket
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Table, and_, case, create_engine, event, func, or_, select, text, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import Connection, Engine

from factory.adapters.sql import schema as S
from factory.config import DEFAULT_MAX_OUTPUT
from factory.ports.storage import AlreadyPresent, Inserted, InsertResult, LockHeld

MIGRATIONS = Path(__file__).parent / "migrations"


def utcnow() -> datetime:
    return datetime.now(UTC)


def _row(r: Any) -> dict[str, Any]:
    return dict(r._mapping) if r is not None else None  # type: ignore[return-value]


def _jsonable(row: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in row.items():
        if isinstance(v, datetime):
            out[k] = v.isoformat()
        else:
            out[k] = v
    return out


class SqlStorage:
    """Shared implementation; dialect differences live in `_insert` and the lock."""

    dialect_name = "sqlite"

    def __init__(self, url: str, home: Path, system_db_url: str):
        self.home = home
        self._url = url
        self._system_db_url = system_db_url
        self.engine: Engine = self._make_engine(url)
        self._publish: Callable[[int], None] | None = None
        self.blobs = FileBlobStore(home / "blobs")
        self.runs = RunsRepo(self)
        self.events = EventsRepo(self)
        self.handoffs = HandoffsRepo(self)
        self.watchdog = WatchdogRepo(self)
        self.verdicts = VerdictsRepo(self)
        self.memory = MemoryRepo(self)
        self.forge_runs = ForgeRunsRepo(self)
        self.deliveries = DeliveriesRepo(self)
        self.cursors = CursorsRepo(self)
        self.reviews = RowsRepo(self, S.review_verdicts)
        self.ci_results = RowsRepo(self, S.ci_results)
        self.deployments = RowsRepo(self, S.deployments)
        self.incidents = IncidentsRepo(self)
        self.postmortems = PostmortemsRepo(self)
        self.lessons = LessonsRepo(self)
        self.overlays = OverlaysRepo(self)
        self.model_requests = ModelRequestsRepo(self)

    # ---- port surface
    def dbos_system_database_url(self) -> str:
        return self._system_db_url

    def saved_model_responses(self) -> Iterator[tuple[str, str, str]]:
        """(workflow ID, step name, serialized output) of every model request DBOS saved, for backfilling."""
        engine = create_engine(self._system_db_url)
        table = "operation_outputs" if engine.dialect.name == "sqlite" else "dbos.operation_outputs"
        try:
            with engine.connect() as conn:
                yield from conn.execute(text(f"SELECT workflow_uuid, function_name, output FROM {table} "
                                             "WHERE function_name LIKE '%model.request' AND output IS NOT NULL"))
        finally:
            engine.dispose()

    def set_publisher(self, publish: Callable[[int], None] | None) -> None:
        self._publish = publish

    def migrate(self) -> None:
        from alembic import command
        from alembic.config import Config as AlembicConfig

        cfg = AlembicConfig()
        cfg.set_main_option("script_location", str(MIGRATIONS))
        with self.engine.begin() as conn:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "head")

    def close(self) -> None:
        self.engine.dispose()

    # ---- internals
    def _make_engine(self, url: str) -> Engine:
        raise NotImplementedError

    def write(self) -> Any:
        return self.engine.begin()

    def read(self) -> Any:
        return self.engine.connect()

    def _insert_stmt(self, table: Table, row: dict[str, Any]) -> Any:
        dialect = sqlite if self.dialect_name == "sqlite" else postgresql
        return dialect.insert(table).values(**row).on_conflict_do_nothing(index_elements=["idem_key"])

    def insert_idempotent(self, conn: Connection, table: Table, row: dict[str, Any], idem_key: str,
                          pk: str = "id") -> InsertResult:
        row = dict(row, idem_key=idem_key)
        if "created_at" in table.c and row.get("created_at") is None:
            row["created_at"] = utcnow()
        stmt = self._insert_stmt(table, row).returning(table.c[pk])
        got = conn.execute(stmt).first()
        if got is None:
            existing = conn.execute(select(table.c[pk]).where(table.c.idem_key == idem_key)).first()
            return AlreadyPresent(existing[0] if existing else None)
        event_id = None
        if table.name in S.RUN_TABLES:
            run_id = row.get(S.RUN_TABLES[table.name])
            payload = _jsonable({**row, pk: got[0]})
            payload.pop("idem_key", None)
            event_id = self.append_event(conn, run_id, row.get("node_id") or row.get("to_node"), table.name,
                                         payload, f"{table.name}:{idem_key}")
        return Inserted(got[0], event_id)

    def append_event(self, conn: Connection, run_id: str | None, node_id: str | None, kind: str,
                     payload: dict[str, Any], idem_key: str) -> int | None:
        stmt = self._insert_stmt(S.run_events, {
            "run_id": run_id, "node_id": node_id, "kind": kind, "payload": _jsonable(payload),
            "created_at": utcnow(), "idem_key": idem_key,
        }).returning(S.run_events.c.id)
        got = conn.execute(stmt).first()
        if got is None:
            return None
        conn.info.setdefault("factory_events", []).append(got[0])
        return got[0]

    def publish_committed(self, conn: Connection) -> None:
        ids = conn.info.pop("factory_events", [])
        if self._publish:
            for i in ids:
                self._publish(i)


class Tx:
    """A write transaction that publishes its run_events IDs after commit."""

    def __init__(self, storage: SqlStorage, immediate: bool = True):
        self.storage = storage
        self.immediate = immediate

    def __enter__(self) -> Connection:
        self.conn = self.storage.engine.connect()
        if self.immediate:
            self.conn = self.conn.execution_options(factory_immediate=True)
        self.tx = self.conn.begin()
        return self.conn

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if exc_type is None:
                self.tx.commit()
                self.storage.publish_committed(self.conn)
            else:
                self.tx.rollback()
                self.conn.info.pop("factory_events", None)
        finally:
            self.conn.close()


class SqliteStorage(SqlStorage):
    dialect_name = "sqlite"

    def __init__(self, home: Path):
        self.db_path = home / "factory.db"
        home.mkdir(parents=True, exist_ok=True)
        url = f"sqlite:///{self.db_path}"
        super().__init__(url, home, url)

    def _make_engine(self, url: str) -> Engine:
        engine = create_engine(url, connect_args={"timeout": 60, "check_same_thread": False})

        @event.listens_for(engine, "connect")
        def _connect(dbapi_conn, _record):
            dbapi_conn.isolation_level = None
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=FULL")
            cur.execute("PRAGMA busy_timeout=60000")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

        @event.listens_for(engine, "begin")
        def _begin(conn):
            if conn.get_execution_options().get("factory_immediate"):
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            else:
                conn.exec_driver_sql("BEGIN")

        return engine

    def acquire_singleton_lock(self) -> FileLock:
        return FileLock.acquire(self.home / "daemon.lock", self.home / "daemon.pid")


class PostgresStorage(SqlStorage):
    dialect_name = "postgresql"
    LOCK_KEY = 0x46414354  # "FACT"

    def __init__(self, url: str, home: Path):
        sa_url = url
        if sa_url.startswith("postgresql://"):
            sa_url = "postgresql+psycopg://" + sa_url[len("postgresql://"):]
        elif sa_url.startswith("postgres://"):
            sa_url = "postgresql+psycopg://" + sa_url[len("postgres://"):]
        dbos_url = url.replace("postgresql+psycopg://", "postgresql://")
        super().__init__(sa_url, home, dbos_url)

    def _make_engine(self, url: str) -> Engine:
        return create_engine(url, pool_pre_ping=True)

    def acquire_singleton_lock(self) -> PgLock:
        return PgLock.acquire(self.engine, self.LOCK_KEY, self.home / "daemon.pid")


class FileLock:
    def __init__(self, fd: int, pid_path: Path):
        self.fd = fd
        self.pid_path = pid_path

    @classmethod
    def acquire(cls, lock_path: Path, pid_path: Path) -> FileLock:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            owner = pid_path.read_text().strip() if pid_path.exists() else "unknown"
            raise LockHeld(f"PID {owner}, lock {lock_path}") from None
        pid_path.write_text(str(os.getpid()))
        return cls(fd, pid_path)

    def release(self) -> None:
        try:
            if self.pid_path.exists() and self.pid_path.read_text().strip() == str(os.getpid()):
                self.pid_path.unlink()
        except OSError:
            pass
        try:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)
        except OSError:
            pass


class PgLock:
    def __init__(self, conn: Connection, key: int, pid_path: Path):
        self.conn = conn
        self.key = key
        self.pid_path = pid_path

    @classmethod
    def acquire(cls, engine: Engine, key: int, pid_path: Path) -> PgLock:
        me = f"factory-daemon {socket.gethostname()} {os.getpid()}"
        conn = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
        conn.execute(text("SELECT set_config('application_name', :n, false)"), {"n": me})
        ok = conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": key}).scalar()
        if not ok:
            owner = conn.execute(text(
                "SELECT a.application_name FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid "
                "WHERE l.locktype = 'advisory' AND l.objid = :k AND l.granted LIMIT 1"), {"k": key}).scalar()
            conn.close()
            raise LockHeld(f"{owner or 'unknown owner'} (Postgres advisory lock)")
        pid_path.parent.mkdir(parents=True, exist_ok=True)
        pid_path.write_text(str(os.getpid()))
        return cls(conn, key, pid_path)

    def release(self) -> None:
        try:
            self.conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": self.key})
        finally:
            self.conn.close()
            try:
                if self.pid_path.exists() and self.pid_path.read_text().strip() == str(os.getpid()):
                    self.pid_path.unlink()
            except OSError:
                pass


class FileBlobStore:
    """Content-addressed blobs at $FACTORY_HOME/blobs/<sha256>."""

    def __init__(self, root: Path):
        self.root = root
        self._lock = threading.Lock()

    def put(self, data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()
        path = self.root / digest
        if not path.exists():
            self.root.mkdir(parents=True, exist_ok=True)
            tmp = self.root / f".{digest}.{os.getpid()}.{threading.get_ident()}.tmp"
            tmp.write_bytes(data)
            os.replace(tmp, path)
        return digest

    def get(self, digest: str) -> bytes | None:
        if not all(c in "0123456789abcdef" for c in digest) or len(digest) != 64:
            return None
        path = self.root / digest
        return path.read_bytes() if path.exists() else None

    def sweep(self, referenced: set[str], min_age_s: float = 0) -> int:
        """Remove orphans: blobs written before a row that never committed. Young blobs may still be awaiting
        their row, so only blobs older than `min_age_s` are considered."""
        import time

        removed = 0
        if not self.root.exists():
            return 0
        cutoff = time.time() - min_age_s
        for p in self.root.iterdir():
            try:
                old = p.stat().st_mtime < cutoff
            except FileNotFoundError:
                continue
            if old and (p.name.endswith(".tmp") or (len(p.name) == 64 and p.name not in referenced)):
                p.unlink(missing_ok=True)
                removed += 1
        return removed


# ---------------------------------------------------------------- repositories


class _Repo:
    def __init__(self, s: SqlStorage):
        self.s = s


class RunsRepo(_Repo):
    def create(self, row: dict[str, Any], idem_key: str) -> InsertResult:
        with Tx(self.s) as conn:
            return self.s.insert_idempotent(conn, S.runs, row, idem_key)

    def get(self, run_id: str) -> dict[str, Any] | None:
        with self.s.read() as conn:
            return _row(conn.execute(select(S.runs).where(S.runs.c.id == run_id)).first())

    def list(self, limit: int = 200, status: str | None = None) -> list[dict[str, Any]]:
        q = select(S.runs).order_by(S.runs.c.created_at.desc()).limit(limit)
        if status:
            q = q.where(S.runs.c.status == status)
        with self.s.read() as conn:
            return [_row(r) for r in conn.execute(q)]

    def update(self, run_id: str, fields: dict[str, Any], idem_key: str | None = None) -> int | None:
        with Tx(self.s) as conn:
            conn.execute(update(S.runs).where(S.runs.c.id == run_id).values(**fields))
            key = idem_key or f"runs:{run_id}:{utcnow().isoformat()}:{os.urandom(4).hex()}"
            return self.s.append_event(conn, run_id, fields.get("current_node"), "runs",
                                       {"id": run_id, **fields}, key)


class EventsRepo(_Repo):
    def append(self, run_id: str | None, node_id: str | None, kind: str, payload: dict[str, Any],
               idem_key: str) -> int | None:
        with Tx(self.s) as conn:
            return self.s.append_event(conn, run_id, node_id, kind, payload, idem_key)

    def list(self, run_id: str | None = None, after: int = 0, limit: int = 1000,
             kinds: list[str] | None = None) -> list[dict[str, Any]]:
        q = select(S.run_events).where(S.run_events.c.id > after).order_by(S.run_events.c.id).limit(limit)
        if run_id is not None:
            q = q.where(S.run_events.c.run_id == run_id)
        if kinds:
            q = q.where(S.run_events.c.kind.in_(kinds))
        with self.s.read() as conn:
            return [_row(r) for r in conn.execute(q)]

    def max_id(self) -> int:
        with self.s.read() as conn:
            return conn.execute(select(func.max(S.run_events.c.id))).scalar() or 0


class HandoffsRepo(_Repo):
    def insert(self, row: dict[str, Any], idem_key: str) -> InsertResult:
        with Tx(self.s) as conn:
            return self.s.insert_idempotent(conn, S.handoffs, {"status": "pending", **row}, idem_key)

    def claim_pending(self, run_id: str) -> list[dict[str, Any]]:
        t = S.handoffs
        with Tx(self.s) as conn:
            q = select(t).where(and_(t.c.run_id == run_id, t.c.status == "pending")).order_by(t.c.id)
            if self.s.dialect_name != "sqlite":
                q = q.with_for_update()
            rows = [_row(r) for r in conn.execute(q)]
            if rows:
                now = utcnow()
                conn.execute(update(t).where(t.c.id.in_([r["id"] for r in rows]))
                             .values(status="delivered", delivered_at=now))
                for r in rows:
                    r["status"] = "delivered"
                    self.s.append_event(conn, run_id, r.get("to_node"), "handoff_delivered",
                                        {"id": r["id"], "kind": r["kind"]}, f"handoff_delivered:{r['id']}")
            return [_jsonable(r) for r in rows]

    def mark_acted(self, ids: list[int], idem_key: str) -> None:
        if not ids:
            return
        t = S.handoffs
        with Tx(self.s) as conn:
            conn.execute(update(t).where(and_(t.c.id.in_(ids), t.c.status == "delivered"))
                         .values(status="acted_on", acted_on_at=utcnow()))

    def expire_pending(self, run_id: str, idem_key: str) -> int:
        t = S.handoffs
        with Tx(self.s) as conn:
            res = conn.execute(update(t).where(and_(t.c.run_id == run_id, t.c.status == "pending"))
                               .values(status="expired"))
            return res.rowcount or 0

    def list(self, run_id: str) -> list[dict[str, Any]]:
        t = S.handoffs
        with self.s.read() as conn:
            return [_row(r) for r in conn.execute(select(t).where(t.c.run_id == run_id).order_by(t.c.id))]


class WatchdogRepo(_Repo):
    def insert(self, row: dict[str, Any], idem_key: str) -> InsertResult:
        with Tx(self.s) as conn:
            return self.s.insert_idempotent(conn, S.watchdog_events, row, idem_key)

    def get(self, event_id: int) -> dict[str, Any] | None:
        t = S.watchdog_events
        with self.s.read() as conn:
            return _row(conn.execute(select(t).where(t.c.id == event_id)).first())

    def list(self, run_id: str | None = None, signature: str | None = None) -> list[dict[str, Any]]:
        t = S.watchdog_events
        q = select(t).order_by(t.c.id)
        if run_id:
            q = q.where(t.c.run_id == run_id)
        if signature:
            q = q.where(t.c.signature == signature)
        with self.s.read() as conn:
            return [_row(r) for r in conn.execute(q)]


class VerdictsRepo(_Repo):
    def insert(self, row: dict[str, Any], idem_key: str) -> InsertResult:
        with Tx(self.s) as conn:
            return self.s.insert_idempotent(conn, S.judge_verdicts, row, idem_key)

    def get(self, verdict_id: int) -> dict[str, Any] | None:
        t = S.judge_verdicts
        with self.s.read() as conn:
            return _row(conn.execute(select(t).where(t.c.id == verdict_id)).first())

    def list(self, run_id: str | None = None, unlabelled: bool = False, tier: int | None = None,
             action: str | None = None) -> list[dict[str, Any]]:
        t = S.judge_verdicts
        q = select(t).order_by(t.c.id)
        if run_id:
            q = q.where(t.c.run_id == run_id)
        if unlabelled:
            q = q.where(and_(t.c.applied.is_(True), t.c.outcome.is_(None)))
        if tier is not None:
            q = q.where(t.c.tier == tier)
        if action:
            q = q.where(t.c.action == action)
        with self.s.read() as conn:
            return [_row(r) for r in conn.execute(q)]

    def set_outcome(self, verdict_id: int, outcome: str, idem_key: str) -> None:
        t = S.judge_verdicts
        with Tx(self.s) as conn:
            res = conn.execute(update(t).where(and_(t.c.id == verdict_id, t.c.outcome.is_(None)))
                               .values(outcome=outcome, outcome_at=utcnow()))
            if res.rowcount:
                run_id = conn.execute(select(t.c.run_id).where(t.c.id == verdict_id)).scalar()
                self.s.append_event(conn, run_id, None, "verdict_outcome",
                                    {"id": verdict_id, "outcome": outcome}, idem_key)

    def set_applied(self, verdict_id: int, applied: bool, idem_key: str) -> None:
        t = S.judge_verdicts
        with Tx(self.s) as conn:
            conn.execute(update(t).where(t.c.id == verdict_id).values(applied=applied))

    def set_observe(self, verdict_id: int, observe: dict[str, Any]) -> None:
        t = S.judge_verdicts
        with Tx(self.s) as conn:
            conn.execute(update(t).where(t.c.id == verdict_id).values(observe=observe))


class MemoryRepo(_Repo):
    def lookup(self, scope: str, signature: str, statuses: tuple[str, ...]) -> dict[str, Any] | None:
        t = S.memory
        with self.s.read() as conn:
            return _row(conn.execute(select(t).where(and_(
                t.c.scope == scope, t.c.signature == signature, t.c.status.in_(statuses)))).first())

    def get(self, memory_id: int) -> dict[str, Any] | None:
        t = S.memory
        with self.s.read() as conn:
            return _row(conn.execute(select(t).where(t.c.id == memory_id)).first())

    def list(self, status: str | None = None, scope: str | None = None) -> list[dict[str, Any]]:
        t = S.memory
        q = select(t).order_by(t.c.id)
        if status:
            q = q.where(t.c.status == status)
        if scope:
            q = q.where(t.c.scope == scope)
        with self.s.read() as conn:
            return [_row(r) for r in conn.execute(q)]

    def insert(self, row: dict[str, Any], idem_key: str) -> InsertResult:
        t = S.memory
        with Tx(self.s) as conn:
            existing = conn.execute(select(t.c.id).where(and_(
                t.c.scope == row["scope"], t.c.signature == row["signature"]))).first()
            if existing:
                return AlreadyPresent(existing[0])
            return self.s.insert_idempotent(conn, t, row, idem_key)

    def update(self, memory_id: int, fields: dict[str, Any], idem_key: str | None = None) -> None:
        t = S.memory
        with Tx(self.s) as conn:
            conn.execute(update(t).where(t.c.id == memory_id).values(**fields))
            if idem_key:
                self.s.append_event(conn, None, None, "memory", {"id": memory_id, **fields}, idem_key)

    def projects_with(self, signature: str, status: str) -> list[str]:
        t = S.memory
        with self.s.read() as conn:
            return [r[0] for r in conn.execute(select(t.c.scope).where(and_(
                t.c.signature == signature, t.c.status == status, t.c.scope.like("project:%"))))]


class ForgeRunsRepo(_Repo):
    def upsert(self, run_id: str, fields: dict[str, Any], idem_key: str) -> None:
        t = S.forge_runs
        with Tx(self.s) as conn:
            exists = conn.execute(select(t.c.run_id).where(t.c.run_id == run_id)).first()
            if exists:
                if fields:
                    conn.execute(update(t).where(t.c.run_id == run_id).values(**fields))
                    self.s.append_event(conn, run_id, None, "forge_runs", {"run_id": run_id, **fields},
                                        f"forge_runs:{idem_key}")
            else:
                self.s.insert_idempotent(conn, t, {"run_id": run_id, **fields}, idem_key, pk="run_id")

    def get(self, run_id: str) -> dict[str, Any] | None:
        t = S.forge_runs
        with self.s.read() as conn:
            return _row(conn.execute(select(t).where(t.c.run_id == run_id)).first())

    def max_attempt(self, repo: str, issue_number: int) -> int:
        t = S.forge_runs
        with self.s.read() as conn:
            return conn.execute(select(func.max(t.c.attempt)).where(and_(
                t.c.repo == repo, t.c.issue_number == issue_number))).scalar() or 0

    def for_issue(self, repo: str, issue_number: int) -> list[dict[str, Any]]:
        t = S.forge_runs
        with self.s.read() as conn:
            return [_row(r) for r in conn.execute(select(t).where(and_(
                t.c.repo == repo, t.c.issue_number == issue_number)).order_by(t.c.attempt))]

    def list(self) -> list[dict[str, Any]]:
        with self.s.read() as conn:
            return [_row(r) for r in conn.execute(select(S.forge_runs))]


class DeliveriesRepo(_Repo):
    def record(self, delivery_id: str, repo: str, event: str) -> bool:
        with Tx(self.s) as conn:
            res = self.s.insert_idempotent(conn, S.forge_deliveries, {
                "delivery_id": delivery_id, "repo": repo, "event": event, "received_at": utcnow(),
            }, f"delivery:{delivery_id}", pk="delivery_id")
            return res.inserted

    def mark_processed(self, delivery_id: str) -> None:
        t = S.forge_deliveries
        with Tx(self.s) as conn:
            conn.execute(update(t).where(t.c.delivery_id == delivery_id).values(processed_at=utcnow()))


class CursorsRepo(_Repo):
    def get(self, repo: str) -> int:
        t = S.forge_cursors
        with self.s.read() as conn:
            return conn.execute(select(t.c.last_comment_id).where(t.c.repo == repo)).scalar() or 0

    def set(self, repo: str, last_comment_id: int) -> None:
        t = S.forge_cursors
        with Tx(self.s) as conn:
            exists = conn.execute(select(t.c.repo).where(t.c.repo == repo)).first()
            if exists:
                conn.execute(update(t).where(t.c.repo == repo).values(
                    last_comment_id=last_comment_id, updated_at=utcnow()))
            else:
                self.s.insert_idempotent(conn, t, {"repo": repo, "last_comment_id": last_comment_id,
                                                   "updated_at": utcnow()}, f"cursor:{repo}", pk="repo")


class RowsRepo(_Repo):
    def __init__(self, s: SqlStorage, table: Table):
        super().__init__(s)
        self.table = table

    def insert(self, row: dict[str, Any], idem_key: str) -> InsertResult:
        with Tx(self.s) as conn:
            return self.s.insert_idempotent(conn, self.table, row, idem_key)

    def list(self, **where: Any) -> list[dict[str, Any]]:
        t = self.table
        q = select(t).order_by(t.c.id)
        for k, v in where.items():
            q = q.where(t.c[k] == v)
        with self.s.read() as conn:
            return [_row(r) for r in conn.execute(q)]


class ModelRequestsRepo(_Repo):
    def insert(self, row: dict[str, Any], idem_key: str) -> InsertResult:
        with Tx(self.s) as conn:
            return self.s.insert_idempotent(conn, S.model_requests, row, idem_key)

    def stats(self, since: datetime | None = None) -> list[dict[str, Any]]:
        """Per model and host: requests, how many were cut off at the output limit, tokens, cost, runs, last seen.

        Cut off means finish reason `length` or output reaching the cap: some hosts (Wafer) report `tool_call` for a
        response stopped at the cap. Rows from before caps count from DEFAULT_MAX_OUTPUT, which no real one reached."""
        t = S.model_requests
        cut_off = and_(func.coalesce(t.c.finish_reason, "") != "agent",  # "agent" rows are whole nodes, not responses
                       or_(t.c.finish_reason == "length",
                           t.c.output_tokens >= func.coalesce(t.c.max_output, DEFAULT_MAX_OUTPUT)))
        q = select(t.c.model, t.c.provider, func.count().label("requests"),
                   func.sum(case((cut_off, 1), else_=0)).label("truncated"),
                   func.sum(case((t.c.finish_reason == "error", 1), else_=0)).label("errors"),
                   func.sum(t.c.input_tokens).label("input_tokens"), func.sum(t.c.output_tokens).label("output_tokens"),
                   func.sum(t.c.cost).label("cost"), func.avg(t.c.duration_ms).label("avg_ms"),
                   func.count(func.distinct(t.c.run_id)).label("runs"), func.max(t.c.created_at).label("last_seen"),
                   ).group_by(t.c.model, t.c.provider).order_by(t.c.model, func.count().desc())
        if since is not None:
            q = q.where(t.c.created_at >= since)
        with self.s.read() as conn:
            return [_row(r) for r in conn.execute(q)]

    def cost_by_run(self) -> dict[str, float]:
        t = S.model_requests
        q = select(t.c.run_id, func.sum(t.c.cost)).where(t.c.run_id.is_not(None)).group_by(t.c.run_id)
        with self.s.read() as conn:
            return {run_id: float(cost or 0) for run_id, cost in conn.execute(q)}


class IncidentsRepo(_Repo):
    def insert(self, row: dict[str, Any], idem_key: str) -> InsertResult:
        with Tx(self.s) as conn:
            return self.s.insert_idempotent(conn, S.incidents, row, idem_key)

    def find_open(self, fingerprint: str) -> dict[str, Any] | None:
        t = S.incidents
        with self.s.read() as conn:
            return _row(conn.execute(select(t).where(and_(
                t.c.fingerprint == fingerprint, t.c.status != "closed")).order_by(t.c.id.desc())).first())

    def get(self, incident_id: int) -> dict[str, Any] | None:
        t = S.incidents
        with self.s.read() as conn:
            return _row(conn.execute(select(t).where(t.c.id == incident_id)).first())

    def update(self, incident_id: int, fields: dict[str, Any], idem_key: str | None = None) -> None:
        t = S.incidents
        with Tx(self.s) as conn:
            conn.execute(update(t).where(t.c.id == incident_id).values(**fields))

    def list(self, status: str | None = None) -> list[dict[str, Any]]:
        t = S.incidents
        q = select(t).order_by(t.c.id.desc())
        if status:
            q = q.where(t.c.status == status)
        with self.s.read() as conn:
            return [_row(r) for r in conn.execute(q)]

    def count_created_since(self, since_iso: str) -> int:
        t = S.incidents
        with self.s.read() as conn:
            return conn.execute(select(func.count()).select_from(t).where(
                t.c.first_seen_at >= datetime.fromisoformat(since_iso))).scalar() or 0


class PostmortemsRepo(_Repo):
    def insert(self, row: dict[str, Any], idem_key: str) -> InsertResult:
        with Tx(self.s) as conn:
            return self.s.insert_idempotent(conn, S.postmortems, row, idem_key)

    def get(self, postmortem_id: int) -> dict[str, Any] | None:
        t = S.postmortems
        with self.s.read() as conn:
            return _row(conn.execute(select(t).where(t.c.id == postmortem_id)).first())

    def find(self, idem_key: str) -> dict[str, Any] | None:
        t = S.postmortems
        with self.s.read() as conn:
            return _row(conn.execute(select(t).where(t.c.idem_key == idem_key)).first())

    def list(self, run_id: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
        t = S.postmortems
        q = select(t).order_by(t.c.id.desc())
        if run_id:
            q = q.where(t.c.run_id == run_id)
        if status:
            q = q.where(t.c.status == status)
        with self.s.read() as conn:
            return [_row(r) for r in conn.execute(q)]

    def update(self, postmortem_id: int, fields: dict[str, Any], idem_key: str) -> None:
        t = S.postmortems
        with Tx(self.s) as conn:
            row = conn.execute(select(t.c.run_id).where(t.c.id == postmortem_id)).first()
            conn.execute(update(t).where(t.c.id == postmortem_id).values(**fields))
            if row is not None:
                self.s.append_event(conn, row[0], None, "postmortems", {"id": postmortem_id, **fields}, idem_key)


class LessonsRepo(_Repo):
    def insert(self, row: dict[str, Any], idem_key: str) -> InsertResult:
        with Tx(self.s) as conn:
            return self.s.insert_idempotent(conn, S.lessons, {"updated_at": utcnow(), **row}, idem_key)

    def get(self, lesson_id: int) -> dict[str, Any] | None:
        t = S.lessons
        with self.s.read() as conn:
            return _row(conn.execute(select(t).where(t.c.id == lesson_id)).first())

    def list(self, status: str | None = None, scope: str | None = None,
             kind: str | None = None) -> list[dict[str, Any]]:
        t = S.lessons
        q = select(t).order_by(t.c.occurrences.desc(), t.c.id.desc())
        for col, v in (("status", status), ("scope", scope), ("kind", kind)):
            if v:
                q = q.where(t.c[col] == v)
        with self.s.read() as conn:
            return [_row(r) for r in conn.execute(q)]

    def find_by_key(self, key: str) -> dict[str, Any] | None:
        """The lesson with this deduplication key, whatever its status (a rejected one stays rejected)."""
        t = S.lessons
        with self.s.read() as conn:
            return _row(conn.execute(select(t).where(t.c.key == key).order_by(t.c.id)).first())

    def update(self, lesson_id: int, fields: dict[str, Any]) -> None:
        t = S.lessons
        with Tx(self.s) as conn:
            conn.execute(update(t).where(t.c.id == lesson_id).values(updated_at=utcnow(), **fields))

    def add_occurrence(self, lesson_id: int, run_id: str, evidence: list[int]) -> bool:
        """Adds a run to a lesson. Idempotent per run: returns False when the run was already counted."""
        t = S.lessons
        with Tx(self.s) as conn:
            row = conn.execute(select(t.c.run_ids, t.c.evidence).where(t.c.id == lesson_id)).first()
            if row is None or run_id in (row[0] or []):
                return False
            conn.execute(update(t).where(t.c.id == lesson_id).values(
                run_ids=[*(row[0] or []), run_id], evidence=[*(row[1] or []), *evidence][-50:],
                occurrences=len(row[0] or []) + 1, updated_at=utcnow()))
            return True


class OverlaysRepo(_Repo):
    def insert(self, row: dict[str, Any], idem_key: str) -> InsertResult:
        with Tx(self.s) as conn:
            return self.s.insert_idempotent(conn, S.prompt_overlays, row, idem_key)

    def get(self, overlay_id: int) -> dict[str, Any] | None:
        t = S.prompt_overlays
        with self.s.read() as conn:
            return _row(conn.execute(select(t).where(t.c.id == overlay_id)).first())

    def list(self, status: str | None = None) -> list[dict[str, Any]]:
        t = S.prompt_overlays
        q = select(t).order_by(t.c.id)
        if status:
            q = q.where(t.c.status == status)
        with self.s.read() as conn:
            return [_row(r) for r in conn.execute(q)]

    def update(self, overlay_id: int, fields: dict[str, Any]) -> None:
        t = S.prompt_overlays
        with Tx(self.s) as conn:
            conn.execute(update(t).where(t.c.id == overlay_id).values(**fields))
