# pylint: disable=missing-docstring,protected-access,unused-import
import os
import sys
import json
import importlib.util
import subprocess
import pytest

# Dynamically import the hyphenated script file 'verify-scope.py'.
# Resolved from this file's location so the suite passes regardless
# of the pytest invocation cwd (repo root or cli/).
script_path = os.path.normpath(
    os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "..",
        "..",
        "scripts",
        "verify-scope.py",
    )
)
spec = importlib.util.spec_from_file_location("verify_scope", script_path)
assert spec is not None
verify_scope = importlib.util.module_from_spec(spec)
sys.modules["verify_scope"] = verify_scope
assert spec.loader is not None
spec.loader.exec_module(verify_scope)


@pytest.fixture(autouse=True)
def chdir_to_repo_root(monkeypatch):
    monkeypatch.chdir(
        os.path.normpath(
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
        )
    )


def test_exact_file_match():
    issue_text = "Fix a bug in .github/workflows/release.yml related to Docker buildx."
    changed_files = [".github/workflows/release.yml"]

    success, allowed, disallowed = verify_scope.check_scope(changed_files, issue_text)

    assert success is True
    assert len(allowed) == 1
    assert allowed[0][0] == ".github/workflows/release.yml"
    assert len(disallowed) == 0


@pytest.mark.parametrize(
    "branch,body,expected",
    [
        ("agent/issue-271", "", 0),
        ("feature/fix", "Fixes #271", 0),
        ("feature/fix", "Fixes: #271", 0),
        ("feature/fix", "Fixes #272", 1),
        ("feature/fix", "Fixes #271 and closes #272", 1),
        ("feature/fix", "", 1),
    ],
)
def test_ci_generated_spec_uses_linked_issue(
    monkeypatch, tmp_path, branch, body, expected
):
    event = tmp_path / "event.json"
    event.write_text(
        json.dumps({"pull_request": {"head": {"ref": branch}, "body": body}})
    )
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.delenv("GITHUB_HEAD_REF", raising=False)
    monkeypatch.setattr(verify_scope, "check_override", lambda: False)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args[0], 0, json.dumps({"title": "Fix mcp/login.ts", "body": ""}), ""
        ),
    )
    monkeypatch.setattr(
        verify_scope, "get_changed_files", lambda *args: ["docs/specs/issue-271.md"]
    )
    monkeypatch.setattr(sys, "argv", ["verify-scope.py", "--strict-scope"])
    with pytest.raises(SystemExit) as error:
        verify_scope.main()
    assert error.value.code == expected


def test_ci_spec_allowance_follows_fetched_issue_not_branch(monkeypatch, tmp_path):
    event = tmp_path / "event.json"
    event.write_text(
        json.dumps(
            {
                "pull_request": {
                    "head": {"ref": "agent/issue-271"},
                    "body": "Fixes: #272",
                }
            }
        )
    )
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.delenv("GITHUB_HEAD_REF", raising=False)
    monkeypatch.setattr(verify_scope, "check_override", lambda: False)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args[0], 0, json.dumps({"title": "Fix mcp/login.ts"}), ""
        ),
    )
    monkeypatch.setattr(
        verify_scope, "get_changed_files", lambda *args: ["docs/specs/issue-271.md"]
    )
    monkeypatch.setattr(sys, "argv", ["verify-scope.py", "--strict-scope"])
    with pytest.raises(SystemExit) as error:
        verify_scope.main()
    assert error.value.code == 1


