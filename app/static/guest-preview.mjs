import {LIMITS, countWords, dictionaryWords, validateText, validateDictionary} from './guest-rules.mjs';

const $ = id => document.getElementById(id);
const texts = [], dictionaries = [];
let lastActivity = Date.now(), generation = 0, reading = false;
function message(text, error = false) {
  $('guest-message').textContent = text;
  $('guest-message').dataset.error = String(error);
}
function paint() {
  for (const [items, prefix, unit] of [[texts, 'text', 'слов'], [dictionaries, 'dict', 'слов']]) {
    $(prefix + '-count').textContent = `${items.length} / 5`;
    const list = $(prefix + '-list');
    list.replaceChildren();
    items.forEach((item, index) => {
      const li = document.createElement('li'), label = document.createElement('span'), detail = document.createElement('small'), remove = document.createElement('button');
      label.textContent = item.title;
      detail.textContent = `${item.count} ${unit}`;
      label.append(detail);
      remove.type = 'button'; remove.className = 'secondary'; remove.textContent = 'Удалить';
      remove.setAttribute('aria-label', `Удалить ${item.title}`);
      remove.addEventListener('click', () => { items.splice(index, 1); paint(); message(''); });
      li.append(label, remove); list.append(li);
    });
  }
}
function add(kind, title, body) {
  const isText = kind === 'text', items = isText ? texts : dictionaries;
  const error = (isText ? validateText : validateDictionary)(body, items.length);
  if (error) return error;
  items.push({title: title.trim() || `${isText ? 'Текст' : 'Словарь'} ${items.length + 1}`, body,
    count: isText ? countWords(body) : dictionaryWords(body).length});
  paint(); return '';
}
for (const kind of ['text', 'dict']) {
  $('add-' + kind).addEventListener('click', () => {
    const error = add(kind, $(kind + '-title').value, $(kind + '-body').value);
    message(error || 'Материал добавлен в макет. На сервер ничего не отправлено.', Boolean(error));
    if (!error) {
      $(kind + '-title').value = ''; $(kind + '-body').value = '';
      if (kind === 'text') $('draft-count').textContent = '0 / 5000 слов';
    }
  });
  $(kind + '-files').addEventListener('change', async event => {
    if (reading) { event.target.value = ''; message('Дождитесь чтения выбранных файлов.', true); return; }
    reading = true;
    const currentGeneration = generation, errors = [], files = [...event.target.files];
    event.target.value = '';
    try {
      for (const file of files) {
        if (currentGeneration !== generation) break;
        if (!/\.txt$/i.test(file.name)) { errors.push(`${file.name}: выберите файл TXT.`); continue; }
        if (file.size > LIMITS.fileBytes) { errors.push(`${file.name}: файл больше 5 МБ.`); continue; }
        try {
          const body = new TextDecoder('utf-8', {fatal: true}).decode(await file.arrayBuffer());
          if (currentGeneration !== generation) break;
          const error = add(kind, file.name, body);
          if (error) errors.push(`${file.name}: ${error}`);
        } catch { errors.push(`${file.name}: не удалось прочитать UTF-8. Сохраните файл в этой кодировке.`); }
      }
      if (currentGeneration === generation) message(errors.join('\n') || 'Файлы добавлены в макет. На сервер ничего не отправлено.', errors.length > 0);
    } finally { reading = false; }
  });
}
$('text-body').addEventListener('input', () => { $('draft-count').textContent = `${countWords($('text-body').value)} / 5000 слов`; });
$('validate-materials').addEventListener('click', () => {
  if (reading) return message('Дождитесь чтения выбранных файлов.', true);
  if (!texts.length) return message('Добавьте хотя бы один текст.', true);
  if (!$('guest-consent').checked) return message('Подтвердите, что ознакомились с условиями временного хранения.', true);
  message(`Материалы подходят: текстов — ${texts.length}, словарей — ${dictionaries.length}, стоп-слов — ${dictionaryWords($('stopwords').value).length}.\nЭто макет: анализ не запускался. Материалы остаются только в этой вкладке.`);
  $('guest-message').focus();
});
function clear(reason) {
  generation++; texts.length = 0; dictionaries.length = 0;
  $('guest-form').reset(); $('draft-count').textContent = '0 / 5000 слов';
  paint(); message(reason); lastActivity = Date.now();
}
$('clear-materials').addEventListener('click', () => clear('Материалы удалены из формы. Можно начать заново.'));
function checkExpiry() {
  if (Date.now() - lastActivity >= LIMITS.idleMs) clear('Прошло 30 минут бездействия. Материалы удалены из формы.');
}
for (const event of ['pointerdown', 'keydown', 'input', 'scroll']) {
  document.addEventListener(event, () => { checkExpiry(); lastActivity = Date.now(); }, {passive: true});
}
document.addEventListener('visibilitychange', checkExpiry);
window.addEventListener('pageshow', event => { if (event.persisted) clear('Материалы предыдущего просмотра удалены.'); });
setInterval(checkExpiry, 1000);
$('guest-form').reset();
paint();
