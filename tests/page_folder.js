// Picking and dropping folders on the upload page in headless Chromium. usage: node page_folder.js <repoDir>
const { chromium } = require('playwright');
const { spawn } = require('child_process');
const fs = require('fs'), path = require('path'), os = require('os'), assert = require('assert');
(async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'dd-')), out = path.join(tmp, 'out');
  const src = path.join(tmp, 'Trip'), want = {};
  const add = (rel, data) => {
    const p = path.join(src, rel); fs.mkdirSync(path.dirname(p), { recursive: true });
    fs.writeFileSync(p, data); want[path.join('Trip', rel)] = data;
  };
  for (let i = 0; i < 30; i++) add(`day ${i % 2}/n${i}.txt`, 'file ' + i);
  add('day 0/same.txt', 'copy'); add('day 1/same.txt', 'copy'); add('empty.txt', '');
  fs.writeFileSync(path.join(src, '.DS_Store'), 'junk');
  const port = 20000 + Math.floor(Math.random() * 20000);
  const srv = spawn('python', ['-m', 'dropdock', 'serve', '--allow', '127.0.0.1', '--dest', out,
    '--port', String(port), '--key', 'kkkk', '--bind', '127.0.0.1', '--name', 'box'], { cwd: process.argv[2] });
  const browser = await chromium.launch();
  try {
    await new Promise((ok) => srv.stdout.once('data', ok));
    const page = await browser.newPage(), errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.goto(`http://127.0.0.1:${port}/kkkk/`);
    const finished = (n) => page.waitForFunction((n) => jobs.length === n && jobs.every(over) && document.querySelector('#sum-t').textContent === 'All done',
      n, { timeout: 30000 });
    await page.setInputFiles('#pd', src);
    await finished(33);
    for (const [rel, data] of Object.entries(want)) assert.strictEqual(fs.readFileSync(path.join(out, rel), 'utf8'), data, rel);
    assert(!fs.existsSync(path.join(out, 'Trip', '.DS_Store')));
    assert.deepStrictEqual(fs.readdirSync(path.join(out, '.partial')), []);
    assert.strictEqual(await page.locator('.f').count(), 1);  // one card for the folder
    assert.match(await page.textContent('.f .s'), /33 files saved on box/);
    await page.click('text=Show files');
    assert.strictEqual(await page.locator('.in .f').count(), 33);
    // the same folder again: everything is in place already
    await page.setInputFiles('#pd', src);
    await finished(66);
    assert.match(await page.locator('#list > .f').nth(1).locator('.s').first().textContent(), /all 33 files already there/);
    // a dropped folder (directory entries can't be made from a script, so stand-ins with the same methods)
    await page.evaluate(async () => {
      const file = (p) => ({ isDirectory: false, fullPath: p, file: (ok) => ok(new File(['dropped ' + p], p.split('/').pop())) });
      const dir = (p, items) => ({ isDirectory: true, fullPath: p, name: p.split('/').pop(), createReader: () => {
        const left = [items.slice(0, 2), items.slice(2), []]; return { readEntries: (ok) => ok(left.shift()) }; } });
      const got = [];
      await walk(dir('/Drop', [file('/Drop/a'), file('/Drop/b'), dir('/Drop/sub', [file('/Drop/sub/c')])]), got);
      add(got);
    });
    await finished(69);
    assert.strictEqual(fs.readFileSync(path.join(out, 'Drop', 'sub', 'c'), 'utf8'), 'dropped /Drop/sub/c');
    assert.deepStrictEqual(errors, []);
    console.log('ok');
  } finally { await browser.close(); srv.kill(); fs.rmSync(tmp, { recursive: true, force: true }); }
})().catch(e => { console.log(e); process.exit(1); });
