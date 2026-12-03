import * as fs from 'fs';
import * as path from 'path';
import { Buffer } from 'node:buffer';
import type { RouteReview, VisualRouteSummary, VisualReviewFinding, VisualReviewState } from './visualReviewTypes';
import { DOM_REVIEW_DIR, REVIEW_PROMPT } from './visualReviewConstants';

const MAX_REVIEWS_PER_PR = parseInt(process.env.MAX_AI_REVIEWS ?? '10', 10);

export function parseVisualReviewFindings(feedback: string): VisualReviewFinding[] {
  const openTag = '<findings>';
  const closeTag = '</findings>';

  const openIdx = feedback.lastIndexOf(openTag);
  const closeIdx = feedback.lastIndexOf(closeTag);

  if (openIdx === -1 || closeIdx === -1 || closeIdx < openIdx) {
    const openedButNeverClosed = openIdx !== -1 && (closeIdx === -1 || closeIdx < openIdx);
    if (openedButNeverClosed) {
      console.warn('⚠️ Visual findings block opened but never closed (truncation?).');
    }
    return [];
  }

  let jsonText = feedback.slice(openIdx + openTag.length, closeIdx).trim();

  const startIdx = jsonText.indexOf('{');
  const endIdx = jsonText.lastIndexOf('}');
  if (startIdx !== -1 && endIdx !== -1 && endIdx >= startIdx) {
    jsonText = jsonText.slice(startIdx, endIdx + 1);
  } else {
    jsonText = jsonText.replace(/^```[a-z]*\s*/gi, '').replace(/\s*```$/g, '').trim();
  }

  try {
    const data = JSON.parse(jsonText) as VisualReviewState;
    if (data.findings && Array.isArray(data.findings)) {
      data.findings = data.findings.map(f => {
        if (f && typeof f === 'object' && typeof f.status === 'string') {
          return { ...f, status: f.status.toLowerCase() as 'open' | 'resolved' };
        }
        return f;
      });
    }
    return data.findings || [];
  } catch (e) {
    console.warn('Failed to parse findings JSON from visual LLM response:', e);
    return [];
  }
}

function imageToBase64(filePath: string): string {
  return fs.readFileSync(filePath).toString('base64');
}

export function parseLLMVerdict(feedback: string): 'pass' | 'fail' | 'warn' {
  // 1. Split feedback to isolate the main evaluation from recommendations and structured state
  const parts = feedback.split(/recommendations for improvement|---|<findings>/i);
  const coreEvaluation = parts[0] || '';

  // 2. Clean the core evaluation of "resolved" findings to avoid false failure signals
  const lines = coreEvaluation.split('\n');
  const activeLines = lines.filter(line => {
    const isResolved = /status["']?\s*:\s*["']?resolved["']?/i.test(line) ||
                       /✅|resolved|fixed/i.test(line);

    // Filter out positive affirmations to avoid false positives on negative keywords (e.g. "no clipping")
    const isPositiveAffirmation = /none found|no new issues|no regression|consistent|no evidence of|intentional|visually stable|preserved|no clipping|no overflow|no issues|no major|no significant/i.test(line);

    return !isResolved && !isPositiveAffirmation;
  });

  const activeText = activeLines.join('\n').toLowerCase();

  // 3. Look for explicit failure signals in the remaining "active" text
  if (/❌|bug|regression|broken|clipping|overflow|missing|unintentional/i.test(activeText)) return 'fail';

  // 4. Check for warnings, but only in the core evaluation.
  // We ignore polish recommendations from triggering a CI-blocking 'warn' verdict on HIGH severity routes.
  if (/⚠️|warn|minor|unbalanced/i.test(activeText)) return 'warn';

  return 'pass';
}

function severityEmoji(severity: 'LOW' | 'MEDIUM' | 'HIGH'): string {
  if (severity === 'HIGH') return '🔴';
  if (severity === 'MEDIUM') return '🟡';
  return '🟢';
}

