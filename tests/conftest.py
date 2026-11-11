import os
import socket
import warnings
from pathlib import Path

import pytest

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
# The forge suites run on the host sandbox; production config refuses that (issue #69, tests/unit/test_forge_sandbox.py).
os.environ.setdefault("FACTORY_TEST_ALLOW_NONE_SANDBOX_IN_FORGE", "1")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def postgres_url() -> str | None:
    return os.environ.get("FACTORY_TEST_POSTGRES_URL") or None


def reset_postgres(url: str) -> None:
    from sqlalchemy import create_engine, text

    sa_url = url.replace("postgresql://", "postgresql+psycopg://", 1) if url.startswith("postgresql://") else url
    eng = create_engine(sa_url, isolation_level="AUTOCOMMIT")
    with eng.connect() as conn:
        conn.execute(text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                          "WHERE datname = current_database() AND pid <> pg_backend_pid()"))
        conn.execute(text("DROP SCHEMA IF EXISTS dbos CASCADE"))
        conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    eng.dispose()


def storage_backends() -> list:
    params = [pytest.param("sqlite", id="sqlite")]
    params.append(pytest.param("postgres", id="postgres", marks=pytest.mark.postgres))
    return params


def storage_overrides(backend: str) -> dict:
    if backend == "postgres":
        url = postgres_url()
        if not url:
            pytest.skip("Postgres suite skipped: set FACTORY_TEST_POSTGRES_URL to a disposable database")
        reset_postgres(url)
        return {"storage": {"backend": "postgres", "url": url}}
    return {}


def default_storage_backend() -> str:
    return os.environ.get("FACTORY_TEST_STORAGE", "sqlite")


@pytest.fixture
def tmp_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    return home


def pytest_sessionfinish(session, exitstatus):
    if not postgres_url():
        warnings.warn("Postgres contract suites were skipped (FACTORY_TEST_POSTGRES_URL is not set)", stacklevel=1)
