// Node 22, Edge and qvgeocheck on localhost:8001.
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {withEdge} from './edge_preview.mjs';

async function checkNetwork({send, evaluate, until}) {
  const chart = 'document.getElementById("chart-net")';
  const nodes = chart + '.data.at(-1)';
  const selected = nodes + '.customdata.filter((_, i) => ' + nodes + '.marker.line.width[i]).map(d => d[0])';
  await evaluate(chart + '.scrollIntoView({block:"center", behavior:"instant"})');
  const names = await evaluate(`${nodes}.customdata.map(d => d[0])`);
  const points = await evaluate(`Array.from(${chart}.querySelectorAll('.points .point'), p => {
    const r = p.getBoundingClientRect();
    return {x: r.left + r.width / 2, y: r.top + r.height / 2};
  })`);
  const visible = await evaluate("Array.from(document.querySelectorAll('.merge-check'), c => c.value)");
  const indices = points.map((_, i) => i).filter(i => visible.includes(names[i])).slice(0, 2);
  assert.equal(indices.length, 2);
  const [first, second] = indices.map(i => names[i]);
  for (const i of indices) {
    for (const type of ['mouseMoved', 'mousePressed', 'mouseReleased']) {
      await send('Input.dispatchMouseEvent', {type, ...points[i], button: 'left', clickCount: 1});
    }
    await until(`entChecked().includes(${JSON.stringify(names[i])})`, 'Node selects ' + names[i]);
  }
  assert.deepEqual(await evaluate(selected), [first, second]);
  await evaluate("document.getElementById('ent-network-mentions').click()");
  await until("document.querySelectorAll('#marked mark').length >= 2", 'Combined mentions');
  const highlights = await evaluate("Array.from(document.querySelectorAll('#marked mark'), m => m.textContent)");
  assert.ok(highlights.includes(first) && highlights.includes(second));
  assert.ok(await evaluate("!document.querySelector('#marked .mention-editor')"));
  assert.ok(await evaluate("!document.querySelector('#ent-export-mentions')"), 'Guest export restrictions');
  assert.equal(await evaluate("document.getElementById('ent-checked').textContent"), 'отмечено: 2');
  await evaluate(`Array.from(document.querySelectorAll('.merge-check')).find(c => c.value === ${JSON.stringify(first)}).click()`);
  assert.deepEqual(await evaluate(selected), [second]);
  assert.equal(await evaluate("document.getElementById('ent-network-count').textContent"), 'В указателе отмечено: 1');
  assert.deepEqual(await evaluate("new FormData(document.getElementById('bulk-form')).getAll('names')"), [second]);
  await evaluate("document.getElementById('ent-network-mentions').click()");
  await until(`document.getElementById('marked-title').textContent.includes(${JSON.stringify(second)}) && !!document.querySelector('#marked .mention-editor')`, 'Network mentions');
  assert.deepEqual(await evaluate('entChecked()'), [second]);
  console.log('OK: two network clicks, table deselection, form and mentions');
}

