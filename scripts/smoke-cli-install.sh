#!/usr/bin/env bash
# Clean-install smoke test for the td CLI (#1368).
# Installs cli/ (or the pip requirement given as the second argument, such as a
# published boomtick-cli==X.Y.Z) into a fresh venv with no repo-root PYTHONPATH, then runs
# `td --help` and two read-only commands with no GitHub credentials.
# torch is installed first from the CPU-only index (avoids CUDA wheels pulled in
# by sentence-transformers); everything else resolves from PyPI only.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
venv="${1:-$(mktemp -d)/venv}"
package="${2:-$repo_root/cli}"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

python3 -m venv "$venv"
"$venv/bin/pip" install --quiet --index-url https://download.pytorch.org/whl/cpu torch
"$venv/bin/pip" install --quiet "$package"

# Run from outside the checkout with a scrubbed environment.
cat > "$work/spec.md" <<'SPEC'
# Smoke
## Problem Statement
Smoke spec.
SPEC
cd "$work"
run_td() {
  env -i PATH="/usr/bin:/bin" HOME="$work" "$venv/bin/td" "$@"
}
run_td --help > /dev/null
run_td --json schema | "$venv/bin/python" -c 'import json,sys; assert json.load(sys.stdin)["status"] == "success"'
# validate-spec exits 1 for an invalid spec; any other failure is an error.
rc=0
out="$(run_td --json validate-spec spec.md)" || rc=$?
[ "$rc" -eq 1 ] || { echo "validate-spec exited $rc, expected 1" >&2; exit 1; }
echo "$out" | "$venv/bin/python" -c 'import json,sys; assert json.load(sys.stdin)["valid"] is False'
echo "td clean-install smoke passed"
