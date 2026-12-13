#!/usr/bin/env python3
"""
Robust Python tool runner that assumes the environment is already pre-warmed,
failing fast if the required developer tool is missing.
"""

import os
import sys
import subprocess

from lib.env_utils import get_venv_paths


def is_tool_available(python_exe, tool_module):
    """Checks if a tool is installed/available via the given python executable."""
    try:
        res = subprocess.run(
            [python_exe, "-m", tool_module, "--version"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return res.returncode == 0
    except Exception:
        return False


def main():
    if len(sys.argv) < 2:
        print("Usage: run-python-tool.py <tool_module> [args...]", file=sys.stderr)
        sys.exit(1)

    tool_module = sys.argv[1]
    args = sys.argv[2:]

    # Run from the repo root, so the repo root is the current directory.
    repo_root = "."

    # 1. Check if local .venv has the tool (prioritize local repository venv)
    venv_path, python_bin = get_venv_paths(repo_root)

    check_python = os.environ.get("BOOMTICK_CHECK_PYTHON")
    if check_python:
        tool_cmd = [check_python, "-m", tool_module]
    elif os.path.exists(python_bin) and is_tool_available(python_bin, tool_module):
        tool_cmd = [python_bin, "-m", tool_module]
    elif is_tool_available(sys.executable, tool_module):
        tool_cmd = [sys.executable, "-m", tool_module]
    else:
        print(
            f"Error: {tool_module} not found in local .venv or current environment.",
            file=sys.stderr,
        )
        print(
            "Please run the setup script first to configure your local environment:",
            file=sys.stderr,
        )
        print("    ./setup-agent.sh", file=sys.stderr)
        sys.exit(1)

    # Some defaults for tools if args are not passed
    if tool_module == "pylint" and not args:
        args = ["cli", f"--rcfile={os.path.join(repo_root, '.pylintrc')}"]
    elif tool_module == "pytest" and not args:
        args = ["cli/tests"]
    elif tool_module == "mypy" and not args:
        args = ["cli", "--ignore-missing-imports"]

    cmd = tool_cmd + args
    print(f"Executing: {' '.join(cmd)}", flush=True)

    result = subprocess.run(cmd)
    sys.exit(result.returncode)


if __name__ == "__main__":
    main()
