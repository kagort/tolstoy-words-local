// Вся разметка привязана к долям исходного изображения.
document.addEventListener('DOMContentLoaded', () => {
  const $ = id => document.getElementById('cm-' + id);
  const root = document.getElementById('cm');
  const key = root.dataset.id;
  const prefix = '/api/custom-maps';
  const base = prefix + '/' + key;
  const query = root.dataset.query;
  const report = error => {
    const target = $('dialog')?.open ? $('form-error') : $('error');
    target.textContent = error.message;
    target.scrollIntoView({block:'nearest'});
  };
  async function api(url, method = 'GET', data) {
    const headers = {'X-Map-Edit': '1'};
    if (data && !(data instanceof FormData)) {
      headers['Content-Type'] = 'application/json';
      data = JSON.stringify(data);
    }
    const r = await fetch(url, {method, headers, body:data, cache:'no-store'});
    if (!r.ok) {
      const detail = (await r.json().catch(() => ({}))).detail;
      throw Error(typeof detail === 'string' ? detail : 'Проверьте данные и повторите попытку.');
    }
    return r.json();
  }
  function switchTo(id) {
    const url = new URL(location.href);
    url.searchParams.set('geo_mode', 'custom');
    url.searchParams.delete('last_map');
    if (id) url.searchParams.set('map_id', id);
    else url.searchParams.delete('map_id');
    location.assign(url);
  }
  const file = $('file');
  $('upload').onclick = () => {
    file.hidden = !file.hidden && !!key;
    if (!file.hidden) file.elements.image.click();
  };
  file.elements.image.onchange = () => {
    const image = file.elements.image.files[0];
    if (image) file.elements.title.value = image.name.replace(/\.[^.]+$/, '').slice(0,120);
  };
  file.onsubmit = async e => {
    e.preventDefault();
    const btn = file.querySelector('button');
    btn.disabled = true;
    try {
      const image = file.elements.image.files[0];
      if (image.size > 8388608) throw Error('Максимальный размер изображения — 8 МБ.');
      const bitmap = await createImageBitmap(image).catch(() => { throw Error('Не удалось прочитать изображение.'); });
      bitmap.close();
      switchTo((await api(prefix, 'POST', new FormData(file))).id);
    } catch (error) { report(error); btn.disabled = false; }
  };
  if (!key) return;
  const {places, pins, kinds} = JSON.parse($('data').textContent);
  const palette = {city:'#246bea', country:'#874bc2', region:'#dc731a', water:'#008aa5',
    forest:'#008552', mountain:'#89553b', building:'#c92e56', station:'#c73a27', other:'#535f78'};
  const dialog = $('dialog'), edit = $('edit'), fields = edit.elements;
  const board = $('board'), viewport = $('viewport');
  const norm = s => s.trim().toLowerCase().replaceAll('ё','е');
  let points = [], revision, draft, placing, scale = 1;
  const create = (tag, cls, label = '') => {
    const el = document.createElement(tag);
    el.className = cls;
    el.textContent = label;
    return el;
  };
  function button(label, action, cls = 'link') {
    const b = create('button', cls, label);
    b.type = 'button';
    b.onclick = action;
    return b;
  }
  $('switch').onchange = e => switchTo(e.target.value);
  $('delete').onclick = async () => {
    if (!revision || !confirm('Удалить карту и все её отметки? Тексты сохранятся.')) return;
    try { await api(base + '?revision=' + revision, 'DELETE'); switchTo(''); }
    catch (error) { report(error); }
  };
  root.querySelectorAll('[data-bind]').forEach(b => {
    const scope = b.dataset.bind;
    function label() {
      b.textContent = (pins[scope] === key ? 'Открепить от ' + b.dataset.target + 'а' :
        'Закрепить за ' + b.dataset.target + 'ом');
    }
    label();
    b.onclick = async () => {
      const enable = pins[scope] !== key;
      if (enable && pins[scope] && !confirm('Заменить ранее закреплённую карту?')) return;
      try {
        Object.assign(pins, await api(base + '/pin?' + query + '&scope=' + scope + '&enabled=' + enable, 'POST'));
        label();
      } catch (error) { report(error); }
    };
  });

  function zoom(next) {
    const old = scale;
    scale = Math.min(6, Math.max(1, next));
    board.style.width = scale * 100 + '%';
    viewport.scrollLeft = (viewport.scrollLeft + viewport.clientWidth / 2) * scale / old - viewport.clientWidth / 2;
    viewport.scrollTop = (viewport.scrollTop + viewport.clientHeight / 2) * scale / old - viewport.clientHeight / 2;
  }
  $('plus').onclick = () => zoom(scale * 1.5);
  $('minus').onclick = () => zoom(scale / 1.5);
  $('fit').onclick = () => { zoom(1); viewport.scrollTo(0,0); };
  $('labels').onchange = e => $('dots').classList.toggle('labels',e.target.checked);
  $('alpha').oninput = e => board.style.setProperty('--alpha', e.target.value / 100);

  function choose(p) {
    placing = p;
    $('guide').textContent = p ? 'Укажите место «' + p.name + '» на изображении. Esc — отмена.' :
      'Щёлкните по карте, чтобы добавить место. Размер точки показывает число упоминаний.';
    if (p) {
      $('guide').append(' ', button('Отмена', () => choose(null)));
      viewport.scrollIntoView({block:'nearest'});
    }
  }
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && placing) choose(null); });
  function show(p) {
    draft = p;
    $('form-error').textContent = '';
    $('title').textContent = p.id ? 'Изменить место' : 'Добавить место';
    $('remove').hidden = $('move').hidden = !p.id;
    fields.caption.value = p.name;
    fields.kind.value = p.kind;
    fields.variants.value = p.variants.join(', ');
    if (p.entity && ![...fields.entity.options].some(o => o.value === p.entity))
      fields.entity.add(new Option(p.entity + ' · 0', p.entity));
    fields.entity.value = p.entity;
    dialog.showModal();
  }
  function values() {
    return {name:fields.caption.value.trim(), entity:fields.entity.value, kind:fields.kind.value,
      variants:fields.variants.value.split(/[,;\n]/).map(v => v.trim()).filter(Boolean),
      x:draft.x, y:draft.y};
  }
  fields.caption.oninput = () => {
    if (!draft.id) fields.entity.value = places.find(p => norm(p.name) === norm(fields.caption.value))?.name || '';
  };
  $('cancel').onclick = () => dialog.close();
  $('move').onclick = () => {
    if (!edit.reportValidity()) return;
    choose({...values(), id:draft.id});
    dialog.close();
  };
  board.onclick = e => {
    if (moved || e.target.closest('button') || !revision) return;
    const r = board.getBoundingClientRect();
    const p = placing || {name:'', entity:'', kind:'city', variants:[]};
    choose(null);
    show({...p, x:(e.clientX-r.left)/r.width, y:(e.clientY-r.top)/r.height});
  };
  async function change(remove) {
    const url = base + '/points/' + (draft.id || 'new') + '?revision=' + revision;
    try {
      await api(url, remove ? 'DELETE' : 'PUT', remove ? null : values());
      dialog.close();
      $('search').value = '';
      await refresh();
    } catch (error) { report(error); }
  }
  edit.onsubmit = e => { e.preventDefault(); change(false); };
  $('remove').onclick = () => { if (confirm('Удалить отметку с карты?')) change(true); };

  function draw() {
    const matches = name => norm(name).includes(norm($('search').value));
    const used = new Set(points.map(p => p.entity));
    const free = places.filter(p => !used.has(p.name) && matches(p.name));
    const visible = points.filter(p => [p.name,p.entity,...p.variants].some(matches));
    $('total').textContent = visible.length;
    $('left').textContent = free.length;
    for (const id of ['placed','dots','free','legend']) $(id).replaceChildren();
    const max = points.reduce((n,p) => Math.max(n,p.count),1);
    for (const p of visible) {
      const desc = p.name + ' · ' + kinds[p.kind] + ' · ' + p.count;
      const open = () => showMarked(base + '/points/' + p.id + '/mentions?' + query, desc);
      const dot = button('', open, 'cm-dot');
      dot.title = desc;
      dot.setAttribute('aria-label', desc);
      const diameter = (10 + 30 * Math.sqrt(p.count / max)) + 'px';
      Object.assign(dot.style, {left:p.x*100+'%', top:p.y*100+'%', width:diameter, height:diameter,
        backgroundColor:p.count ? palette[p.kind] : 'transparent'});
      dot.append(create('span','',p.name + ' · ' + p.count));
      $('dots').append(dot);
      const row = create('div','cm-line');
      const title = button(p.name, open, 'link-btn cm-name');
      title.title = 'Показать упоминания';
      row.append(title, create('strong','',p.count), button('Править', () => show(p)));
      row.onmouseenter = () => dot.classList.add('active');
      row.onmouseleave = () => dot.classList.remove('active');
      dot.onmouseenter = () => row.classList.add('active');
      dot.onmouseleave = () => row.classList.remove('active');
      $('placed').append(row);
    }
    for (const kind of new Set(visible.map(p => p.kind))) {
      const label = create('span','',kinds[kind]);
      const key = create('i','cm-key');
      key.style.backgroundColor = palette[kind];
      label.prepend(key);
      $('legend').append(label);
    }
    for (const p of free) {
      const row = create('div','cm-line');
      row.append(create('span','cm-name',p.name), create('strong','',p.count),
        button('Разместить', () => choose({name:p.name, entity:p.name, kind:'city', variants:[]})));
      $('free').append(row);
    }
  }
  async function refresh() {
    const data = await api(base + '/points?' + query);
    points = data.points.sort((a,b) => b.count-a.count);
    revision = data.revision;
    $('error').textContent = '';
    document.getElementById('marked-box').style.display = 'none';
    draw();
  }
  $('search').oninput = draw;
  board.querySelector('img').onerror = () => report(Error('Изображение недоступно. Обновите страницу.'));
  // При увеличении можно двигать карту мышью без создания лишних точек.
  let drag, moved = false;
  board.addEventListener('pointerdown', e => {
    moved = false;
    if (e.pointerType !== 'mouse' || e.button || e.target.closest('button')) return;
    drag = {x:e.clientX, y:e.clientY, left:viewport.scrollLeft, top:viewport.scrollTop};
    board.setPointerCapture(e.pointerId);
  });
  board.addEventListener('pointermove', e => {
    if (!drag) return;
    const dx = drag.x - e.clientX, dy = drag.y - e.clientY;
    if (Math.hypot(dx,dy) > 4) moved = true;
    if (moved) viewport.scrollTo(drag.left + dx, drag.top + dy);
  });
  board.addEventListener('lostpointercapture', () => { drag = null; });
  choose(null);
  refresh().catch(report);
});
