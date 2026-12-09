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
      if (await evaluate(`location.pathname === ${JSON.stringify(path)} && document.readyState === 'complete'`)) return;
      await wait(100);
    }
    throw new Error('Page did not load');
  }
  async function screenshot(name) {
    const result = await send('Page.captureScreenshot', {format: 'png', captureBeyondViewport: true});
    await writeFile(join(directory, name), Buffer.from(result.data, 'base64'));
  }
  await send('Emulation.setDeviceMetricsOverride', {width: 1440, height: 1080, deviceScaleFactor: 1, mobile: false});
  await navigate('/login'); await screenshot('welcome-desktop.png');
  assert.ok(await evaluate(`Boolean(document.querySelector("a[href='/guest-preview'],a[href='/guest']"))`));
  await send('Emulation.setDeviceMetricsOverride', {width: 390, height: 844, deviceScaleFactor: 1, mobile: true});
  assert.ok(await evaluate('document.documentElement.scrollWidth <= window.innerWidth'), 'No welcome mobile overflow');
  await screenshot('welcome-mobile.png');
  await evaluate("document.documentElement.dataset.theme='dark'");
  await screenshot('welcome-mobile-dark.png');
  await send('Emulation.setDeviceMetricsOverride', {width: 1440, height: 1080, deviceScaleFactor: 1, mobile: false});
  await navigate('/guest-preview');
  await evaluate(`document.querySelector('.guest-paste').open = true;
    document.getElementById('text-title').value = '<img src=x onerror=alert(1)>';
    document.getElementById('text-body').value = 'слово '.repeat(5000);
    document.getElementById('add-text').click();`);
  assert.equal(await evaluate("document.getElementById('text-count').textContent"), '1 / 5');
  assert.equal(await evaluate("document.querySelectorAll('#text-list img').length"), 0);
  await evaluate("document.getElementById('text-body').value = 'слово '.repeat(5001); document.getElementById('add-text').click();");
  assert.equal(await evaluate("document.getElementById('guest-message').dataset.error"), 'true');
  await evaluate("for(let i=0;i<5;i++){document.getElementById('text-body').value='Лес и река';document.getElementById('add-text').click();}");
  assert.equal(await evaluate("document.getElementById('text-count').textContent"), '5 / 5');
  await evaluate("document.getElementById('dict-body').value=Array.from({length:21},(_,i)=>'слово'+i).join(' ');document.getElementById('add-dict').click();");
  assert.equal(await evaluate("document.getElementById('dict-count').textContent"), '0 / 5');
  await evaluate("document.getElementById('dict-body').value='Лес, лес, река';document.getElementById('add-dict').click(); document.getElementById('validate-materials').click();");
  assert.equal(await evaluate("document.getElementById('guest-message').dataset.error"), 'true');
  await evaluate("document.getElementById('guest-consent').checked=true;document.getElementById('validate-materials').click();");
  assert.equal(await evaluate("document.getElementById('guest-message').dataset.error"), 'false');
  await screenshot('guest-desktop.png');
  await send('Emulation.setDeviceMetricsOverride', {width: 390, height: 844, deviceScaleFactor: 1, mobile: true});
  assert.ok(await evaluate('document.documentElement.scrollWidth <= window.innerWidth'), 'No mobile overflow');
  await screenshot('guest-mobile.png');
  await evaluate("document.documentElement.dataset.theme='dark'");
  await screenshot('guest-mobile-dark.png');
  await evaluate("window.idleJump=31*60*1000; document.dispatchEvent(new Event('visibilitychange'));");
  assert.equal(await evaluate("document.getElementById('text-count').textContent"), '0 / 5');
  assert.equal(await evaluate("document.getElementById('dict-count').textContent"), '0 / 5');
  assert.equal(await evaluate("document.getElementById('guest-consent').checked"), false);
  await evaluate("document.getElementById('stopwords').value='и, на';document.getElementById('clear-materials').click();");
  assert.equal(await evaluate("document.getElementById('stopwords').value"), '');
  const sampleFile = join(directory, 'sample.txt');
  await writeFile(sampleFile, 'Лес, река и ветер.', 'utf8');
  const dom = await send('DOM.getDocument');
  const input = await send('DOM.querySelector', {nodeId: dom.root.nodeId, selector: '#text-files'});
  await send('DOM.setFileInputFiles', {nodeId: input.nodeId, files: [sampleFile]});
  for (let i = 0; i < 50; i++) {
    if (await evaluate("document.getElementById('text-count').textContent === '1 / 5'")) break;
    await wait(100);
  }
  assert.equal(await evaluate("document.getElementById('text-count').textContent"), '1 / 5');
  await send('Page.reload');
  await wait(500);
  assert.equal(await evaluate("document.getElementById('text-count').textContent"), '0 / 5');
  assert.deepEqual(errors, [], 'No browser exceptions');
  assert.deepEqual(submissions, [], 'Preview sends no POST requests');
  console.log('Browser checks: OK (limits, consent, escaped titles, mobile, themes, expiry, cleanup, TXT upload, reload, no submissions).');
  console.log(`Screenshots: ${directory}`);
  await send('Browser.close');
} finally {
  if (socket) socket.close();
  browser.kill();
}
