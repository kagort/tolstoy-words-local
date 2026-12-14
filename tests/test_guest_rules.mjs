import test from 'node:test';
import assert from 'node:assert/strict';
import {countWords, dictionaryWords, validateText, validateDictionary} from '../app/static/guest-rules.mjs';

test('Russian words, punctuation, hyphens and apostrophes', () => {
  assert.equal(countWords('«Лес», река… кто-то l’homme 2026'), 5);
  assert.equal(countWords(' — , … '), 0);
});
test('10000 words are accepted per text; 10001 rejected', () => {
  assert.equal(validateText('слово '.repeat(10000), 4), '');
  assert.match(validateText('слово '.repeat(10001), 0), /10000/);
});
test('sixth text is rejected even when short', () => {
  assert.match(validateText('лес', 5), /5 текстов/);
  assert.notEqual(validateText('', 0), '');
});
test('dictionary limit counts unique individual words, not lines', () => {
  assert.deepEqual(dictionaryWords('Лес, лес\nрека; РЕКА'), ['лес', 'река']);
  const words = Array.from({length: 21}, (_, i) => 'слово' + i);
  assert.equal(validateDictionary(words.slice(0, 20).join('\n'), 4), '');
  assert.match(validateDictionary(words.join(' '), 0), /20/);
  assert.match(validateDictionary('лес', 5), /5 словарей/);
  assert.notEqual(validateDictionary('...', 0), '');
});
