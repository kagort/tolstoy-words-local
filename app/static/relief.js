// Leaflet EPSG:4326 matches the native Natural Earth raster, including the poles.
const reliefPreferences = {color:110, labels:true, rivers:true, regions:false};
let modernBorderData;
async function modernBorders() {
  if (!modernBorderData) {
    const response = await fetch('/static/relief/borders.json');
    if (!response.ok) throw Error('Borders HTTP ' + response.status);
    modernBorderData = await response.json();
  }
  return modernBorderData;
}

// Find an interior label position on a wide horizontal section, excluding holes.
function territoryLabels(features) {
  const best = new Map();
  for (const {geometry, properties} of features) {
    if (!geometry) continue;
    const polygons = geometry.type === 'Polygon' ? [geometry.coordinates] : geometry.coordinates;
    for (const rings of polygons) {
      if (!rings[0]?.length) continue;
      let south = 90, north = -90;
      for (const [,y] of rings[0]) {
        south = Math.min(south, y);
        north = Math.max(north, y);
      }
      const name = properties.NAME;
      for (const fraction of [0.5, 0.35, 0.65]) {
        const lat = south + fraction * (north - south);
        const crossings = [];
        for (const ring of rings) {
          for (let i = 1; i < ring.length; i++) {
            const [x,y] = ring[i-1], [u,v] = ring[i];
            if ((y > lat) !== (v > lat)) crossings.push(x + (u-x)*(lat-y)/(v-y));
          }
        }
        crossings.sort((a,b) => a-b);
        for (let i = 1; i < crossings.length; i += 2) {
          const width = crossings[i] - crossings[i-1];
          if (width > (best.get(name)?.[3] || 0)) {
            best.set(name, [lat, crossings[i-1] + width/2, name, width]);
          }
        }
      }
    }
  }
  return [...best.values()].sort((a,b) => b[3]-a[3]);
}

