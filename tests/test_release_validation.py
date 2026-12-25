"""Exercise the actual release lookup with simulated GitHub API snapshots."""

import json
import subprocess
import time
from pathlib import Path

import pytest
import yaml


def run(number: int, conclusion: str | None, *, branch: str = "main", event: str = "push", sha: str = "release"):
    return {
        "id": number,
        "run_number": number,
        "head_sha": sha,
        "head_branch": branch,
        "event": event,
        "status": "completed" if conclusion else "in_progress",
        "conclusion": conclusion,
        "html_url": f"https://example.test/run/{number}",
    }


@pytest.mark.parametrize(
    ("snapshots", "expected"),
    [
        ([[run(1, None)], [run(1, "success"), run(2, "failure", event="workflow_dispatch")]], "blocked"),
        ([[run(1, None)], [run(2, None), run(1, "success")], [run(2, "success")]], "reused"),
        ([[run(1, None)], []], "blocked"),
        ([[run(2, None)], [run(1, "success")]], "blocked"),
        ([[run(1, "cancelled")]], "blocked"),
        ([[run(1, "success", branch="dev"), run(2, "success", sha="other")], []], "fresh"),
        ([[], [run(1, "success")]], "reused"),
    ],
)
def test_release_follows_latest_full_validation(monkeypatch, tmp_path, snapshots, expected):
    workflow = Path(__file__).parents[1] / ".github/workflows/docker-publish.yml"
    lookup = yaml.safe_load(workflow.read_text(encoding="utf8"))["jobs"]["lookup"]
    script = next(step["run"] for step in lookup["steps"] if step.get("id") == "check")
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "release")
    monkeypatch.setenv("GITHUB_SHA", "release")
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/repo")
    monkeypatch.setattr(time, "sleep", lambda _: None)
    responses = iter(snapshots)
    monkeypatch.setattr(subprocess, "check_output", lambda _: json.dumps({"workflow_runs": next(responses)}))
    if expected == "blocked":
        with pytest.raises(SystemExit) as error:
            exec(script, {})
        assert error.value.code
    else:
        exec(script, {})
    assert next(responses, None) is None
    if expected == "reused":
        assert output.read_text().strip() == "reused=true"
    else:
        assert not output.exists()
