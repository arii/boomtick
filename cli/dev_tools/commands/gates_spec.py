"""Issue-spec validation and scope-gate commands."""

import os
import re
import sys

import click

from dev_tools.commands.core import (
    _gate_json_option,
    _handle_unexpected_error,
    cli,
    out,
)
from dev_tools.commands.gates_audit import _prune_walk_dirs, _worktree_changed_files
from dev_tools.utils import run_command


def _read_spec_source(file):
    """Read spec text from a path, or stdin when file is '-'."""
    if file == "-":
        return sys.stdin.read()
    with open(file, encoding="utf-8") as handle:
        return handle.read()


def _normalize_spec_heading(text):
    """Lowercase heading with markdown emphasis and qualifiers removed.

    "Allowed Files (Create / Modify / Delete)", "Allowed Files: Modify" and
    "**Allowed Files** - Create" all normalize to "allowed files".
    """
    text = text.replace("*", "").replace("`", "")
    text = re.sub(r"\s*\([^)]*\)", "", text)
    text = re.split(r"\s*(?::|\s[-\u2013\u2014]\s)", text, maxsplit=1)[0]
    return text.strip().lower()


def _spec_section_lines(body, *headings):
    """Raw lines of the first section whose heading matches."""
    wanted = {h.lower() for h in headings}
    capture = False
    lines = []
    for line in (body or "").splitlines():
        match = re.match(r"^#{1,3}\s+(.+?)\s*$", line.strip())
        if match:
            if capture:
                break
            heading = _normalize_spec_heading(match.group(1))
            capture = heading in wanted
            continue
        if capture:
            lines.append(line)
    return lines


def _spec_backtick_paths(body, *headings):
    """Backtick-quoted paths inside the given sections."""
    paths = []
    for line in _spec_section_lines(body, *headings):
        entries = re.findall(r"`([^`]+)`", line)
        for index, path in enumerate(entries):
            path = path.strip()
            # A leading list entry can name an extensionless file. Elsewhere,
            # bare identifiers in explanation prose are not file boundaries.
            listed_path = index == 0 and re.match(r"^\s*(?:[-*+]|\d+[.)])\s+`", line)
            is_path = "/" in path or "." in path or listed_path
            if path and is_path and path not in paths:
                paths.append(path)
    return paths


def _ledger_section_lines(body, *labels):
    """Lines under an Agent Ledger top-level `Label:` section."""
    wanted = {label.lower() for label in labels}
    capture = False
    lines = []
    for line in (body or "").splitlines():
        stripped = line.strip()
        if re.match(r"^#{1,3}\s+", stripped):
            if capture:
                break
            continue
        label_match = re.match(r"^([A-Za-z][A-Za-z ]+?)\s*:\s*(.*)$", stripped)
        if label_match and not stripped.startswith(("-", "*", "http")):
            name = label_match.group(1).strip().lower()
            if name in (
                "problem",
                "out of scope",
                "done when",
                "context",
                "steps",
                "verify",
            ):
                if capture:
                    break
                capture = name in wanted
                rest = label_match.group(2).strip()
                if capture and rest:
                    lines.append(rest)
                continue
        if capture:
            lines.append(line)
    return lines


def _spec_checklist_items(body, standard_markdown):
    """Checkbox acceptance criteria lines, or Done when bullets in Agent Ledger issues."""
    items = []
    for line in (body or "").splitlines():
        match = re.match(r"^\s*[-*]\s+\[[\sxX]\]\s+(.+?)\s*$", line)
        if match:
            items.append(match.group(1))
    if not items:
        for line in _ledger_section_lines(body, "done when"):
            match = re.match(r"^\s*[-*]\s+(.+?)\s*$", line)
            if match:
                items.append(match.group(1))
    if standard_markdown:
        for line in _spec_section_lines(
            body, "acceptance criteria", "acceptance checklist", "definition of done"
        ):
            match = re.match(r"^\s*(?:[-*+]|\d+[.)])\s+(?!\[[ xX]\])(\S.*?)\s*$", line)
            if match and match.group(1) not in items:
                items.append(match.group(1))
    return items


def _spec_fenced_commands(body):
    """Bash commands from fenced blocks in Verification, or Verify: lines in Agent Ledger issues."""
    lines = _spec_section_lines(
        body, "verify", "verification", "verification commands", "validation"
    )
    commands = []
    in_fence = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence and stripped and not stripped.startswith("#"):
            commands.append(stripped)
    if not commands:
        for line in _ledger_section_lines(body, "verify"):
            stripped = line.strip()
            if stripped and not stripped.startswith(("```", "#")):
                commands.append(stripped)
    return commands


