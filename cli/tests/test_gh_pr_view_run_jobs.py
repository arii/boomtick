# pylint: disable=missing-docstring,line-too-long,protected-access,redefined-outer-name
"""
Tests for the flat PR snapshot and GitHub orchestration shaping contracts.
"""

from unittest.mock import MagicMock, patch

import pytest
from dev_tools.orchestrator import Orchestrator


@pytest.fixture
def orchestrator():
    with (
        patch("dev_tools.orchestrator.GitHubClient"),
        patch("dev_tools.orchestrator.get_config"),
    ):
        orch = Orchestrator()
        orch._github = MagicMock()
        return orch


def test_get_pr_view_shapen_contract(orchestrator):
    orchestrator.github.fetch_pr_details.return_value = {
        "title": "Add feature",
        "state": "open",
        "draft": True,
        "mergeable": True,
        "head": {"sha": "abc123"},
    }
    orchestrator.github.fetch_pr_review_decision.return_value = "CHANGES_REQUESTED"
    orchestrator.github.fetch_check_runs.return_value = [
        {"name": "ci", "status": "completed", "conclusion": "success"},
        {"name": "lint", "status": "completed", "conclusion": "failure"},
        {"name": "e2e", "status": "in_progress", "conclusion": None},
        {"name": "docs", "status": "completed", "conclusion": "skipped"},
    ]

    res = orchestrator.get_pr_view_shapen(42)

    assert res["prNumber"] == 42
    assert res["title"] == "Add feature"
    assert res["state"] == "OPEN"
    assert res["draft"] is True
    assert res["reviewDecision"] == "CHANGES_REQUESTED"
    assert res["mergeable"] == "MERGEABLE"
    assert len(res["checks"]) == 4
    assert res["checks"][0] == {
        "name": "ci",
        "status": "completed",
        "conclusion": "success",
    }
    assert res["checksSummary"] == {
        "total": 4,
        "passed": 1,
        "failed": 1,
        "pending": 1,
        "skipped": 1,
    }
    orchestrator.github.fetch_check_runs.assert_called_once_with("abc123")


def test_get_pr_view_shapen_mergeable_mapping(orchestrator):
    orchestrator.github.fetch_pr_review_decision.return_value = None
    orchestrator.github.fetch_check_runs.return_value = []

    orchestrator.github.fetch_pr_details.return_value = {
        "title": "t",
        "state": "open",
        "draft": False,
        "mergeable": False,
        "head": {"sha": "s"},
    }
    assert orchestrator.get_pr_view_shapen(1)["mergeable"] == "CONFLICTING"

    orchestrator.github.fetch_pr_details.return_value = {
        "title": "t",
        "state": "open",
        "draft": False,
        "mergeable": None,
        "head": {"sha": "s"},
    }
    assert orchestrator.get_pr_view_shapen(1)["mergeable"] == "UNKNOWN"


def test_get_pr_view_shapen_no_head_sha_skips_checks(orchestrator):
    orchestrator.github.fetch_pr_details.return_value = {
        "title": "t",
        "state": "closed",
        "draft": False,
        "mergeable": True,
        "head": {},
    }
    orchestrator.github.fetch_pr_review_decision.return_value = None

    res = orchestrator.get_pr_view_shapen(7)

    assert res["checks"] == []
    assert res["checksSummary"] == {
        "total": 0,
        "passed": 0,
        "failed": 0,
        "pending": 0,
        "skipped": 0,
    }
    orchestrator.github.fetch_check_runs.assert_not_called()


def test_get_pr_view_shapen_repo_passthrough(orchestrator):
    orchestrator.github.fetch_pr_details.return_value = {
        "title": "t",
        "state": "open",
        "draft": False,
        "mergeable": True,
        "head": {"sha": "s"},
    }
    orchestrator.github.fetch_pr_review_decision.return_value = None
    orchestrator.github.fetch_check_runs.return_value = []

    orchestrator.get_pr_view_shapen(9, repo="org/repo")

    orchestrator.github.fetch_pr_details.assert_called_once_with(9, repo="org/repo")
    orchestrator.github.fetch_pr_review_decision.assert_called_once_with(
        9, repo="org/repo"
    )
    orchestrator.github.fetch_check_runs.assert_called_once_with("s", repo="org/repo")


def test_get_run_jobs_shapen_contract(orchestrator):
    orchestrator.github.fetch_workflow_run_jobs.return_value = [
        {
            "id": 1,
            "name": "build",
            "status": "completed",
            "conclusion": "failure",
            "html_url": "http://example.com/job/1",
            "steps": [
                {
                    "number": 1,
                    "name": "checkout",
                    "status": "completed",
                    "conclusion": "success",
                },
                {
                    "number": 2,
                    "name": "test",
                    "status": "completed",
                    "conclusion": "failure",
                },
            ],
        }
    ]

    res = orchestrator.get_run_jobs_shapen(123)

    assert res["runId"] == 123
    assert res["totalCount"] == 1
    assert len(res["jobs"]) == 1
    job = res["jobs"][0]
    assert job["name"] == "build"
    assert job["conclusion"] == "failure"
    assert job["htmlUrl"] == "http://example.com/job/1"
    assert len(job["steps"]) == 2
    assert job["steps"][1]["name"] == "test"


def test_get_run_jobs_shapen_empty_and_repo_passthrough(orchestrator):
    orchestrator.github.fetch_workflow_run_jobs.return_value = []

    res = orchestrator.get_run_jobs_shapen(999, repo="org/repo")

    assert res["runId"] == 999
    assert res["totalCount"] == 0
    assert res["jobs"] == []
    orchestrator.github.fetch_workflow_run_jobs.assert_called_once_with(
        999, repo="org/repo"
    )
