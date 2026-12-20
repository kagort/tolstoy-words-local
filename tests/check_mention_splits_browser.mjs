// Run with Node 22, Edge and qvgeocheck on localhost:8001.
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {withEdge} from './edge_preview.mjs';

await withEdge(async ({send, navigate, evaluate, until, errors, submissions}) => {
  await navigate('/login');
  await evaluate(`document.querySelector('form[action="/guest/enter"]').requestSubmit()`);
  await until("location.pathname === '/' && !!document.querySelector('body[data-workspace-guest]')", 'Guest workspace');
  try {
    const {cookies} = await send('Network.getCookies');
    const session = cookies.find(c => c.name === 'session');
    const {guest_id} = JSON.parse(Buffer.from(session.value.split('.')[0], 'base64'));
    assert.match(guest_id, /^[0-9a-f]{32}$/);
    execFileSync('docker', ['exec', '-i', '-e', 'PYTHONPATH=/app:/app/tests', 'qvgeocheck-web-1',
      'python', '-c', 'from check_mention_splits import prepare_browser_case; prepare_browser_case(input())'],
      {input: guest_id + '\n', windowsHide: true, timeout: 30000});

    await navigate('/analysis?tab=entities');
    const options = 'document.querySelectorAll("#mention-history [data-anchor]")';
    assert.equal(await evaluate(options + '.length'), 2, 'Two pending choices');
    await evaluate(`document.querySelector('#mention-history summary').click()`);
    assert.deepEqual(await evaluate(`Array.from(${options}, b => b.parentElement.querySelector('a').innerText)`),
      ['Предложение 56', 'Предложение 57']);
    const sentence = await evaluate(`${options}[1].parentElement.querySelector('a').pathname`);
    await evaluate(options + '[1].click()');
    const resolved = `!!document.querySelector('tr[data-name="Олимпия (город)"]') && !${options}.length`;
    await until(resolved, 'Reconnect and reload');
    await evaluate('window.beforeReload = true');
    await send('Page.reload');
    await until("!window.beforeReload && document.readyState === 'complete' && " + resolved, 'Saved choice');
    await evaluate(`document.querySelector('a[data-name="Олимпия (город)"]').click()`);
    await until("!!document.querySelector('#marked mark')", 'Selected context');
    assert.equal(await evaluate("document.querySelector('#marked .example a').pathname"), sentence);
    assert.equal(await evaluate("document.querySelectorAll('#marked mark').length"), 1);
    assert.equal(await evaluate("document.querySelector('#marked .mention-choice').previousSibling.textContent"), 'Олимпия и ');
    await evaluate(`document.querySelector('#mention-history summary').click();
      document.querySelector('#mention-history [data-key]').click()`);
    await until(`!document.querySelector('#mention-history') && !!document.querySelector('tr[data-name="Олимпия"]')`, 'Undo');
    assert.deepEqual(errors, []);
    for (const action of ['reconnect', 'undo-separation']) {
      assert.equal(submissions.filter(url => new URL(url).pathname === '/api/entities/' + action).length, 1);
    }
    console.log('OK: second mention in sentence 57, reload, context and undo');
  } finally {
    await evaluate(`window.confirm = () => true; document.querySelector('form[action="/logout"]').requestSubmit()`);
    await until("location.pathname === '/login'", 'Guest cleanup');
  }
});
