from subprocess import CompletedProcess
from unittest.mock import Mock, patch

from click.testing import CliRunner

from dev_tools.commands.sessions import screenshots, ux_audit
from dev_tools.orchestrator import Orchestrator


def test_ux_audit_forwards_route_and_viewport_options():
    orchestrator = Mock()
    orchestrator.run_ux_audit.return_value = {"status": "success", "results": []}

    result = CliRunner().invoke(
        ux_audit,
        ["--route", "/settings", "--mobile"],
        obj={"ORCHESTRATOR": orchestrator, "JSON": True},
    )

    assert result.exit_code == 0, result.output
    orchestrator.run_ux_audit.assert_called_once_with(
        route="/settings", all_routes=False, desktop=False, mobile=True
    )


def test_ux_audit_returns_nonzero_when_audit_fails():
    orchestrator = Mock()
    orchestrator.run_ux_audit.return_value = {
        "status": "error",
        "results": [{"route": "/", "status": "error"}],
    }

    result = CliRunner().invoke(
        ux_audit, ["--route", "/"], obj={"ORCHESTRATOR": orchestrator, "JSON": True}
    )

    assert result.exit_code == 1
    assert '"status": "error"' in result.output


def test_ux_screenshots_uses_capture_mode_and_propagates_capture_failures():
    with patch(
        "dev_tools.orchestrator.run_command",
        side_effect=[
            CompletedProcess([], 0),
            CompletedProcess([], 0),
            CompletedProcess([], 0),
            CompletedProcess([], 1),
        ],
    ) as run:
        runner = CliRunner()
        args = ["--route", "/settings"]
        obj = {"ORCHESTRATOR": Orchestrator(), "JSON": True}
        success = runner.invoke(screenshots, args, obj=obj)
        failure = runner.invoke(screenshots, args, obj=obj)

    assert run.call_args_list[1].args[0] == [
        "pnpm",
        "exec",
        "tsx",
        "scripts/ux-audit-runner.ts",
        "/settings",
        "--screenshots-only",
    ]
    assert success.exit_code == 0, success.output
    assert '"status": "success"' in success.output
    assert failure.exit_code == 1, failure.output
    assert '"status": "error"' in failure.output
