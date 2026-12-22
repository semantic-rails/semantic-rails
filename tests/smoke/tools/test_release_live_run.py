"""The release's check that its commit passed every live test, on replies as GitHub sends them."""

from __future__ import annotations

import importlib.util
import os
import subprocess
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
    conclusion, that of its last job, or None for a run that has no such job, and that of its job on
    Snowflake."""
    spec = importlib.util.spec_from_file_location(
        "release_checks", ROOT / "scripts" / "release_checks.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def run(*runs, options=(), error=None, main="ahead"):
        asked = "actions/workflows/warehouse-live.yml/runs?event=workflow_dispatch"
        replies = {
            "commits/refs/tags/v1.2.3": {"sha": COMMIT},
            f"compare/{COMMIT}...main?per_page=1&page=2": {"status": main},
            f"{asked}&head_sha={COMMIT}&per_page=100": {
                "workflow_runs": [
                    {"id": n, "html_url": f"https://run/{n}", "status": "in_progress"}
                    | {"conclusion": conclusion}
                    for n, (conclusion, *_) in enumerate(runs)
                ]
            },
        }
        for n, (conclusion, last, *snowflake) in enumerate(runs):
            jobs = [{"name": "Every kind of statement on Athena", "conclusion": "success"}]
            jobs.append({"name": "On Snowflake", "conclusion": (snowflake or [conclusion])[0]})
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


@pytest.mark.parametrize("main", ["identical", "ahead"])  # the newest commit on main, or an older
def test_a_whole_run_that_passed_lets_the_release_go(check, main):
    runs = [("failure", "skipped"), ("success", "skipped"), ("success", "success")]
    code, out, _ = check(*runs, main=main)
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
    assert err.endswith(f"Live runs on this commit:\n  https://run/0: {told}\n")


START = "gh workflow run warehouse-live.yml --ref main -f warehouse=all"
WAIT = "A run has not ended yet: wait for it"


@pytest.mark.parametrize(
    ("runs", "advice"),
    [
        ([], START),
        ([("success", "skipped", "skipped")], START),  # on one warehouse
        ([("failure", "skipped", "skipped")], START),
        ([("failure", None)], START),  # its workflow has no last job to repeat
        ([(None, None)], WAIT),
        ([("failure", "skipped"), (None, None)], WAIT),
        ([("success", "skipped"), ("failure", "skipped")], "gh run rerun 1 --failed`"),
        ([("failure", "failure"), ("failure", "skipped")], "gh run rerun 0 --failed`"),
        ([("cancelled", "skipped")], "gh run rerun 0`"),
        ([("failure", "skipped", "cancelled")], "gh run rerun 0`"),  # `--failed` may leave it out
    ],
)
def test_the_advice_is_to_wait_or_to_repeat_a_whole_run_or_else_to_start_one(check, runs, advice):
    out = check(*runs)[1]
    assert advice in out
    assert [WAIT in out, "gh run rerun" in out, START in out].count(True) == 1


def test_a_commit_that_is_not_on_main_is_refused(check):
    code, out, _ = check(("success", "success"), main="diverged")
    assert code == 1 and f"{COMMIT} is not on main." in out


def test_no_run_and_no_reply_stop_the_release(check):
    code, _, err = check()
    assert code == 1 and err.endswith("Live runs on this commit:\n  none\n")
    code, out, _ = check(("success", "success"), error=urllib.error.URLError("no route"))
    assert code == 1 and "no route" in out


def test_readiness_only_warns(check):
    code, out, _ = check(options=["--warn"])
    assert code == 0 and out.startswith("::warning title=Not ready to release::No run of every")


def jobs(name):
    return yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text("utf-8"))["jobs"]


def test_the_live_workflow_ends_with_a_job_that_only_a_whole_run_completes():
    live = jobs("warehouse-live.yml")
    last = live.pop("whole-run")
    assert last["name"] == WHOLE_RUN
    assert last["if"] == "inputs.warehouse == 'all' && inputs.select == ''"
    assert sorted(last["needs"]) == sorted(live)


def test_the_job_is_named_after_what_it_did():
    name = " ".join(jobs("publish.yml")["live"]["name"].split())
    assert name == (
        "${{ vars.RELEASE_WITHOUT_LIVE_TESTS == (inputs.tag || github.ref_name) "
        "&& 'NO LIVE TESTS for this release' || 'Live tests on every warehouse' }}"
    )


def test_publishing_waits_for_the_check_and_cannot_pass_over_it():
    publish = jobs("publish.yml")
    assert set(publish["publish"]["needs"]) == {"test", "live"}
    for part in (publish["publish"], publish["live"], *publish["live"]["steps"]):
        assert not {"if", "continue-on-error"} & set(part)


@pytest.mark.parametrize(
    ("variable", "without"),
    [("", False), ("v1.2.2", False), ("v1.2", False), ("true", False), ("v*", False)]
    + [("v1.2.3", True)],
)
def test_only_the_tag_that_the_variable_names_goes_without_the_check(tmp_path, variable, without):
    step = jobs("publish.yml")["live"]["steps"][-1]
    assert step["env"]["WITHOUT"] == "${{ vars.RELEASE_WITHOUT_LIVE_TESTS }}"
    python = tmp_path / "python3"
    python.write_text('#!/bin/sh\necho "called: $*"\nexit 7\n')
    python.chmod(0o755)
    env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "RELEASE_TAG": "v1.2.3"}
    env |= {"WITHOUT": variable, "GITHUB_STEP_SUMMARY": str(tmp_path / "summary")}
    done = subprocess.run(
        ["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True, check=False
    )
    if without:
        assert done.returncode == 0
        assert done.stdout.startswith("::warning title=No live tests for this release::")
        assert "lets v1.2.3 go without" in (tmp_path / "summary").read_text()
    else:
        assert done.returncode == 7
        assert done.stdout == "called: scripts/release_checks.py live --ref refs/tags/v1.2.3\n"
