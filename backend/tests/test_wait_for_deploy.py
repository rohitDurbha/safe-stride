"""Tests for the deploy step that waits for the new backend to answer."""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github" / "scripts" / "wait_for_deploy.py"
spec = importlib.util.spec_from_file_location("wait_for_deploy", SCRIPT)
wait_for_deploy = importlib.util.module_from_spec(spec)
sys.modules["wait_for_deploy"] = wait_for_deploy
spec.loader.exec_module(wait_for_deploy)

SHA = "b39e576f0c1d2e3f4a5b6c7d8e9f00112233445566"


def replay(*answers):
    seen = list(answers)
    return lambda base: seen.pop(0)


def test_waits_through_the_old_deployment_until_the_new_commit_answers(capsys):
    naps = []
    ok = wait_for_deploy.wait_for("https://x.test", SHA, attempts=5,
                                  fetcher=replay("", None, "5ed618c00000", SHA[:12]),
                                  sleep=naps.append)
    assert ok
    assert len(naps) == 3
    out = capsys.readouterr().out
    assert "attempt 4: the backend runs b39e576f0c1d" in out


def test_gives_up_when_the_new_commit_never_answers():
    naps = []
    ok = wait_for_deploy.wait_for("https://x.test", SHA, attempts=3,
                                  fetcher=lambda base: "5ed618c00000", sleep=naps.append)
    assert not ok
    assert len(naps) == 2


def test_an_empty_commit_never_counts_as_a_match():
    assert not wait_for_deploy.wait_for("https://x.test", "", attempts=2,
                                        fetcher=lambda base: "", sleep=lambda s: None)


def test_deploy_passes_the_commit_and_waits_before_checking_the_site():
    workflow = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
    assert '--env "DEPLOY_COMMIT=$GITHUB_SHA"' in workflow
    wait = workflow.index("wait_for_deploy.py")
    assert wait < workflow.index("Ask the live backend for a route")
    assert wait < workflow.index("live_check.py")