@cli.command(name="validate-issue")
@click.option(
    "--file",
    "file",
    required=True,
    help="Path to the spec markdown file, or '-' for stdin",
)
@click.option(
    "--repo-root",
    "repo_root",
    default=None,
    help="Checkout for scope existence checks (default: git root)",
)
@_gate_json_option
@click.pass_context
def validate_issue_spec(ctx, file, repo_root):
    """Validate a design spec file deterministically (exit 0 iff valid).

    Emits {"valid", "allowed_files", "forbidden_files",
    "verification_commands", "acceptance_criteria", "errors"}.
    """
    from dev_tools.services import local_sessions as ls
    from dev_tools.services import spec_issue as spec

    try:
        body = _read_spec_source(file)
        title = ""
        for line in body.splitlines():
            match = re.match(r"^#\s+(.+?)\s*$", line.strip())
            if match:
                title = match.group(1)
                break
        if not title:
            for line in body.splitlines():
                if line.strip():
                    title = line.strip()
                    break
        root = ls.repo_root_for(repo_root)
        problem = _spec_section_lines(body, "problem", "context", "problem statement")
        scope_lines = _spec_section_lines(body, "scope")
        standard_markdown = any(line.strip() for line in problem) and any(
            line.strip() for line in scope_lines
        )
        missing = [] if standard_markdown else spec.missing_headers(body)
        scope = spec.scope_status(title + "\n" + body, root)
        forbidden_files = _spec_backtick_paths(body, "forbidden files", "forbidden")
        allowed_norm = {
            os.path.normpath(path).lower()
            for path in _spec_backtick_paths(body, "allowed files", "allowed")
        }
        forbidden_lower = {
            p.lower()
            for p in forbidden_files
            if os.path.normpath(p).lower() not in allowed_norm
        }
        actual = set()
        actual_dirs = set()
        for dirpath, dirnames, filenames in os.walk(root):
            _prune_walk_dirs(dirnames)
            for dirname in dirnames:
                actual_dirs.add(
                    os.path.relpath(os.path.join(dirpath, dirname), root).lower()
                )
            for filename in filenames:
                actual.add(
                    os.path.relpath(os.path.join(dirpath, filename), root).lower()
                )
        allowed_files = []
        acceptance_criteria = _spec_checklist_items(body, standard_markdown)
        verification_commands = _spec_fenced_commands(body)
        has_explicit_verification = bool(verification_commands)
        if not verification_commands:
            verification_commands = spec.detect_gates(root)
        errors = []
        for header in missing:
            errors.append(f"missing required section: {header}")
        resolved_basenames = {
            os.path.basename(item["path"]).lower()
            for item in scope
            if item["kind"] == "file" and item["path"].lower() in actual
        }
        has_in_checkout_file = bool(resolved_basenames)
        for item in scope:
            if item["path"] in forbidden_lower:
                continue
            if item["kind"] == "dir":
                if item["path"].strip("/").lower() in actual_dirs:
                    allowed_files.append(item["path"])
                    continue
                # Prose slash pairs (e.g. "ledger/pricing", "arii/remote-server")
                # produce single-segment `word/` hits when real checkout paths exist;
                # only flag them when explicitly backtick-quoted or no checkout paths exist.
                clean_dir = item["path"].strip("/")
                if (
                    has_in_checkout_file
                    and "/" not in clean_dir
                    and f"`{item['path']}`" not in body
                    and f"`{clean_dir}/`" not in body
                ):
                    continue
            elif item["path"].lower() in actual:
                allowed_files.append(item["path"])
                continue
            elif "/" not in item["path"] and item["path"].lower() in resolved_basenames:
                continue
            allowed_files.append(item["path"])
            # A command mention never excuses a missing file: only a
            # same-line (CREATE) marking (or real checkout existence)
            # clears the error.
            same_line_created = any(
                item["path"].lower() in line.lower() and "(create)" in line.lower()
                for line in body.splitlines()
            )
            if not same_line_created:
                errors.append(
                    f"allowed path not in checkout: {item['path']} "
                    "(mark with (CREATE) if it is a new file)"
                )
        if re.search(r"\bTODO\b|\bTBD\b", body):
            errors.append("spec contains TODO/TBD placeholders")
        if not verification_commands:
            errors.append("no verification commands found")
        if not acceptance_criteria and not (
            standard_markdown and has_explicit_verification
        ):
            errors.append("no acceptance criteria checklist found")
        data = {
            "valid": not errors,
            "allowed_files": allowed_files,
            "forbidden_files": forbidden_files,
            "verification_commands": verification_commands,
            "acceptance_criteria": acceptance_criteria,
            "errors": errors,
        }
        if not ctx.obj["JSON"]:
            if data["valid"]:
                click.echo("spec is valid")
            else:
                click.echo("spec is NOT valid:")
                for error in errors:
                    click.echo(f"   ❌ {error}")
        out(ctx, f"spec valid: {data['valid']}.", data=data)
        if errors:
            sys.exit(1)
    except Exception as e:
        _handle_unexpected_error(ctx, "validate-issue", e)


