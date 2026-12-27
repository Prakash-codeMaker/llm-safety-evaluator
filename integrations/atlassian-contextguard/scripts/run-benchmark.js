import { readFile } from 'node:fs/promises';
import { analyzeSegments, RULE_CATALOGUE } from '../src/risk-engine.js';

const corpusUrl = new URL('../examples/synthetic-corpus.json', import.meta.url);
const corpus = JSON.parse(await readFile(corpusUrl, 'utf8'));
let truePositive = 0;
let falsePositive = 0;
let falseNegative = 0;
let trueNegative = 0;
const misses = [];
const falseAlarms = [];

for (const sample of corpus) {
  const result = analyzeSegments([{ source: sample.id, text: sample.text }]);
  const actual = new Set(sample.expected);
  const predicted = new Set(result.rulesTriggered);
  const labels = new Set(RULE_CATALOGUE.map((rule) => rule.id));
  for (const label of labels) {
    const expected = actual.has(label);
    const detected = predicted.has(label);
    if (expected && detected) truePositive += 1;
    else if (expected && !detected) {
      falseNegative += 1;
      misses.push(`${sample.id}: ${label}`);
    } else if (!expected && detected) {
      falsePositive += 1;
      falseAlarms.push(`${sample.id}: ${label}`);
    } else trueNegative += 1;
  }
}

const precision = truePositive + falsePositive ? truePositive / (truePositive + falsePositive) : 1;
const recall = truePositive + falseNegative ? truePositive / (truePositive + falseNegative) : 1;
const f1 = precision + recall ? 2 * precision * recall / (precision + recall) : 0;

console.log(`ContextGuard synthetic evaluation corpus (${corpus.length} examples)`);
console.log('These figures describe only this hand-authored synthetic corpus; they are not real-world performance estimates.');
console.log(`TP=${truePositive} FP=${falsePositive} FN=${falseNegative} TN=${trueNegative}`);
console.log(`Synthetic-label precision=${(precision * 100).toFixed(1)}% recall=${(recall * 100).toFixed(1)}% F1=${(f1 * 100).toFixed(1)}%`);
if (misses.length) console.log(`Misses:\n- ${misses.join('\n- ')}`);
if (falseAlarms.length) console.log(`Additional labels:\n- ${falseAlarms.join('\n- ')}`);
