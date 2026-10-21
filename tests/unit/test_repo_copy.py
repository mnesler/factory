import json
from pathlib import Path

import httpx

from factory.adapters.repo_copy import RepoCopier, stack_password
from factory.cli import issue_numbers
from factory.config import add_forge_repo, load_config

SRC, NEW = "acme/demo", "acme/demo-2"
PIPELINE = "kind: pipeline\nname: pr\n---\nkind: signature\nhmac: 0bad\n\n...\n"


class Stack:
    """Just enough Gitea, Drone and SonarQube for a copy, keeping what it creates."""

    def __init__(self):
        self.repos = {SRC}
        self.labels = {SRC: [{"id": 1, "name": "complexity:simple", "color": "00ff00"},
                             {"id": 2, "name": "factory/ready", "color": "ff0000"},
                             {"id": 3, "name": "factory-state/merged", "color": "0000ff"}]}
        self.issues = {SRC: {n: {"number": n, "title": f"M0-{n - 1}", "body": f"Depends on #{n - 1}",
                                 "labels": [{"name": "complexity:simple"}, {"name": "factory-state/merged"}],
                                 "state": "closed"} for n in range(2, 5)}}
        self.hooks = {SRC: [{"type": "gitea", "events": ["push"], "config": {"url": "http://factory/api/hook"}},
                            {"type": "gitea", "events": ["push"], "config": {"url": "http://drone.test/hook?secret=x"}}]}
        self.protections = {SRC: [{"rule_name": "main", "required_approvals": 0, "created_at": "x"}]}
        self.main: set[str] = set()
        self.drone = {SRC: {"protected": True, "timeout": 60, "active": True}}
        self.secrets: dict[str, list[dict]] = {}
        self.sonar = {"acme_demo"}
        self.sonar_perms: list[tuple[str, str]] = []
        self.calls: list[str] = []

    def handle(self, req: httpx.Request) -> httpx.Response:
        host, path, m = req.url.host, req.url.path, req.method
        body = json.loads(req.content) if req.content and req.headers.get("content-type") == "application/json" else {}
        self.calls.append(f"{host} {m} {path}")
        if host == "gitea.test":
            return self.gitea(m, path.removeprefix("/api/v1"), body)
        if host == "drone.test":
            return self.drone_api(m, path.removeprefix("/api"), body)
        return self.sonar_api(m, path.removeprefix("/api"), dict(httpx.QueryParams(req.content.decode()))
                              if m == "POST" else dict(req.url.params))

    def gitea(self, m, path, body):
        if path == "/user/repos" and m == "POST":
            self.repos.add(f"acme/{body['name']}")
            return httpx.Response(201, json={})
        parts = path.split("/")  # "", repos, owner, name, ...
        repo, rest = "/".join(parts[2:4]), parts[4:]
        if repo not in self.repos:
            return httpx.Response(404)
        if not rest:
            return httpx.Response(200, json={"private": False})
        what = rest[0]
        if what == "collaborators":
            return httpx.Response(204)
        if what == "labels":
            if m == "POST":
                lbls = self.labels.setdefault(repo, [])
                lbls.append({**body, "id": 100 + len(lbls)})
                return httpx.Response(201, json=lbls[-1])
            return httpx.Response(200, json=self.labels.get(repo, []))
        if what == "branches":
            return httpx.Response(200, json={}) if repo in self.main else httpx.Response(404)
        if what == "issues":
            iss = self.issues.setdefault(repo, {})
            if m == "POST":
                n = len(iss) + 1
                ids = {lbl["id"]: lbl for lbl in self.labels[repo]}
                iss[n] = {"number": n, **body, "state": "open", "labels": [ids[i] for i in body.get("labels", [])]}
                return httpx.Response(201, json=iss[n])
            if m == "PATCH":
                iss[int(rest[1])].update(body)
                return httpx.Response(201, json={})
            if len(rest) > 1:
                return httpx.Response(200, json=iss[int(rest[1])])
            return httpx.Response(200, json=list(iss.values()))
        if what == "hooks":
            if m == "POST":
                self.hooks.setdefault(repo, []).append(body)
                return httpx.Response(201, json={})
            return httpx.Response(200, json=self.hooks.get(repo, []))
        if what == "branch_protections":
            if m == "POST":
                self.protections.setdefault(repo, []).append(body)
                return httpx.Response(201, json={})
            return httpx.Response(200, json=self.protections.get(repo, []))
        return httpx.Response(404)

    def drone_api(self, m, path, body):
        if path == "/user/repos":
            return httpx.Response(200, json=[])
        parts = path.split("/")
        repo, rest = "/".join(parts[2:4]), parts[4:]
        if not rest:
            if m == "POST":
                self.drone[repo] = {"active": True}
                return httpx.Response(200, json=self.drone[repo])
            if m == "PATCH":
                self.drone[repo].update(body)
                return httpx.Response(200, json=self.drone[repo])
            return httpx.Response(200, json=self.drone[repo]) if repo in self.drone else httpx.Response(404)
        if rest[0] == "secrets":
            self.secrets.setdefault(repo, []).append(body)
            return httpx.Response(200, json={"name": body["name"]})
        if rest[0] == "sign":
            assert "kind: signature" not in body["data"]
            return httpx.Response(200, json={"data": "beef"})
        return httpx.Response(404)

    def sonar_api(self, m, path, params):
        if path == "/projects/search":
            return httpx.Response(200, json={"components": [{"key": params["projects"]}] if params["projects"]
                                             in self.sonar else []})
        if path == "/projects/create":
            self.sonar.add(params["project"])
            return httpx.Response(200, json={})
        if path == "/qualitygates/get_by_project":
            return httpx.Response(200, json={"qualityGate": {"name": "Advisory"}})
        if path == "/permissions/users":
            return httpx.Response(200, json={"users": [{"login": "drone-ci", "permissions": ["user", "scan"]}]})
        if path == "/permissions/add_user":
            self.sonar_perms.append((params["login"], params["permission"]))
            return httpx.Response(204)
        if path == "/user_tokens/generate":
            return httpx.Response(200, json={"token": "squ_new"})
        return httpx.Response(200, json={})


