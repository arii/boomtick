import { afterEach, describe, expect, it, vi } from 'vitest';

const finalizeVerdictGate = vi.fn();
const runReviewScript = vi.fn(async () => undefined);
const initializeGitHubAuth = vi.fn(async () => undefined);
const orchestrateCodeReview = vi.fn();

vi.mock('../../lib/verdictGate', () => ({ finalizeVerdictGate }));
vi.mock('../../lib/githubAuth', () => ({ initializeGitHubAuth }));
vi.mock('../../lib/codeReviewOrchestrator', () => ({ orchestrateCodeReview }));
vi.mock('../../scripts/utils/reviewScriptRunner', () => ({ runReviewScript }));

describe('impact-ai-code-review main wiring', () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.resetModules();
    finalizeVerdictGate.mockClear();
    runReviewScript.mockClear();
    initializeGitHubAuth.mockClear();
    orchestrateCodeReview.mockClear();
  });

  async function runMain(): Promise<void> {
    vi.stubEnv('GEMINI_API_KEY', 'fixture-only');
    await import('../../scripts/impact-ai-code-review');
    await vi.waitFor(() => expect(finalizeVerdictGate).toHaveBeenCalled());
  }

  it('calls finalizeVerdictGate after the review with the real report file name', async () => {
    vi.stubEnv('BOOMTICK_FAIL_ON_VERDICT', 'true');
    await runMain();
    expect(runReviewScript).toHaveBeenCalled();
    expect(finalizeVerdictGate).toHaveBeenCalledWith({ reportFileName: 'gemini-code-review.md', failOnVerdict: true });
    expect(runReviewScript.mock.invocationCallOrder[0]).toBeLessThan(finalizeVerdictGate.mock.invocationCallOrder[0]);
  });

  it('passes failOnVerdict=false unless the input is exactly true', async () => {
    vi.stubEnv('BOOMTICK_FAIL_ON_VERDICT', 'false');
    await runMain();
    expect(finalizeVerdictGate).toHaveBeenCalledWith(expect.objectContaining({ failOnVerdict: false }));
  });

  it.each(['missing key', 'runner quota error'])('fails closed on %s', async (scenario) => {
    const missingKey = scenario === 'missing key';
    vi.stubEnv('GEMINI_API_KEY', missingKey ? '' : 'fixture-only');
    if (!missingKey) runReviewScript.mockRejectedValueOnce(new Error('429: fixture quota error'));
    const previousExitCode = process.exitCode;
    process.exitCode = undefined;
    try {
      await import('../../scripts/impact-ai-code-review');
      await vi.waitFor(() => expect(process.exitCode).toBe(1));
      expect(initializeGitHubAuth).toHaveBeenCalledTimes(missingKey ? 0 : 1);
      expect(runReviewScript).toHaveBeenCalledTimes(missingKey ? 0 : 1);
      expect(orchestrateCodeReview).not.toHaveBeenCalled();
      expect(finalizeVerdictGate).not.toHaveBeenCalled();
    } finally {
      process.exitCode = previousExitCode;
    }
  });
});
