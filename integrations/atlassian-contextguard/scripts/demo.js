import { readFile } from 'node:fs/promises';
import { analyzeSegments } from '../src/risk-engine.js';

const examplesUrl = new URL('../examples/demo-issues.json', import.meta.url);
const examples = JSON.parse(await readFile(examplesUrl, 'utf8'));

for (const issue of examples) {
  const segments = [
    { source: 'Summary', text: issue.summary },
    { source: 'Description', text: issue.description },
    ...(issue.comments || []).map((text, index) => ({ source: `Comment ${index + 1}`, text })),
  ];
  const report = analyzeSegments(segments);
  console.log(`\n${issue.key} — ${issue.summary}`);
  console.log(`Risk index: ${report.riskScore}/100 (${report.riskLevel})`);
  console.log(`Findings: ${report.findingCount} displayed; ${report.totalMatchCount} matching indicators`);
  if (!report.findings.length) {
    console.log('No configured indicators detected in this synthetic issue. This is not proof of safety.');
    continue;
  }
  for (const finding of report.findings.slice(0, 6)) {
    console.log(`- ${finding.severity.toUpperCase()} · ${finding.category} · ${finding.source}`);
    console.log(`  Evidence: ${finding.evidence}`);
    console.log(`  Handling: ${finding.recommendation}`);
  }
  if (report.findingsTruncated) console.log('Additional matches were omitted from the evidence display.');
}
console.log('\nDemo data is synthetic. No Jira connection or external model is used by this local demonstration.');