export function buildVisualReviewPayload(summary: VisualRouteSummary): Array<{ type: 'text'; text: string } | { type: 'image_url'; image_url: { url: string } }> {
  const beforePath = summary.beforePath;
  const afterPath = summary.afterPath;
  const diffPath = summary.diffPath;

  // 1. Grab the DOM diff for ground truth
  const routeDomDir = path.join(DOM_REVIEW_DIR, summary.slug);
  const domDiffCandidates = [
    path.join(routeDomDir, `diff${summary.suffix || ''}.txt`),
    path.join(routeDomDir, 'diff.txt'),
    path.join(DOM_REVIEW_DIR, summary.slug.split('-')[0] ?? summary.slug, `diff${summary.suffix || ''}.txt`),
    path.join(DOM_REVIEW_DIR, summary.slug.split('-')[0] ?? summary.slug, 'diff.txt')
  ];
  const domDiffPath = domDiffCandidates.find(p => fs.existsSync(p));
  let domDiffContext = 'No DOM diff available.';
  if (domDiffPath && fs.existsSync(domDiffPath)) {
    const diffContent = fs.readFileSync(domDiffPath, 'utf8');
    domDiffContext = diffContent.length > 3000
      ? diffContent.slice(0, 3000) + '\n...[TRUNCATED]'
      : diffContent;
  }

  // 2. Grab the DOM structure diff
  const structureDiffCandidates = [
    path.join(routeDomDir, `structure-diff${summary.suffix || ''}.txt`),
    path.join(routeDomDir, 'structure-diff.txt'),
    path.join(DOM_REVIEW_DIR, summary.slug.split('-')[0] ?? summary.slug, `structure-diff${summary.suffix || ''}.txt`),
    path.join(DOM_REVIEW_DIR, summary.slug.split('-')[0] ?? summary.slug, 'structure-diff.txt')
  ];
  const structureDiffPath = structureDiffCandidates.find(p => fs.existsSync(p));
  let structureDiffContext = 'No DOM structure diff available.';
  if (structureDiffPath && fs.existsSync(structureDiffPath)) {
    const diffContent = fs.readFileSync(structureDiffPath, 'utf8');
    structureDiffContext = diffContent.length > 2000
      ? diffContent.slice(0, 2000) + '\n...[TRUNCATED]'
      : diffContent;
  }

  // 3. Build the payload
  const baseContent: Array<{ type: 'text'; text: string } | { type: 'image_url'; image_url: { url: string } }> = [
    { type: 'text', text: REVIEW_PROMPT },
    { type: 'text', text: `Route: ${summary.route} | Pixel difference: ${summary.differencePercent.toFixed(2)}% | Severity: ${summary.severity}` },
  ];

  if (summary.validation && !summary.validation.passed) {
    baseContent.push({
      type: 'text',
      text: `AUTOMATED LAYOUT FAILURE: ${summary.validation.reason}`
    });
  }

  if (summary.metrics) {
    baseContent.push({
      type: 'text',
      text: `LAYOUT METRICS:
Base: Width=${summary.metrics.before.scrollWidth}px, Main=${summary.metrics.before.mainWidth}px, Height=${summary.metrics.before.scrollHeight}px
PR: Width=${summary.metrics.after.scrollWidth}px, Main=${summary.metrics.after.mainWidth}px, Height=${summary.metrics.after.scrollHeight}px
Viewport: ${summary.metrics.after.viewportWidth}px`
    });
  }

  baseContent.push(
    { type: 'text', text: `DOM STRUCTURE DIFF:\n\n${structureDiffContext}` },
    { type: 'text', text: `DOM TEXT DIFF:\n\n${domDiffContext}` },
    { type: 'text', text: 'BEFORE' },
    { type: 'image_url', image_url: { url: `data:image/png;base64,${imageToBase64(beforePath)}` } },
    { type: 'text', text: 'AFTER' },
    { type: 'image_url', image_url: { url: `data:image/png;base64,${imageToBase64(afterPath)}` } },
  );

  if (diffPath && fs.existsSync(diffPath)) {
    baseContent.push(
      { type: 'text', text: 'VISUAL DIFF' },
      { type: 'image_url', image_url: { url: `data:image/png;base64,${imageToBase64(diffPath)}` } }
    );
  }

  return baseContent;
}

