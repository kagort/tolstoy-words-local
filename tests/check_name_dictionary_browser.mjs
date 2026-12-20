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
    assert.deepEqual(errors, []);
  } finally {
    await evaluate(`window.confirm = () => true; document.querySelector('form[action="/logout"]').requestSubmit()`);
    await until("location.pathname === '/login'", 'Guest cleanup');
  }
  console.log('OK: filtered selection beyond 300, exclusion, all three modes, aliases and phrases');
});
