import { spawnSync } from "child_process";

export interface TdPreflightResult {
  available: boolean;
  /** Why the check failed; only set when available is false. */
  reason?: string;
}

export function checkTdAvailability(cwd: string): TdPreflightResult {
  const result = spawnSync("td", ["schema"], {
    encoding: "utf-8",
    cwd,
    shell: false, // Explicitly disabled to clear Semgrep rules
  });

  if (result.error) {
    return { available: false, reason: `td is not resolvable on PATH: ${result.error.message}` };
  }

  if (result.status !== 0) {
    return { available: false, reason: `td schema returned exit code: ${result.status}` };
  }

  return { available: true };
}
