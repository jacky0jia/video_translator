import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

test('overlap-only summaries do not show a warning; repair undo remains available', () => {
  const source = readFileSync(new URL('../app/frontend/src/components/SubtitleTimingNotice.jsx', import.meta.url), 'utf8');
  assert.ok(!source.includes("t('timingRemaining')"));
  assert.ok(!source.includes('!summary.remaining_overlaps'));
  assert.ok(source.includes('onClick={undo}'));
});

test('unreliable semantic audit does not highlight subtitle rows', () => {
  const source = readFileSync(new URL('../app/frontend/src/components/VideoPreview.jsx', import.meta.url), 'utf8');
  assert.ok(source.includes('const reviewRows = new Set();'));
  assert.ok(!source.includes('reviewRows.size > 0 || activeReview.check_incomplete'));
});
