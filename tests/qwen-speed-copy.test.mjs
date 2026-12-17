import assert from 'node:assert/strict';
import test from 'node:test';
import { translations } from '../app/frontend/src/i18n/translations.js';

test('Qwen distinguishes fixed synthesis speed from adaptive dialogue pacing', () => {
  assert.equal(translations.en.qwenFixedSpeed,
    'Qwen generates speech at 1.00x speed. Dubbing adapts to the dialogue, with local boosts up to 0.10x and a maximum speed of 1.60x.');
  assert.match(translations.zh.qwenFixedSpeed, /1\.00x.*0\.10x.*1\.60x/);
});