export function enrichVisualReviewPayload(
  baseContent: Array<{ type: 'text'; text: string } | { type: 'image_url'; image_url: { url: string } }>,
  summary: VisualRouteSummary
): Array<{ type: 'text'; text: string } | { type: 'image_url'; image_url: { url: string } }> {
  if (summary.previousFindings && summary.previousFindings.length > 0) {
    const findingsStr = summary.previousFindings
      .map(f => {
        let line = `- [${f.id}] ${f.issue} (Status: ${f.status})`;
        if (f.fixSummary) {
          line += `\n   → ${f.fixSummary}`;
        }
        return line;
      })
      .join('\n');

    baseContent.push({
      type: 'text',
      text: `PREVIOUS REVIEW ROUND FINDINGS FOR THIS ROUTE:\n${findingsStr}\n\nYour job:\n- Confirm THIS issue is resolved before raising anything new.\n- Only raise a NEW issue if it is unrelated to anything already addressed, or if the fix for a previous issue introduced a new problem.\n- Do not re-open a resolved issue under a different framing.`
    });
  }

  baseContent.push({
    type: 'text',
    text: `You MUST also provide a structured JSON summary of the findings (both old and new) for this route at the end of your response, inside a <findings> tag:\n<findings>\n{\n  "findings": [\n    {\n      "id": "finding-1",\n      "route": "${summary.route}",\n      "issue": "Brief description of the issue",\n      "status": "resolved",\n      "fixSummary": "Brief summary of how it was addressed"\n    }\n  ]\n}\n</findings>`
  });

  return baseContent;
}

export function generateMarkdownReport(
  reviews: RouteReview[],
  botName: string,
  reportTitle: string,
  botTagline: string,
  iteration?: number
): string {
  const highCount = reviews.filter(r => r.severity === 'HIGH').length;
  const medCount = reviews.filter(r => r.severity === 'MEDIUM').length;
  const lowCount = reviews.filter(r => r.severity === 'LOW').length;

  const totalCost = reviews.reduce((acc, r) => acc + r.cost, 0);
  const totalTokens = reviews.reduce((acc, r) => acc + r.tokens, 0);

  const prNumber = process.env.PR_NUMBER;
  const prLink = prNumber ? `[PR #${prNumber}](https://github.com/${process.env.GITHUB_REPOSITORY}/pull/${prNumber})` : 'this PR';

  const sections = reviews.map(r => `
### ${severityEmoji(r.severity)} \`${r.route}\` ${r.role ? `(${r.role})` : ''}

**Pixel diff:** ${r.differencePercent.toFixed(2)}%

${r.feedback}
`).join('\n---\n');

  let costLine = '';
  if (totalCost > 0) {
    costLine = `**Cost:** ~$${totalCost.toFixed(5)} (${totalTokens} tokens)\n`;
  }

  const modelLine = reviews[0]?.modelName ? `**Model:** ${reviews[0].modelName}\n` : '';
  const iterationLine = iteration ? `**Review Iteration:** #${iteration} of ${MAX_REVIEWS_PER_PR}\n` : '';

  return `## ${reportTitle}

> ${botTagline}

${iterationLine}**Summary:** 🔴 ${highCount} high · 🟡 ${medCount} medium · 🟢 ${lowCount} low
**Reviewing:** ${prLink}
${costLine}${modelLine}${sections}

---
*Generated by ${botName} — [Blast-Radius Analyzer](https://boomtick.blog/research)*
`;
}

interface GitHubItem {
  body?: string;
  user?: { type: string };
  submitted_at?: string;
  created_at?: string;
  updated_at?: string;
}

async function fetchPaginatedGitHubItems(
  url: string,
  token: string
): Promise<GitHubItem[]> {
  const items: GitHubItem[] = [];
  let currentUrl: string | null = `${url}${url.includes('?') ? '&' : '?'}per_page=100`;

  while (currentUrl) {
    const response: Response = await fetch(currentUrl, {
      headers: { Authorization: `Bearer ${token}`, Accept: 'application/vnd.github+json' },
    });

    if (!response.ok) break;

    const data = (await response.json()) as GitHubItem[];
    if (Array.isArray(data)) {
      items.push(...data);
    }

    const linkHeader = response.headers.get('Link');
    const nextMatch = linkHeader?.match(/<([^>]+)>;\s*rel="next"/);
    currentUrl = nextMatch ? nextMatch[1] : null;
  }

  return items;
}