@pytest.mark.parametrize(
    "branch,body,sidebar,expected",
    [
        ("agent/issue-271", "Background #272", [], {271}),
        ("feature/fix", "Background #271", [], set()),
        ("agent/issue-272", "Fixes: #271; background #273", [], {271}),
        ("agent/issue-272", "Closes #271; background #273", [], {271}),
        ("agent/issue-272", "Resolves: #271; background #273", [], {271}),
        ("agent/issue-272", "Background #273", [271], {271}),
        ("agent/issue-272", "Fixes #271", [274], set()),
        ("agent/issue-271", "Fixes #272 and closes #273", [], set()),
    ],
)
def test_spec_identity_priority_preserves_background_scope(
    monkeypatch, tmp_path, branch, body, sidebar, expected
):
    event = tmp_path / "event.json"
    event.write_text(
        json.dumps(
            {
                "repository": {"full_name": "o/r"},
                "pull_request": {"number": 999, "head": {"ref": branch}, "body": body},
            }
        )
    )
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.delenv("GITHUB_HEAD_REF", raising=False)
    fetched = set()

    def run(args, **kwargs):
        if args[:3] == ["gh", "pr", "view"]:
            payload = {
                "closingIssuesReferences": [
                    {"number": n, "url": f"https://github.com/o/r/issues/{n}"}
                    for n in sidebar
                ]
            }
        else:
            fetched.add(int(args[3]))
            payload = {"title": f"Fix source{args[3]}.py", "body": ""}
        return subprocess.CompletedProcess(args, 0, json.dumps(payload), "")

    monkeypatch.setattr(subprocess, "run", run)
    resolved = set()
    text = verify_scope.fetch_issue_description(resolved_issues=resolved)
    assert resolved == expected
    for number in set(verify_scope.re.findall(r"#(\d+)", body)):
        assert int(number) in fetched
        assert f"source{number}.py" in text
    for number in [271, 272, 273, 274]:
        passed, _, _ = verify_scope.check_scope(
            [f"docs/specs/issue-{number}.md"],
            text,
            issue=verify_scope.submitted_issue_number(resolved),
        )
        assert passed == (number in expected)


def test_ci_sidebar_link_supplies_scope_and_spec_identity(monkeypatch, tmp_path):
    event = tmp_path / "event.json"
    event.write_text(
        json.dumps(
            {
                "repository": {"full_name": "o/r"},
                "pull_request": {
                    "number": 999,
                    "head": {"ref": "feature/fix"},
                    "body": "Small change",
                },
            }
        )
    )
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.delenv("GITHUB_HEAD_REF", raising=False)
    monkeypatch.setattr(verify_scope, "check_override", lambda: False)
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        payload = (
            {
                "closingIssuesReferences": [
                    {"number": 271, "url": "https://github.com/o/r/issues/271"}
                ]
            }
            if args[:3] == ["gh", "pr", "view"]
            else {"title": "Fix mcp/login.ts", "body": ""}
        )
        return subprocess.CompletedProcess(args, 0, json.dumps(payload), "")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(
        verify_scope,
        "get_changed_files",
        lambda *args: ["docs/specs/issue-271.md", "mcp/login.ts"],
    )
    monkeypatch.setattr(sys, "argv", ["verify-scope.py", "--strict-scope"])
    with pytest.raises(SystemExit) as error:
        verify_scope.main()
    assert error.value.code == 0
    assert any(args[:4] == ["gh", "issue", "view", "271"] for args in calls)


@pytest.mark.parametrize(
    "body,code,expected",
    [("Fixes: #271", 0, {271}), ("Fixes: #271", 1, set()), ("No links", 0, set())],
)
def test_spec_identity_records_only_successfully_loaded_issues(
    monkeypatch, body, code, expected
):
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args[0], code, json.dumps({"title": "Fix mcp/login.ts"}), ""
        ),
    )
    resolved = set()
    verify_scope.fetch_issue_description(issue_body=body, resolved_issues=resolved)
    assert resolved == expected


def test_explicit_issue_number_supplies_scope_identity(monkeypatch):
    monkeypatch.delenv("GITHUB_EVENT_PATH", raising=False)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args[0], 0, json.dumps({"title": "Fix mcp/login.ts"}), ""
        ),
    )
    resolved = set()
    text = verify_scope.fetch_issue_description(
        issue_number=271, resolved_issues=resolved
    )
    assert resolved == {271}
    assert "mcp/login.ts" in text


