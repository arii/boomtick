import * as fs from 'fs';
import * as path from 'path';
import { IMPACT_CONFIG } from '../scripts/impact-analysis.config';
import { ARTIFACTS_DIR } from './visualReviewConstants';
import { postPRComment, countExistingReviews, getPreviousReviewState, publishSkippedReview, clearReviewHold } from './visualReviewUtils';
import { runWithConcurrencyLimit, checkReviewQuota, writeVerdictJson, writeGracefulExitVerdict, createTaskErrorResult, isOpenBlockingFinding } from './sharedUtils';
import { calculateEstimatedTokens, cleanupFeedback, batchFiles, calculateReviewHash, pruneCache, filterLowImpactFiles, filterUnifiedDiffByAST } from './codeReviewUtils';
import type { CodeReviewSummary, CodeReviewResult, CodeReviewState, CodeReviewRole } from './codeReviewTypes';
import { execFile as execFileCb, spawn } from 'child_process';
import { promisify } from 'util';
import { logReviewExecution } from './aiLogger';
import { loadProjectConfig } from './projectConfig';

const execFile = promisify(execFileCb);

const projectConfig = loadProjectConfig();
const MAX_DIFF_CHARS = projectConfig.max_diff_chars;

export interface CodeReviewClientStrategy {
  botName: string;
  reportTitle: string;
  botTagline: string;
  reportFileName: string;
  invokeReview: (summary: CodeReviewSummary & { role: string }, forceMaxOutputTokens?: number) => Promise<CodeReviewResult>;
}

const MAX_REVIEWS_PER_PR = parseInt(process.env.MAX_AI_REVIEWS ?? '10', 10);

function getInputComplexity(summary: CodeReviewSummary): number {
  return (summary.diffContext?.length ?? 0) + (summary.externalContext?.length ?? 0);
}

interface GraphQLIssueNode {
  number: number;
  title: string;
  body: string | null;
  labels?: {
    nodes?: Array<{
      name: string;
    }>;
  };
}

interface GraphQLResponse {
  data?: {
    repository?: {
      pullRequest?: {
        title: string;
        body: string | null;
        closingIssuesReferences?: {
          nodes?: GraphQLIssueNode[];
        };
      };
    };
  };
  errors?: Array<{ message: string }>;
}

let cachedPRGoal: string | undefined | null = null;

export function clearCachedPRGoal(): void {
  cachedPRGoal = null;
}

export function formatLinkedIssues(closingIssues: GraphQLIssueNode[], repo: string): string {
  const issueParts: string[] = [];
  for (const issue of closingIssues) {
    const labelsList = issue.labels?.nodes?.map(l => l.name) || [];
    const labelsStr = `[${labelsList.join(', ')}]`;
    const issueBody = issue.body?.trim() || '[No description provided]';

    issueParts.push(
      `LINKED ISSUE ${repo}#${issue.number} SPECIFICATION:\n` +
      `Title: ${issue.title}\n` +
      `Labels: ${labelsStr}\n` +
      `Description:\n` +
      `${issueBody}`
    );
  }
  return issueParts.join('\n\n');
}

export async function fetchPRGoal(): Promise<string | undefined> {
  if (cachedPRGoal !== null) return cachedPRGoal;
  const token = process.env.GITHUB_TOKEN;
  const repo = process.env.GITHUB_REPOSITORY;
  const prNumber = process.env.PR_NUMBER;
  if (!token || !repo || !prNumber) return undefined;

  const [owner, repoName] = repo.split('/');
  if (!owner || !repoName) return undefined;

  try {
    const graphqlRes = await fetch('https://api.github.com/graphql', {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${token}`,
        'Content-Type': 'application/json',
        'User-Agent': 'boomtick-mcp-agent',
      },
      body: JSON.stringify({
        query: `
          query ($owner: String!, $repo: String!, $prNumber: Int!) {
            repository(owner: $owner, name: $repo) {
              pullRequest(number: $prNumber) {
                title
                body
                closingIssuesReferences(first: 5) {
                  nodes {
                    number
                    title
                    body
                    labels(first: 10) {
                      nodes {
                        name
                      }
                    }
                  }
                }
              }
            }
          }
        `,
        variables: {
          owner,
          repo: repoName,
          prNumber: parseInt(prNumber, 10),
        },
      }),
    });

    if (graphqlRes.ok) {
      const payload = await graphqlRes.json() as GraphQLResponse;
      if (payload.errors && payload.errors.length > 0) {
        console.warn('⚠️ GraphQL API returned errors:', payload.errors.map(e => e.message).join(', '));
      } else {
        const pr = payload.data?.repository?.pullRequest;
        if (pr) {
          const body = pr.body?.trim() ? `\n\n${pr.body.trim()}` : '';
          let resultStr = `${pr.title}${body}`;

          const closingIssues = pr.closingIssuesReferences?.nodes || [];
          const formattedIssues = formatLinkedIssues(closingIssues, repo);

          if (formattedIssues) {
            resultStr += `\n\n${formattedIssues}`;
          }

          cachedPRGoal = resultStr;
          return cachedPRGoal;
        }
      }
    } else {
      console.warn(`⚠️ GraphQL response not ok: ${graphqlRes.status} ${graphqlRes.statusText}`);
    }
  } catch (err) {
    console.warn('⚠️ GraphQL fetch for PR context failed, falling back to REST:', err);
  }

  try {
    const res = await fetch(`https://api.github.com/repos/${repo}/pulls/${prNumber}`, {
      headers: { Authorization: `Bearer ${token}`, Accept: 'application/vnd.github+json' },
    });
    if (!res.ok) return undefined;
    const pr = await res.json() as { title?: string; body?: string | null } | null;
    if (!pr || typeof pr !== 'object') return undefined;
    const body = pr.body?.trim() ? `\n\n${pr.body.trim()}` : '';
    cachedPRGoal = `${pr.title || ''}${body}`;
    return cachedPRGoal;
  } catch {
    cachedPRGoal = undefined;
    return undefined;
  }
}

