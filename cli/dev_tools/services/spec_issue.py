"""Turn an existing issue into an agent-implementable spec (deterministic).

``spec_issue()`` fetches nothing itself: it takes issue title + body and
a checkout path, then reports template conformance, extracts the scope
(file/dir mentions per the CI gate's regexes) with existence checks,
detects the repo's validation gates, and renders an improved body with
``## Agent scope`` + ``## Validation`` sections appended (idempotent).
No LLM: it structures and verifies, never invents scope.
"""

import json
import os
import re

from pydantic import BaseModel, ValidationError, field_validator

from dev_tools.services import scope_gate
from dev_tools.utils import log_warn

# Headers an agent needs to implement without follow-up questions.
REQUIRED_HEADERS = (
    "Problem Statement",
    "Goal",
    "Scope",
    "Definition of Done",
)

# Dispatches run on a fixed $1.00 spend cap with TwT gateway routing.
SPEND_CAP_USD = 1.00

# Concrete routing pins that violate the logical-route-intent rule
# (no named model, no fixed route order). Bare owner/repo paths are
# deliberately not matched: they are indistinguishable from issue links.
_ROUTE_PIN_PATTERNS = (
    re.compile(r"\broute:(strong|default)\b"),
    re.compile(r"\bprovider_models\b"),
    re.compile(r"\bPROVIDER_ORDER\b"),
    re.compile(r"\bfree[- ]first\b", re.IGNORECASE),
    re.compile(r"\bCODER_(STRONG_)?MODEL\b"),
    re.compile(r"\bSTAGE_[A-Z]+_MODEL\b"),
)

_AMOUNT_RE = re.compile(r"\$\s*(\d+(?:\.\d+)?)")


class DispatchManifest(BaseModel):
    """Strict dispatch manifest for agent execution (all fields required)."""

    allowed_files: list[str]
    verification_command: str
    spend_cap_usd: float
    route_intent: str

    @field_validator("allowed_files")
    @classmethod
    def _require_files(cls, value):
        if not value:
            raise ValueError("missing allowed-files")
        return value

    @field_validator("verification_command")
    @classmethod
    def _require_command(cls, value):
        if not value or not value.strip():
            raise ValueError("missing verification-command")
        return value

    @field_validator("spend_cap_usd")
    @classmethod
    def _require_cap(cls, value):
        if value is None or abs(float(value) - SPEND_CAP_USD) > 1e-9:
            raise ValueError(f"spend-cap must be ${SPEND_CAP_USD:.2f}")
        return value

    @field_validator("route_intent")
    @classmethod
    def _require_logical_intent(cls, value):
        if value != "logical":
            raise ValueError("route-intent pinned; use logical intent only")
        return value


def _spend_cap_usd(text):
    """Parsed $1.00 cap, another stated amount, or None when unstated."""
    # The amount pattern only matches digits, so float() cannot fail.
    amounts = [float(match.group(1)) for match in _AMOUNT_RE.finditer(text or "")]
    if any(abs(amount - SPEND_CAP_USD) < 1e-9 for amount in amounts):
        return SPEND_CAP_USD
    return amounts[0] if amounts else None


def _route_intent(text):
    """("logical", "") or ("pinned", offending token)."""
    for pattern in _ROUTE_PIN_PATTERNS:
        match = pattern.search(text or "")
        if match:
            return "pinned", match.group(0)
    return "logical", ""


def manifest_fields(title, body, checkout):
    """Raw dispatch manifest values extracted without validation."""
    text = f"{title or ''}\n{body or ''}"
    scope = scope_status(text, checkout)
    gates = [gate for gate in detect_gates(checkout) if not gate.startswith("Scope:")]
    cap = _spend_cap_usd(text)
    intent, _pin = _route_intent(text)
    return {
        "allowed_files": [item["path"] for item in scope if item["kind"] == "file"],
        "verification_command": gates[0] if gates else "",
        "spend_cap_usd": cap,
        "route_intent": intent,
    }


def validate_manifest(title, body, checkout):
    """Validated manifest dict, plus error strings naming missing fields.

    Raises nothing: every gap is returned as an error string so the
    caller can report all missing fields at once.
    """
    fields = manifest_fields(title, body, checkout)
    try:
        manifest = DispatchManifest(**fields)
    except ValidationError as error:
        errors = []
        for sub in error.errors():
            location = ".".join(str(part) for part in sub.get("loc", ()))
            message = str(sub.get("msg", ""))
            name = {
                "allowed_files": "allowed-files",
                "verification_command": "verification-command",
                "spend_cap_usd": "spend-cap",
                "route_intent": "route-intent",
            }.get(location, location)
            if "missing" in message:
                errors.append(f"missing {name}")
            elif location == "spend_cap_usd":
                errors.append(f"spend-cap must be ${SPEND_CAP_USD:.2f}")
            elif location == "route_intent":
                _intent, pin = _route_intent(f"{title or ''}\n{body or ''}")
                errors.append(
                    f"route-intent pinned by {pin!r}; use logical intent only"
                )
            else:
                errors.append(f"invalid {name}: {message}")
        return None, sorted(set(errors))
    return manifest.model_dump(), []


