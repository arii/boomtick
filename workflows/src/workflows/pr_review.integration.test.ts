import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, unlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { expect, it } from "vitest";
import { groupChanges } from "./pr_review.js";

it("keeps file-level summaries compact in a real Git patch without hiding source edits", () => {
  const cwd = mkdtempSync(join(tmpdir(), "boomtick-review-"));
  const git = (...args: string[]) => execFileSync("git", args, { cwd, encoding: "utf8" });
  const write = (path: string, contents: string | Buffer) => {
    mkdirSync(dirname(join(cwd, path)), { recursive: true });
    writeFileSync(join(cwd, path), contents);
  };
  try {
    git("init", "--quiet");
    const summaries = {
      "old source.ts": "deleted",
      "old.bin": "deleted",
      "package-lock.json": "lockfile",
      "app/pnpm-lock.yaml": "lockfile",
      "app/__snapshots__/large.snap": "snapshot",
      "app/generated/types.ts": "generated",
      "app/client.generated.ts": "generated",
    };
    for (const path of Object.keys(summaries)) write(path, "OMITTED_OLD_CONTENT\n");
    write("old.bin", Buffer.from([0, 1]));
    write("app/source.ts", "const edition = 'stable';\nexport const version = 1;\n");
    git("add", "--all");
    git("-c", "user.name=Integration Test", "-c", "user.email=test@example.invalid", "commit", "--quiet", "-m", "before");
    unlinkSync(join(cwd, "old source.ts"));
    unlinkSync(join(cwd, "old.bin"));
    for (const [path, reason] of Object.entries(summaries)) {
      if (reason !== "deleted") write(path, "OMITTED_NEW_CONTENT\n".repeat(2000));
    }
    write("app/source.ts", "const edition = 'stable';\nexport const version = 2;\n");
    const diff = git("diff", "--no-ext-diff", "HEAD");
    const files = git("diff", "--name-only", "-z", "HEAD").split("\0").slice(0, -1);
    expect(diff.length).toBeGreaterThan(100_000);
    const groups = groupChanges(diff, files);
    expect(groups).toHaveLength(Object.keys(summaries).length + 1);
    for (const [path, summary] of Object.entries(summaries)) {
      expect(groups.find((group) => group.path === path)).toEqual({
        path, summary, lines: [{ id: expect.any(Number), hunk: null, text: `File-level change: ${summary}; line diff omitted.` }],
      });
    }
    expect(groups.find(({ path }) => path === "app/source.ts")?.lines.map(({ text }) => text))
      .toEqual(["-export const version = 1;", "+export const version = 2;"]);
    const source = groups.find(({ path }) => path === "app/source.ts")!;
    const [{ hunk }] = source.lines;
    expect(source.hunks?.get(hunk!)).toEqual([
      { text: " const edition = 'stable';" },
      ...source.lines.map(({ id, text }) => ({ id, text })),
    ]);
    expect(JSON.stringify(groups)).not.toContain("OMITTED_");
  } finally {
    rmSync(cwd, { recursive: true, force: true });
  }
});