def verify_worktree_scope(spec_file, worktree, auto_revert, issue):
    from dev_tools.services import scope_gate

    with open(spec_file, encoding="utf-8") as handle:
        spec_text = handle.read()
    changed = _worktree_changed_files(worktree)
    forbidden_norm = {
        entry.strip().lower().lstrip("./")
        for entry in _spec_backtick_paths(spec_text, "forbidden files", "forbidden")
    }
    allowed_norm = {
        os.path.normpath(entry).lower()
        for entry in _spec_backtick_paths(spec_text, "allowed files", "allowed")
    }

    def scope_violations(paths):
        _, _, disallowed = scope_gate.check_scope(
            paths, spec_text, root=worktree, issue=issue
        )
        return sorted(
            path
            for path in paths
            if os.path.normpath(path).lower() not in allowed_norm
            and (
                path in disallowed
                or any(
                    path.lower() == norm or path.lower().endswith("/" + norm)
                    for norm in forbidden_norm
                )
            )
        )

    violations = scope_violations(changed)
    passed = not violations
    reverted = []
    if auto_revert and violations:
        for path in violations:
            full = os.path.join(worktree, path)
            if os.path.isdir(full):
                continue
            if os.path.isfile(full):
                tracked = run_command(
                    [
                        "git",
                        "-C",
                        worktree,
                        "ls-files",
                        "--error-unmatch",
                        "--",
                        path,
                    ],
                    check=False,
                )
                if tracked.returncode == 0:
                    res = run_command(
                        ["git", "-C", worktree, "checkout", "--", path], check=False
                    )
                else:
                    try:
                        os.remove(full)
                        res = None
                    except OSError as exc:
                        raise RuntimeError(f"Cannot revert {path}: {exc}") from exc
                    reverted.append(path)
                    continue
                if res.returncode == 0:
                    reverted.append(path)
        violations = scope_violations([p for p in changed if p not in reverted])
        passed = not violations
    data = {
        "passed": passed,
        "modified_files": changed,
        "violations": violations,
        "reverted": reverted,
    }
    return data


@cli.command(name="verify-scope")
@click.option(
    "--spec-file",
    "spec_file",
    required=True,
    help="Path to the validated design spec markdown file",
)
@click.option(
    "--worktree", "worktree", required=True, help="Path to the worktree to gate"
)
@click.option(
    "--auto-revert",
    is_flag=True,
    default=False,
    help="Revert files outside the allowed scope",
)
@click.option(
    "--issue",
    "issue",
    type=click.IntRange(min=1),
    default=None,
    help="Issue number; also allows only docs/specs/issue-<N>.md as in submit-pr",
)
@_gate_json_option
@click.pass_context
def verify_scope_gate(ctx, spec_file, worktree, auto_revert, issue):
    """Gate worktree changes against a spec file (exit 0 iff in scope).

    Emits {"passed", "modified_files", "violations"}.
    """
    try:
        data = verify_worktree_scope(spec_file, worktree, auto_revert, issue)
        passed = data["passed"]
        violations = data["violations"]
        if not ctx.obj["JSON"]:
            if passed:
                click.echo("✅ scope check passed")
            else:
                click.echo("❌ scope violations:")
                for path in violations:
                    click.echo(f"   ❌ {path}")
        out(ctx, f"scope passed: {passed}.", data=data)
        if not passed:
            sys.exit(1)
    except Exception as e:
        _handle_unexpected_error(ctx, "verify-scope", e)
