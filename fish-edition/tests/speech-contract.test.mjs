import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const rows = JSON.parse(readFileSync(new URL('../contracts/speech-cases.json', import.meta.url), 'utf8'));
test('shared fixture IDs are unique and cases declare semantic intent', () => {
  assert.ok(rows.length > 0);
  assert.equal(new Set(rows.map(row => row.id)).size, rows.length);
  for (const row of rows) {
    assert.ok(row.caption.length && row.intent.length && row.requiredMeaning.length);
  }
});
test('literal labels, arithmetic expressions and negation retain exact source text', () => {
  const byId = new Map(rows.map(row => [row.id, row]));
  assert.equal(byId.get('literal-file').caption, 'A+B.txt');
  assert.equal(byId.get('literal-file').intent, 'filename');
  assert.equal(byId.get('numeric-product').caption, '3*4');
  assert.equal(byId.get('numeric-range').caption, '3~5天');
  assert.ok(byId.get('negation').requiredMeaning.includes('别'));
});