def test_unavailable_sidebar_metadata_keeps_pr_scope(monkeypatch):
    monkeypatch.delenv("GITHUB_HEAD_REF", raising=False)
    monkeypatch.delenv("GITHUB_REF", raising=False)

    def unavailable(*args, **kwargs):
        raise OSError("gh unavailable")

    monkeypatch.setattr(subprocess, "run", unavailable)
    text, numbers, issue = verify_scope.event_scope_context(
        {
            "repository": {"full_name": "o/r"},
            "pull_request": {"number": 999, "body": "Fix mcp/login.ts"},
        }
    )
    assert "mcp/login.ts" in text
    assert numbers == set()
    assert issue is None


def test_out_of_scope_file_blocked():
    issue_text = "Fix a bug in .github/workflows/release.yml related to Docker buildx."
    # publish-runner.yml is NOT mentioned and is unrelated
    changed_files = [
        ".github/workflows/release.yml",
        ".github/workflows/publish-runner.yml",
    ]

    success, allowed, disallowed = verify_scope.check_scope(changed_files, issue_text)

    assert success is False
    assert len(allowed) == 1
    assert len(disallowed) == 1
    assert disallowed[0] == ".github/workflows/publish-runner.yml"


def test_ci_changed_files_include_both_rename_sides(tmp_path, monkeypatch):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    (tmp_path / "unrelated.md").write_text("unrelated content\n")
    git("add", "unrelated.md")
    git("commit", "-qm", "base")
    (tmp_path / "docs/specs").mkdir(parents=True)
    git("mv", "unrelated.md", "docs/specs/issue-271.md")
    monkeypatch.chdir(tmp_path)
    assert verify_scope.get_changed_files("HEAD") == [
        "docs/specs/issue-271.md",
        "unrelated.md",
    ]


def test_exempt_configuration_files():
    issue_text = "Fix a bug in .github/workflows/release.yml."
    changed_files = [
        "package.json",
        "project_config.json",
        "ci.yml",
        "README.md",
        "cli/pyproject.toml",
    ]

    success, allowed, disallowed = verify_scope.check_scope(changed_files, issue_text)

    assert success is True
    assert len(allowed) == 5
    assert len(disallowed) == 0


def test_test_file_mapping():
    issue_text = "Introduce a lightweight Python script in scripts/verify-scope.py."
    # The source file is mentioned, so any test file corresponding to 'verify-scope' should be allowed
    changed_files = ["scripts/verify-scope.py", "cli/tests/test_verify_scope.py"]

    success, allowed, disallowed = verify_scope.check_scope(changed_files, issue_text)

    assert success is True
    assert len(allowed) == 2
    assert len(disallowed) == 0


def test_directory_match():
    issue_text = (
        "Optimize files and configurations under scripts/ and help with validation."
    )
    changed_files = ["scripts/run-python-tool.py", "scripts/validate_workspace.py"]

    success, allowed, disallowed = verify_scope.check_scope(changed_files, issue_text)

    assert success is True
    assert len(allowed) == 2
    assert len(disallowed) == 0


def test_multi_segment_directory_match():
    files = [
        ".github/workflows/release.yml",
        "other/.github/workflows/publish-runner.yml",
    ]
    success, allowed, disallowed = verify_scope.check_scope(
        files, "Edit .github/workflows/"
    )
    assert success is False
    assert [name for name, _ in allowed] == files[:1]
    assert disallowed == files[1:]


def test_module_hierarchy_subfile():
    issue_text = "Refactor monolithic configuration logic in mcp/src/config.ts into modular files."
    changed_files = [
        "mcp/src/config.ts",
        "mcp/src/config/dynamic.ts",
        "mcp/src/config/github.ts",
        "mcp/src/config/repo.ts",
    ]

    success, allowed, disallowed = verify_scope.check_scope(changed_files, issue_text)

    assert success is True
    assert len(allowed) == 4
    assert len(disallowed) == 0


def test_refactor_import_heuristic():
    issue_text = (
        "Extract JSON schema parsing from "
        "mcp/src/tools/run_workflow.ts into shared "
        "schema helper."
    )
    # mcp/src/tools/run_workflow.ts imports ./contract
    changed_files = [
        "mcp/src/tools/run_workflow.ts",
        "mcp/src/tools/contract.ts",
    ]

    success, allowed, disallowed = verify_scope.check_scope(changed_files, issue_text)

    assert success is True
    assert len(allowed) == 2
    assert len(disallowed) == 0


