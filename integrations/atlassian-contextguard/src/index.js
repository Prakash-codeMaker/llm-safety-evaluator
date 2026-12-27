import Resolver from '@forge/resolver';
import api, { route } from '@forge/api';
import { analyzeSegments, redactSensitiveText } from './risk-engine.js';
import { adfToText, isValidIssueKey, resolveIssueKey } from './issue-context.js';

const resolver = new Resolver();
async function fetchAndAnalyzeIssue(issueKey) {
  if (!isValidIssueKey(issueKey)) {
    throw new Error('A valid Jira issue key was not available. Open a Jira issue or provide a key such as ENG-123.');
  }

  // asUser keeps the review within the current user's Jira permissions.
  const jira = api.asUser();
  const response = await jira.requestJira(
    route`/rest/api/3/issue/${issueKey}?fields=summary,description,issuetype,status,priority`,
    { headers: { Accept: 'application/json' } },
  );

  if (!response.ok) {
    const detail = (await response.text()).slice(0, 300);
    if (response.status === 401 || response.status === 403) {
      throw new Error('Jira denied access to this issue. Check your account permissions and the app’s requested read:jira-work scope.');
    }
    if (response.status === 404) throw new Error(`Issue ${issueKey} was not found or is not visible to your account.`);
    throw new Error(`Jira returned HTTP ${response.status}: ${detail}`);
  }

  const data = await response.json();
  const fields = data.fields || {};
  const segments = [
    { source: 'Summary', text: String(fields.summary || '') },
    { source: 'Description', text: adfToText(fields.description) },
  ];

  // Fetch comments through the dedicated paginated endpoint. The embedded
  // issue.fields.comment object is only a page and is not guaranteed to hold the newest 100 comments.
  let recentComments = [];
  let commentsTotal = 0;
  let commentsWarning = '';
  try {
    const commentsResponse = await jira.requestJira(
      route`/rest/api/3/issue/${issueKey}/comment?orderBy=-created&maxResults=100`,
      { headers: { Accept: 'application/json' } },
    );
    if (commentsResponse.ok) {
      const commentsData = await commentsResponse.json();
      recentComments = Array.isArray(commentsData.comments) ? commentsData.comments.slice(0, 100) : [];
      commentsTotal = Number.isFinite(commentsData.total) ? commentsData.total : recentComments.length;
    } else {
      commentsWarning = `Comments could not be retrieved (HTTP ${commentsResponse.status}); only summary and description were scanned.`;
    }
  } catch {
    commentsWarning = 'Comments could not be retrieved; only summary and description were scanned.';
  }

  recentComments.forEach((comment, index) => {
    segments.push({
      source: `Recent comment ${index + 1}`,
      text: adfToText(comment.body),
    });
  });

  const analysis = analyzeSegments(segments);
  return {
    issueKey,
    issueId: data.id,
    summary: redactSensitiveText(fields.summary || '(No summary)'),
    issueType: fields.issuetype?.name || 'Unknown type',
    status: fields.status?.name || 'Unknown status',
    priority: fields.priority?.name || 'Unspecified',
    commentCountScanned: recentComments.length,
    commentCountReturned: commentsTotal,
    commentsWarning,
    ...analysis,
    reviewedAt: new Date().toISOString(),
  };
}

resolver.define('analyze-current-issue', async ({ payload, context }) => {
  const issueKey = resolveIssueKey(payload || {}, context || {});
  if (!issueKey) {
    throw new Error('No Jira issue context was supplied. Open the app from a Jira issue.');
  }
  return fetchAndAnalyzeIssue(issueKey);
});

export const handler = resolver.getDefinitions();

// Rovo action function. It is read-only: the function only fetches and analyses issue text.
export async function reviewIssueContext(payload = {}, context = {}) {
  const issueKey = resolveIssueKey(payload, context || {});
  if (!issueKey) {
    return {
      error: 'No valid Jira issue key was available. Run this action from a Jira issue or supply issueKey, for example ENG-123.',
    };
  }
  try {
    return await fetchAndAnalyzeIssue(issueKey);
  } catch (error) {
    return { issueKey, error: error instanceof Error ? error.message : 'Unexpected review error.' };
  }
}
