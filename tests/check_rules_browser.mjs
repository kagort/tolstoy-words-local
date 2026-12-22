// Use check_settings_persistence.py preview in the isolated Compose project.
import assert from 'node:assert/strict';
import {withEdge} from './edge_preview.mjs';

await withEdge(async ({navigate, evaluate, errors}) => {
  await navigate('/login');
  const login = await evaluate(`fetch('/login', {method:'POST', body:new URLSearchParams({
    username:'preview82',password:'test-only-82-pass',next:'/healthz'})}).then(r=>r.url)`);
  assert.ok(login.endsWith('/healthz'), login);
  await navigate('/analysis?tab=entities&corpus_id=1');
  const scope = "document.querySelector('#rule-scope')";
  assert.equal(await evaluate(scope + '?.value'), 'corpus:1', await evaluate('document.body.innerText.slice(0,350)'));
  assert.equal(await evaluate(`(${scope}.value='1',new FormData(document.querySelector('form[action="/entities/override"]')).get('scope'))`), '1');
  await evaluate("entHide(['Иван'], true)");
  assert.equal(await evaluate(scope + '.value'), '1');
  assert.equal(await evaluate("document.querySelector('tr[data-name=Иван]') === null"), true);
  await evaluate("entHide(['Иван'], false)");
  assert.ok(await evaluate("!!document.querySelector('tr[data-name=Иван]')"));
  await navigate('/analysis?tab=geo&corpus_id=1&geo_mode=places');
  assert.equal(await evaluate(scope + '?.value'), 'corpus:1', await evaluate('document.body.innerText.slice(0,350)'));
  const form = `[...document.querySelectorAll('form[action="/places"]')].find(f=>f.elements.namedItem('name').value==='Петровка')`;
  // Remove the previous run's text override before checking the corpus default.
  await evaluate(`(async()=>{
    ${scope}.value='1';
    const data = new FormData(${form});
    data.set('action','reset');
    await fetch('/places',{method:'POST',body:data});
    ${scope}.value='corpus:1';
  })()`);
  const save = await evaluate(`(async()=>{
    const data = new FormData(${form});
    data.set('coords','51.11, 39.22');
    data.set('action','coords');
    const r = await fetch('/places',{method:'POST',body:data});
    return [data.get('scope'),r.status,(await r.text()).includes('51.11')];
  })()`);
  assert.deepEqual(save, ['corpus:1', 200, true]);
  await navigate('/analysis?tab=geo&corpus_id=2&geo_mode=places');
  assert.ok(!await evaluate("document.body.innerHTML.includes('51.11, 39.22')"));
  await navigate('/analysis?tab=geo&corpus_id=&geo_mode=places');
  await evaluate(`(async()=>{
    ${scope}.value='1';
    const data = new FormData(${form});
    data.set('coords','54.11, 32.22');
    data.set('action','coords');
    await fetch('/places',{method:'POST',body:data});
  })()`);
  await navigate('/analysis?tab=geo&corpus_id=&geo_mode=places');
  assert.equal(await evaluate("document.querySelectorAll('tr[data-place^=Петровка]').length"), 2);
  const ids = await evaluate(`(() => {
    const ids = [];
    window.showMarked = url => ids.push(new URL(url,location.origin).searchParams.get('texts'));
    document.querySelectorAll('tr[data-place^=Петровка] .geo-name').forEach(b => b.click());
    return ids.sort();
  })()`);
  assert.deepEqual(ids, ['1','2']);
  assert.deepEqual(errors, []);
  console.log('Edge: name actions, scope, geo save OK');
});