def test_linked_issue_fetching(monkeypatch):
    issue_text = "Clean up MCP server complexity. Fixes #936."

    class MockCompletedProcess:  # pylint: disable=too-few-public-methods
        returncode = 0
        stdout = json.dumps(
            {
                "title": "[cleanup] MCP Server & Tools",
                "body": "Refactor targets in mcp/src/lib/visualReviewUtils.ts, mcp/src/config.ts.",
            }
        )
        stderr = ""

    monkeypatch.setattr(
        "subprocess.run", lambda *args, **kwargs: MockCompletedProcess()
    )

    full_text = verify_scope.fetch_linked_issue_bodies(issue_text)
    assert "mcp/src/config.ts" in full_text

    changed_files = ["mcp/src/config.ts", "mcp/src/config/dynamic.ts"]
    success, allowed, disallowed = verify_scope.check_scope(changed_files, full_text)

    assert success is True
    assert len(allowed) == 2
    assert len(disallowed) == 0


def test_pr_949_scenario(monkeypatch):
    pr_body = """Cleaned up dead code, complexity, and duplication in the MCP server package:
1. Removed unused startHttp method in BoomtickMCPServer.
2. Broken down complex files (shared.ts, config.ts) into smaller modular sub-files.
3. Extracted duplicate td execution and error parsing boilerplate in 7 tool handlers into shared runTDCli helper.

Fixes #936"""

    body_text = (
        "## Dead Code\n- Remove unused class member `startHttp` in `mcp/src/mcp/server.ts`.\n\n"
        "## Complexity\n- Refactor targets in `mcp/src/lib/visualReviewUtils.ts` (64 LOC, 6 dependents), "
        "`mcp/src/config.ts` (144 LOC, 9 dependents).\n\n"
        "## Duplication\n- DRY up clone groups in the following files: "
        "`mcp/src/tools/github.get_pr_diff.ts`, `mcp/src/tools/repo.logs.ts`, "
        "`mcp/src/tools/repo.multi_exec.ts`, `mcp/src/tools/repo.read_ci_logs.ts`, "
        "`mcp/src/lib/tdCli.ts`."
    )

    class MockCompletedProcess:  # pylint: disable=too-few-public-methods
        returncode = 0
        stdout = json.dumps(
            {"title": "[cleanup] MCP Server & Tools", "body": body_text}
        )
        stderr = ""

    monkeypatch.setattr(
        "subprocess.run", lambda *args, **kwargs: MockCompletedProcess()
    )

    full_text = verify_scope.fetch_linked_issue_bodies(pr_body)

    changed_files = [
        "mcp/src/config.ts",
        "mcp/src/config/dynamic.ts",
        "mcp/src/config/github.ts",
        "mcp/src/config/repo.ts",
        "mcp/src/http.ts",
        "mcp/src/mcp/http.test.ts",
        "mcp/src/mcp/server.ts",
        "mcp/src/tools/github.get_pr_diff.ts",
        "mcp/src/tools/repo.logs.ts",
        "mcp/src/tools/repo.multi_exec.ts",
        "mcp/src/tools/repo.read_ci_logs.ts",
        "mcp/src/lib/tdCli.ts",
    ]

    success, allowed, disallowed = verify_scope.check_scope(changed_files, full_text)

    assert success is True
    assert len(allowed) == len(changed_files)
    assert len(disallowed) == 0


def test_unrelated_file_blocked_under_strict():
    issue_text = "Refactor monolithic configuration logic in mcp/src/config.ts into modular files."
    changed_files = [
        "mcp/src/config.ts",
        "mcp/src/config/dynamic.ts",
        "cli/dev_tools/schema_gen.py",  # Completely unrelated package/directory
    ]

    success, allowed, disallowed = verify_scope.check_scope(changed_files, issue_text)

    assert success is False
    assert len(allowed) == 2
    assert len(disallowed) == 1
    assert disallowed[0] == "cli/dev_tools/schema_gen.py"


