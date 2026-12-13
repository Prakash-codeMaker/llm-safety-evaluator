export const ISSUE_KEY_PATTERN = /^[A-Z][A-Z0-9_]{0,39}-[1-9][0-9]*$/;

export function isValidIssueKey(value) {
  return ISSUE_KEY_PATTERN.test(String(value || '').trim());
}

/**
 * Resolve an issue key from an explicitly supplied value or Atlassian context.
 * Explicit payload fields are untrusted identifiers and are validated before
 * they are ever interpolated into a Jira route.
 */
export function resolveIssueKey(payload = {}, context = {}) {
  const candidates = [
    payload.issueKey,
    payload.key,
    payload.context?.jira?.issueKey,
    context.extension?.issue?.key,
    context.extension?.issueKey,
    context.jira?.issueKey,
  ];

  const jiraUrl = payload.context?.jira?.url || context.extension?.jira?.url;
  if (jiraUrl) {
    const match = String(jiraUrl).match(/\/browse\/([A-Z][A-Z0-9_]+-[0-9]+)/);
    if (match) candidates.push(match[1]);
  }

  return candidates
    .map((value) => String(value || '').trim())
    .find((value) => isValidIssueKey(value)) || '';
}

export function adfToText(node) {
  if (node == null) return '';
  if (typeof node === 'string') return node;
  if (Array.isArray(node)) return node.map(adfToText).filter(Boolean).join(' ');
  if (typeof node !== 'object') return '';
  if (node.type === 'text') return String(node.text || '');
  if (node.type === 'hardBreak') return '\n';

  const childText = Array.isArray(node.content) ? node.content.map(adfToText).filter(Boolean) : [];
  if (['doc', 'blockquote', 'listItem', 'bulletList', 'orderedList', 'codeBlock'].includes(node.type)) {
    return childText.join('\n');
  }
  if (node.type === 'paragraph' || node.type === 'heading') return childText.join('');
  return childText.join(' ');
}
