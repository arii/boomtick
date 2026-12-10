"""CLI entry point for the fixed BoomTick workflows."""

import subprocess
import sys

import click

from dev_tools.commands.core import cli


@cli.command(name="run-workflow")
def run_workflow():
    """Read a run_workflow request as JSON on stdin and print its receipt."""
    try:
        process = subprocess.run(
            ["boomtick-mcp", "--workflow"],
            input=sys.stdin.read(),
            text=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise click.ClickException("boomtick-mcp is not installed on PATH.") from exc
    raise click.exceptions.Exit(process.returncode)
