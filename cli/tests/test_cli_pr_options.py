# pylint: disable=missing-docstring,line-too-long
"""
Tests for PR options on operator jobs.
Verifies that both --pr and --pr-number (and positional args where supported)
are accepted without CLI parsing errors.
"""

from unittest.mock import patch, MagicMock
from click.testing import CliRunner
from dev_tools.maintenance import maintenance


def test_gh_read_pr_reviews_options():
    runner = CliRunner()
    with patch("dev_tools.cli.LazyOrchestrator") as mock_lazy:
        mock_orch = MagicMock()
        mock_lazy.return_value = mock_orch
        mock_orch.github.fetch_reviews.return_value = []

        res_pr = runner.invoke(maintenance, ["list-pr-reviews", "--pr", "42"])
        assert res_pr.exit_code == 0, res_pr.output

        res_pr_num = runner.invoke(
            maintenance, ["list-pr-reviews", "--pr-number", "42"]
        )
        assert res_pr_num.exit_code == 0, res_pr_num.output


def test_gh_read_pr_comments_options():
    runner = CliRunner()
    with patch("dev_tools.cli.LazyOrchestrator") as mock_lazy:
        mock_orch = MagicMock()
        mock_lazy.return_value = mock_orch
        mock_orch.get_pr_comments.return_value = {
            "pr": {"number": 42, "title": "Test PR"},
            "comments": [],
            "review_comments": [],
        }

        res_pr = runner.invoke(maintenance, ["list-pr-comments", "--pr", "42"])
        assert res_pr.exit_code == 0, res_pr.output

        res_pr_num = runner.invoke(
            maintenance, ["list-pr-comments", "--pr-number", "42"]
        )
        assert res_pr_num.exit_code == 0, res_pr_num.output


def test_gh_resolve_conflicts_options():
    runner = CliRunner()
    with patch("dev_tools.cli.LazyOrchestrator") as mock_lazy:
        mock_orch = MagicMock()
        mock_lazy.return_value = mock_orch
        mock_orch.resolve_pr_conflicts.return_value = {"message": "Resolved"}

        res_pr = runner.invoke(maintenance, ["resolve-conflicts", "--pr", "42"])
        assert res_pr.exit_code == 0, res_pr.output

        res_pr_num = runner.invoke(
            maintenance, ["resolve-conflicts", "--pr-number", "42"]
        )
        assert res_pr_num.exit_code == 0, res_pr_num.output


def test_gh_pr_diff_positional_and_options():
    runner = CliRunner()
    with patch("dev_tools.cli.LazyOrchestrator") as mock_lazy:
        mock_orch = MagicMock()
        mock_lazy.return_value = mock_orch
        mock_orch.get_pr_diff_shapen.return_value = {"diff": ""}

        res_pos = runner.invoke(maintenance, ["pr-diff", "42"])
        assert res_pos.exit_code == 0, res_pos.output

        res_pr = runner.invoke(maintenance, ["pr-diff", "--pr", "42"])
        assert res_pr.exit_code == 0, res_pr.output

        res_pr_num = runner.invoke(maintenance, ["pr-diff", "--pr-number", "42"])
        assert res_pr_num.exit_code == 0, res_pr_num.output


def test_agent_plan_review_options():
    runner = CliRunner()
    with patch("dev_tools.cli.LazyOrchestrator") as mock_lazy:
        mock_orch = MagicMock()
        mock_lazy.return_value = mock_orch
        mock_orch.generate_review_workflow.return_value = {"plan_path": "/tmp/plan"}

        res_pr = runner.invoke(maintenance, ["plan-review", "--pr", "42"])
        assert res_pr.exit_code == 0, res_pr.output

        res_pr_num = runner.invoke(maintenance, ["plan-review", "--pr-number", "42"])
        assert res_pr_num.exit_code == 0, res_pr_num.output
