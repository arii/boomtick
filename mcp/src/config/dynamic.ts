import { execFileSync } from "child_process";
import { z } from "zod";
import { findRepoRoot } from "./repo.js";

const DynamicConfigSchema = z
  .object({
    github_repo: z.string().optional(),
    package_name: z.string().nullish(),
    base_branch: z.string().optional(),
    vite_base_path: z.string().optional(),
    gh_path: z.string().optional(),
  })
  .catchall(z.unknown());

export type DynamicConfig = z.infer<typeof DynamicConfigSchema>;

let cachedDynamicConfig: DynamicConfig | null = null;

export function initializeConfig(targetCwd?: string): DynamicConfig {
  if (cachedDynamicConfig !== null) {
    return cachedDynamicConfig;
  }

  try {
    const cwd = findRepoRoot(targetCwd);
    const output = execFileSync("python3", ["-m", "dev_tools.maintenance", "config"], {
      cwd,
      encoding: "utf-8",
      stdio: ["ignore", "pipe", "pipe"],
    });
    cachedDynamicConfig = DynamicConfigSchema.parse(JSON.parse(output));
    return cachedDynamicConfig;
  } catch (e) {
    const message = e instanceof Error ? e.message : String(e);
    cachedDynamicConfig = DynamicConfigSchema.parse({});
    console.warn(
      "WARN: Falling back to default MCP config because Python dynamic config could not be loaded. Details: " + message,
    );
    return cachedDynamicConfig;
  }
}

export function getCachedDynamicConfig(): DynamicConfig | null {
  return cachedDynamicConfig;
}
