"""Every scheduled workflow opens an issue when it does not pass, so that none stays red unseen."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[3] / ".github" / "workflows"


def scheduled():
    for file in sorted(WORKFLOWS.glob("*.y*ml")):
        workflow = yaml.safe_load(file.read_text("utf-8"))
        if "schedule" in workflow[True]:  # YAML reads the key `on` as true
            yield pytest.param(workflow["jobs"], id=file.stem)


@pytest.mark.parametrize("jobs", list(scheduled()))
def test_a_scheduled_workflow_tracks_each_of_its_jobs(jobs):
    track = jobs.pop("track")
    assert track["uses"] == "./.github/workflows/scheduled-run-issue.yml"
    # whatever became of the jobs, and never left out on a schedule, which runs on main
    on_main, on_schedule = "github.ref == 'refs/heads/main'", "github.event_name == 'schedule'"
    assert track["if"] in [f"${{{{ always() && {when} }}}}" for when in (on_main, on_schedule)]
    assert track["permissions"] == {"actions": "read", "issues": "write"}
    assert track["needs"] == list(jobs)
    # a job that reached its time limit is `cancelled`, so only `success` is a pass
    passed = " && ".join(f"needs.{job}.result == 'success'" for job in jobs)
    assert track["with"]["passed"] == f"${{{{ {passed} }}}}"


def test_each_has_an_issue_of_its_own():
    titles = [case.values[0]["track"]["with"]["title"] for case in scheduled()]
    assert len(set(titles)) == len(titles) > 1


def test_the_tracking_also_runs_after_a_cancelled_job():
    file = WORKFLOWS / "scheduled-run-issue.yml"
    assert yaml.safe_load(file.read_text("utf-8"))["jobs"]["track"]["if"] == "${{ always() }}"
