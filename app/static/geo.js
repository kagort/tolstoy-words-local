// Поиск сохраняет выборку и заменяет только результаты, не трогая поле ввода.
document.addEventListener('DOMContentLoaded', () => {
  const input = document.getElementById('geo-search');
  const highlight = document.getElementById('geo-highlight');
  const status = document.getElementById('geo-status');
  let timer, pending;

  function search(delay = 0, pager = null) {
    clearTimeout(timer);
    pending?.abort();
    const controller = new AbortController();
    pending = controller;
    const url = new URL(location.href);
    const params = url.searchParams;
    // Явный выбор защищает от подстановки корпуса из cookie другой вкладки.
    if (url.pathname === '/analysis' && !params.has('corpus_id')) params.set('corpus_id', '');
    const q = input.value.trim();
    if (q) params.set('geo_q', q);
    else params.delete('geo_q');
    if (highlight?.checked) params.set('geo_highlight', '1');
    else params.delete('geo_highlight');
    if (pager) params.set('geo_' + pager.table, pager.page);
    else {
      params.delete('geo_points');
      params.delete('geo_unresolved');
    }
    const old = document.getElementById('geo-results');
    old.setAttribute('aria-busy', 'true');
    status.textContent = 'Поиск…';
    timer = setTimeout(async () => {
      try {
        const response = await fetch(url, {
          headers: {'X-Geo-Results': '1'}, signal: controller.signal, cache: 'no-store'
        });
        if (!response.ok || new URL(response.url).pathname !== url.pathname) throw Error('Geo search failed: ' + response.status);
        const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
        const next = doc.getElementById('geo-results');
        if (controller.signal.aborted) return;
        if (!next) throw Error('Geo search failed: ' + response.status);
        const chart = old.querySelector('#chart-geo');
        old.dispatchEvent(new Event('geo-dispose'));
        if (chart && window.Plotly) Plotly.purge(chart);
        old.replaceWith(next);
        history.replaceState(history.state, '', response.url);
        const geo = renderGeo(next);
        status.textContent = q ? 'Найдено мест: ' + geo.total : '';
        if (pager) document.getElementById('geo-' + pager.table).scrollIntoView({block:'center'});
      } catch (error) {
        if (controller.signal.aborted) return;
        console.error(error);
        old.removeAttribute('aria-busy');
        status.textContent = 'Не удалось обновить карту. Повторите поиск или обновите страницу.';
      }
    }, delay);
  }

  input.addEventListener('input', () => search(300));
  input.addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); search(); }
  });
  highlight?.addEventListener('change', () => search());
  document.getElementById('geo-clear').addEventListener('click', () => {
    input.value = '';
    input.focus();
    search();
  });
  document.addEventListener('click', e => {
    const page = e.target.closest('#geo-results [data-page]');
    if (page) search(0, page.dataset);
  });
  renderGeo(document.getElementById('geo-results'));
});

// Поиск заменяет весь блок результатов, включая карту.
let selectedEra;
const historicalMaps = new Map();

async function historicalMap(era) {
  if (!historicalMaps.has(era)) {
    const response = await fetch('/static/history/world_' + era + '.geojson');
    if (!response.ok) throw Error('Map HTTP ' + response.status);
    const data = await response.json();
    data.features = data.features.filter(f => f.properties.NAME);
    data.features.forEach((f, i) => { f.id = String(i); });
    if (historicalMaps.size >= 4) historicalMaps.delete(historicalMaps.keys().next().value);
    historicalMaps.set(era, data);
  }
  return historicalMaps.get(era);
}

function historicalLayer(data) {
  const names = data.features.map(f => f.properties.NAME);
  const groups = new Map([...new Set(names)].map((name, i) => [name, i % 5]));
  return {visible: true, geojson: [data], locations: [data.features.map(f => f.id)],
    text: [names], z: [names.map(name => groups.get(name))]};
}

