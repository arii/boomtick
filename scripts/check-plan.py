"""Execute the repository's versioned CI check plan."""

import argparse
import json
import subprocess
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("group", nargs="?")
    args = parser.parse_args()
    plan = json.loads(Path(".github/check-plan.json").read_text(encoding="utf-8"))
    if plan["version"] != 1:
        parser.exit(1, "Unsupported CI check plan version.\n")
    groups = plan["commands"]
    if args.group in plan["ci_only"]:
        parser.error(f"CI only: {args.group}: {plan['ci_only'][args.group]}")
    if args.group is not None and args.group not in groups:
        parser.error("unknown check group")
    for group in [args.group] if args.group else groups:
        for command in groups[group]:
            print(f"[{group}] {' '.join(command)}", flush=True)
            try:
                subprocess.run(command, check=True)
            except (OSError, subprocess.CalledProcessError) as exc:
                parser.exit(1, f"{group}: {exc}\n")
    if args.group is None:
        for job, reason in plan["ci_only"].items():
            print(f"CI only: {job}: {reason}", flush=True)


if __name__ == "__main__":
    main()
