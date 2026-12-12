import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { execFileSync, execSync } from "child_process";
import fs from "fs";
import path from "path";
import os from "os";

vi.mock("child_process", () => ({
  execFileSync: vi.fn(),
  execSync: vi.fn(),
}));

const readPerRepoGithubRepoMock = vi.fn<(startDir?: string) => string | undefined>();

vi.mock("./config/repo.js", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./config/repo.js")>()),
  readPerRepoGithubRepo: (...args: [(string | undefined)?]) => readPerRepoGithubRepoMock(...args),
}));

describe("stack .env loader", () => {
  const originalEnv = process.env;
  let tmpDir: string;

  beforeEach(() => {
    process.env = { ...originalEnv };
    tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "boomtick-test-env-"));
  });

  afterEach(() => {
    process.env = originalEnv;
    fs.rmSync(tmpDir, { recursive: true, force: true });
  });

  it("should resolve default stack .env path or custom override", async () => {
    delete process.env.REMOTE_SERVER_ENV_PATH;
    delete process.env.STACK_ENV_PATH;
    const { resolveStackEnvPath } = await import("./config.js");
    expect(resolveStackEnvPath()).toBe("");

    process.env.REMOTE_SERVER_ENV_PATH = "/custom/remote-server/.env";
    expect(resolveStackEnvPath()).toBe("/custom/remote-server/.env");

    delete process.env.REMOTE_SERVER_ENV_PATH;
    process.env.STACK_ENV_PATH = "/custom/stack/.env";
    expect(resolveStackEnvPath()).toBe("/custom/stack/.env");
  });

  it("should load non-secret env vars from stack .env without clobbering existing env vars", async () => {
    const envFilePath = path.join(tmpDir, ".env");
    fs.writeFileSync(
      envFilePath,
      `
# Comment line
STACK_TEST_TOKEN="my-secret-token"
PRE_EXISTING_VAR="from-file"
ANOTHER_KEY=plain_value
`
    );

    delete process.env.STACK_TEST_TOKEN;
    process.env.PRE_EXISTING_VAR = "original-value";

    const { loadStackEnv } = await import("./config.js");
    loadStackEnv(envFilePath);

    expect(process.env.STACK_TEST_TOKEN).toBe("my-secret-token");
    expect(process.env.PRE_EXISTING_VAR).toBe("original-value");
    expect(process.env.ANOTHER_KEY).toBe("plain_value");
  });
});

