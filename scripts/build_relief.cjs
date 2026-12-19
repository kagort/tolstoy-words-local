// node scripts/build_relief.cjs HYP_HR_SR_W.tif ne_10m_rivers_lake_centerlines.geojson (sharp 0.34.5)
const sharp = require('sharp');
const fs = require('node:fs/promises');
const path = require('node:path');

async function build() {
  const source = process.argv[2];
  const rivers = JSON.parse(await fs.readFile(process.argv[3], 'utf8'));
  const groups = {};
  for (const {geometry, properties} of rivers.features) {
    if (properties.featurecla !== 'River') continue;
    const paths = groups[properties.scalerank] ??= [];
    for (const line of geometry.coordinates) {
      paths.push(line.map(([x,y]) => [Number(y.toFixed(3)), Number(x.toFixed(3))]));
    }
  }
  const root = path.join(__dirname, '../app/static/relief');
  await fs.mkdir(root, {recursive:true});
  await fs.writeFile(path.join(root, 'rivers.json'), JSON.stringify(groups));
  const metadata = await sharp(source).metadata();
  if (metadata.width !== 21600 || metadata.height !== 10800 || metadata.channels !== 3)
    throw Error('Expected Natural Earth HYP_HR_SR_W 21600 × 10800 RGB');
  // EPSG:4326, two tiles at zoom zero. Keep the full resolution for overzoom.
  for (let z = 0; z <= 4; z++) {
    const size = z === 4 ? 675 : 384;
    const height = size * (2 ** z), width = 2 * height;
    const pixels = await sharp(source).resize(width, height).raw().toBuffer();
    const directory = path.join(root, String(z));
    await fs.mkdir(directory, {recursive:true});
    for (let y = 0; y < height / size; y++) {
      const strip = pixels.subarray(y * width * size * 3, (y + 1) * width * size * 3);
      const row = sharp(strip, {raw:{width, height:size, channels:3}});
      for (let x = 0; x < width / size; x++) {
        await row.clone().extract({left:x*size, top:0, width:size, height:size})
          .webp({quality:88}).toFile(path.join(directory, x + '-' + y + '.webp'));
      }
    }
    console.log('Zoom', z, width, height);
  }
}
build().catch(error => { console.error(error); process.exitCode = 1; });
