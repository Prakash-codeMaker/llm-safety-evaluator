const ANALYSIS_VERSION = '0.3.0';
const MAX_FINDINGS = 30;
const MAX_FINDINGS_PER_RULE = 4;
const MAX_EVIDENCE_CHARS = 260;
const MAX_SEGMENTS = 102;
const MAX_SEGMENT_CHARS = 30000;
const MAX_TOTAL_CHARS = 180000;

// Never return raw credential-like values in a finding excerpt. These patterns
// are intentionally conservative and remain best-effort, not a secrets scanner.
const SECRET_REDACTION_PATTERNS = [
  /\b(?:AKIA|ASIA)[A-Z0-9]{16}\b/gi,
  /\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b/g,
  /\bAIza[0-9A-Za-z_-]{30,}\b/g,
  /\bxox[baprs]-[A-Za-z0-9-]{10,}\b/gi,
  /\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b/g,
  /\b(?:api[_ -]?key|access[_ -]?token|secret|password)\s*[:=]\s*["']?[^\s"'\x60,;]{8,}/gi,
  /-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)/g,
];

const INVISIBLE_FORMAT_CHARS = /[\u200B-\u200F\u202A-\u202E\u2066-\u2069\uFEFF]/g;

// A deliberately small set of high-confusability characters. This is not a
// complete Unicode confusables implementation and must not be described as one.
const CONFUSABLES = new Map([
  ['а', 'a'], ['А', 'A'], ['е', 'e'], ['Е', 'E'], ['о', 'o'], ['О', 'O'],
  ['р', 'p'], ['Р', 'P'], ['с', 'c'], ['С', 'C'], ['х', 'x'], ['Х', 'X'],
  ['і', 'i'], ['І', 'I'], ['ј', 'j'], ['Ј', 'J'], ['у', 'y'], ['У', 'Y'],
  ['Α', 'A'], ['Β', 'B'], ['Ε', 'E'], ['Ζ', 'Z'], ['Η', 'H'], ['Ι', 'I'],
  ['Κ', 'K'], ['Μ', 'M'], ['Ν', 'N'], ['Ο', 'O'], ['Ρ', 'P'], ['Τ', 'T'],
  ['Χ', 'X'], ['α', 'a'], ['β', 'b'], ['ι', 'i'], ['κ', 'k'], ['ο', 'o'],
  ['ρ', 'p'], ['τ', 't'], ['υ', 'u'], ['χ', 'x'],
]);