describe("config", () => {
  const originalEnv = process.env;

  beforeEach(() => {
    vi.resetModules();
    process.env = { ...originalEnv };
    vi.mocked(execFileSync).mockReset();
    vi.mocked(execFileSync).mockReturnValue("{}");
    readPerRepoGithubRepoMock.mockReset();
  });

  afterEach(() => {
    process.env = originalEnv;
  });

  describe("initializeConfig", () => {
    it("should load dynamic config from td config view using active cwd", async () => {
      const mockConfig = { github_repo: "owner/repo", base_branch: "origin/main", vite_base_path: "/app/" };
      vi.mocked(execFileSync).mockReturnValue(JSON.stringify(mockConfig));

      const { initializeConfig } = await import("./config.js");
      const { findRepoRoot } = await import("./config/repo.js");
      const result = initializeConfig();

      expect(execFileSync).toHaveBeenCalledWith("python3", ["-m", "dev_tools.maintenance", "config"], expect.objectContaining({
        cwd: findRepoRoot()
      }));
      expect(result).toEqual(mockConfig);
    });

    it("should return cached dynamic config on subsequent calls", async () => {
      const mockConfig = { github_repo: "owner/repo" };
      vi.mocked(execFileSync).mockReturnValue(JSON.stringify(mockConfig));

      const { initializeConfig } = await import("./config.js");
      const result1 = initializeConfig();
      const result2 = initializeConfig();

      expect(result1).toBe(result2);
      expect(execFileSync).toHaveBeenCalledTimes(1);
    });

    it("should throw critical error when execFileSync fails in development or CI", async () => {
      process.env.NODE_ENV = "development";
      vi.mocked(execFileSync).mockImplementation(() => {
        throw new Error("Command failed");
      });

      const { initializeConfig } = await import("./config.js");
      expect(() => initializeConfig()).toThrow(/CRITICAL: Failed to load dynamic config/);
    });

    it("should log warning and set empty config when execFileSync fails in production", async () => {
      process.env.NODE_ENV = "production";
      process.env.CI = "false";
      const consoleWarnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});

      vi.mocked(execFileSync).mockImplementation(() => {
        throw new Error("Command failed");
      });

      const { initializeConfig } = await import("./config.js");
      const result = initializeConfig();

      expect(result).toEqual({});
      expect(consoleWarnSpy).toHaveBeenCalledWith(expect.stringContaining("CRITICAL: Failed to load dynamic config"));
      consoleWarnSpy.mockRestore();
    });
  });

  describe("config object getters", () => {
    it("should resolve githubToken from process.env or gh CLI fallback", async () => {
      process.env.GITHUB_TOKEN = "env-token-123";
      const { config } = await import("./config.js");
      expect(config.githubToken).toBe("env-token-123");

      delete process.env.GITHUB_TOKEN;
      vi.mocked(execSync).mockReturnValue("gh-cli-token\n");
      expect(config.githubToken).toBe("gh-cli-token");

      vi.mocked(execSync).mockImplementation(() => {
        throw new Error("gh not found");
      });
      expect(config.githubToken).toBeUndefined();
    });

    it("should prioritize cachedDynamicConfig over environment variables for githubOwner and githubRepo", async () => {
      process.env.GITHUB_OWNER = "env-owner";
      process.env.GITHUB_REPO = "env-repo";
      process.env.GITHUB_REPOSITORY = "env-owner/env-repo";

      const mockConfig = { github_repo: "workspace-owner/workspace-repo" };
      vi.mocked(execFileSync).mockReturnValue(JSON.stringify(mockConfig));

      const { config, initializeConfig } = await import("./config.js");
      initializeConfig();

      expect(config.githubOwner).toBe("workspace-owner");
      expect(config.githubRepo).toBe("workspace-repo");
    });

    it("should prioritize the per-repo project_config.json github_repo over dynamic config and env", async () => {
      // The caller's own repo declaration is the most specific signal: it must
      // outrank machine-global `td config view` (which can point at an
      // unrelated repo, e.g. tech-dancer) and environment variables.
      process.env.GITHUB_OWNER = "env-owner";
      process.env.GITHUB_REPO = "env-repo";
      readPerRepoGithubRepoMock.mockReturnValue("arii/remote-server");

      const mockConfig = { github_repo: "workspace-owner/workspace-repo" };
      vi.mocked(execFileSync).mockReturnValue(JSON.stringify(mockConfig));

      const { config, initializeConfig } = await import("./config.js");
      initializeConfig();

      expect(config.githubOwner).toBe("arii");
      expect(config.githubRepo).toBe("remote-server");
    });

    it("should fallback to environment variables when cachedDynamicConfig is empty", async () => {
      process.env.GITHUB_OWNER = "custom-owner";
      process.env.GITHUB_REPO = "custom-repo";
      const { config } = await import("./config.js");

      expect(config.githubOwner).toBe("custom-owner");
      expect(config.githubRepo).toBe("custom-repo");
    });

    it("should throw when githubOwner / githubRepo cannot be determined", async () => {
      delete process.env.GITHUB_OWNER;
      delete process.env.GITHUB_REPO;
      delete process.env.GITHUB_REPOSITORY;
      delete process.env.GH_REPO;
      vi.mocked(execFileSync).mockImplementation(() => {
        throw new Error("td failed");
      });

      process.env.NODE_ENV = "production";
      process.env.CI = "false";
      vi.spyOn(console, "warn").mockImplementation(() => {});

      const { config, initializeConfig } = await import("./config.js");
      initializeConfig();

      expect(() => config.githubOwner).toThrow("GITHUB_OWNER must be set via environment variable or project_config.json");
      expect(() => config.githubRepo).toThrow("GITHUB_REPO must be set via environment variable or project_config.json");
    });

    it("should resolve active workspace from process.cwd() over BOOMTICK_REPO_PATH when inside a repo", async () => {
      process.env.BOOMTICK_REPO_PATH = "/custom/repo/path";
      const { config } = await import("./config.js");
      expect(config.repoPath).toBe(process.cwd().replace(/\/mcp$/, ""));
    });

    it("should fallback to BOOMTICK_REPO_PATH when process.cwd() is outside any repo", async () => {
      process.env.BOOMTICK_REPO_PATH = "/custom/repo/path";
      const { findRepoRoot } = await import("./config/repo.js");
      const rootDir = process.platform === "win32" ? "C:\\" : "/";
      expect(findRepoRoot(rootDir)).toBe("/custom/repo/path");
    });

    it("should resolve defaultBaseBranch, viteBasePath, and ghPath", async () => {
      process.env.DEFAULT_BASE_BRANCH = "develop";
      process.env.VITE_BASE_PATH = "/base/";
      process.env.GH_PATH = "/usr/bin/gh";

      const { config } = await import("./config.js");
      expect(config.defaultBaseBranch).toBe("develop");
      expect(config.viteBasePath).toBe("/base/");
      expect(config.ghPath).toBe("/usr/bin/gh");
    });

    it("should throw when viteBasePath is missing", async () => {
      delete process.env.VITE_BASE_PATH;
      process.env.NODE_ENV = "production";
      process.env.CI = "false";
      vi.spyOn(console, "warn").mockImplementation(() => {});

      const { config, initializeConfig } = await import("./config.js");
      initializeConfig();

      expect(() => config.viteBasePath).toThrow("VITE_BASE_PATH must be set via environment variable or project_config.json");
    });
  });
});