export async function countExistingReviews(reportTitles: string[]): Promise<number> {
  const token = process.env.GITHUB_TOKEN;
  const repo = process.env.GITHUB_REPOSITORY;
  const prNumber = process.env.PR_NUMBER;

  if (!token || !repo || !prNumber) return 0;

  const commentsUrl = `https://api.github.com/repos/${repo}/issues/${prNumber}/comments`;
  const reviewsUrl = `https://api.github.com/repos/${repo}/pulls/${prNumber}/reviews`;

  const [comments, reviews] = await Promise.all([
    fetchPaginatedGitHubItems(commentsUrl, token),
    fetchPaginatedGitHubItems(reviewsUrl, token),
  ]);

  const allItems = [...comments, ...reviews];
  let totalReviews = 0;

  for (const title of reportTitles) {
    let maxTitleCount = 0;
    for (const item of allItems) {
      if (item.body && item.user?.type === 'Bot' && item.body.includes(`## ${title}`)) {
        const match = item.body.match(/<!-- ai-review-count: (\d+) -->/);
        const count = match ? parseInt(match[1], 10) : 1;
        if (count > maxTitleCount) {
          maxTitleCount = count;
        }
      }
    }
    totalReviews += maxTitleCount;
  }

  return totalReviews;
}

export async function getPreviousReviewState<T>(reportTitle: string): Promise<T | undefined> {
  const token = process.env.GITHUB_TOKEN;
  const repo = process.env.GITHUB_REPOSITORY;
  const prNumber = process.env.PR_NUMBER;

  if (!token || !repo || !prNumber) return undefined;

  const commentsUrl = `https://api.github.com/repos/${repo}/issues/${prNumber}/comments`;
  const reviewsUrl = `https://api.github.com/repos/${repo}/pulls/${prNumber}/reviews`;

  const [comments, reviews] = await Promise.all([
    fetchPaginatedGitHubItems(commentsUrl, token),
    fetchPaginatedGitHubItems(reviewsUrl, token),
  ]);

  const allItems = [...comments, ...reviews];

  const getItemTimestamp = (item: GitHubItem): number => {
    const ts = item.submitted_at || item.created_at || item.updated_at;
    return ts ? new Date(ts).getTime() : 0;
  };

  const matchingItems = allItems
    .filter(item => item.body && item.user?.type === 'Bot' && item.body.includes(`## ${reportTitle}`))
    .sort((a, b) => getItemTimestamp(b) - getItemTimestamp(a));

  if (matchingItems.length === 0) return undefined;

  for (const item of matchingItems) {
    const stateMatch = item.body!.match(/<!-- ai-review-state: (.*?) -->/);
    if (stateMatch) {
      try {
        const base64 = stateMatch[1];
        return JSON.parse(Buffer.from(base64, 'base64').toString('utf-8')) as T;
      } catch (e) {
        console.warn('Failed to parse previous review state:', e);
      }
    }
  }

  return undefined;
}

export interface ReviewInlineComment {
  path: string;
  line: number;
  start_line?: number;
  start_side?: 'RIGHT' | 'LEFT';
  side?: 'RIGHT' | 'LEFT';
  body: string;
}

export function formatAsGitHubSuggestion(code: string): string {
  const trimmed = code.trim();
  if (!trimmed) return '';

  if (trimmed.startsWith('```suggestion')) {
    return trimmed.endsWith('```') ? trimmed : `${trimmed}\n\`\`\``;
  }

  if (/^```[a-zA-Z0-9_-]*\n/.test(trimmed) && trimmed.endsWith('```')) {
    const lines = trimmed.split('\n');
    const innerCode = lines.slice(1, -1).join('\n');
    return `\`\`\`suggestion\n${innerCode}\n\`\`\``;
  }

  return `\`\`\`suggestion\n${trimmed}\n\`\`\``;
}

/**
 * Formats a finding's suggested fix or code snippet into GitHub suggestion markdown.
 */