function parseImports(content: string): Map<string, string> {
  const imports = new Map<string, string>();
  const importRegex = /import\s+([\s\S]*?)\s+from\s+['"]([^'"]+)['"]/g;
  let match;
  while ((match = importRegex.exec(content)) !== null) {
    let symbolsPart = match[1].trim();
    const importPath = match[2];

    if (symbolsPart.startsWith('type ')) {
      symbolsPart = symbolsPart.slice(5).trim();
    }

    if (symbolsPart.includes('{')) {
      const curlyMatch = symbolsPart.match(/\{([\s\S]*?)\}/);
      if (curlyMatch) {
        const curlySymbols = curlyMatch[1].split(',');
        for (let s of curlySymbols) {
          s = s.trim();
          if (!s) continue;
          if (s.startsWith('type ')) {
            s = s.slice(5).trim();
          }
          const parts = s.split(/\s+as\s+/);
          const localName = parts[parts.length - 1].trim();
          imports.set(localName, importPath);
        }
      }
      const beforeCurlies = symbolsPart.split('{')[0].replace(/,/g, '').trim();
      if (beforeCurlies) {
        imports.set(beforeCurlies, importPath);
      }
    } else if (symbolsPart.includes('* as ')) {
      const parts = symbolsPart.split(/\s+as\s+/);
      const localName = parts[parts.length - 1].trim();
      imports.set(localName, importPath);
    } else if (symbolsPart) {
      imports.set(symbolsPart, importPath);
    }
  }
  return imports;
}