function setupTimeline(root, el, ready, {years, pins, query}, relief) {
  const byId = id => root.querySelector('#geo-' + id);
  const input = byId('year'), era = byId('era'), slider = byId('timeline');
  const status = byId('era-status'), controls = byId('pins');
  const links = document.querySelectorAll('a[data-base]');
  const today = years.at(-1);
  const borders = root.querySelector('#relief-borders');
  const timelineVisible = state => state.base === 'history' ||
    (state.base === 'physical' && state.borders === 'history');
  const date = y => Math.abs(y) + (y < 0 ? ' г. до н. э.' : ' г.');
  const ordinal = y => y < 0 ? y + 1 : y;
  function choose(year) {
    const distance = y => Math.abs(ordinal(year) - ordinal(y));
    return {base:'history', year, layer:years.reduce((a,b) => distance(a) <= distance(b) ? a : b)};
  }
  function initial() {
    const pin = pins.text?.year ? pins.text : pins.corpus;
    return pin?.year ? {base:'history', year:pin.year, layer:pin.layer} : {...choose(1815), base:'modern'};
  }
  let current = {...choose(1815), base:'modern'};
  let revision = 0;
  function sync(state) {
    const {base, year, layer} = state;
    const historyMode = timelineVisible(state);
    borders.value = state.borders || 'none';
    root.querySelector('#relief-regions-option').hidden = borders.value === 'none';
    for (const link of links) {
      const active = link.dataset.base === base;
      link.setAttribute('aria-current', active ? 'true' : 'false');
      link.style.fontWeight = active ? 'bold' : '';
      link.style.textDecoration = active ? 'none' : '';
    }
    byId('history').hidden = !historyMode;
    byId('era-source').hidden = layer === today;
    byId('natural').hidden = base === 'physical' || (historyMode && layer !== today);
    byId('natural').textContent = 'Современная карта · Natural Earth';
    input.value = Math.abs(year);
    input.max = year < 0 ? -years[0] : today;
    era.value = Math.sign(year);
    slider.value = years.indexOf(layer);
    const label = layer === today ? 'современная карта' : date(layer);
    slider.setAttribute('aria-valuetext', label);
    byId('date').textContent = year === layer ? date(year) : 'Выбран ' + date(year) + ' · ближайшая карта — ' + label;
    controls.replaceChildren();
    for (const [scope, title] of [['text','Текст'], ['corpus','Корпус']]) {
      const pin = pins[scope];
      if (!pin || (!historyMode && !pin.year)) continue;
      const row = document.createElement('div');
      row.className = 'row';
      row.style.alignItems = 'center';
      row.style.flexWrap = 'wrap';
      row.append(title + ' «' + pin.title + '»' + (pin.year ? ' · закреплено ' + date(pin.year) : ''));
      function action(label, value) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'secondary small shrink';
        button.textContent = label;
        button.onclick = () => save(scope, value);
        row.append(button);
      }
      if (historyMode && pin.year !== year) action('Закрепить ' + date(year), year);
      if (pin.year) action('Открепить', null);
      controls.append(row);
    }
    if (historyMode && !controls.childElementCount) controls.textContent = 'Чтобы закрепить эпоху, выберите один текст или корпус.';
  }
  async function save(scope, year) {
    const params = new URLSearchParams(query);
    params.set('scope', scope);
    if (year !== null) params.set('year', year);
    controls.inert = true;
    const before = revision;
    try {
      const response = await fetch('/api/epochs?' + params, {method:'POST', headers:{'X-Map-Edit':'1'}});
      if (!response.ok) throw Error(response.status);
      pins = (await response.json()).pins;
      if (el.isConnected && revision === before) {
        const next = initial();
        if (current.base === 'physical') {
          next.borders = current.borders === 'history' && next.base === 'modern' ? 'none' : current.borders;
          next.base = 'physical';
        }
        await change(next);
      }
    } catch (error) {
      status.textContent = 'Не удалось сохранить настройку. Повторите попытку.';
    } finally {
      controls.inert = false;
    }
  }
  async function change(state) {
    const request = ++revision;
    selectedEra = state;
    sync(state);
    controls.hidden = true;
    status.textContent = 'Загрузка карты…';
    try {
      await ready;
      const {base, layer} = state;
      const historical = timelineVisible(state) && layer !== today;
      const physical = base === 'physical';
      let data = null;
      if (historical) data = await historicalMap(layer < 0 ? 'bc' + -layer : layer);
      else if (physical && state.borders && state.borders !== 'none') data = await modernBorders();
      if (request !== revision || !el.isConnected) return;
      relief.toggle(physical);
      el.style.display = physical ? 'none' : '';
      if (physical) relief.overlay(data);
      else {
        if (current.base === 'physical') {
          await Plotly.Plots.resize(el);
          const scope = byId('scope');
          if (scope.value !== el.layout.geo.scope) scope.dispatchEvent(new Event('change'));
        }
        await Plotly.update(el, historical ? historicalLayer(data) : {visible:false}, {'geo.showcountries': !historical}, [0]);
      }
      if (request !== revision || !el.isConnected) return;
      current = state;
      status.textContent = '';
    } catch (error) {
      if (request !== revision || !el.isConnected) return;
      console.error(error);
      selectedEra = current;
      relief.toggle(current.base === 'physical');
      el.style.display = current.base === 'physical' ? 'none' : '';
      sync(current);
      status.textContent = 'Не удалось сменить карту. Повторите попытку.';
    } finally {
      if (request === revision) controls.hidden = false;
    }
  }
  for (const link of links) link.onclick = event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    change({...selectedEra, base:link.dataset.base});
  };
  borders.onchange = () => change({...selectedEra, borders:borders.value});
  function selectYear(year) {
    change({...selectedEra, ...choose(year), base:selectedEra.base});
  }
  slider.oninput = () => selectYear(years[slider.value]);
  input.oninput = () => { controls.hidden = Number(input.value) * Number(era.value) !== current.year; };
  input.onkeydown = event => { if (event.key === 'Enter') input.blur(); };
  input.onchange = era.onchange = () => {
    input.max = era.value === '-1' ? -years[0] : today;
    if (input.reportValidity()) selectYear(Number(input.value) * Number(era.value));
    else controls.hidden = true;
  };
  const state = selectedEra || initial();
  const url = new URL(location.href);
  const explicit = url.searchParams.get('geo_base');
  if (!selectedEra && ['modern','physical','history'].includes(explicit)) {
    state.base = explicit;
    const overlay = url.searchParams.get('geo_borders');
    if (explicit === 'physical' && ['modern','history'].includes(overlay)) {
      state.borders = overlay;
      const year = Number(url.searchParams.get('geo_year'));
      if (overlay === 'history' && Number.isInteger(year) && year && year >= years[0] && year <= today) {
        state.year = year;
        state.layer = choose(year).layer;
      }
    }
    url.searchParams.delete('geo_borders');
    url.searchParams.delete('geo_year');
    // Переход со своей карты действует один раз. При загрузке снова учитываем закрепление.
    url.searchParams.delete('geo_base');
    history.replaceState(history.state, '', url);
  }
  change(state);
}