function formatFindingSuggestion(suggestion?: unknown, fixSummary?: unknown): string {
  if (typeof suggestion === 'string' && suggestion.trim()) {
    return `\n\n${formatAsGitHubSuggestion(suggestion)}`;
  }

  if (typeof fixSummary === 'string' && fixSummary.trim()) {
    const trimmedFix = fixSummary.trim();
    if (trimmedFix.includes('```suggestion') || /^```[a-zA-Z0-9_-]*\n/.test(trimmedFix)) {
      return `\n\n${formatAsGitHubSuggestion(trimmedFix)}`;
    }
    return `\n\n**Suggested Fix:** ${trimmedFix}`;
  }

  return '';
}

/**
 * Builds the markdown comment body for an inline review finding.
 */
function formatFindingCommentBody(finding: Record<string, any>): string {
  let commentBody = finding.issue ? `**[${finding.severity || 'Finding'}]** ${finding.issue}` : '';

  if (finding.counterexample) {
    commentBody += `\n\n*Why it fails:* ${finding.counterexample}`;
  }

  commentBody += formatFindingSuggestion(finding.suggestion, finding.fixSummary);
  return commentBody.trim();
}

/**
 * Converts a single raw finding object into a GitHub inline review comment.
 * Returns null if the finding is invalid, not open, or lacks required file/line metadata.
 */
function createReviewCommentFromFinding(f: unknown): ReviewInlineComment | null {
  if (!f || typeof f !== 'object') return null;
  const finding = f as Record<string, any>;

  if (finding.status && finding.status !== 'open') return null;

  const filePath = finding.file || finding.path;
  const lineNum = finding.line || finding.endLine;

  if (!filePath || typeof filePath !== 'string' || !lineNum || typeof lineNum !== 'number') {
    return null;
  }

  const comment: ReviewInlineComment = {
    path: filePath,
    line: lineNum,
    side: 'RIGHT',
    body: formatFindingCommentBody(finding),
  };

  if (finding.startLine && typeof finding.startLine === 'number' && finding.startLine < lineNum) {
    comment.start_line = finding.startLine;
    comment.start_side = 'RIGHT';
  }

  return comment;
}

export function buildReviewComments(state: unknown): ReviewInlineComment[] {
  if (!state || typeof state !== 'object') return [];
  const findings = (state as { findings?: any[] }).findings;
  if (!Array.isArray(findings)) return [];

  const comments: ReviewInlineComment[] = [];

  for (const f of findings) {
    const comment = createReviewCommentFromFinding(f);
    if (comment) {
      comments.push(comment);
    }
  }

  return comments;
}

async function _postPRReview(
  token: string,
  repo: string,
  prNumber: string,
  body: string,
  reportTitle: string,
  stateTag: string,
  verdict: 'pass' | 'fail' | 'warn',
  state?: unknown
): Promise<void> {
  const reviewUrl = `https://api.github.com/repos/${repo}/pulls/${prNumber}/reviews`;
  let event = 'COMMENT';
  if (verdict === 'pass') event = 'APPROVE';
  else if (verdict === 'fail') event = 'REQUEST_CHANGES';

  // 1. Fetch existing reviews to see if we can just update the body
  let fetchReviewsUrl: string | null = `${reviewUrl}?per_page=100`;
  let existingReview: { id: number; body: string; state: string; user: { type: string } } | undefined;

  while (fetchReviewsUrl) {
    const getReviewsResponse: Response = await fetch(fetchReviewsUrl, {
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: 'application/vnd.github+json',
      },
    });

    if (!getReviewsResponse.ok) break;

    const reviews = (await getReviewsResponse.json()) as Array<{
      id: number;
      body: string;
      state: string;
      user: { type: string };
    }>;

    existingReview = reviews.find(
      r => r.user && r.user.type === 'Bot' && r.body && r.body.includes(`## ${reportTitle}`)
    );

    if (existingReview) break;

    const linkHeader = getReviewsResponse.headers.get('Link');
    const nextMatch = linkHeader?.match(/<([^>]+)>;\s*rel="next"/);
    fetchReviewsUrl = nextMatch ? nextMatch[1] : null;
  }

  let reviewBody = `${stateTag}${body}`;
  if (existingReview) {
    const match = existingReview.body.match(/<!-- ai-review-count: (\d+) -->/);
    const currentCount = match ? parseInt(match[1], 10) : 1;
    const newCount = currentCount + 1;
    reviewBody = `<!-- ai-review-count: ${newCount} -->\n${reviewBody}`;

    // Update the body of the existing review
    const updateUrl = `https://api.github.com/repos/${repo}/pulls/${prNumber}/reviews/${existingReview.id}`;
    const updateResponse = await fetch(updateUrl, {
      method: 'PUT',
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: 'application/vnd.github+json',
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ body: reviewBody }),
    });

    if (!updateResponse.ok) {
      console.warn(`⚠️  Failed to update existing PR review body: ${await updateResponse.text()}`);
    } else {
      console.log(`✅ Updated existing PR review body`);
    }

    const currentState = existingReview.state.toUpperCase();
    const desiredState =
      event === 'APPROVE' ? 'APPROVED' : event === 'REQUEST_CHANGES' ? 'CHANGES_REQUESTED' : 'COMMENTED';

    if (currentState === desiredState || event === 'COMMENT') {
      return;
    }

    reviewBody = `Status updated to ${desiredState}. See the updated review comment above for details.`;
  } else {
    reviewBody = `<!-- ai-review-count: 1 -->\n${reviewBody}`;
  }

  const inlineComments = buildReviewComments(state);

  const submitReview = async (submitEvent: string) => {
    const payload: Record<string, any> = { body: reviewBody, event: submitEvent };
    if (inlineComments.length > 0 && !existingReview) {
      payload.comments = inlineComments;
    }

    const response = await fetch(reviewUrl, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: 'application/vnd.github+json',
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(payload),
    });

    if (!response.ok) {
      const text = await response.text();
      if (response.status === 422 && text.includes('Can not approve your own pull request')) {
        console.warn('⚠️  Cannot approve own PR. Retrying as COMMENT...');
        const retryPayload = { ...payload, event: 'COMMENT' };
        return await fetch(reviewUrl, {
          method: 'POST',
          headers: {
            Authorization: `Bearer ${token}`,
            Accept: 'application/vnd.github+json',
            'Content-Type': 'application/json',
          },
          body: JSON.stringify(retryPayload),
        });
      }
      if (response.status === 422 && payload.comments && payload.comments.length > 0) {
        console.warn('⚠️ Failed to post inline review comments. Retrying review without inline comments...');
        const retryPayload = { ...payload };
        delete retryPayload.comments;
        return await fetch(reviewUrl, {
          method: 'POST',
          headers: {
            Authorization: `Bearer ${token}`,
            Accept: 'application/vnd.github+json',
            'Content-Type': 'application/json',
          },
          body: JSON.stringify(retryPayload),
        });
      }
      throw new Error(`GitHub API error ${response.status}: ${text}`);
    }
    return response;
  };

  const response = await submitReview(event);
  if (!response.ok) {
    throw new Error(`GitHub API error ${response.status}: ${await response.text()}`);
  }

  console.log(`✅ Posted PR review state change (${event})`);
}

