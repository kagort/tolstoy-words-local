import {LIMITS, countWords, dictionaryWords, validateText, validateDictionary} from './guest-rules.mjs';

const $ = id => document.getElementById(id);
const live = $('guest-preview').dataset.live === 'true';
const csrf = $('guest-preview').dataset.csrf;
const texts = [], dictionaries = [];
let lastActivity = Date.now(), generation = 0, reading = false;
let active = false, busy = false, submitting = false, polling = false, lastSent = 0;
let stopwordsEdited = false;
async function api(path, method = 'GET', body) {
  const response = await fetch('/guest/' + path, {method, cache: 'no-store',
    headers: {'Content-Type': 'application/json', 'X-Guest-CSRF': csrf},
    ...(body === undefined ? {} : {body: JSON.stringify(body)})});
  const data = await response.json();
  if (response.status === 410) {
    active = false; busy = false;
    clear('Гостевая сессия завершена. Материалы удалены. Можно начать заново.');
    $('guest-results').hidden = true;
  }
  if (data.guest_limit || (Array.isArray(data.detail) && data.detail.some(e => e.type === 'too_long' || e.type === 'string_too_long'))) {
    inviteGuest(data.guest_limit || 'Проверьте размер материалов и количество файлов.');
  }
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Не удалось выполнить запрос. Проверьте материалы и повторите действие.');
  return data;
}
function restore(data, preserveDrafts = true) {
  active = data.active; busy = Boolean(data.busy);
  if (!active) return;
  for (const [items, incoming] of [[texts, data.texts], [dictionaries, data.dictionaries]]) {
    const drafts = preserveDrafts ? items.filter(item => !item.id) : [];
    items.splice(0, items.length, ...incoming, ...drafts);
  }
  $('guest-results').hidden = false;
  $('guest-result-links').hidden = !data.ready;
  $('guest-jobs').textContent = data.jobs.length
    ? data.jobs.map(job => `${job.title}: ${job.status === 'error' ? job.message : (job.message || (job.status === 'queued' ? 'в очереди' : 'выполняется'))}`).join('\n')
    : (data.ready ? 'Анализ завершён. Откройте результаты.' : 'Добавьте материалы для анализа.');
  paint();
}
function message(text, error = false) {
  $('guest-message').textContent = text;
  $('guest-message').dataset.error = String(error);
}
function updateDraftCount() {
  $('draft-count').textContent = `${countWords($('text-body').value)} / ${LIMITS.words.toLocaleString('ru')} слов`;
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
      remove.disabled = live && (busy || submitting);
      remove.addEventListener('click', async () => {
        try {
          if (live && item.id) {
            restore(await api(`materials/${prefix === 'text' ? 'texts' : 'dictionaries'}/${item.id}`, 'DELETE'));
          } else { items.splice(index, 1); paint(); }
          message('');
        } catch (error) { message(error.message, true); }
      });
      li.append(label, remove); list.append(li);
    });
  }
}
function add(kind, title, body) {
  const isText = kind === 'text', items = isText ? texts : dictionaries;
  const error = (isText ? validateText : validateDictionary)(body, items.length);
  if (error) {
    if (items.length >= (isText ? LIMITS.texts : LIMITS.dictionaries) ||
        (isText ? countWords(body) > LIMITS.words : dictionaryWords(body).length > LIMITS.entries)) inviteGuest(error);
    return error;
  }
  const count = isText ? countWords(body) : dictionaryWords(body).length;
  if (isText && items.reduce((total, item) => total + item.count, count) > LIMITS.sessionWords) {
    inviteGuest(`За сессию можно добавить до ${LIMITS.sessionWords} слов.`);
    return `Суммарный объём текстов не должен превышать ${LIMITS.sessionWords} слов.`;
  }
  items.push({title: title.trim() || `${isText ? 'Текст' : 'Словарь'} ${items.length + 1}`, body, count});
  paint(); return '';
}
for (const kind of ['text', 'dict']) {
  $('add-' + kind).addEventListener('click', () => {
    const error = add(kind, $(kind + '-title').value, $(kind + '-body').value);
    message(error || (live ? 'Материал добавлен. Нажмите «Начать анализ», чтобы отправить его на сервер.' : 'Материал добавлен в макет. На сервер ничего не отправлено.'), Boolean(error));
    if (!error) {
      $(kind + '-title').value = ''; $(kind + '-body').value = '';
      if (kind === 'text') updateDraftCount();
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
        if (file.size > LIMITS.fileBytes) { inviteGuest('Размер файла ограничен 5 МБ.'); errors.push(`${file.name}: файл больше 5 МБ.`); continue; }
        try {
          const body = new TextDecoder('utf-8', {fatal: true}).decode(await file.arrayBuffer());
          if (currentGeneration !== generation) break;
          const error = add(kind, file.name, body);
          if (error) errors.push(`${file.name}: ${error}`);
        } catch { errors.push(`${file.name}: не удалось прочитать UTF-8. Сохраните файл в этой кодировке.`); }
      }
      if (currentGeneration === generation) message(errors.join('\n') || (live ? 'Файлы добавлены. Нажмите «Начать анализ».' : 'Файлы добавлены в макет. На сервер ничего не отправлено.'), errors.length > 0);
    } finally { reading = false; }
  });
}
$('text-body').addEventListener('input', updateDraftCount);
$('stopwords').addEventListener('input', () => { stopwordsEdited = true; });
$('validate-materials').addEventListener('click', async () => {
  if (reading) return message('Дождитесь чтения выбранных файлов.', true);
  if (!texts.length) return message('Добавьте хотя бы один текст.', true);
  if (!$('guest-consent').checked) return message('Подтвердите, что ознакомились с условиями временного хранения.', true);
  if (live) {
    if (busy || submitting) return message('Дождитесь завершения текущего анализа.', true);
    submitting = true;
    for (const input of $('guest-form').querySelectorAll('button,input,textarea')) input.disabled = true;
    try {
      if (!active) { await api('start', 'POST', {consent: true}); active = true; }
      const data = await api('materials', 'POST', {
        consent: true, texts: texts.filter(t => !t.id).map(({title, body}) => ({title, body})),
        dictionaries: dictionaries.filter(d => !d.id).map(({title, body}) => ({title, body})),
        ...(stopwordsEdited ? {stopwords: $('stopwords').value} : {}),
      });
      restore(data, false);
      stopwordsEdited = false;
      $('stopwords').value = data.stopwords;
      message('Материалы приняты. Результаты появятся после завершения анализа.');
    } catch (error) { message(error.message, true); }
    finally {
      submitting = false;
      for (const input of $('guest-form').querySelectorAll('button,input,textarea')) input.disabled = false;
      paint();
    }
    return;
  }
  message(`Материалы подходят: текстов — ${texts.length}, словарей — ${dictionaries.length}, стоп-слов — ${dictionaryWords($('stopwords').value).length}.\nЭто макет: анализ не запускался. Материалы остаются только в этой вкладке.`);
  $('guest-message').focus();
});
function clear(reason) {
  generation++; texts.length = 0; dictionaries.length = 0;
  stopwordsEdited = false;
  $('guest-form').reset(); updateDraftCount();
  paint(); message(reason); lastActivity = Date.now();
}
$('clear-materials').addEventListener('click', async () => {
  try {
    if (live && !confirmGuestExit()) return;
    if (live && active) await api('end', 'POST');
    active = false; busy = false;
    clear(live ? 'Сессия завершена. Материалы удаляются; доступ к ним закрыт. Можно начать заново.' : 'Материалы удалены из формы. Можно начать заново.');
    if (live) $('guest-results').hidden = true;
  } catch (error) { message(error.message, true); }
});
function checkExpiry() {
  if (live && active) return;
  if (Date.now() - lastActivity >= LIMITS.idleMs) clear('Прошло 30 минут бездействия. Материалы удалены из формы.');
}
for (const event of ['pointerdown', 'keydown', 'input', 'scroll']) {
  document.addEventListener(event, () => { checkExpiry(); lastActivity = Date.now(); }, {passive: true});
  if (live) document.addEventListener(event, () => {
    if (active && Date.now() - lastSent > 30000) {
      lastSent = Date.now(); api('activity', 'POST').catch(error => message(error.message, true));
    }
  }, {passive: true});
}
document.addEventListener('visibilitychange', checkExpiry);
window.addEventListener('pageshow', event => { if (event.persisted) { if (live) location.reload(); else clear('Материалы предыдущего просмотра удалены.'); } });
setInterval(checkExpiry, 1000);
$('guest-form').reset();
paint();
if (live) {
  $('validate-materials').disabled = true;
  try {
    const data = await api('status');
    restore(data);
    if (data.active) { $('stopwords').value = data.stopwords; $('guest-consent').checked = true; }
  } catch (error) { message(error.message, true); }
  finally { $('validate-materials').disabled = false; }
  setInterval(async () => {
    if (!active || submitting || polling) return;
    polling = true;
    const currentGeneration = generation;
    try {
      const data = await api('status');
      if (currentGeneration === generation && !submitting) restore(data);
    }
    catch (error) { message(error.message, true); }
    finally { polling = false; }
  }, 3000);
}
