import assert from 'node:assert/strict';
import { test } from 'node:test';

import { auditActionLabel } from '../src/utils/displayLabels.ts';
import { formatDaysBeforeExpiryText, parseDaysBeforeExpiryText } from '../src/utils/reminderPolicyForm.ts';

test('auditActionLabel maps stale recognition timeout and falls back for unknown actions', () => {
  assert.equal(auditActionLabel('certificate_document.recognize.timeout'), '证书智能识别超时');
  assert.equal(auditActionLabel('unknown.custom.action'), 'unknown.custom.action');
  assert.equal(auditActionLabel(undefined), '-');
});

test('parseDaysBeforeExpiryText normalizes separators, deduplicates and sorts descending', () => {
  assert.deepEqual(parseDaysBeforeExpiryText('7， 30, 60 30'), [60, 30, 7]);
  assert.deepEqual(parseDaysBeforeExpiryText('0'), [0]);
});

test('parseDaysBeforeExpiryText fails closed on blank, negative or non-integer inputs', () => {
  for (const invalid of ['', '   ', '-1,30', '15.5', 'abc', '30,NaN']) {
    assert.throws(() => parseDaysBeforeExpiryText(invalid), /非负整数/);
  }
});

test('formatDaysBeforeExpiryText formats existing values and defaults when empty', () => {
  assert.equal(formatDaysBeforeExpiryText([90, 30]), '90,30');
  assert.equal(formatDaysBeforeExpiryText([]), '60,30,7');
  assert.equal(formatDaysBeforeExpiryText(undefined), '60,30,7');
});
