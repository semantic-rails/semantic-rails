"""Every scheduled workflow opens an issue when it does not pass, so that none stays red unseen."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[3] / ".github" / "workflows"


def scheduled():
    for file in sorted(WORKFLOWS.glob("*.yml")):
        workflow = yaml.safe_load(file.read_text("utf-8"))
        if "schedule" in workflow[True]:  # YAML reads the key `on` as true
            yield pytest.param(workflow["jobs"], id=file.stem)


@pytest.mark.parametrize("jobs", list(scheduled()))
def test_a_scheduled_workflow_tracks_each_of_its_jobs(jobs):
    track = jobs.pop("track")
    assert track["uses"] == "./.github/workflows/scheduled-run-issue.yml"
    assert "always()" in track["if"]
    assert track["needs"] == list(jobs)
    # a job that reached its time limit is `cancelled`, so only `success` is a pass
    passed = " && ".join(f"needs.{job}.result == 'success'" for job in jobs)
    assert track["with"]["passed"] == f"${{{{ {passed} }}}}"
