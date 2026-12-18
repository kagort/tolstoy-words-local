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
let selectedEra = 'modern';
const historicalMaps = new Map();

async function historicalLayer(era) {
  if (!historicalMaps.has(era)) {
    const response = await fetch('/static/history/world_' + era + '.geojson');
    if (!response.ok) throw Error('Map HTTP ' + response.status);
    const data = await response.json();
    data.features = data.features.filter(f => f.properties.NAME);
    data.features.forEach((f, i) => { f.id = String(i); });
    historicalMaps.set(era, data);
  }
  const data = historicalMaps.get(era);
  const names = data.features.map(f => f.properties.NAME);
  const groups = [...new Set(names)];
  return {visible: true, geojson: [data], locations: [data.features.map(f => f.id)],
    text: [names], z: [names.map(name => groups.indexOf(name) % 5)]};
}

function setupTimeline(root, el, ready) {
  const select = root.querySelector('#geo-era');
  const slider = root.querySelector('#geo-timeline');
  const source = root.querySelector('#geo-era-source');
  const status = root.querySelector('#geo-era-status');
  function sync() {
    slider.value = select.selectedIndex;
    slider.setAttribute('aria-valuetext', select.selectedOptions[0].text);
  }
  let current = 'modern';
  let revision = 0;
  async function change() {
    const request = ++revision;
    const era = selectedEra = select.value;
    sync();
    status.textContent = 'Загрузка карты…';
    try {
      await ready;
      const modern = era === 'modern';
      const layer = modern ? {visible: false} : await historicalLayer(era);
      if (request !== revision || !el.isConnected) return;
      await Plotly.update(el, layer, {'geo.showcountries': modern}, [0]);
      if (request !== revision || !el.isConnected) return;
      current = era;
      source.hidden = modern;
      status.textContent = '';
    } catch (error) {
      if (request !== revision || !el.isConnected) return;
      console.error(error);
      selectedEra = select.value = current;
      sync();
      status.textContent = 'Не удалось сменить карту. Повторите попытку.';
    }
  }
  select.addEventListener('change', change);
  slider.addEventListener('input', () => {
    select.selectedIndex = Number(slider.value);
    change();
  });
  select.value = selectedEra;
  sync();
  if (selectedEra !== current) change();
}

function renderGeo(root) {
  const {geo, mode, kindsData, mentions} = JSON.parse(root.querySelector('#geo-data').textContent);
  const open = name => showMarked(mentions + '&name=' + encodeURIComponent(name), 'Упоминания: ' + name);
  root.addEventListener('click', e => {
    if (e.target.closest('.geo-name')) open(e.target.closest('[data-place]').dataset.place);
  });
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
        customdata: pts.map(p => [p.name, p.count, p.label]),
        marker: { size: pts.map(p => 6 + 28 * Math.sqrt(p.count / maxC)), color: palette[k] || cssVar('--accent'), opacity: 0.75,
          line: { width: 1, color: cssVar('--panel') } },
        hovertemplate: '<b>%{customdata[0]}</b><br>упоминаний: %{customdata[1]}<br>%{customdata[2]}<extra></extra>' });
    });
  }
  const geoLayout = scope => ({ geo: { scope, resolution: 110, showcountries: el.layout?.geo?.showcountries ?? true,
    showsubunits: false, countrycolor: cssVar('--border'), showland: true,
    landcolor: cssVar('--accent-soft'), showocean: true, oceancolor: cssVar('--panel'), showlakes: false, coastlinecolor: cssVar('--border'),
    projection: { type: scope === 'world' ? 'natural earth' : 'mercator' }, bgcolor: 'rgba(0,0,0,0)' },
    margin: { l: 0, r: 0, t: 0, b: 0 }, height: 560, legend: { orientation: 'h', x: 0, y: 1.02 } });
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
  scope.addEventListener('change', () => Plotly.relayout(el, {geo: geoLayout(scope.value).geo}));
  if (mode === 'countries' || !el.on) return geo;
  setupTimeline(root, el, ready);

  const rows = new Map([...root.querySelectorAll('tr[data-place]')].map(row => [row.dataset.place, row]));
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
        const point = {lat: trace.lat[i], lon: trace.lon[i]};
        Plotly.relayout(el, {geo: {...geoLayout('world').geo, ...view([point])}});
        el.scrollIntoView({block: 'center', behavior: 'smooth'});
      });
      const mark = on => {
        const widths = trace.lat.map((_, j) => on && j === i ? 4 : 1);
        Plotly.restyle(el, {'marker.line.width': [widths]}, [index]);
      };
      row.addEventListener('mouseenter', () => mark(true));
      row.addEventListener('mouseleave', () => mark(false));
    });
  });
  return geo;
}
