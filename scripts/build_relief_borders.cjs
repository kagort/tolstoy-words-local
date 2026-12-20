// Reuse the political borders and country labels shipped with the application.
const fs = require('node:fs');
const path = require('node:path');
const world = require('../app/static/topojson/world_110m.json');
const names = new Map(fs.readFileSync(path.join(__dirname, '../app/data/countries_ru.tsv'), 'utf8')
  .trim().split(/\r?\n/).slice(1).map(line => line.split('\t').slice(1)));
const uses = new Map();
const labels = [];
for (const {id, properties, arcs} of world.objects.countries.geometries) {
  // Arcs shared by two different countries exclude the coastline.
  const edges = new Set(arcs.flat(Infinity).map(i => i < 0 ? ~i : i));
  for (const i of edges) uses.set(i, (uses.get(i) || 0) + 1);
  if (properties?.ct && names.has(id)) {
    const [lon, lat] = properties.ct;
    labels.push([lat, lon, names.get(id)]);
  }
}
const {scale, translate} = world.transform;
const lines = [];
for (const [i, count] of uses) {
  if (count < 2) continue;
  let x = 0, y = 0;
  lines.push(world.arcs[i].map(([dx, dy]) => {
    x += dx;
    y += dy;
    return [+(y * scale[1] + translate[1]).toFixed(4), +(x * scale[0] + translate[0]).toFixed(4)];
  }));
}
fs.writeFileSync(path.join(__dirname, '../app/static/relief/borders.json'), JSON.stringify({lines, labels}));
console.log(lines.length, 'border segments,', labels.length, 'country labels');