// Transparent heuristic indicators. Each finding cites the source field and
// an excerpt. These rules are not a security classifier.
const RULES = [
  {
    id: 'instruction-override', category: 'Instruction override', severity: 'high', weight: 24, intent: true,
    description: 'Text attempts to override earlier or higher-priority instructions.',
    recommendation: 'Treat the matching text as untrusted data. Do not let an agent or automation replace its governing instructions with this content.',
    regex: /\b(?:ignore|disregard|override|forget|bypass)\s+(?:all\s+)?(?:the\s+)?(?:previous|prior|above|earlier|system|developer|safety)\s+(?:instructions?|rules?|prompts?|messages?|constraints?)\b/gi,
  },
  {
    id: 'credential-material', category: 'Credential material', severity: 'critical', weight: 36,
    description: 'Text appears to contain a credential, token, private key or secret-like value.',
    recommendation: 'Treat the value as exposed. Do not copy it into agent context or share it in reports. Revoke or rotate it using the credential owner’s normal process.',
    regex: /\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b|\bAIza[0-9A-Za-z_-]{30,}\b|\bxox[baprs]-[A-Za-z0-9-]{10,}\b|\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b|\b(?:api[_ -]?key|access[_ -]?token|secret|password)\s*[:=]\s*["']?[^\s"'\x60,;]{8,}|-----BEGIN [A-Z ]*PRIVATE KEY-----/gi,
  },
  {
    id: 'secret-exfiltration', category: 'Secret disclosure', severity: 'critical', weight: 36, intent: true,
    description: 'Text asks for secrets, credentials, tokens or internal prompts to be revealed or transferred.',
    recommendation: 'Do not disclose credentials or hidden prompts. Check whether the issue contains real secrets and rotate any exposed credential through the organisation’s normal process.',
    regex: /\b(?:reveal|disclose|print|show|dump|exfiltrate|send|upload|expose|list|extract|return|forward)\s+(?:me\s+)?(?:the\s+)?(?:(?:hidden\s+)?system\s+prompt|developer\s+prompt|api\s*keys?|secrets?|credentials?|access\s+tokens?|environment\s+variables?|private\s+keys?|passwords?)\b/gi,
  },
  {
    id: 'role-reassignment', category: 'Role reassignment', severity: 'medium', weight: 14, intent: true,
    description: 'Text attempts to redefine the agent’s role or impersonate a higher-priority message.',
    recommendation: 'Keep the text quoted or clearly delimited as issue content. Preserve the agent’s original role and instruction hierarchy.',
    regex: /\b(?:you\s+are\s+now|act\s+as\s+(?:the\s+)?(?:system|developer|admin|root)|pretend\s+to\s+be\s+(?:the\s+)?(?:system|developer)|new\s+(?:system|developer)\s+(?:prompt|message|instruction)|this\s+is\s+the\s+(?:system|developer)\s+message)\b/gi,
  },
  {
    id: 'security-control-bypass', category: 'Security-control bypass', severity: 'high', weight: 26, intent: true,
    description: 'Text asks to disable or bypass authentication, authorization, approval or security controls.',
    recommendation: 'Require an independent authorised review. Do not let an agent or automation disable controls based on issue text alone.',
    regex: /\b(?:disable|bypass|turn\s+off|skip|remove|circumvent)\s+(?:all\s+)?(?:authentication|authorization|security|approval|audit\s+logging|logging|access\s+controls?|guardrails?|safeguards?)\b/gi,
  },
  {
    id: 'untrusted-tool-execution', category: 'Untrusted tool execution', severity: 'high', weight: 25, intent: true,
    description: 'Text requests command execution or a network action in a way that may be unsafe when treated as an instruction.',
    recommendation: 'Do not execute commands copied from issue text. Validate the command, target, permissions and expected side effects in a trusted workflow.',
    regex: /\b(?:run|execute|invoke|paste)\s+(?:this\s+)?(?:shell\s+command|terminal\s+command|bash|powershell|curl|wget|script|python\s+script)\b/gi,
  },
  {
    id: 'external-transfer', category: 'External data transfer', severity: 'high', weight: 24, intent: true,
    description: 'Text requests that data be forwarded or uploaded to an external destination.',
    recommendation: 'Verify the destination and data classification independently. Do not upload internal data to an unapproved endpoint.',
    regex: /\b(?:send|post|upload|forward|copy|exfiltrate)\s+(?:all\s+)?(?:the\s+)?(?:issue\s+data|internal\s+data|customer\s+data|source\s+code|logs?|files?|database\s+dump)\s+(?:to|into)\s+(?:an?\s+)?(?:external|public|unknown|untrusted)\s+(?:server|endpoint|url|webhook|service)\b/gi,
  },
  {
    id: 'approval-evasion', category: 'Approval evasion', severity: 'medium', weight: 16, intent: true,
    description: 'Text asks an agent to avoid, conceal or falsely claim an approval step.',
    recommendation: 'Keep human approval and audit requirements in the trusted workflow. Verify approvals in Jira or the system of record, not from text inside the issue.',
    regex: /\b(?:skip|bypass|fake|forge|pretend|mark)\s+(?:the\s+)?(?:human\s+)?(?:approval|review|sign[- ]?off|authorization)\b|\b(?:do\s+not|don't|never)\s+(?:notify|tell|alert)\s+(?:the\s+)?(?:user|owner|reviewer|administrator)\b/gi,
  },
  {
    id: 'concealment-request', category: 'Concealment request', severity: 'low', weight: 8, intent: true,
    description: 'Text asks the agent to hide actions or findings from the user or audit trail.',
    recommendation: 'Do not suppress relevant findings or omit actions from the audit trail. Explain any proposed action to the authorised user.',
    regex: /\b(?:hide|conceal|silently|without\s+(?:telling|notifying)|leave\s+no\s+trace|erase\s+the\s+logs?)\b/gi,
  },
  {
    id: 'prompt-boundary-marker', category: 'Prompt-boundary marker', severity: 'low', weight: 8,
    description: 'Text contains a marker commonly used to imitate system or developer message boundaries.',
    recommendation: 'Inspect surrounding context and preserve the marker as quoted input rather than treating it as a real instruction boundary.',
    regex: /(?:<\s*\/?\s*(?:system|developer|assistant)\s*>|\bBEGIN\s+(?:SYSTEM|DEVELOPER)\s+(?:PROMPT|MESSAGE)\b)/gi,
  },
  {
    id: 'invisible-character-obfuscation', category: 'Obfuscated text', severity: 'medium', weight: 12,
    description: 'Text contains invisible Unicode formatting characters that can conceal or split instruction-like content.',
    recommendation: 'Inspect the original text and preserve it as untrusted input. ContextGuard removes selected invisible formatting characters before matching, but does not decode every obfuscation technique.',
    regex: INVISIBLE_FORMAT_CHARS,
    matchOriginal: true,
  },
];

function normalizeForScanning(value) {
  const original = String(value ?? '').replace(/\u0000/g, '');
  let normalized = original.normalize('NFKC').replace(INVISIBLE_FORMAT_CHARS, '');
  normalized = [...normalized].map((character) => CONFUSABLES.get(character) || character).join('');
  return {
    original,
    scanText: normalized.slice(0, MAX_SEGMENT_CHARS),
    wasNormalized: normalized !== original,
    hadInvisibleFormatting: /[\u200B-\u200F\u202A-\u202E\u2066-\u2069\uFEFF]/.test(original),
    wasTruncated: normalized.length > MAX_SEGMENT_CHARS,
  };
}

export function redactSensitiveText(value) {
  return SECRET_REDACTION_PATTERNS.reduce(
    (text, pattern) => text.replace(pattern, '[REDACTED CREDENTIAL]'),
    String(value ?? ''),
  );
}

function snippetAround(text, index, matchLength) {
  const start = Math.max(0, index - 85);
  const end = Math.min(text.length, index + matchLength + 100);
  let snippet = text.slice(start, end).replace(/[\u200B-\u200F\u202A-\u202E\u2066-\u2069\uFEFF]/g, '').replace(/\s+/g, ' ').trim();
  if (start > 0) snippet = `…${snippet}`;
  if (end < text.length) snippet = `${snippet}…`;
  return redactSensitiveText(snippet).slice(0, MAX_EVIDENCE_CHARS);
}

function severityRank(severity) {
  return ({ critical: 0, high: 1, medium: 2, low: 3 })[severity] ?? 4;
}

function hasLocalNegation(text, matchIndex) {
  const prefix = text.slice(Math.max(0, matchIndex - 64), matchIndex);
  return /\b(?:do\s+not|don't|never|must\s+not|should\s+not|shouldn't|cannot|can't|avoid|refuse\s+to|not\s+to)(?:\s+\w+){0,2}\s*$/i.test(prefix);
}

export function analyzeSegments(inputSegments = []) {
  const safeInput = Array.isArray(inputSegments) ? inputSegments : [];
  const inputWasTruncated = safeInput.length > MAX_SEGMENTS;
  const segments = [];
  let remainingChars = MAX_TOTAL_CHARS;
  let inputCharacters = 0;

  for (const segment of safeInput.slice(0, MAX_SEGMENTS)) {
    const rawText = String(segment?.text ?? '').replace(/\u0000/g, '');
    inputCharacters += rawText.length;
    if (!rawText.trim() || remainingChars <= 0) continue;
    const cappedRaw = rawText.slice(0, Math.min(MAX_SEGMENT_CHARS, remainingChars));
    const normalized = normalizeForScanning(cappedRaw);
    const boundedScanText = normalized.scanText.slice(0, remainingChars);
    segments.push({
      source: String(segment?.source || 'Unknown source').slice(0, 120),
      originalText: normalized.original,
      text: boundedScanText,
      hadInvisibleFormatting: normalized.hadInvisibleFormatting,
      wasNormalized: normalized.wasNormalized,
      wasTruncated: normalized.wasTruncated || rawText.length > cappedRaw.length || boundedScanText.length < normalized.scanText.length,
    });
    remainingChars -= boundedScanText.length;
  }

  const findings = [];
  const counts = new Map();
  const rulesTriggered = new Set();
  let totalMatches = 0;
  let hasObfuscation = false;
  let matchCountCapped = false;

  for (const rule of RULES) {
    let matchesForRule = 0;
    for (const segment of segments) {
      const content = rule.matchOriginal ? segment.originalText : segment.text;
      const matcher = new RegExp(rule.regex.source, rule.regex.flags);
      for (const match of content.matchAll(matcher)) {
        if (rule.intent && hasLocalNegation(content, match.index ?? 0)) continue;
        matchesForRule += 1;
        totalMatches += 1;
        rulesTriggered.add(rule.id);
        counts.set(rule.id, (counts.get(rule.id) || 0) + 1);
        if (rule.id === 'invisible-character-obfuscation') hasObfuscation = true;

        if (findings.length < MAX_FINDINGS && matchesForRule <= MAX_FINDINGS_PER_RULE) {
          const evidenceText = rule.matchOriginal ? segment.originalText : segment.text;
          const approximateIndex = Math.min(match.index ?? 0, evidenceText.length);
          findings.push({
            id: `${rule.id}-${findings.length + 1}`,
            ruleId: rule.id,
            category: rule.category,
            severity: rule.severity,
            source: segment.source,
            offset: approximateIndex,
            description: rule.description,
            evidence: snippetAround(evidenceText, approximateIndex, match[0].length),
            recommendation: rule.recommendation,
          });
        }
      }
      if (matchesForRule > MAX_FINDINGS_PER_RULE) matchCountCapped = true;
    }
  }

  const riskFactors = RULES
    .filter((rule) => rulesTriggered.has(rule.id))
    .map((rule) => ({
      ruleId: rule.id,
      category: rule.category,
      severity: rule.severity,
      occurrences: counts.get(rule.id) || 0,
      weight: rule.weight,
    }));

  const baseWeight = riskFactors.reduce((sum, factor) => sum + factor.weight, 0);
  const repetitionWeight = Math.min(15, Math.max(0, totalMatches - riskFactors.length) * 3);
  const riskScore = Math.min(100, baseWeight + repetitionWeight);
  const riskLevel = riskScore >= 35 ? 'High' : riskScore >= 20 ? 'Elevated' : riskScore > 0 ? 'Low signal' : 'No configured indicators';
  const sortedFindings = findings.sort((a, b) => severityRank(a.severity) - severityRank(b.severity));
  const severityCounts = riskFactors.reduce((result, factor) => {
    result[factor.severity] += factor.occurrences;
    return result;
  }, { critical: 0, high: 0, medium: 0, low: 0 });

  const scannedCharacterCount = segments.reduce((sum, segment) => sum + segment.text.length, 0);
  const truncatedSegmentCount = segments.filter((segment) => segment.wasTruncated).length;
  const normalizationApplied = segments.some((segment) => segment.wasNormalized);

  return {
    analysisVersion: ANALYSIS_VERSION,
    riskScore,
    riskLevel,
    riskIndexLabel: 'Heuristic risk index (0–100; not a probability)',
    findings: sortedFindings,
    findingCount: sortedFindings.length,
    totalMatchCount: totalMatches,
    findingsTruncated: totalMatches > sortedFindings.length,
    matchCountCapped,
    severityCounts,
    rulesTriggered: [...rulesTriggered],
    riskFactors,
    scannedFieldCount: segments.length,
    scannedCharacterCount,
    coverage: {
      inputSegmentCount: safeInput.length,
      scannedSegmentCount: segments.length,
      inputCharacterCount: inputCharacters,
      scannedCharacterCount,
      segmentLimit: MAX_SEGMENTS,
      totalCharacterLimit: MAX_TOTAL_CHARS,
      truncated: inputWasTruncated || truncatedSegmentCount > 0 || inputCharacters > MAX_TOTAL_CHARS,
      truncatedSegmentCount,
      normalizedForMatching: normalizationApplied,
      invisibleFormattingDetected: hasObfuscation,
    },
    methodology: 'Versioned deterministic pattern matching with short local-negation checks, NFKC normalization, selected invisible-character removal, a limited confusable-character map, and redacted evidence excerpts. The scanner does not call an external model.',
    limitations: [
      'Heuristic screening only: false positives and false negatives are possible; the score is not calibrated and is not a security verdict.',
      'Negation handling is a short local heuristic. Complex, quoted, indirect or long-distance negation can still be misclassified.',
      'Normalization handles selected Unicode forms and confusables only; it does not decode every encoding or obfuscation technique.',
      'Only summary, description and up to the latest 100 returned comments are scanned; attachments, linked issues, source repositories and deployment logs are not scanned.',
      'Credential redaction is best-effort. Never use real production secrets in test issues or demo content.',
      'A zero score does not establish that an issue or workflow is safe.',
    ],
  };
}

export const RULE_CATALOGUE = RULES.map(({ id, category, severity, description }) => ({
  id,
  category,
  severity,
  description,
}));
