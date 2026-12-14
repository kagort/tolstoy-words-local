// Rules for the client-side preview only. Server enforcement belongs to AUTH-001.
export const LIMITS = Object.freeze({texts: 5, words: 10000, sessionWords: 25000, dictionaries: 5, entries: 20, fileBytes: 5 * 1024 * 1024, idleMs: 30 * 60 * 1000});
export function countWords(text) {
  return (text.match(/[\p{L}\p{N}]+(?:[-’'][\p{L}\p{N}]+)*/gu) || []).length;
}
export function dictionaryWords(text) {
  return [...new Set((text.match(/[\p{L}\p{N}]+(?:[-’'][\p{L}\p{N}]+)*/gu) || []).map(w => w.toLocaleLowerCase('ru')))];
}
export function validateText(text, currentCount) {
  if (currentCount >= LIMITS.texts) return 'Можно добавить не больше 5 текстов. Сначала удалите один из добавленных.';
  const count = countWords(text);
  if (!count) return 'Текст пуст или не содержит слов.';
  if (count > LIMITS.words) return `В тексте ${count} слов. Допустимо не больше ${LIMITS.words} в каждом тексте.`;
  return '';
}
export function validateDictionary(text, currentCount) {
  if (currentCount >= LIMITS.dictionaries) return 'Можно добавить не больше 5 словарей.';
  const count = dictionaryWords(text).length;
  if (!count) return 'Добавьте хотя бы одно слово в словарь.';
  if (count > LIMITS.entries) return `В словаре ${count} уникальных слов. Допустимо не больше 20.`;
  return '';
}
