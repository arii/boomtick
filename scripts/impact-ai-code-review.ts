import { orchestrateCodeReview } from '../lib/codeReviewOrchestrator';
import { geminiCodeReviewClient } from './clients/geminiCodeReviewClient';
import { runReviewScript } from './utils/reviewScriptRunner';
import { initializeGitHubAuth } from '../lib/githubAuth';
import { finalizeVerdictGate } from '../lib/verdictGate';
import { getPreviousReviewState } from '../lib/visualReviewUtils';
import type { CodeReviewState } from '../lib/codeReviewTypes';

const ALL_REVIEW_TITLES = [
  geminiCodeReviewClient.reportTitle,
];

async function main(): Promise<void> {
  if (!process.env.GEMINI_API_KEY?.trim()) {
    throw new Error('GEMINI_API_KEY is required for code review');
  }
  await initializeGitHubAuth();

  await runReviewScript({
    scriptName: 'code review',
    geminiClient: geminiCodeReviewClient,
    orchestrateGemini: () => orchestrateCodeReview(geminiCodeReviewClient, ALL_REVIEW_TITLES),
    getPreviousState: () => getPreviousReviewState<CodeReviewState>(geminiCodeReviewClient.reportTitle),
  });

  finalizeVerdictGate({
    reportFileName: geminiCodeReviewClient.reportFileName,
    failOnVerdict: process.env.BOOMTICK_FAIL_ON_VERDICT === 'true',
  });
}

main().catch((error: unknown) => {
  console.error('Code review failed:', error instanceof Error ? error.message : String(error));
  process.exitCode = 1;
});
