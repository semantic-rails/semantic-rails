"""The release's check that its commit passed every live test, on replies as GitHub sends them."""

from __future__ import annotations

import importlib.util
import urllib.error
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
COMMIT = "b43f5581edba0e78110b2acdc6b07a8a1b78eb4f"
WHOLE_RUN = "Every test ran on every warehouse"


@pytest.fixture
def check(monkeypatch, capsys):
    """The exit code and the words of `live` when GitHub holds `runs` on the commit, each the run's
    conclusion and that of its last job, or None for a run that has no such job."""
    spec = importlib.util.spec_from_file_location(
        "release_checks", ROOT / "scripts" / "release_checks.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def run(*runs, options=(), error=None):
        asked = "actions/workflows/warehouse-live.yml/runs?event=workflow_dispatch"
        replies = {
            "commits/refs/tags/v1.2.3": {"sha": COMMIT},
            f"{asked}&head_sha={COMMIT}&per_page=100": {
                "workflow_runs": [
                    {"id": n, "html_url": f"https://run/{n}", "status": "in_progress"}
                    | {"conclusion": conclusion}
                    for n, (conclusion, _) in enumerate(runs)
                ]
            },
        }
        for n, (_, last) in enumerate(runs):
            jobs = [{"name": "Every kind of statement on Athena", "conclusion": "success"}]
            jobs += [{"name": WHOLE_RUN, "conclusion": last}] if last else []
            replies[f"actions/runs/{n}/jobs?per_page=100"] = {"jobs": jobs}

        def github(path):
            if error:
                raise error
            return replies[path]

        monkeypatch.setattr(module, "github", github)
        code = module.main(["live", "--ref", "refs/tags/v1.2.3", *options])
        said = capsys.readouterr()
        return code, said.out, said.err

    return run


def test_a_whole_run_that_passed_lets_the_release_go(check):
    code, out, _ = check(("failure", "skipped"), ("success", "skipped"), ("success", "success"))
    assert code == 0
    assert out == f"{COMMIT}: every live test passed on every warehouse, https://run/2\n"


@pytest.mark.parametrize(
    ("run", "told"),
    [
        (("success", "skipped"), f"passed, without the job `{WHOLE_RUN}`"),  # targeted
        (("success", None), f"passed, without the job `{WHOLE_RUN}`"),  # older than the job
        (("failure", "skipped"), "failure"),
        (("failure", "success"), "failure"),  # one job was run again alone, and failed
        (("cancelled", None), "cancelled"),
        ((None, None), "in_progress"),
    ],
)
def test_any_other_run_does_not(check, run, told):
    code, out, err = check(run)
    assert code == 1
    assert out.startswith("::error title=Release check failed::No run of every live test")
    assert "gh workflow run warehouse-live.yml --ref main -f warehouse=all" in out
    assert err.endswith(f"Live runs on this commit:\n  https://run/0: {told}\n")


def test_no_run_and_no_reply_stop_the_release(check):
    code, _, err = check()
    assert code == 1 and err.endswith("Live runs on this commit:\n  none\n")
    code, out, _ = check(("success", "success"), error=urllib.error.URLError("no route"))
    assert code == 1 and "no route" in out


def test_readiness_only_warns(check):
    code, out, _ = check(options=["--warn"])
    assert code == 0 and out.startswith("::warning title=Not ready to release::No run of every")


def test_the_workflows_hold_what_the_check_relies_on():
    def jobs(name):
        text = (ROOT / ".github" / "workflows" / name).read_text("utf-8")
        return yaml.safe_load(text)["jobs"]

    live = jobs("warehouse-live.yml")
    last = live.pop("whole-run")
    assert last["name"] == WHOLE_RUN
    assert last["if"] == "inputs.warehouse == 'all' && inputs.select == ''"
    assert sorted(last["needs"]) == sorted(live)
    assert set(jobs("publish.yml")["publish"]["needs"]) == {"test", "live"}