def test_override_env(monkeypatch):
    monkeypatch.setenv("SCOPE_OVERRIDE", "true")
    assert verify_scope.check_override() is True


def test_override_commit_msg(monkeypatch):
    monkeypatch.delenv("SCOPE_OVERRIDE", raising=False)

    # Mock subprocess.run to return a commit message containing [skip-scope-check]
    class MockCompletedProcess:  # pylint: disable=too-few-public-methods
        returncode = 0
        stdout = "feat: implement scope verification [skip-scope-check]"
        stderr = ""

    monkeypatch.setattr(
        "subprocess.run", lambda *args, **kwargs: MockCompletedProcess()
    )

    assert verify_scope.check_override() is True


def test_override_release_please_head_ref(monkeypatch):
    monkeypatch.delenv("SCOPE_OVERRIDE", raising=False)
    monkeypatch.setenv("GITHUB_HEAD_REF", "release-please--branches--main")
    assert verify_scope.check_override() is True


def test_override_release_please_github_ref(monkeypatch):
    monkeypatch.delenv("SCOPE_OVERRIDE", raising=False)
    monkeypatch.delenv("GITHUB_HEAD_REF", raising=False)
    monkeypatch.setenv("GITHUB_REF", "refs/heads/release-please--branches--main")
    assert verify_scope.check_override() is True


def test_override_release_please_event_path(monkeypatch, tmp_path):
    monkeypatch.delenv("SCOPE_OVERRIDE", raising=False)
    monkeypatch.delenv("GITHUB_HEAD_REF", raising=False)
    monkeypatch.delenv("GITHUB_REF", raising=False)

    event_file = tmp_path / "event.json"
    event_data = {
        "pull_request": {
            "title": "chore: release main (#942)",
            "head": {"ref": "release-please--branches--main"},
            "user": {"login": "release-please[bot]"},
        }
    }
    event_file.write_text(json.dumps(event_data), encoding="utf-8")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_file))

    assert verify_scope.check_override() is True


def test_override_boomtick_bot_user(monkeypatch, tmp_path):
    monkeypatch.delenv("SCOPE_OVERRIDE", raising=False)
    monkeypatch.delenv("GITHUB_HEAD_REF", raising=False)
    monkeypatch.delenv("GITHUB_REF", raising=False)

    event_file = tmp_path / "event.json"
    event_data = {
        "pull_request": {
            "title": "chore: release main (#972)",
            "head": {"ref": "release-please--branches--main"},
            "user": {"login": "boomtick[bot]"},
        }
    }
    event_file.write_text(json.dumps(event_data), encoding="utf-8")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_file))

    assert verify_scope.check_override() is True


def test_dockerfile_case_insensitive_exempt():
    issue_text = "Fix a bug in .github/workflows/release.yml."
    changed_files = [
        "Dockerfile",
        "package-lock.json",
        "action.yml",
        ".dependency-cruiser.config.mjs",
        "tsup.config.ts",
    ]

    success, allowed, disallowed = verify_scope.check_scope(changed_files, issue_text)

    assert success is True
    assert len(allowed) == 5
    assert len(disallowed) == 0


def test_override_release_please_commit_msg(monkeypatch):
    monkeypatch.delenv("SCOPE_OVERRIDE", raising=False)
    monkeypatch.delenv("GITHUB_HEAD_REF", raising=False)
    monkeypatch.delenv("GITHUB_REF", raising=False)
    monkeypatch.delenv("GITHUB_EVENT_PATH", raising=False)

    class MockCompletedProcess:  # pylint: disable=too-few-public-methods
        returncode = 0
        stdout = "chore: release main (#942)"
        stderr = ""

    monkeypatch.setattr(
        "subprocess.run", lambda *args, **kwargs: MockCompletedProcess()
    )

    assert verify_scope.check_override() is True


def _clear_override_env(monkeypatch):
    """Neutralize every check_override() early-return path except the commit-log probe."""
    monkeypatch.delenv("SCOPE_OVERRIDE", raising=False)
    monkeypatch.delenv("GITHUB_HEAD_REF", raising=False)
    monkeypatch.delenv("GITHUB_REF", raising=False)
    monkeypatch.delenv("GITHUB_EVENT_PATH", raising=False)


