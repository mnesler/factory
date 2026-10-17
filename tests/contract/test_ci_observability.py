"""CI and Observability contracts on the fake adapters (Drone and GCP/Docker variants need real services)."""

from factory.adapters.ci_fake import FakeCI
from factory.adapters.obs_fake import FakeObservability
from factory.ports.observability import Alert


def test_fake_ci_builds_restart_and_logs(tmp_path):
    ci = FakeCI(tmp_path / "ci.json")
    assert ci.latest_build("a/b", "sha1").status == "success"
    ci.script("sha2", ["error", "failure"], failed_steps=["trivy-fs"], logs={"trivy-fs": "CVE"})
    b = ci.latest_build("a/b", "sha2")
    assert b.status == "error" and b.final
    n = ci.restart("a/b", b.number)
    again = ci.get_build("a/b", n)
    assert again.status == "failure" and again.failed_steps == ["trivy-fs"]
    assert ci.failed_step_logs("a/b", n) == [("trivy-fs", "CVE")]
    ci.set_default("running")
    assert not ci.latest_build("a/b", "sha3").final
    ci.finish_all("success")
    assert ci.latest_build("a/b", "sha3").status == "success"
    s = ci.repo_settings("a/b")
    assert s.protected and s.pull_request_secrets == ["sonar_token"]


def test_fake_observability_pull_ack_logs_revisions(tmp_path):
    obs = FakeObservability(tmp_path / "obs.json")
    obs.fire(Alert(id="1", policy="p", service="api", environment="prod", condition="c", started_at="t", ack_id="k1"))
    alerts = obs.pull_alerts()
    assert [a.id for a in alerts] == ["1"]
    obs.ack(alerts[0])
    assert obs.pull_alerts() == []
    obs.set_logs("api", "prod", "line")
    obs.set_revision("api", "prod", "r1", "abc")
    assert obs.logs("api", "prod", "a", "b") == "line" and obs.revision_sha("api", "prod", "r1") == "abc"