function escapeRegExp(str: string): string {
  return str.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function resolveImportPath(importPath: string, currentFile: string): string | undefined {
  let resolvedPath: string;
  if (importPath.startsWith('@/')) {
    resolvedPath = path.join('src', importPath.slice(2));
  } else if (importPath.startsWith('.')) {
    resolvedPath = path.join(path.dirname(currentFile), importPath);
  } else {
    return undefined;
  }

  const extensions = ['.tsx', '.ts', '.d.ts', '.jsx', '.js'];
  try {
    if (fs.existsSync(resolvedPath) && fs.lstatSync(resolvedPath).isFile()) {
      return resolvedPath;
    }

    for (const ext of extensions) {
      if (fs.existsSync(resolvedPath + ext)) {
        return resolvedPath + ext;
      }
    }

    for (const ext of extensions) {
      const indexPath = path.join(resolvedPath, 'index' + ext);
      if (fs.existsSync(indexPath)) {
        return indexPath;
      }
    }
  } catch {
    return undefined;
  }

  return undefined;
}

let cachedGitArgs: { diffArgs: string[], nameOnlyArgs: string[], contextBaseRef: string } | null = null;

async function getGitArgs(): Promise<{ diffArgs: string[], nameOnlyArgs: string[], contextBaseRef: string }> {
  if (cachedGitArgs) return cachedGitArgs;

  const baseRef = process.env.GITHUB_BASE_REF || projectConfig.base_branch;
  let diffArgs = ['diff', '-U10', `${baseRef}...HEAD`];
  let nameOnlyArgs = ['diff', '--name-only', `${baseRef}...HEAD`];
  let contextBaseRef = baseRef;

  try {
    await execFile('git', ['rev-parse', '--verify', baseRef]);
  } catch {
    try {
      await execFile('git', ['rev-parse', '--verify', 'main']);
      diffArgs = ['diff', '-U10', 'main...HEAD'];
      nameOnlyArgs = ['diff', '--name-only', 'main...HEAD'];
      contextBaseRef = 'main';
    } catch {
      diffArgs = ['diff', '-U10', 'HEAD~1', 'HEAD'];
      nameOnlyArgs = ['diff', '--name-only', 'HEAD~1', 'HEAD'];
      contextBaseRef = 'HEAD~1';
    }
  }

  cachedGitArgs = { diffArgs, nameOnlyArgs, contextBaseRef };
  return cachedGitArgs;
}

interface AIContextEntry {
  path: string;
  dependencies?: string[];
  dependents?: string[];
  semantic?: { path: string; document: string }[];
}

async function getAIContext(inputData: string): Promise<AIContextEntry[]> {
  return new Promise((resolve, reject) => {
    const child = spawn('td', ['ai', 'get-context']);
    let stdout = '';
    let stderr = '';

    child.stdout.on('data', (data) => { stdout += data; });
    child.stderr.on('data', (data) => { stderr += data; });

    child.on('close', (code) => {
      if (code === 0) {
        try {
          resolve(JSON.parse(stdout));
        } catch (e) {
          reject(new Error(`Failed to parse AI context: ${e instanceof Error ? e.message : String(e)}`));
        }
      } else {
        reject(new Error(`AI context error (code ${code}): ${stderr}`));
      }
    });

    child.on('error', (err) => {
      reject(err);
    });

    child.stdin.on('error', (err) => {
      if ((err as NodeJS.ErrnoException).code !== 'EPIPE') {
        reject(err);
      }
    });
    child.stdin.write(inputData);
    child.stdin.end();
  });
}

async function fetchRawDiffAndStat(
  diffArgs: string[],
  targetFiles?: string[]
): Promise<{ rawDiff: string; diffContext: string; diffStat?: string; isTruncated: boolean }> {
  let rawDiff: string;
  if (targetFiles && targetFiles.length > 0) {
    const specificDiffArgs = [...diffArgs, '--', ...targetFiles];
    const res = await execFile('git', specificDiffArgs, { encoding: 'utf-8', maxBuffer: 1024 * 1024 * 10 });
    rawDiff = (res.stdout as string) || '';
  } else {
    const res = await execFile('git', diffArgs, { encoding: 'utf-8', maxBuffer: 1024 * 1024 * 10 });
    rawDiff = (res.stdout as string) || '';
  }

  rawDiff = filterUnifiedDiffByAST(rawDiff);

  let diffContext = rawDiff;
  let isTruncated = false;
  let diffStat: string | undefined = undefined;

  if (rawDiff.length > MAX_DIFF_CHARS) {
    isTruncated = true;
    const statArgs = ['diff', '--stat', ...diffArgs.slice(1).filter(arg => arg !== '-U10')];

    const specificStatArgs = (targetFiles && targetFiles.length > 0)
      ? [...statArgs, '--', ...targetFiles]
      : statArgs;

    try {
      const statRes = await execFile('git', specificStatArgs, {
        encoding: 'utf-8',
        maxBuffer: 1024 * 1024 * 10
      });
      diffStat = (statRes.stdout as string) || '';
    } catch (err) {
      console.warn('⚠️  Failed to fetch git diff --stat for large PR:', err);
      diffStat = '[Error fetching diff stat summary]';
    }

    diffContext = rawDiff.slice(0, MAX_DIFF_CHARS) +
      `\n\n...[TRUNCATED FOR LLM]\n\nDIFF STAT SUMMARY:\n${diffStat}\n\n[The diff was truncated at ${MAX_DIFF_CHARS} characters. AI analysis may be incomplete.]`;
  }

  return { rawDiff, diffContext, diffStat, isTruncated };
}

async function extractExternalContext(
  accessibleFiles: string[],
  contextBaseRef: string
): Promise<string> {
  const externalFilePaths = new Set<string>();
  let localDefinitions = '';

  for (const file of accessibleFiles) {
    try {
      if (fs.lstatSync(file).isDirectory()) {
        continue;
      }

      const diffResult = await execFile('git', ['diff', contextBaseRef, '--', file], { encoding: 'utf-8' });
      const fileDiff = diffResult.stdout || '';
      const fileContent = await fs.promises.readFile(file, 'utf-8');
      const imports = parseImports(fileContent);

      const symbolsUsedInDiff = new Set<string>();
      const wordRegex = /[a-zA-Z0-9_$]+/g;
      let wordMatch;
      while ((wordMatch = wordRegex.exec(fileDiff)) !== null) {
        symbolsUsedInDiff.add(wordMatch[0]);
      }

      for (const [symbol, importPath] of imports.entries()) {
        if (symbolsUsedInDiff.has(symbol)) {
          const resolved = resolveImportPath(importPath, file);
          if (resolved && resolved !== file) externalFilePaths.add(resolved);
        }
      }

      const fileLines = fileContent.split('\n');
      for (const symbol of symbolsUsedInDiff) {
        if (!imports.has(symbol)) {
          const defRegex = new RegExp(`(?:export\\s+)?(?:const|let|var|function|class|interface|type)\\s+${escapeRegExp(symbol)}\\b`);
          const defLineIndex = fileLines.findIndex(line => defRegex.test(line));
          if (defLineIndex !== -1) {
            const start = Math.max(0, defLineIndex - 2);
            const end = Math.min(fileLines.length, defLineIndex + 15);
            const defSnippet = fileLines.slice(start, end).join('\n');
            localDefinitions += `\n\n--- LOCAL DEF: ${file}:${defLineIndex + 1} (${symbol}) ---\n${defSnippet}`;
          }
        }
      }
    } catch (err) {
      console.warn(`Could not gather context for ${file}:`, err);
    }
  }

  let externalContext = localDefinitions;
  const maxExternalChars = 30000;
  for (const extPath of externalFilePaths) {
    if (externalContext.length >= maxExternalChars) break;
    if (fs.existsSync(extPath)) {
      const content = await fs.promises.readFile(extPath, 'utf-8');
      externalContext += `\n\n--- FILE: ${extPath} ---\n${content}`;
    }
  }

  if (externalContext.length > maxExternalChars) {
    externalContext = externalContext.slice(0, maxExternalChars) + '\n\n...[TRUNCATED EXTERNAL CONTEXT]';
  }

  return externalContext;
}

async function enrichAIContext(
  accessibleFiles: string[],
  contextBaseRef: string
): Promise<string> {
  let impactSemanticContext = '';
  try {
    const batchFiles = [];
    for (const file of accessibleFiles) {
      try {
        const diffResult = await execFile('git', ['diff', contextBaseRef, '--', file], { encoding: 'utf-8' });
        const fileDiff = (diffResult.stdout as string) || '';
        if (fileDiff) {
          batchFiles.push({ path: file, diff: fileDiff });
        }
      } catch (err) {
        console.warn(`Could not gather diff context for ${file}:`, err);
      }
    }

    if (batchFiles.length > 0) {
      const inputData = JSON.stringify({ files: batchFiles });
      const contextResults = await getAIContext(inputData);

      if (contextResults) {
        for (const ctx of contextResults) {
          if (ctx.dependencies?.length || ctx.dependents?.length || ctx.semantic?.length) {
            impactSemanticContext += `\n\n### Context for ${ctx.path}\n`;
            if (ctx.dependencies?.length) impactSemanticContext += `- Dependencies: ${ctx.dependencies.join(', ')}\n`;
            if (ctx.dependents?.length) impactSemanticContext += `- Impacted (dependents): ${ctx.dependents.join(', ')}\n`;
            if (ctx.semantic?.length) {
              impactSemanticContext += `- Semantically related snippets:\n`;
              for (const s of ctx.semantic) {
                impactSemanticContext += `  - From ${s.path}:\n    \`\`\`\n    ${s.document.slice(0, 300).replace(/\n/g, '\n    ')}\n    \`\`\`\n`;
              }
            }
          }
        }
      }
    }
  } catch (err) {
    console.warn('Could not gather impact/semantic context:', err);
  }

  return impactSemanticContext.trim();
}

export async function getCodeDiffSummary(targetFiles?: string[]): Promise<CodeReviewSummary> {
  try {
    const { diffArgs, nameOnlyArgs, contextBaseRef } = await getGitArgs();
    const { rawDiff, diffContext, diffStat, isTruncated } = await fetchRawDiffAndStat(diffArgs, targetFiles);

    const fullDiff = rawDiff;
    const prGoal = await fetchPRGoal();
    let files: string[];
    if (targetFiles) {
      files = targetFiles;
    } else {
      const res = await execFile('git', nameOnlyArgs, { encoding: 'utf-8' });
      files = (res.stdout as string || '').split('\n').filter(Boolean);
    }

    const accessibleFiles = files.filter(file => {
      if (typeof file !== 'string') return false;
      try {
        return fs.existsSync(file);
      } catch (err) {
        console.warn(`⚠️ Error checking existence of file ${file}:`, err);
        return false;
      }
    });

    const externalContext = await extractExternalContext(accessibleFiles, contextBaseRef);
    const hasRealContent = externalContext.replace(/\n\n\.\.\.\[TRUNCATED EXTERNAL CONTEXT\]/g, '').trim().length > 0;

    const impactSemanticContext = await enrichAIContext(accessibleFiles, contextBaseRef);

    const summary: CodeReviewSummary = {
      diffContext,
      fullDiff,
      prGoal,
      changedFiles: files,
      externalContext: hasRealContent ? externalContext.trim() : undefined,
      impactSemanticContext: impactSemanticContext || undefined,
      isTruncated,
      diffStat,
    };

    summary.estimatedInputTokens = calculateEstimatedTokens([
      summary.diffContext,
      summary.externalContext || ''
    ]);

    return summary;
  } catch (error) {
    console.warn('Could not generate code diff:', error);
    return { diffContext: '' };
  }
}

function generateTruncatedReviewMarkdown(
  summary: CodeReviewSummary,
  client: CodeReviewClientStrategy,
  iteration: number,
  verdict: 'warn' | 'fail'
): string {
  console.warn(`⚠️  Diff is too large (${summary.fullDiff?.length} chars) — skipping AI review and requesting human review.`);
  const prNumber = process.env.PR_NUMBER;
  const prLink = prNumber ? `[PR #${prNumber}](https://github.com/${process.env.GITHUB_REPOSITORY}/pull/${prNumber})` : 'this PR';

  const statSummary = summary.diffStat ? `\n\nDIFF STAT SUMMARY:\n${summary.diffStat}` : '';
  const verdictHeader = verdict === 'fail' ? '### 🔴 Verdict: CHANGES REQUESTED' : '### 🟡 Verdict: WARNINGS FOUND';

  return `## ${client.reportTitle}

> ${client.botTagline}

${verdictHeader}

**Review Iteration:** #${iteration} of ${MAX_REVIEWS_PER_PR}
**Reviewing:** ${prLink}

### ⚠️ Review Skipped: Large Diff Detected
The diff for this PR exceeds the maximum character limit for automated AI review. To ensure accuracy and prevent incomplete analysis, the AI review has been skipped for this round.

**Please perform a manual human review of these changes.**
${statSummary}

---
*Generated by ${client.botName}*
`;
}

export function generateCodeReviewMarkdown(
  result: CodeReviewResult,
  client: CodeReviewClientStrategy,
  iteration: number = 1
): string {
  const prNumber = process.env.PR_NUMBER;
  const prLink = prNumber ? `[PR #${prNumber}](https://github.com/${process.env.GITHUB_REPOSITORY}/pull/${prNumber})` : 'this PR';

  let verdictHeader = '### 🟢 Verdict: APPROVED';
  if (result.llmVerdict === 'fail') {
    verdictHeader = '### 🔴 Verdict: CHANGES REQUESTED';
  } else if (result.llmVerdict === 'warn') {
    verdictHeader = '### 🟡 Verdict: WARNINGS FOUND';
  }

  const findings = result.state?.findings || [];
  const openFindings = findings.filter(f => f.status === 'open');
  const highCount = openFindings.filter(f => f.severity === 'HIGH' || f.severity === 'error').length;
  const warnCount = openFindings.filter(f => f.severity === 'MEDIUM' || f.severity === 'LOW' || f.severity === 'warn').length;
  const cleanCount = findings.filter(f => f.status === 'resolved').length;

  let costLine = '';
  if (result.cost > 0) {
    costLine = `**Cost:** ~$${result.cost.toFixed(5)} (${result.tokens} tokens)\n`;
  }
  const modelLine = result.modelName ? `**Model:** ${result.modelName}\n` : '';

  const displayFeedback = cleanupFeedback(result.feedback);

  return `## ${client.reportTitle}

> ${client.botTagline}

${verdictHeader}

**Review Iteration:** #${iteration} of ${MAX_REVIEWS_PER_PR}
**Findings:** ${highCount} blocking · ${warnCount} warning(s) · ${cleanCount} clean.
**Reviewing:** ${prLink}
${costLine}${modelLine}
### Code Review Feedback
<details><summary>Review Details</summary>

${displayFeedback}
</details>

---
*Generated by ${client.botName}*
`;
}

export async function orchestrateCodeReview(
  client: CodeReviewClientStrategy,
  allReportTitles: string[] = []
): Promise<void> {
  if (!fs.existsSync(ARTIFACTS_DIR)) {
    fs.mkdirSync(ARTIFACTS_DIR, { recursive: true });
  }

  const agentReportPath = path.join(ARTIFACTS_DIR, client.reportFileName);

  if (!fs.existsSync(ARTIFACTS_DIR)) {
    fs.mkdirSync(ARTIFACTS_DIR, { recursive: true });
  }

  const existing = await countExistingReviews(allReportTitles);
  const iteration = existing + 1;
  const isQuotaMet = await checkReviewQuota(
    existing,
    MAX_REVIEWS_PER_PR,
    client.botName,
    client.reportTitle,
    agentReportPath,
    client.reportFileName,
    ARTIFACTS_DIR,
    (title) => getPreviousReviewState<any>(title)
  );
  if (isQuotaMet) return;

  const initialSummary = await getCodeDiffSummary();
  const prevState = await getPreviousReviewState<CodeReviewState>(client.reportTitle).catch(error => {
    console.warn('⚠ Could not load the previous review state; a prior FAIL cannot be carried over this run.', error);
    return undefined;
  });
  if (!initialSummary.diffContext) {
    console.log(`✅ No code changes detected — skipping agent review.`);
    await fs.promises.writeFile(agentReportPath, `## ${client.reportTitle}\n\nNo code changes detected.\n`);
    await writeGracefulExitVerdict(client.reportFileName, ARTIFACTS_DIR, prevState);
    return;
  }

  const rawChangedFiles = Array.isArray(initialSummary.changedFiles) ? initialSummary.changedFiles : [];

  const changedFiles = filterLowImpactFiles(rawChangedFiles, IMPACT_CONFIG.LOW_IMPACT_PATHS);

  if (changedFiles.length === 0) {
    console.log(`✅ No reviewable code changes detected after filtering (${rawChangedFiles.length} files filtered) — skipping agent review.`);
    await fs.promises.writeFile(agentReportPath, `## ${client.reportTitle}\n\nNo reviewable code changes detected.\n`);
    await writeGracefulExitVerdict(client.reportFileName, ARTIFACTS_DIR, prevState);
    return;
  }

  const filteredSummary = await getCodeDiffSummary(changedFiles);

  if (filteredSummary.isTruncated) {
    const highCount = prevState?.findings?.filter(isOpenBlockingFinding).length ?? 0;
    const verdict = highCount > 0 ? 'fail' : 'warn';
    const report = generateTruncatedReviewMarkdown(filteredSummary, client, iteration, verdict);
    await fs.promises.writeFile(agentReportPath, report);
    await postPRComment(report, client.reportTitle, prevState, verdict);

    const safeReportFileName = path.basename(client.reportFileName);
    const verdictPath = path.join(ARTIFACTS_DIR, `${safeReportFileName.replace('.md', '')}-verdict.json`);
    await writeVerdictJson(verdictPath, {
      passed: verdict !== 'fail',
      highCount,
      routes: [],
      llmVerdict: verdict,
      isTruncated: true,
      state: prevState || { findings: [] }
    });
    return;
  }

  const fileBatches = batchFiles(changedFiles.sort(), 10);
  const roles: CodeReviewRole[] = ['SECURITY', 'PERFORMANCE', 'STYLE', 'ARCHITECTURE'];

  console.log(`🤖 Reviewing ${changedFiles.length} files in ${fileBatches.length} batches with ${roles.length} specialized agents...`);

  const orchestratorStartTime = Date.now();
  const allResults: CodeReviewResult[] = [];
  const CONCURRENCY_LIMIT = 2;
  const newCache: Record<string, CodeReviewResult> = {};

  await executeReviewTasks(client, fileBatches, roles, prevState, CONCURRENCY_LIMIT, allResults, newCache);
  const orchestratorDurationMs = Date.now() - orchestratorStartTime;

  const finalResult = aggregateReviewResults(allResults, prevState, newCache, initialSummary, orchestratorDurationMs);
  const isTruncated = finalResult.isTruncated || false;
  const finalSkipReason = finalResult.skipReason;
  const budgetSkipped = finalSkipReason && finalSkipReason.split(', ').some(reason => reason === 'RATE_LIMIT' || reason === 'EMPTY_REVIEW');
  let report = generateCodeReviewMarkdown(finalResult, client, iteration);

  await fs.promises.writeFile(agentReportPath, report);
  console.log(`✅ Local report written to ${agentReportPath}`);

  if (budgetSkipped) {
    await publishSkippedReview(finalSkipReason);
  } else {
    await postPRComment(report, client.reportTitle, finalResult.state, finalResult.llmVerdict);
    if (finalResult.llmVerdict === 'pass' && allResults.length > 0 && allResults.every(isCompleteResult)) {
      await clearReviewHold();
    }
  }

  const openHighFindings = finalResult.state?.findings?.filter(isOpenBlockingFinding) || [];
  const isFail = finalResult.llmVerdict === 'fail';

  const safeReportFileName = path.basename(client.reportFileName);
  const verdictPath = path.join(ARTIFACTS_DIR, `${safeReportFileName.replace('.md', '')}-verdict.json`);
  await writeVerdictJson(verdictPath, {
    passed: !isFail && !budgetSkipped,
    highCount: openHighFindings.length || (isFail ? 1 : 0),
    routes: [],
    llmVerdict: finalResult.llmVerdict,
    isTruncated: isTruncated,
    skipReason: finalSkipReason,
    state: finalResult.state || { findings: [] }
  });

  if (isFail) {
    console.error(`❌ Code review returned FAIL (the step fails only when fail-on-verdict is enabled).`);
  }
}

export function reconcileVerdict(
  result: CodeReviewResult,
  _diffForVerification: string
): CodeReviewResult {
  const openFindings = result.state?.findings?.filter(f => f.status === 'open') || [];
  if (openFindings.length > 0) {
    return result;
  }

  if (result.llmVerdict === 'fail') {
    console.warn(`⚠️  Downgrading FAIL→WARN: no open findings found to justify the FAIL verdict.`);
    return { ...result, llmVerdict: 'warn' };
  }

  if (result.llmVerdict === 'warn') {
    console.warn(`⚠️  Downgrading WARN→PASS: no open findings found to justify the WARN verdict.`);
    return { ...result, llmVerdict: 'pass' };
  }

  return result;
}

async function executeReviewTasks(
  client: CodeReviewClientStrategy,
  fileBatches: string[][],
  roles: CodeReviewRole[],
  prevState: CodeReviewState | undefined,
  concurrencyLimit: number,
  allResults: CodeReviewResult[],
  newCache: Record<string, CodeReviewResult>
): Promise<void> {
  const batchSummaryCache = new Map<string, Promise<CodeReviewSummary>>();
  const getMemoizedBatchSummary = async (batch: string[]) => {
    const key = batch.join(',');
    const cached = batchSummaryCache.get(key);
    if (cached) return cached;

    const promise = getCodeDiffSummary(batch);
    batchSummaryCache.set(key, promise);
    return promise;
  };

  const taskQueue: (() => Promise<void>)[] = [];

  for (const batch of fileBatches) {
    for (const role of roles) {
      taskQueue.push(async () => {
        try {
          const batchSummary = await getMemoizedBatchSummary(batch);
          if (!batchSummary.diffContext) {
            console.warn(`⚠️  Empty diff for batch ${batch.join(', ')} — skipping ${role} review.`);
            return;
          }

          const summary = { ...batchSummary, role, previousState: prevState };
          const hash = calculateReviewHash(summary);

          // Incomplete results (truncated, parse error, any skip reason) are never replayed:
          // a transient failure must not become a permanent verdict for the same diff.
          if (prevState?.cache?.[hash] && isCompleteResult(prevState.cache[hash])) {
            console.log(`✨ Cache hit for ${role} (hash: ${hash.slice(0, 8)}) on batch ${batch.join(', ')} — skipping API call.`);
            const cachedResult = prevState.cache[hash];
            allResults.push(cachedResult);
            newCache[hash] = cachedResult;
            return;
          }

          const invokeWithTelemetry = async (forceMaxTokens?: number): Promise<CodeReviewResult> => {
            const start = Date.now();
            const result = await client.invokeReview(summary, forceMaxTokens);
            const durationMs = Date.now() - start;
            logReviewExecution('code-review', result, durationMs, {
              inputChars: getInputComplexity(summary)
            });
            return result;
          };

          let result = await invokeWithTelemetry();

          if (result.isTruncated) {
            console.warn(`⚠️  Initial review truncated — retrying once with a larger output budget.`);
            result = await invokeWithTelemetry(8192);
          }

          const hasValidFindings = Array.isArray(result.findings);
          if (!result.feedback.trim() || result.skipReason === 'EMPTY_REVIEW') {
            allResults.push({ ...result, llmVerdict: 'warn', skipReason: 'EMPTY_REVIEW' });
            return;
          }
          if (result.isTruncated || (result.parseError && !hasValidFindings)) {
            const reason = result.isTruncated
              ? "was truncated before completion (likely an output token limit)"
              : `had a malformed findings block (parse error: ${result.parseError})`;
            console.error(
              `❌ ${client.botName} output ${reason} — treating as inconclusive, not PASS.`
            );
            result = {
              ...result,
              llmVerdict: 'warn',
              skipReason: result.isTruncated ? 'TRUNCATED' : 'PARSE_ERROR',
              feedback: `${result.feedback}\n\n---\n⚠️ **Review incomplete:** the model's response ${reason}. This review could not verify all findings and should not be treated as a clean pass. Consider re-running.`,
            };
          } else if (result.parseError) {
            console.warn(`⚠️ ${client.botName} had a parse error (${result.parseError}) but returned valid findings. Proceeding.`);
          }

          if (!result.skipReason) {
            result = reconcileVerdict(result, summary.fullDiff || summary.diffContext);
          }
          allResults.push(result);
          if (isCompleteResult(result)) newCache[hash] = result;
        } catch (err) {
          const errorMsg = err instanceof Error ? err.message : String(err);
          const isRateLimit = /\b429\b|rate limit|resource_exhausted|quota|spend cap/i.test(errorMsg);
          const isInvalidApiKey = errorMsg.includes('API_KEY_INVALID') || errorMsg.includes('401') || errorMsg.includes('400') ||
                                  errorMsg.toLowerCase().includes('unauthorized') || errorMsg.toLowerCase().includes('not valid') ||
                                  errorMsg.toLowerCase().includes('permission');

          console.warn(`⚠️ [${role}] review failed: ${errorMsg} (isRateLimit: ${isRateLimit}, isInvalidApiKey: ${isInvalidApiKey})`);

          allResults.push(createTaskErrorResult<CodeReviewResult>(role, err, 'review', {
            findings: [],
            state: { findings: [] },
            skipReason: isRateLimit ? 'RATE_LIMIT' : (isInvalidApiKey ? 'MISSING_API_KEY' : 'UNHANDLED_ERROR'),
          }));
        }
      });
    }
  }

  await runWithConcurrencyLimit(taskQueue, concurrencyLimit);
  batchSummaryCache.clear();
}

function combineReviewMetrics(allResults: CodeReviewResult[]): {
  aggregatedFeedback: string;
  aggregatedFindings: any[];
  totalTokens: number;
  totalInputTokens: number;
  totalOutputTokens: number;
  totalCacheTokens: number;
  totalCost: number;
  finalVerdict: 'pass' | 'fail' | 'warn';
  isTruncated: boolean;
  skipReasons: Set<string>;
  modelNames: Set<string>;
} {
  allResults.sort((a, b) => (a.role || '').localeCompare(b.role || ''));

  let aggregatedFeedback = '';
  const aggregatedFindings: any[] = [];
  let totalTokens = 0;
  let totalInputTokens = 0;
  let totalOutputTokens = 0;
  let totalCacheTokens = 0;
  let totalCost = 0;
  let finalVerdict: 'pass' | 'fail' | 'warn' = 'pass';
  let isTruncated = false;
  const skipReasons = new Set<string>();
  const modelNames = new Set<string>();

  for (const res of allResults) {
    if (res.feedback) {
      if (res.feedback.startsWith('Error: failed to execute')) {
        console.warn(`⚠️  Skipping failed review output for ${res.role}`);
      } else {
        aggregatedFeedback += `\n\n#### [${res.role}] Review\n${res.feedback}`;
      }
    }
    if (res.state?.findings) {
      aggregatedFindings.push(...res.state.findings);
    }
    totalTokens += res.tokens;
    totalInputTokens += res.inputTokens ?? 0;
    totalOutputTokens += res.outputTokens ?? 0;
    totalCacheTokens += res.cacheTokens ?? 0;
    totalCost += res.cost;

    if (res.llmVerdict === 'fail') finalVerdict = 'fail';
    else if (res.llmVerdict === 'warn' && finalVerdict !== 'fail') finalVerdict = 'warn';

    if (res.isTruncated) isTruncated = true;
    if (res.skipReason) skipReasons.add(res.skipReason);

    if (res.modelName) modelNames.add(res.modelName);
  }

  return {
    aggregatedFeedback: aggregatedFeedback.trim(),
    aggregatedFindings,
    totalTokens,
    totalInputTokens,
    totalOutputTokens,
    totalCacheTokens,
    totalCost,
    finalVerdict,
    isTruncated,
    skipReasons,
    modelNames,
  };
}

/** A result safe to cache and replay: the review finished and its findings parsed. */
function isCompleteResult(result: CodeReviewResult): boolean {
  return !result.skipReason && !result.isTruncated && !result.parseError;
}

function restoreOmittedCodeFindings(
  aggregatedFindings: any[],
  prevState: CodeReviewState | undefined,
  summary: CodeReviewSummary,
  autoResolve = true
): void {
  if (!prevState?.findings) return;

  const currentIds = new Set(aggregatedFindings.map(f => f.id));
  const missingFindings = prevState.findings.filter(f => !currentIds.has(f.id));

  if (missingFindings.length > 0) {
    const diffToVerify = summary.fullDiff || summary.diffContext;
    const restored = [];

    for (const finding of missingFindings) {
      if (autoResolve && finding.status === 'open' && finding.snippet) {
        if (!diffToVerify.includes(finding.snippet)) {
          finding.status = 'resolved';
          finding.fixSummary = 'Auto-resolved: snippet no longer present in diff.';
          console.log(`✅ Auto-resolved finding: ${finding.issue}`);
        }
      }
      restored.push(finding);
    }

    if (restored.length > 0) {
        console.log(`♻️ Restoring ${restored.length} findings omitted by LLM agents.`);
      aggregatedFindings.push(...restored);
    }
  }
}

function aggregateReviewResults(
  allResults: CodeReviewResult[],
  prevState: CodeReviewState | undefined,
  newCache: Record<string, CodeReviewResult>,
  initialSummary: CodeReviewSummary,
  orchestratorDurationMs: number
): CodeReviewResult & { isTruncated: boolean; skipReason?: string; durationMs: number } {
  const {
    aggregatedFeedback,
    aggregatedFindings,
    totalTokens,
    totalInputTokens,
    totalOutputTokens,
    totalCacheTokens,
    totalCost,
    finalVerdict,
    isTruncated,
    skipReasons,
    modelNames,
  } = combineReviewMetrics(allResults);

  const incomplete = allResults.length === 0 || isTruncated || skipReasons.size > 0 || allResults.some(result => result.parseError);
  if (allResults.length === 0) skipReasons.add('EMPTY_REVIEW');
  // A finding reported by a task that did complete keeps that task's status (a resolved
  // finding stays resolved). Prior findings nobody reported come back through
  // restoreOmittedCodeFindings. Its snippet auto-resolve runs only when the review
  // completed: an incomplete run did not look at the code, so it cannot resolve anything.
  const findings = [...aggregatedFindings];
  restoreOmittedCodeFindings(findings, prevState, initialSummary, !incomplete);
  // An incomplete run cannot clear an open blocking finding (#1403): it stays red.
  const keepFail = incomplete && findings.some(isOpenBlockingFinding);

  return {
    feedback: aggregatedFeedback,
    findings,
    tokens: totalTokens,
    inputTokens: totalInputTokens,
    outputTokens: totalOutputTokens,
    cacheTokens: totalCacheTokens,
    cost: totalCost,
    llmVerdict: keepFail ? 'fail' : finalVerdict === 'pass' && skipReasons.has('EMPTY_REVIEW') ? 'warn' : finalVerdict,
    state: {
      findings,
      cache: pruneCache({ ...prevState?.cache, ...newCache }),
    },
    modelName: Array.from(modelNames).join(', '),
    durationMs: orchestratorDurationMs,
    isTruncated,
    skipReason: skipReasons.size > 0 ? Array.from(skipReasons).join(', ') : undefined
  };
}
