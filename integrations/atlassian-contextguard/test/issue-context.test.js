import test from 'node:test';
import assert from 'node:assert/strict';
import { adfToText, isValidIssueKey, resolveIssueKey } from '../src/issue-context.js';

test('resolves a validated explicit Jira key', () => {
  assert.equal(resolveIssueKey({ issueKey: 'ENG-123' }), 'ENG-123');
});

test('resolves issue key from Jira action context', () => {
  assert.equal(resolveIssueKey({ context: { jira: { issueKey: 'OPS-9' } } }), 'OPS-9');
});

test('extracts a Jira issue key from the current issue URL', () => {
  assert.equal(resolveIssueKey({ context: { jira: { url: 'https://example.atlassian.net/browse/APP-77' } } }), 'APP-77');
});

test('rejects invalid or untrusted issue key input', () => {
  assert.equal(resolveIssueKey({ issueKey: '../../rest/api/3/issue/APP-5' }), '');
  assert.equal(resolveIssueKey({ issueKey: 'APP-0' }), '');
});

test('converts Atlassian Document Format into readable text', () => {
  const adf = {
    type: 'doc',
    content: [
      { type: 'paragraph', content: [{ type: 'text', text: 'First line' }] },
      { type: 'paragraph', content: [{ type: 'text', text: 'Second line' }] },
    ],
  };
  assert.equal(adfToText(adf), 'First line\nSecond line');
});

test('validates Jira issue keys before constructing REST routes', () => {
  assert.equal(isValidIssueKey('ENG-123'), true);
  assert.equal(isValidIssueKey('bad/../../route'), false);
  assert.equal(isValidIssueKey('ENG-0'), false);
});