class _Proc:  # pylint: disable=too-few-public-methods
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def test_log_probe_scopes_to_pr_range_not_last_10(monkeypatch):
    """With GITHUB_BASE_REF=main the log probe queries origin/main..HEAD, never -n 10 (#1206)."""
    _clear_override_env(monkeypatch)
    monkeypatch.setenv("GITHUB_BASE_REF", "main")

    calls = []

    def fake_run(args, **kwargs):
        calls.append(list(args))
        if list(args)[:2] == ["git", "rev-parse"]:
            return _Proc(returncode=0, stdout="feature/fix-thing\n")
        return _Proc(returncode=0, stdout="feat: fix unrelated thing\n")

    monkeypatch.setattr("subprocess.run", fake_run)

    assert verify_scope.check_override() is False

    log_calls = [c for c in calls if c[:2] == ["git", "log"]]
    assert log_calls, "expected check_override() to probe git log"
    assert any("origin/main..HEAD" in c for c in log_calls)
    for call in log_calls:
        assert not ("-n" in call and "10" in call), (
            f"probe must not read history: {call}"
        )


def test_old_history_release_does_not_bypass(monkeypatch):
    """Release text visible only in older history must not bypass strict scope (#1206)."""
    _clear_override_env(monkeypatch)
    monkeypatch.setenv("GITHUB_BASE_REF", "main")

    def fake_run(args, **kwargs):
        argv = list(args)
        if argv[:2] == ["git", "rev-parse"]:
            return _Proc(returncode=0, stdout="feature/fix-thing\n")
        if "origin/main..HEAD" in argv:
            # The PR's own commits contain no release text.
            return _Proc(returncode=0, stdout="feat: fix unrelated thing\n")
        # Anything else (e.g. the old `-n 10` history probe) would see
        # an old release in history and wrongly bypass.
        return _Proc(returncode=0, stdout="chore: release main (#942)\n")

    monkeypatch.setattr("subprocess.run", fake_run)

    assert verify_scope.check_override() is False


def test_log_probe_tip_only_without_base_ref(monkeypatch):
    """Without GITHUB_BASE_REF the probe falls back to the tip commit only."""
    _clear_override_env(monkeypatch)
    monkeypatch.delenv("GITHUB_BASE_REF", raising=False)

    calls = []

    def fake_run(args, **kwargs):
        calls.append(list(args))
        if list(args)[:2] == ["git", "rev-parse"]:
            return _Proc(returncode=0, stdout="feature/fix-thing\n")
        return _Proc(returncode=0, stdout="feat: fix unrelated thing\n")

    monkeypatch.setattr("subprocess.run", fake_run)

    assert verify_scope.check_override() is False

    log_calls = [c for c in calls if c[:2] == ["git", "log"]]
    assert ["git", "log", "-n", "1", "HEAD", "--pretty=%B"] in log_calls


def test_log_probe_falls_back_to_tip_when_no_origin_ref(monkeypatch):
    """When the range query fails (no origin ref) the probe denies bypass (fail closed)."""
    _clear_override_env(monkeypatch)
    monkeypatch.setenv("GITHUB_BASE_REF", "main")

    calls = []

    def fake_run(args, **kwargs):
        argv = list(args)
        calls.append(argv)
        if argv[:2] == ["git", "rev-parse"]:
            return _Proc(returncode=0, stdout="feature/fix-thing\n")
        if "origin/main..HEAD" in argv:
            return _Proc(returncode=1, stdout="", stderr="unknown revision")
        if argv == ["git", "log", "-n", "1", "HEAD", "--pretty=%B"]:
            return _Proc(returncode=0, stdout="feat: fix thing [skip-scope-check]\n")
        return _Proc(returncode=0, stdout="feat: fix unrelated thing\n")

    monkeypatch.setattr("subprocess.run", fake_run)

    assert verify_scope.check_override() is False

    log_calls = [c for c in calls if c[:2] == ["git", "log"]]
    assert len(log_calls) == 1
    assert "origin/main..HEAD" in log_calls[0]
