// Run with check_settings_persistence.py preview on loopback port 8001.
import assert from 'node:assert/strict';
import {withEdge} from './edge_preview.mjs';

await withEdge(async ({navigate, evaluate, until, errors, submissions}) => {
  await navigate('/login');
  assert.ok((await evaluate(`fetch('/login', {method:'POST',body:new URLSearchParams({
    username:'preview82',password:'test-only-82-pass',next:'/healthz'})}).then(r=>r.url)`)).endsWith('/healthz'));
  await navigate('/settings-archive');
  await evaluate(`(async()=>{
    const edit = coords => fetch('/places',{method:'POST',body:new URLSearchParams({
      name:'Петровка',action:'coords',coords,scope:'1',back:'/settings-archive'})});
    await edit('51, 38');
    const download = document.querySelector('form[action$="/download"]');
    const result = await fetch(download.action,{method:'POST',body:new FormData(download)});
    const transfer = new DataTransfer();
    transfer.items.add(new File([await result.blob()],'test.qvsettings'));
    await edit('52, 39');
    const input = document.querySelector('#archive-file');
    input.files = transfer.files;
    input.dispatchEvent(new Event('change'));
  })()`);
  await until("document.querySelectorAll('[data-text]').length===2", 'Text mapping');
  assert.deepEqual(await evaluate("Array.from(document.querySelectorAll('[data-text]'),el=>el.value)"),['1','2']);
  await evaluate("document.querySelector('#archive-plan').click()");
  await until("!!document.querySelector('#conflict-mode')", 'Conflict preview');
  assert.equal(await evaluate("document.querySelectorAll('[data-replace]').length"),1);
  await evaluate(`(()=>{
    const select = document.querySelector('#conflict-mode');
    select.value='manual';
    select.dispatchEvent(new Event('change',{bubbles:true}));
    document.querySelector('[data-replace]').click();
  })()`);
  assert.deepEqual(await evaluate("JSON.parse(document.querySelector('[name=options]').value).replace"),[0]);
  await evaluate("document.querySelector('#archive-restore').click()");
  await until("document.readyState === 'complete' && !document.querySelector('#conflict-mode')", 'Restore submission');
  const message = await evaluate("Array.from(document.querySelectorAll('.flash'),el=>el.textContent).join(' ')");
  console.log('Restore:',message, submissions);
  assert.ok(submissions.some(url=>url.endsWith('/settings-archive/restore')));
  const lat = await evaluate(`(async()=>{
    const response = await fetch('/analysis?tab=geo&corpus_id=1&geo_mode=places');
    const doc = new DOMParser().parseFromString(await response.text(),'text/html');
    return JSON.parse(doc.querySelector('#geo-data').textContent).geo.points.find(p=>p.name==='Петровка').lat;
  })()`);
  assert.equal(lat,51);
  assert.ok(message.includes('Применено правок — 1'), message);
  assert.deepEqual(errors, []);
  console.log('Edge: export, preview, individual conflict, restore and map verification OK');
});