function reliefView(root, geo, traces, rows, open) {
  const panel = root.querySelector('#geo-relief');
  const container = root.querySelector('#relief-map');
  const labels = root.querySelector('#relief-labels');
  const color = root.querySelector('#relief-color');
  const route = root.querySelector('#relief-route');
  const scope = root.querySelector('#geo-scope');
  const regions = {
    world:[[-90,-180],[90,180]], europe:[[35,-12],[71,45]], asia:[[0,26],[78,177]],
    africa:[[-36,-18],[38,52]], 'north america':[[7,-168],[80,-52]], 'south america':[[-56,-82],[14,-34]]
  };
  const markers = new Map();
  const names = [];
  let map, observer, lastScope, overlayData, borders, anchors;
  const regionNames = root.querySelector('#relief-regions');
  let captions;
  function overlay(data) {
    if (data === overlayData) return;
    const style = {color:'#633049', weight:1.3, opacity:0.85, fillOpacity:0.04};
    let next;
    if (data?.features) {
      next = L.geoJSON(data, {style, onEachFeature(feature, layer) {
        const title = document.createElement('span');
        title.textContent = feature.properties.NAME;
        layer.bindTooltip(title, {sticky:true});
      }});
    } else if (data) {
      next = L.polyline(data.lines, {...style, interactive:false});
    }
    borders?.remove();
    borders = next;
    overlayData = data;
    anchors = null;
    borders?.addTo(map).bringToBack();
    nameLayer();
  }
  const visible = () => map && !panel.hidden;
  function fit() {
    lastScope = scope.value = 'world';
    map.fitBounds(geo.points.map(p => [p.lat, p.lon]), {padding:[44,44], maxZoom:6, animate:false});
  }
  function region() {
    lastScope = scope.value;
    map.fitBounds(regions[scope.value], {animate:false});
  }
  function nameLayer() {
    const boxes = [];
    for (const {marker, label, radius} of names) {
      const p = map.latLngToContainerPoint(marker.getLatLng());
      const width = label.length * 3.8 + 6;
      const y = p.y - radius - 10;
      const show = labels.checked && map.getBounds().contains(marker.getLatLng()) &&
        !boxes.some(b => Math.abs(p.x-b.x) < width+b.width && Math.abs(y-b.y) < 18);
      if (show) {
        boxes.push({x:p.x, y, width});
        if (!marker.getTooltip()) {
          const text = document.createElement('span');
          text.textContent = label;
          marker.bindTooltip(text, {permanent:true, direction:'top', offset:[0,-radius], className:'relief-name', opacity:1});
        }
      } else if (marker.getTooltip()) marker.unbindTooltip();
    }
    captions.clearLayers();
    if (!overlayData || !regionNames.checked) return;
    anchors ??= overlayData.labels || territoryLabels(overlayData.features);
    const size = map.getSize();
    const scale = map.options.crs.scale(map.getZoom()) / 180;
    for (const [lat, lon, name, span] of anchors) {
      const width = name.length * 3.8 + 6;
      if (span && span * scale < width * 1.7) continue;
      const p = map.latLngToContainerPoint([lat,lon]);
      if (p.x < width || p.x > size.x-width || p.y < 12 || p.y > size.y-12) continue;
      if (boxes.some(b => Math.abs(p.x-b.x) < width+b.width && Math.abs(p.y-b.y) < 22)) continue;
      const text = document.createElement('span');
      text.textContent = name;
      L.tooltip({direction:'center', className:'relief-region', opacity:1, permanent:true})
        .setLatLng([lat,lon]).setContent(text).addTo(captions);
      boxes.push({x:p.x, y:p.y, width});
    }
  }
  function water() {
    const toggle = root.querySelector('#relief-rivers');
    toggle.checked = reliefPreferences.rivers;
    const pane = map.createPane('water');
    pane.style.zIndex = '300';
    pane.style.pointerEvents = 'none';
    const lines = [];
    function draw() {
      reliefPreferences.rivers = toggle.checked;
      for (const [rank, line] of lines) {
        if (toggle.checked && rank <= Math.max(1, map.getZoom() * 2 - 2)) line.addTo(map);
        else line.remove();
      }
    }
    toggle.onchange = draw;
    map.on('zoomend', draw);
    const controller = new AbortController();
    root.addEventListener('geo-dispose', () => controller.abort(), {once:true});
    fetch('/static/relief/rivers.json', {signal:controller.signal})
      .then(response => response.json())
      .then(groups => {
        if (!container.isConnected) return;
        for (const [rank, paths] of Object.entries(groups)) {
          lines.push([Number(rank), L.polyline(paths, {pane:'water', color:'#3188b7',
            weight:rank < 4 ? 1.3 : 0.9, opacity:0.7, interactive:false})]);
        }
        draw();
      }).catch(error => {
        if (error.name !== 'AbortError') root.querySelector('#relief-error').textContent = 'Не удалось загрузить реки.';
      });
  }
  function init() {
    map = L.map(container, {crs:L.CRS.EPSG4326, preferCanvas:true, minZoom:0, maxZoom:8,
      maxBounds:regions.world, maxBoundsViscosity:1, zoomSnap:0.25, zoomDelta:0.5,
      fadeAnimation:false, zoomAnimation:false, attributionControl:false});
    L.control.attribution({prefix:false}).addTo(map);
    const tiles = L.tileLayer('/static/relief/{z}/{x}-{y}.webp', {
      noWrap:true, maxNativeZoom:4, maxZoom:8,
      attribution:'<a href="/static/relief/README.txt" target="_blank" rel="noopener">Natural Earth</a> · Leaflet'
    }).addTo(map);
    tiles.on('tileerror', () => {
      root.querySelector('#relief-error').textContent = 'Часть карты не загрузилась. Обновите страницу.';
    });
    color.value = reliefPreferences.color;
    color.oninput = () => {
      reliefPreferences.color = color.value;
      container.style.setProperty('--relief-color', color.value + '%');
    };
    color.oninput();
    captions = L.layerGroup().addTo(map);
    regionNames.checked = reliefPreferences.regions;
    regionNames.onchange = () => { reliefPreferences.regions = regionNames.checked; nameLayer(); };
    labels.checked = reliefPreferences.labels;
    labels.onchange = () => { reliefPreferences.labels = labels.checked; nameLayer(); };
    root.querySelector('#relief-fit').onclick = fit;
    if (scope.value !== 'world') region();
    else fit();
    water();
    for (const [lon,lat] of geo.background) {
      L.circleMarker([lat,lon], {radius:4, stroke:false, fillColor:'#424d59', fillOpacity:0.35, interactive:false}).addTo(map);
    }
    if (route) {
      const line = L.polyline(geo.route.map(p => [p.lat,p.lon]), {interactive:false, color:'#583d86', weight:2});
      route.checked = traces.find(t => t.mode === 'lines')?.visible !== 'legendonly';
      route.onchange = () => route.checked ? line.addTo(map).bringToBack() : line.remove();
      route.onchange();
    }
    const hover = L.tooltip({direction:'right', offset:[12,0]});
    for (const trace of traces) {
      trace.customdata?.forEach(([name, count, kind, label], i) => {
        const radius = trace.marker.size[i] / 2;
        const marker = L.circleMarker([trace.lat[i],trace.lon[i]], {radius, weight:1.5,
          color:'#fff', fillColor:trace.marker.color, fillOpacity:0.85}).addTo(map);
        markers.set(name,marker);
        marker.on('click', () => open(name));
        marker.on('mouseover', () => {
          const text = document.createElement('span');
          text.textContent = (label || name) + ' · ' + count + (kind ? ' · ' + kind : '');
          hover.setLatLng(marker.getLatLng()).setContent(text).addTo(map);
          rows.get(name)?.classList.add('geo-active');
        });
        marker.on('mouseout', () => { hover.remove(); rows.get(name)?.classList.remove('geo-active'); });
      });
    }
    for (const p of geo.points.slice(0,25)) {
      const marker = markers.get(p.point_key || p.name);
      if (marker) names.push({marker, label:p.name, radius:marker.getRadius()});
    }
    map.on('moveend', nameLayer);
    nameLayer();
    observer = new ResizeObserver(() => { if (visible()) map.invalidateSize({pan:false}); });
    observer.observe(container);
    root.addEventListener('geo-dispose', () => { observer.disconnect(); map.remove(); }, {once:true});
  }
  return {
    visible, region, overlay,
    toggle(on) {
      panel.hidden = !on;
      if (on && !map) init();
      if (on) {
        map.invalidateSize();
        if (lastScope !== scope.value) region();
      }
    },
    focus(name) {
      lastScope = 'world';
      map.setView(markers.get(name).getLatLng(), Math.max(map.getZoom(),6));
      container.scrollIntoView({block:'center',behavior:'smooth'});
    },
    mark(name,on) { markers.get(name)?.setStyle({weight:on ? 4 : 1.5, color:on ? '#192a47' : '#fff'}); }
  };
}