def copier(stack, pushed):
    def git(*args):
        if args[0] == "clone":
            work = Path(args[-1])
            work.mkdir(parents=True)
            (work / "sonar-project.properties").write_text("sonar.projectKey=acme_demo\nsonar.projectName=acme/demo\n")
            (work / ".drone.yml").write_text(PIPELINE)
            (work / "tests").mkdir()
            (work / "tests" / "test_old.py").write_text("def test_old(): pass\n")
        elif args[2] == "rm":
            import shutil

            shutil.rmtree(Path(args[1]) / args[-1])
        elif args[2] == "push":
            work = Path(args[1])
            pushed.append((args[-2], (work / "sonar-project.properties").read_text(),
                           (work / ".drone.yml").read_text(), (work / "tests").exists()))
            stack.main.add(NEW)
        elif args[2] == "checkout":
            assert args[-1] == "abc123"

    return RepoCopier("http://gitea.test", "http://drone.test", "http://sonar.test", gitea_password="g",
                      drone_token="d", sonar_password="s", admin_user="acme", webhook_secret="hush",
                      log=lambda _: None, transport=httpx.MockTransport(stack.handle), git=git)


def test_copy_makes_an_open_untagged_repo_with_the_same_issue_numbers():
    stack, pushed = Stack(), []
    assert copier(stack, pushed).copy(SRC, "demo-2", "abc123", [3, 4], remove=["tests", "missing"]) == NEW

    issues = stack.issues[NEW]
    assert [i["number"] for i in issues.values()] == [1, 2, 3, 4]
    assert all(issues[n]["state"] == "closed" for n in (1, 2))  # placeholders keep the numbers
    assert [(issues[n]["title"], issues[n]["state"], [lbl["name"] for lbl in issues[n]["labels"]],
             issues[n]["body"]) for n in (3, 4)] == [
        ("M0-2", "open", ["complexity:simple"], "Depends on #2"), ("M0-3", "open", ["complexity:simple"], "Depends on #3")]

    [(url, props, pipeline, has_tests)] = pushed
    assert not has_tests
    assert url == f"http://gitea.test/{NEW}.git"
    assert props == "sonar.projectKey=acme_demo-2\nsonar.projectName=acme/demo-2\n"
    assert pipeline.endswith("kind: signature\nhmac: beef\n\n...\n") and "0bad" not in pipeline

    assert stack.drone[NEW] == {"active": True, "protected": True, "timeout": 60}
    assert stack.secrets[NEW] == [{"name": "sonar_token", "data": "squ_new", "pull_request": True}]
    assert "acme_demo-2" in stack.sonar and stack.sonar_perms == [("drone-ci", "user"), ("drone-ci", "scan")]
    [hook] = stack.hooks[NEW]  # not Drone's: activating the repo in Drone installs that one
    assert hook["config"] == {"url": "http://factory/api/hook", "content_type": "json", "secret": "hush"}
    assert stack.protections[NEW] == [{"rule_name": "main", "required_approvals": 0}]
    assert {lbl["name"] for lbl in stack.labels[NEW]} == {"complexity:simple", "factory/ready", "factory-state/merged"}


def test_running_it_again_creates_nothing_twice():
    stack, pushed = Stack(), []
    copier(stack, pushed).copy(SRC, "demo-2", "abc123", [3, 4])
    copier(stack, pushed).copy(SRC, "demo-2", "abc123", [3, 4])
    assert len(pushed) == 1 and len(stack.issues[NEW]) == 4
    assert len(stack.hooks[NEW]) == 1 and len(stack.protections[NEW]) == 1 and len(stack.labels[NEW]) == 3
    assert len(stack.secrets[NEW]) == 1


def test_issue_numbers_and_logins_file(tmp_path):
    assert issue_numbers("2-4, 7,9-9") == [2, 3, 4, 7, 9]
    assert issue_numbers("") == []
    logins = tmp_path / "logins.txt"
    logins.write_text("Gitea (http://gitea.localhost)\nlogin: factory-admin\npassword: g1\n\n"
                      "SonarQube (http://sonar.localhost)\nlogin: admin\npassword: s1\n")
    assert (stack_password(logins, "Gitea"), stack_password(logins, "SonarQube")) == ("g1", "s1")
    assert stack_password(logins, "Drone") == "" and stack_password(tmp_path / "missing", "Gitea") == ""


def test_add_forge_repo_keeps_the_rest_of_the_config(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text('[forge]\nbackend = "gitea"  # local stack\nrepos = [\n  "acme/demo",\n]\n\n[ci]\nbackend = "drone"\n')
    assert add_forge_repo("acme/demo-2", tmp_path)
    assert not add_forge_repo("acme/demo-2", tmp_path)
    loaded = load_config(tmp_path)
    assert loaded.forge.repos == ["acme/demo", "acme/demo-2"] and loaded.ci.backend == "drone"
    assert 'backend = "gitea"  # local stack' in cfg.read_text()

    empty = tmp_path / "other"
    empty.mkdir()
    (empty / "config.toml").write_text('[ci]\nbackend = "drone"\n')
    add_forge_repo("acme/demo", empty)
    assert load_config(empty).forge.repos == ["acme/demo"]
