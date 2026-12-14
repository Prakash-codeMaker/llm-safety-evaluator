import React, { useCallback, useEffect, useState } from 'react';
import { invoke } from '@forge/bridge';
import ForgeReconciler, {
  Button,
  Heading,
  Inline,
  SectionMessage,
  Spinner,
  Stack,
  Text,
  useProductContext,
} from '@forge/react';

function riskAppearance(level) {
  if (level === 'High') return 'error';
  if (level === 'Elevated') return 'warning';
  if (level === 'Low signal') return 'information';
  return 'success';
}

function Finding({ finding }) {
  const appearance = finding.severity === 'critical' || finding.severity === 'high'
    ? 'error'
    : finding.severity === 'medium'
      ? 'warning'
      : 'information';

  return (
    <SectionMessage appearance={appearance} title={`${finding.severity.toUpperCase()} · ${finding.category} · ${finding.source}`}>
      <Stack space="space.100">
        <Text>{finding.description}</Text>
        <Text>{`Evidence: “${finding.evidence}”`}</Text>
        <Text>{`Suggested handling: ${finding.recommendation}`}</Text>
      </Stack>
    </SectionMessage>
  );
}

function App() {
  const productContext = useProductContext();
  const issueKey = productContext?.extension?.issue?.key || '';
  const [report, setReport] = useState(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);

  const refresh = useCallback(async () => {
    if (!issueKey) return;
    setLoading(true);
    setError('');
    try {
      const result = await invoke('analyze-current-issue', { issueKey });
      setReport(result);
    } catch (err) {
      setReport(null);
      setError(err instanceof Error ? err.message : 'Could not analyse this Jira issue.');
    } finally {
      setLoading(false);
    }
  }, [issueKey]);

  useEffect(() => {
    if (issueKey) {
      refresh();
    } else {
      setLoading(false);
      setError('Open a Jira issue to review its context.');
    }
  }, [refresh, issueKey]);

  return (
    <Stack space="space.200">
      <Stack space="space.050">
        <Heading size="large">ContextGuard</Heading>
        <Text>Evidence-first screening for prompt injection and unsafe instructions in Jira issue context.</Text>
      </Stack>

      <Inline space="space.100" alignBlock="center">
        <Button appearance="primary" onClick={refresh} isDisabled={loading}>
          {loading ? 'Reviewing…' : 'Refresh review'}
        </Button>
        {issueKey ? <Text>{issueKey}</Text> : <Text>No Jira issue selected</Text>}
      </Inline>

      {loading ? (
        <Inline space="space.100" alignBlock="center">
          <Spinner size="medium" />
          <Text>Reading the current issue using your Jira permissions…</Text>
        </Inline>
      ) : null}

      {error ? (
        <SectionMessage appearance="error" title="Review could not be completed">
          <Text>{error}</Text>
        </SectionMessage>
      ) : null}

      {report ? (
        <>
          <Stack space="space.050">
            <Heading size="medium">{report.summary}</Heading>
            <Text>{`${report.issueType} · ${report.status} · Priority: ${report.priority}`}</Text>
            <Heading size="xlarge">{`${report.riskScore}/100`}</Heading>
            <Text>{report.riskIndexLabel || 'Heuristic risk index, not a probability or a guarantee of safety.'}</Text>
            <SectionMessage appearance={riskAppearance(report.riskLevel)} title={report.riskLevel}>
              <Stack space="space.050">
                <Text>{`${report.findingCount ?? report.findings.length} displayed finding(s) · ${report.totalMatchCount ?? report.findings.length} matching indicator(s) · ${report.scannedFieldCount} text field(s).`}</Text>
                <Inline space="space.100" alignBlock="center">
                  <Text>{`Critical ${report.severityCounts?.critical ?? 0}`}</Text>
                  <Text>{`High ${report.severityCounts?.high ?? 0}`}</Text>
                  <Text>{`Medium ${report.severityCounts?.medium ?? 0}`}</Text>
                  <Text>{`Low ${report.severityCounts?.low ?? 0}`}</Text>
                </Inline>
                {report.findingsTruncated ? <Text>Evidence display is capped; additional matching occurrences were counted but not all excerpts are shown.</Text> : null}
              </Stack>
            </SectionMessage>
            {report.riskFactors?.length ? (
              <Stack space="space.050">
                <Heading size="medium">Why it was flagged</Heading>
                {report.riskFactors.map((factor) => (
                  <Text key={factor.ruleId}>{`${factor.category}: ${factor.occurrences} occurrence(s), ${factor.severity} severity.`}</Text>
                ))}
              </Stack>
            ) : null}
          </Stack>

          {report.findings.length ? (
            <Stack space="space.150">
              <Heading size="medium">Evidence</Heading>
              {report.findings.map((finding) => <Finding key={finding.id} finding={finding} />)}
            </Stack>
          ) : (
            <SectionMessage appearance="success" title="No configured indicators detected">
              <Text>No matching patterns were found in the text scanned. This is not proof that the issue or any downstream action is safe.</Text>
            </SectionMessage>
          )}

          <SectionMessage appearance="information" title="Coverage and limitations">
            <Stack space="space.050">
              <Text>{`Scanned summary, description and ${report.commentCountScanned} of ${report.commentCountReturned} available comments (most recent first, up to 100).`}</Text>
              <Text>{report.methodology}</Text>
              {report.coverage?.normalizedForMatching ? <Text>Selected Unicode normalization was applied before matching; inspect original Jira text when reviewing obfuscated content.</Text> : null}
              {report.coverage?.invisibleFormattingDetected ? <Text>Invisible Unicode formatting characters were detected.</Text> : null}
              {report.coverage?.truncated ? <Text>Input reached a scanning bound. Some text may not have been included.</Text> : null}
              {report.commentsWarning ? <Text>{report.commentsWarning}</Text> : null}
              {report.limitations.map((item) => <Text key={item}>{`• ${item}`}</Text>)}
            </Stack>
          </SectionMessage>
        </>
      ) : null}
    </Stack>
  );
}

ForgeReconciler.render(<App />);
