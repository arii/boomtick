import { describe, it, expect, vi, beforeEach } from "vitest";

vi.mock("child_process", () => ({ spawnSync: vi.fn() }));

// eslint-disable-next-line import/first
import { spawnSync } from "child_process";
import { checkTdAvailability } from "./tdHealth.js";

type SpawnSyncResult = ReturnType<typeof spawnSync>;

function spawnResult(overrides: Partial<SpawnSyncResult>): SpawnSyncResult {
  return {
    pid: -1,
    output: [null, "", ""],
    signal: null,
    status: null,
    stdout: "",
    stderr: "",
    error: undefined,
    ...overrides,
  };
}

describe("checkTdAvailability", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("reports unavailable with a reason when td is missing from PATH", () => {
    vi.mocked(spawnSync).mockReturnValue(
      spawnResult({ error: new Error("spawnSync td ENOENT") }),
    );

    const result = checkTdAvailability("/tmp");
    expect(result.available).toBe(false);
    expect(result.reason).toContain("not resolvable on PATH");
  });

  it("reports unavailable with the exit code when td schema fails", () => {
    vi.mocked(spawnSync).mockReturnValue(spawnResult({ status: 3, stderr: "boom" }));

    const result = checkTdAvailability("/tmp");
    expect(result.available).toBe(false);
    expect(result.reason).toContain("exit code: 3");
  });

  it("reports available when td schema succeeds", () => {
    vi.mocked(spawnSync).mockReturnValue(spawnResult({ status: 0, stdout: "{}" }));

    const result = checkTdAvailability("/tmp");
    expect(result.available).toBe(true);
    expect(result.reason).toBeUndefined();
  });

  it("invokes td schema with shell disabled in the given cwd", () => {
    vi.mocked(spawnSync).mockReturnValue(spawnResult({ status: 0, stdout: "{}" }));

    checkTdAvailability("/tmp");
    expect(spawnSync).toHaveBeenCalledWith("td", ["schema"], expect.objectContaining({ cwd: "/tmp", shell: false }));
  });
});