await withEdge(async ({send, navigate, evaluate, until, errors}) => {
  await navigate('/login');
  await evaluate(`document.querySelector('form[action="/guest/enter"]').requestSubmit()`);
  await until("location.pathname === '/' && !!document.querySelector('body[data-workspace-guest]')", 'Guest workspace');
  try {
    const {cookies} = await send('Network.getCookies');
    const session = cookies.find(c => c.name === 'session');
    const {guest_id: sid} = JSON.parse(Buffer.from(session.value.split('.')[0], 'base64'));
    assert.match(sid, /^[0-9a-f]{32}$/);
    const fixture = excluded => execFileSync('docker', ['exec', '-i', '-e', 'PYTHONPATH=/app',
      'qvgeocheck-web-1', 'python', 'tests/check_name_dictionary.py'],
      {input: JSON.stringify({sid, excluded}), windowsHide: true, timeout: 30000});
    fixture();
    await navigate('/analysis?tab=entities');
    await checkNetwork({send, evaluate, until});
    for (const width of [1920, 1366, 1024, 390, 1440]) {
      await send('Emulation.setDeviceMetricsOverride', {width, height: 900, deviceScaleFactor: 1, mobile: false});
      const layout = await evaluate(`(() => {
        const merge = document.querySelector('button[formaction="/entities/merge"]').getBoundingClientRect();
        const dict = document.querySelector('.ent-dict');
        const button = dict.querySelector('summary').getBoundingClientRect();
        dict.open = true;
        const form = dict.querySelector('.ent-dict-form').getBoundingClientRect();
        dict.open = false;
        return {dy: button.top - merge.top, gap: button.left - merge.right,
          left: form.left, right: form.right, width: document.documentElement.clientWidth};
      })()`);
      const info = JSON.stringify({width, layout});
      if (width >= 1024) assert.ok(Math.abs(layout.dy) <= 1 && layout.gap === 8, info);
      assert.ok(layout.left >= 0 && layout.right <= layout.width, info);
    }
    await evaluate(`document.querySelector('[data-ent-live][name=q]').value = 'Имя*';
      document.querySelector('[data-ent-live][name=etype]').value = 'PER';
      document.querySelector('[data-ent-live][name=etype]').dispatchEvent(new Event('change'))`);
    await until("document.querySelector('#ent-checked')?.dataset.total === '305'", 'Filtered index');
    assert.equal(await evaluate("document.querySelectorAll('.merge-check').length"), 300);
    await evaluate(`document.querySelector('.ent-count a').click()`);
    assert.equal(await evaluate('entChecked().length'), 305);
    await evaluate("document.querySelector('#bulk-form [data-selected-mentions]').click()");
    await until("document.querySelectorAll('#marked .example').length === 100", 'First 100 sentences');
    assert.ok(await evaluate("document.getElementById('marked-title').textContent.includes('предложений: 306')"));
    for (const count of [200, 300, 306]) {
      await evaluate("document.querySelector('#marked > button').click()");
      await until(`document.querySelectorAll('#marked .example').length === ${count}`, 'Page ' + count);
    }
    assert.equal(await evaluate("document.querySelectorAll('#marked mark').length"), 308);
    assert.equal(await evaluate("document.querySelectorAll('#marked .example:last-child mark').length"), 3);
    const excluded = await evaluate(`document.querySelector('.merge-check').click();
      document.querySelector('.merge-check').value`);
    assert.equal(await evaluate('entChecked().length'), 304);
    assert.ok(await evaluate("document.querySelector('#ent-page').indeterminate"));
    for (const mode of ['etype', 'person', 'none']) {
      if (mode !== 'etype') {
        // The server may restore the last dictionary by adding query parameters.
        await send('Page.navigate', {url: 'http://127.0.0.1:8001/analysis?tab=entities'});
        await until("location.pathname === '/analysis' && document.readyState === 'complete' && !!document.querySelector('#ent-index')", 'Index restored');
        await evaluate(`document.querySelector('[data-ent-live][name=q]').value = 'Болконский';
          document.querySelector('[data-ent-live][name=q]').dispatchEvent(new Event('input'))`);
        await until("document.querySelector('#ent-checked')?.dataset.total === '1'", 'Alias search');
        await evaluate(`document.querySelector('tr[data-name="Андрей Болконский"] .merge-check').click()`);
      }
      await evaluate(`document.querySelector('.ent-dict summary').click();
        document.querySelector('#ent-dict-name').value = '${mode}';
        document.querySelector('#ent-dict-mode').value = '${mode}'`);
      assert.equal(await evaluate("document.querySelector('#ent-create-dict').innerText"),
        'Создать словарь · имён: ' + (mode === 'etype' ? 304 : 1));
      await evaluate("document.querySelector('#ent-create-dict').click()");
      await until("location.pathname.startsWith('/dictionaries/') && document.readyState === 'complete'", mode);
    }
    fixture(excluded);
    await send('Page.navigate', {url: 'http://127.0.0.1:8001/analysis?tab=entities'});
    await until("document.readyState === 'complete' && !!document.querySelector('#merge-canonical')", 'Merge form');
    await evaluate(`document.querySelector('tr[data-name="Имя0"] .merge-check').click();
      document.querySelector('button[formaction="/entities/merge"]').click()`);
    await until("document.querySelector('#toast')?.textContent.includes('два имени')", 'Invalid merge warning');
    assert.deepEqual(await evaluate('entChecked()'), ['Имя0']);
    await evaluate(`document.querySelector('tr[data-name="Имя1"] .merge-check').click();
      document.getElementById('merge-canonical').value = 'Имя0';
      document.querySelector('#bulk-form [name=scope]').value = 'all';
      document.getElementById('merge-canonical').focus()`);
    await send('Input.dispatchKeyEvent', {type: 'keyDown', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, text: '\r'});
    await send('Input.dispatchKeyEvent', {type: 'keyUp', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13});
    await until(`document.querySelector('tr[data-name="Имя0"]')?.cells[3].innerText === '5' &&
      document.querySelector('#chart-net')?.data?.at(-1).customdata.some(d => d[0] === 'Имя0' && d[1] === 5)`,
      'Merge via Enter sums 3 + 2 mentions in both views');
    assert.deepEqual(await evaluate('entChecked()'), []);
    assert.ok(await evaluate("!entAllNames().includes('Имя1')"));
    assert.match(await evaluate(`document.querySelector('tr[data-name="Имя0"]').cells[5].innerText`),
      /Имя0 \(3\)\s*\+\s*Имя1 \(2\)/);
    await evaluate(`document.querySelector('tr[data-name="Имя0"] .merge-check').click();
      document.getElementById('merge-canonical').value = 'Имя1';
      document.querySelector('#bulk-form [name=scope]').selectedIndex = 1;
      document.querySelector('button[formaction="/entities/merge"]').click()`);
    await until(`document.querySelector('tr[data-name="Имя1"]')?.cells[3].innerText === '5' &&
      document.querySelector('#chart-net')?.data?.at(-1).customdata.some(d => d[0] === 'Имя1' && d[1] === 5)`,
      'Local reversal of a global merge keeps all five mentions');
    assert.ok(await evaluate("!entAllNames().includes('Имя0')"));
    assert.equal(await evaluate("document.getElementById('ent-network-count').textContent"), 'В указателе отмечено: 0');
    // Guest fixtures omit the account-only button. Stub the control and capture the request locally.
    await evaluate(`document.querySelector('#marked-title').insertAdjacentHTML('afterend',
      '<button type="button" id="ent-export-mentions" hidden></button>');
      document.querySelector('tr[data-name="Имя1"] a[data-name]').click()`);
    await until(`!document.querySelector('#ent-export-mentions').hidden &&
      document.querySelectorAll('#marked mark').length === 5`, 'Merged row enables export without node selection');
    assert.deepEqual(await evaluate(`(async () => {
      const original = window.fetch;
      let request;
      window.fetch = async (url, options) => {
        request = [new URL(url, location.href).pathname, options.method, JSON.parse(options.body)];
        return {ok: false};
      };
      try { await document.querySelector('#ent-export-mentions').onclick(); }
      finally { window.fetch = original; }
      return request;
    })()`), ['/export/entity-mentions.xlsx', 'POST', ['Имя1']]);
    assert.deepEqual(errors, []);
  } finally {
    await evaluate(`window.confirm = () => true; document.querySelector('form[action="/logout"]').requestSubmit()`);
    await until("location.pathname === '/login'", 'Guest cleanup');
  }
  console.log('OK: filtered selection beyond 300, exclusion, all three modes, aliases and phrases');
});