async function _postPRIssueComment(
  token: string,
  repo: string,
  prNumber: string,
  body: string,
  reportTitle: string,
  stateTag: string
): Promise<void> {
  const url = `https://api.github.com/repos/${repo}/issues/${prNumber}/comments`;

  let fetchUrl: string | null = `${url}?per_page=100`;
  let existingComment: { id: number; body: string; user: { type: string } } | undefined;

  while (fetchUrl) {
    const getCommentsResponse: Response = await fetch(fetchUrl, {
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: 'application/vnd.github+json',
      },
    });

    if (!getCommentsResponse.ok) break;

    const comments = (await getCommentsResponse.json()) as Array<{
      id: number;
      body: string;
      user: { type: string };
    }>;
    existingComment = comments.find(c => c.user.type === 'Bot' && c.body.includes(`## ${reportTitle}`));

    if (existingComment) break;

    const linkHeader = getCommentsResponse.headers.get('Link');
    const nextMatch = linkHeader?.match(/<([^>]+)>;\s*rel="next"/);
    fetchUrl = nextMatch ? nextMatch[1] : null;
  }

  if (existingComment) {
    const match = existingComment.body.match(/<!-- ai-review-count: (\d+) -->/);
    const currentCount = match ? parseInt(match[1], 10) : 1;
    const newCount = currentCount + 1;
    const updatedBody = `<!-- ai-review-count: ${newCount} -->\n${stateTag}${body}`;

    const updateUrl = `https://api.github.com/repos/${repo}/issues/comments/${existingComment.id}`;
    const updateResponse = await fetch(updateUrl, {
      method: 'PATCH',
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: 'application/vnd.github+json',
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ body: updatedBody }),
    });

    if (!updateResponse.ok) {
      const text = await updateResponse.text();
      throw new Error(`GitHub API error ${updateResponse.status}: ${text}`);
    }

    console.log('✅ Updated existing PR comment');
    return;
  }

  const newBody = `<!-- ai-review-count: 1 -->\n${stateTag}${body}`;

  const response = await fetch(url, {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: 'application/vnd.github+json',
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ body: newBody }),
  });

  if (!response.ok) {
    const text = await response.text();
    throw new Error(`GitHub API error ${response.status}: ${text}`);
  }

  console.log('✅ Posted PR comment');
}