SCOPE_HEADING = "## Agent scope"
VALIDATION_HEADING = "## Validation"


_LEDGER_SECTION_ALIASES = {
    "problem": ("problem statement",),
    "expected behavior": ("goal",),
    "out of scope": ("scope",),
    "done when": ("definition of done", "goal"),
}


def _headers(body):
    found = set()
    for line in (body or "").splitlines():
        stripped = line.strip()
        match = re.match(r"^#{1,3}\s+(.+?)\s*$", stripped)
        if match:
            found.add(match.group(1).strip().lower())
            continue
        label_match = re.match(r"^([A-Za-z][A-Za-z ]+?)\s*:", stripped)
        if label_match:
            label = label_match.group(1).strip().lower()
            for alias in _LEDGER_SECTION_ALIASES.get(label, ()):
                found.add(alias)
    return found


def missing_headers(body):
    """Required template headers absent from the body (original case).

    Substring match: scaffold headers like "SPECIFY SCOPE" and the
    appended "## Agent scope" both satisfy "Scope".
    """
    found = _headers(body)
    return [h for h in REQUIRED_HEADERS if not any(h.lower() in f for f in found)]


def scope_status(body, checkout):
    """Mentioned paths with existence: [{path, kind, status}]."""
    files, dirs = scope_gate.extract_mentions((body or "") + "\n")
    items = []
    for path in sorted(files):
        full = os.path.join(checkout, path)
        items.append(
            {
                "path": path,
                "kind": "file",
                "status": "in checkout"
                if os.path.isfile(full)
                else "NEW - confirm (not in checkout)",
            }
        )
    for path in sorted(dirs):
        clean = path.strip("/")
        full = os.path.join(checkout, clean)
        items.append(
            {
                "path": path,
                "kind": "dir",
                "status": "in checkout"
                if os.path.isdir(full)
                else "NEW - confirm (not in checkout)",
            }
        )
    # Real scope first; prose artifacts and NEW paths last.
    items.sort(key=lambda i: (i["status"] != "in checkout", i["path"]))
    return items


def detect_gates(checkout):
    """Validation commands detected in the checkout (deterministic)."""
    gates = []
    pyproject = os.path.join(checkout, "pyproject.toml")
    has_pytest = os.path.exists(os.path.join(checkout, "pytest.ini")) or os.path.exists(
        os.path.join(checkout, "setup.cfg")
    )
    if os.path.isfile(pyproject):
        try:
            with open(pyproject, encoding="utf-8") as handle:
                content = handle.read()
            if "[tool.pytest" in content or "pytest" in content:
                has_pytest = True
        except OSError as e:
            log_warn(f"spec_issue: skipping unreadable {pyproject}: {e}")
    if has_pytest:
        gates.append("python3 -m pytest <touched-test-paths>")
    pkg = os.path.join(checkout, "package.json")
    if os.path.isfile(pkg):
        try:
            with open(pkg, encoding="utf-8") as handle:
                scripts = json.load(handle).get("scripts", {})
        except (OSError, ValueError):
            scripts = {}
        if isinstance(scripts, dict):
            if "test" in scripts:
                gates.append("pnpm test (or pnpm --filter <pkg> test)")
            if "lint" in scripts:
                gates.append("pnpm run lint")
            if "type-check" in scripts:
                gates.append("pnpm run type-check")
    if os.path.isfile(os.path.join(checkout, "scripts", "verify-scope.py")):
        gates.append(
            "python3 scripts/verify-scope.py --strict-scope "
            "(changes limited to the scope files above)"
        )
    else:
        gates.append("Scope: changes limited to the scope files above")
    return gates


def render_body(title, body, checkout):
    """Improved body + report dict (idempotent section append)."""
    body = body or ""
    missing = missing_headers(body)
    scope = scope_status(title + "\n" + body, checkout)
    gates = detect_gates(checkout)
    has_scope = SCOPE_HEADING.lower() in body.lower()
    has_validation = VALIDATION_HEADING.lower() in body.lower()
    out = body.rstrip()
    if not has_scope:
        lines = ["", "", SCOPE_HEADING, "Allowed files/dirs (scope gate enforces):"]
        if scope:
            for item in scope:
                lines.append(f"- `{item['path']}` ({item['status']})")
        else:
            lines.append("- (no file paths mentioned - add them before dispatch)")
        out += "\n".join(lines)
    if not has_validation:
        lines = ["", "", VALIDATION_HEADING]
        for gate in gates:
            lines.append(f"- [ ] `{gate}`")
        out += "\n".join(lines)
    # Ready means: scope paths exist to enforce, the template is
    # complete, and the dispatch manifest validates. Sections are
    # appended above when missing, so readiness depends on content,
    # not on whether we just added the headings.
    manifest, manifest_errors = validate_manifest(title, body, checkout)
    ready = bool(scope) and not missing and not manifest_errors
    return out + "\n", {
        "ready": ready,
        "missing_headers": missing,
        "manifest_errors": manifest_errors,
        "manifest": manifest,
        "scope": scope,
        "gates": gates,
        "sections_added": [
            s
            for s, had in (("agent scope", has_scope), ("validation", has_validation))
            if not had
        ],
    }