function renderGeo(root) {
  const {geo, epochs, mode, kindsData, mentions} = JSON.parse(root.querySelector('#geo-data').textContent);
  const places = new Map([...geo.points, ...geo.unresolved].map(p => [p.point_key || p.name, p]));
  const open = key => {
    const p = places.get(key);
    const name = p?.name || key;
    const url = new URL(mentions, location.origin);
    if (p?.point_key) {
      url.searchParams.delete('texts');
      Object.keys(p.text_counts).forEach(id => url.searchParams.append('texts', id));
    }
    url.searchParams.set('name', name);
    showMarked(url.pathname + url.search, 'Упоминания: ' + name);
  };
  root.addEventListener('click', e => {
    if (e.target.closest('.geo-name')) open(e.target.closest('[data-place]').dataset.place);
  });
  for (const link of document.querySelectorAll('a[data-base], #geo-custom')) {
    link.onclick = null;
    const url = new URL(link.href);
    for (const key of ['geo_q','geo_highlight']) {
      const value = new URLSearchParams(location.search).get(key);
      if (value) url.searchParams.set(key, value);
      else url.searchParams.delete(key);
    }
    link.href = url;
  }
  const el = root.querySelector('#chart-geo');
  if (!el || !window.Plotly) return geo;
  const maxC = geo.points.reduce((n, p) => Math.max(p.count, n), 1);
  const traces = [];
  if (mode === 'countries') {
    const cs = geo.countries.filter(c => c.iso3);
    traces.push({ type: 'choropleth', locationmode: 'ISO-3', locations: cs.map(c => c.iso3), z: cs.map(c => Math.log10(1 + c.total)),
      customdata: cs.map(c => [c.name, c.total, c.self, c.places.slice(0, 6).map(p => `${p.name} (${p.count})`).join(', ')]),
      colorscale: 'Blues', reversescale: true, marker: { line: { color: cssVar('--panel'), width: 0.5 } },
      colorbar: { title: 'упоминаний', tickvals: [0, 1, 2, 3, 4], ticktext: ['0', '10', '100', '1000', '10000'], len: 0.6 },
      hovertemplate: '<b>%{customdata[0]}</b><br>всего: %{customdata[1]} (сама страна: %{customdata[2]})<br>%{customdata[3]}<extra></extra>' });
  } else {
    // Постоянный индекс подложки сохраняет индексы точек и маршрута.
    traces.push({type: 'choropleth', visible: false, locationmode: 'geojson-id',
      showscale: false, showlegend: false, zmin: 0, zmax: 4,
      colorscale: [[0, '#8bbda8'], [0.25, '#e4bb81'], [0.5, '#b8a6ce'], [0.75, '#84b4d1'], [1, '#dd9887']],
      marker: {opacity: 0.55, line: {color: cssVar('--muted'), width: 0.65}},
      hovertemplate: '%{text}<extra></extra>'});
    if (geo.background.length) {
      traces.push({type: 'scattergeo', mode: 'markers', hoverinfo: 'skip', showlegend: false,
        lon: geo.background.map(p => p[0]), lat: geo.background.map(p => p[1]),
        marker: {size: 8, opacity: 0.3, color: cssVar('--muted')}});
    }
    if (geo.route.length > 1) {
      traces.push({ type: 'scattergeo', mode: 'lines', lat: geo.route.map(p => p.lat), lon: geo.route.map(p => p.lon),
        line: { width: 1.5, color: cssVar('--muted') }, opacity: 0.6, hoverinfo: 'skip', name: 'маршрут (порядок упоминаний)',
        visible: geo.route.length > 12 ? 'legendonly' : true });  // на длинном тексте линии путаются — включаются щелчком по легенде
    }
    // по виду объекта — отдельный цвет и пункт легенды (города, страны, реки, горы…)
    const kinds = kindsData;
    const palette = window.QV2  // новый интерфейс — цвета из токенов
      ? { city: cssVar('--cat-1'), country: cssVar('--cat-5'), region: cssVar('--cat-4'), river: cssVar('--cat-6'), sea: cssVar('--cat-6'),
          lake: cssVar('--cat-6'), mountain: cssVar('--cat-2'), feature: cssVar('--inactive') }
      : { city: cssVar('--accent'), country: '#7c3aed', region: '#0f766e', river: '#0284c7', sea: '#0369a1', lake: '#0369a1',
          mountain: '#b45309', feature: '#6b7280' };
    const top = new Set(geo.points.slice(0, 25).map(p => p.name));
    [...new Set(geo.points.map(p => p.kind || 'city'))].forEach(k => {
      const pts = geo.points.filter(p => (p.kind || 'city') === k);
      traces.push({ type: 'scattergeo', mode: 'markers+text', name: kinds[k] || k, lat: pts.map(p => p.lat), lon: pts.map(p => p.lon),
        text: pts.map(p => top.has(p.name) ? p.name : ''), textposition: 'top center', textfont: { size: 11 },
        customdata: pts.map(p => [p.point_key || p.name, p.count, p.label, p.name]),
        marker: { size: pts.map(p => 6 + 28 * Math.sqrt(p.count / maxC)), color: palette[k] || cssVar('--accent'), opacity: 0.75,
          line: { width: 1, color: cssVar('--panel') } },
        hovertemplate: '<b>%{customdata[3]}</b><br>упоминаний: %{customdata[1]}<br>%{customdata[2]}<extra></extra>' });
    });
  }
  const geoLayout = scope => ({ geo: { scope, resolution: 110, showcountries: el.layout?.geo?.showcountries ?? true,
    showrivers: el.layout?.geo?.showrivers ?? false, showsubunits: false, countrycolor: cssVar('--border'), showland: true,
    landcolor: cssVar('--accent-soft'), showocean: true, oceancolor: cssVar('--panel'), showlakes: el.layout?.geo?.showlakes ?? false, coastlinecolor: cssVar('--border'),
    projection: { type: scope === 'world' ? 'natural earth' : 'mercator' }, bgcolor: 'rgba(0,0,0,0)' },
    // Панель Plotly остаётся у верхнего края. Легенда занимает своё поле под картой.
    margin: { l: 0, r: 0, t: 40, b: 0 }, height: 560,
    legend: { orientation: 'h', x: 0, y: -0.025, yanchor: 'top' } });
  const scope = root.querySelector('#geo-scope');
  const layout = geoLayout('world');
  function view(points) {
    const p = points[0];
    if (points.every(other => other.lon === p.lon && other.lat === p.lat)) {
      return {center: {lat: p.lat, lon: p.lon}, projection: {type: 'natural earth', scale: 6}};
    }
    const range = key => {
      const values = points.map(pt => pt[key]);
      const min = Math.min(...values), max = Math.max(...values);
      const pad = Math.max(0.5, (max - min) * 0.12);
      const bound = key === 'lat' ? 89.9 : 180;
      return [Math.max(-bound, min - pad), Math.min(bound, max + pad)];
    };
    return {lataxis: {range: range('lat')}, lonaxis: {range: range('lon')}};
  }
  if (geo.query && mode === 'places') Object.assign(layout.geo, view(geo.points));
  const ready = drawChart('chart-geo', traces, layout);
  let relief;
  scope.addEventListener('change', () => relief?.visible() ? relief.region() : Plotly.relayout(el, {geo: geoLayout(scope.value).geo}));
  if (mode === 'countries' || !el.on) return geo;

  const rows = new Map([...root.querySelectorAll('tr[data-place]')].map(row => [row.dataset.place, row]));
  relief = reliefView(root, geo, traces, rows, open);
  setupTimeline(root, el, ready, epochs, relief);
  el.on('plotly_click', ev => {
    const d = ev.points[0].customdata;
    if (d) open(d[0]);
  });
  let active;
  el.on('plotly_hover', ev => {
    active?.classList.remove('geo-active');
    active = rows.get(ev.points[0].customdata?.[0]);
    active?.classList.add('geo-active');
  });
  el.on('plotly_unhover', () => active?.classList.remove('geo-active'));
  traces.forEach((trace, index) => {
    trace.customdata?.forEach(([name], i) => {
      const row = rows.get(name);
      if (!row) return;
      const focus = row.querySelector('.geo-focus');
      focus.addEventListener('click', () => {
        scope.value = 'world';
        if (relief.visible()) return relief.focus(name);
        const point = {lat: trace.lat[i], lon: trace.lon[i]};
        Plotly.relayout(el, {geo: {...geoLayout('world').geo, ...view([point])}});
        el.scrollIntoView({block: 'center', behavior: 'smooth'});
      });
      const mark = on => {
        if (relief.visible()) return relief.mark(name, on);
        const widths = trace.lat.map((_, j) => on && j === i ? 4 : 1);
        Plotly.restyle(el, {'marker.line.width': [widths]}, [index]);
      };
      row.addEventListener('mouseenter', () => mark(true));
      row.addEventListener('mouseleave', () => mark(false));
    });
  });
  return geo;
}