export const SKIPPED_REVIEW_TITLE = 'AI review skipped: budget exhausted';

async function reviewEvent() {
  const { GITHUB_TOKEN: token, GITHUB_REPOSITORY: repo, PR_NUMBER: number, GITHUB_EVENT_PATH: eventPath } = process.env;
  if (!token || !repo || !number || !eventPath) return;
  const event = JSON.parse(await fs.promises.readFile(eventPath, 'utf8'));
  if (!event.pull_request) return;
  const head = event.pull_request?.head?.sha;
  if (String(event.pull_request?.number) !== number || !/^[a-f0-9]{40}$/.test(head)) {
    throw new Error('Cannot publish a skipped AI review without the event PR head');
  }
  const api = `https://api.github.com/repos/${repo}`;
  const headers = {
    Authorization: `Bearer ${token}`,
    Accept: 'application/vnd.github+json',
    'Content-Type': 'application/json',
  };
  return { api, headers, head, number };
}

export async function publishSkippedReview(reason: string): Promise<void> {
  const context = await reviewEvent();
  if (!context) return;
  const { api, headers, head, number } = context;
  const existing = await fetch(`${api}/labels/unreviewed`, { headers });
  if (existing.status === 404) {
    const created = await fetch(`${api}/labels`, {
      method: 'POST', headers,
      body: JSON.stringify({ name: 'unreviewed', color: 'fbca04' }),
    });
    if (!created.ok && created.status !== 422) {
      throw new Error(`Could not create the unreviewed label (HTTP ${created.status})`);
    }
  } else if (!existing.ok) {
    throw new Error(`Could not read the unreviewed label (HTTP ${existing.status})`);
  }
  const label = await fetch(`${api}/issues/${number}/labels`, {
    method: 'POST', headers, body: JSON.stringify({ labels: ['unreviewed'] }),
  });
  if (!label.ok || !(await label.json()).some((item: { name: string }) => item.name === 'unreviewed')) {
    throw new Error(`GitHub did not apply the unreviewed label (HTTP ${label.status})`);
  }
  const check = await fetch(`${api}/check-runs`, {
    method: 'POST', headers, body: JSON.stringify({
      name: 'AI review coverage',
      head_sha: head,
      status: 'completed',
      conclusion: 'neutral',
      output: { title: SKIPPED_REVIEW_TITLE, summary: `No complete review ran: ${reason}` },
    }),
  });
  if (!check.ok) throw new Error(`Could not publish skipped AI review (HTTP ${check.status})`);
}

export async function clearReviewHold(): Promise<void> {
  const context = await reviewEvent();
  if (!context) return;
  const { api, headers, head, number } = context;
  const pr = await fetch(`${api}/pulls/${number}`, { headers });
  if (!pr.ok) throw new Error(`Could not verify review head (HTTP ${pr.status})`);
  const current = await pr.json();
  if (current.head.sha !== head || !current.labels.some((label: { name: string }) => label.name === 'unreviewed')) return;
  const removal = await fetch(`${api}/issues/${number}/labels/unreviewed`, { method: 'DELETE', headers });
  if (!removal.ok && removal.status !== 404) {
    throw new Error(`Could not clear the unreviewed label (HTTP ${removal.status})`);
  }
}

export async function postPRComment(
  body: string,
  reportTitle: string,
  state?: unknown,
  verdict?: 'pass' | 'fail' | 'warn'
): Promise<void> {
  const token = process.env.GITHUB_TOKEN;
  const repo = process.env.GITHUB_REPOSITORY;
  const prNumber = process.env.PR_NUMBER;

  if (!token || !repo || !prNumber) {
    console.warn('⚠️  Skipping PR comment — GITHUB_TOKEN, GITHUB_REPOSITORY, or PR_NUMBER not set.');
    return;
  }

  let stateTag = '';
  if (state) {
    try {
      stateTag = `<!-- ai-review-state: ${Buffer.from(JSON.stringify(state)).toString('base64')} -->\n`;
    } catch (e) {
      console.warn('Failed to serialize review state:', e);
      stateTag = '';
    }
  }

  if (verdict) {
    return _postPRReview(token, repo, prNumber, body, reportTitle, stateTag, verdict, state);
  }

  return _postPRIssueComment(token, repo, prNumber, body, reportTitle, stateTag);
}
