// Optional Windows/Edge browser check. Run against the isolated preview on port 8001.
// No npm dependencies; requires a recent Node.js with built-in WebSocket.
import {spawn} from 'node:child_process';
import {mkdtemp, readFile, writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import assert from 'node:assert/strict';

const directory = await mkdtemp(join(tmpdir(), 'quotverba-guest-browser-'));
const browser = spawn('C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', [
  '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
  '--remote-debugging-port=0', `--user-data-dir=${directory}`, 'about:blank',
], {windowsHide: true, stdio: 'ignore'});
let socket;
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
const errors = [], submissions = [];
try {
  let port;
  for (let i = 0; i < 100; i++) {
    try { port = (await readFile(join(directory, 'DevToolsActivePort'), 'utf8')).split('\n')[0]; break; }
    catch { await wait(100); }
  }
  assert.ok(port, 'Edge debugging port');
  const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: 'PUT'})).json();
  socket = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
  let id = 0;
  const pending = new Map();
  socket.onmessage = ({data}) => {
    const event = JSON.parse(data);
    if (event.id) {
      const entry = pending.get(event.id);
      if (!entry) return;
      pending.delete(event.id);
      clearTimeout(entry.timer);
      event.error ? entry.reject(new Error(JSON.stringify(event.error))) : entry.resolve(event.result);
    }
    if (event.method === 'Runtime.exceptionThrown') errors.push(event.params.exceptionDetails.text);
    if (event.method === 'Network.requestWillBeSent' && event.params.request.method === 'POST') submissions.push(event.params.request.url);
  };
  function send(method, params = {}) {
    return new Promise((resolve, reject) => {
      const messageId = ++id;
      const timer = setTimeout(() => { pending.delete(messageId); reject(new Error(`Timeout: ${method}`)); }, 10000);
      pending.set(messageId, {resolve, reject, timer});
      socket.send(JSON.stringify({id: messageId, method, params}));
    });
  }
  async function evaluate(expression) {
    const result = await send('Runtime.evaluate', {expression, returnByValue: true, awaitPromise: true});
    assert.ok(!result.exceptionDetails, JSON.stringify(result.exceptionDetails));
    return result.result.value;
  }
  await send('Page.enable'); await send('Runtime.enable'); await send('Network.enable');
  await send('Emulation.setEmulatedMedia', {features: [{name: 'prefers-color-scheme', value: 'light'}]});
  await send('Page.addScriptToEvaluateOnNewDocument', {source: 'window.idleJump = 0; const realNow = Date.now.bind(Date); Date.now = () => realNow() + window.idleJump;'});
  async function navigate(path) {
    await send('Page.navigate', {url: 'http://127.0.0.1:8001' + path});
    for (let i = 0; i < 100; i++) {
      if (await evaluate(`location.pathname + location.search === ${JSON.stringify(path)} && document.readyState === 'complete'`)) return;
      await wait(100);
    }
    throw new Error('Page did not load');
  }
  async function screenshot(name) {
    const result = await send('Page.captureScreenshot', {format: 'png', captureBeyondViewport: true});
    await writeFile(join(directory, name), Buffer.from(result.data, 'base64'));
  }
  async function until(expression, label, attempts = 100) {
    for (let i = 0; i < attempts; i++) {
      if (await evaluate(expression)) return;
      await wait(200);
    }
    throw new Error(label);
  }
  await send('Emulation.setDeviceMetricsOverride', {width: 1440, height: 1080, deviceScaleFactor: 1, mobile: false});
  await navigate('/login');
  await evaluate("document.querySelector('form[action=\"/guest/enter\"]').requestSubmit()");
  await until("location.pathname === '/' && !!document.querySelector('body[data-workspace-guest]') && !!document.querySelector('a[href=\"/analysis/quick\"]')", 'Shared workspace opened');
  assert.equal(await evaluate("document.querySelectorAll('[data-feedback]').length"), 0);
  await evaluate("document.querySelector('form[action=\"/logout\"]').requestSubmit()");
  await until("location.pathname === '/login' && !!document.querySelector('form[action=\"/guest/enter\"]')", 'Shared logout');
  await navigate('/guest/legacy-form');
  await until("!document.getElementById('validate-materials').disabled", 'Form ready');
  for (const [file, title] of [['3.txt', 'Севастопольские рассказы'], ['7.txt', 'Отцы и дети'], ['22.txt', 'Вишнёвый сад']]) {
    const raw = await readFile(join('data', 'raw', file), 'utf8');
    const matches = [...raw.matchAll(/[\p{L}\p{N}]+(?:[-’'][\p{L}\p{N}]+)*/gu)];
    const end = matches[699];
    const body = raw.slice(0, end.index + end[0].length);
    await evaluate(`document.querySelector('.guest-paste').open=true;
      document.getElementById('text-title').value=${JSON.stringify(title)};
      document.getElementById('text-body').value=${JSON.stringify(body)};
      document.getElementById('add-text').click();`);
  }
  await evaluate(`document.getElementById('dict-title').value='Тематическая лексика';
    document.getElementById('dict-body').value='человек, дом, море, день, ночь, жизнь, город, время, вода, солнце';
    document.getElementById('add-dict').click();
    document.getElementById('stopwords').value='и, в, на';
    document.getElementById('stopwords').dispatchEvent(new Event('input'));
    document.getElementById('guest-consent').checked=true;
    document.getElementById('validate-materials').click();`);
  await until("document.getElementById('guest-message').textContent.includes('Материалы приняты')", 'Materials accepted');
  await until("document.getElementById('guest-jobs').textContent.includes('Анализ завершён')", 'Analysis finished', 1200);
  assert.equal(await evaluate("document.getElementById('text-count').textContent"), '3 / 5');
  await screenshot('live-materials-desktop.png');
  await send('Page.reload'); await wait(700);
  await until("document.getElementById('text-count').textContent === '3 / 5'", 'Materials restored after reload');
  await navigate('/guest/overview');
  assert.ok(await evaluate("document.body.textContent.includes('Севастопольские рассказы')"));
  await screenshot('live-overview-desktop.png');
  await navigate('/guest/dashboard');
  await until("document.querySelectorAll('.js-plotly-plot').length >= 2", 'Dashboard charts rendered');
  assert.equal(await evaluate("document.querySelectorAll('a[href^=\"/export/\"]').length"), 0);
  await screenshot('live-dashboard-desktop.png');
  await send('Emulation.setDeviceMetricsOverride', {width: 390, height: 844, deviceScaleFactor: 1, mobile: true});
  await wait(600);
  assert.ok(await evaluate('document.documentElement.scrollWidth <= window.innerWidth'), 'No dashboard mobile overflow');
  await screenshot('live-dashboard-mobile.png');
  await evaluate("localStorage.setItem('qv-theme','dark')");
  await send('Page.reload'); await wait(500);
  await until("document.documentElement.dataset.theme === 'dark' && document.querySelectorAll('.js-plotly-plot').length >= 2", 'Dark charts rendered');
  await screenshot('live-dashboard-mobile-dark.png');
  await evaluate("localStorage.setItem('qv-theme','light')");
  await send('Emulation.setDeviceMetricsOverride', {width: 1440, height: 1080, deviceScaleFactor: 1, mobile: false});
  await navigate('/guest/texts/1/stats');
  await until("document.querySelectorAll('.js-plotly-plot').length >= 2", 'Text statistics charts rendered');
  assert.equal(await evaluate("document.querySelectorAll('a[href^=\"/export/\"]').length"), 0);
  await screenshot('live-stats-desktop.png');
  await send('Emulation.setDeviceMetricsOverride', {width: 390, height: 844, deviceScaleFactor: 1, mobile: true});
  await wait(500);
  assert.ok(await evaluate('document.documentElement.scrollWidth <= window.innerWidth'), 'No stats mobile overflow');
  await screenshot('live-stats-mobile.png');
  await send('Emulation.setDeviceMetricsOverride', {width: 1440, height: 1080, deviceScaleFactor: 1, mobile: false});
  await navigate('/guest/analysis?tab=geo');
  assert.ok(await evaluate("document.body.textContent.includes('Места на карте')"));
  await navigate('/guest/analysis?tab=entities');
  await until("document.querySelectorAll('.ent-table tbody tr').length > 1", 'Names found');
  await evaluate("document.querySelector('[data-name][data-query]').click()");
  await until("document.querySelector('#marked mark') !== null", 'Entity mentions highlighted');
  await navigate('/guest/stopwords');
  assert.ok(await evaluate("document.body.textContent.includes('Гостевые стоп-слова')"));
  await evaluate(`const form = document.querySelector('form[enctype]');
    const data = new DataTransfer();
    data.items.add(new File(['\ufeff\u0433\u043e\u0440\u043e\u0434; \u0440\u0435\u043a\u0430'], 'words.csv', {type:'text/csv'}));
    form.elements.name.value = 'Импорт из CSV';
    form.elements.file.files = data.files;
    form.elements.with_builtin.checked = false;
    form.requestSubmit();`);
  await until("document.body?.textContent.includes('Импорт из CSV') && [...document.querySelectorAll('textarea')].some(el => el.value === 'город, река')", 'Stop words imported from CSV');
  await navigate('/analysis/quick');
  await evaluate(`document.getElementById('quick-text').value='В Москве шумело море.';
    document.getElementById('quick-dictionary').value='море лес МОРЕ';
    document.getElementById('quick-text').dispatchEvent(new Event('input'));`);
  assert.ok(await evaluate("document.getElementById('quick-dictionary-count').value.startsWith('2 /')"));
  await evaluate("document.querySelector('[name=consent]').checked = true; document.getElementById('quick-text').form.requestSubmit()");
  await until("location.pathname === '/texts/4/stats' && document.querySelector('#freq') !== null", 'Quick analysis result', 600);
  await evaluate(`document.querySelector('form[action="/logout"]').requestSubmit()`);
  await until(`location.pathname === '/login' && !!document.querySelector('form[action="/guest/enter"]')`, 'Session ended');
  await navigate('/guest/legacy-form');
  await until("!document.getElementById('validate-materials').disabled", 'Empty form ready');
  assert.equal(await evaluate("document.getElementById('text-count').textContent"), '0 / 5');
  assert.deepEqual(errors, [], 'No browser exceptions');
  assert.ok(submissions.some(url => url.endsWith('/guest/materials')));
  console.log('Live browser checks: OK (analysis, dashboard/stats charts, themes, mobile, geography, entities, stop-list import, quick analysis, end).');
  console.log(`Screenshots: ${directory}`);
  await send('Browser.close');
} finally {
  if (socket) socket.close();
  browser.kill();
}
