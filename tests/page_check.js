// The upload page in headless Chromium. usage: node page_check.js <repoDir> <mode>
// modes: normal | noslice | slicefrom3 | resume | flaky | nostream (see tests/test_page_browser.py)
const { chromium } = require('playwright');
const { spawn } = require('child_process');
const fs = require('fs'), path = require('path'), crypto = require('crypto'), os = require('os');
const [repo, mode] = [process.argv[2], process.argv[3] || 'normal'];
const CH = 16 << 20;
(async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'dd-'));
  const src = path.join(tmp, 'big.bin');
  const size = 5 * CH + 12345;
  fs.writeFileSync(src, crypto.randomBytes(size));
  const port = 20000 + Math.floor(Math.random() * 20000);
  const srv = spawn('python', ['-m', 'dropdock', 'serve', '--allow', '127.0.0.1', '--dest', path.join(tmp, 'out'),
    '--port', String(port), '--key', 'kkkk', '--bind', '127.0.0.1', '--name', 'box'], { cwd: repo });
  let srvLog = ''; srv.stdout.on('data', d => srvLog += d); srv.stderr.on('data', d => srvLog += d);
  await new Promise(r => setTimeout(r, 1500));
  const browser = await chromium.launch();
  const page = await browser.newPage();
  const errors = []; page.on('pageerror', e => errors.push(e.message));
  if (mode !== 'normal') await page.addInitScript((mode) => {
    // simulate Safari: reading slices of the picked file fails (all of them, or from piece 3 on)
    const CH = 16 << 20, orig = Blob.prototype.arrayBuffer, slice = Blob.prototype.slice;
    Blob.prototype.slice = function (a, b, c) { const s = slice.call(this, a, b, c); s._off = (this._off || 0) + (a || 0); s._fromFile = this instanceof File || this._fromFile; return s; };
    Blob.prototype.arrayBuffer = function () {
      if ((this._fromFile || (mode === 'resume' && this.size === 12 * 65536)) && (mode === 'noslice' || mode === 'resume' || mode === 'nostream' || mode === 'flaky' || this._off >= 3 * CH))
        return Promise.reject(new DOMException('The I/O read operation failed.', 'NotReadableError'));
      return orig.call(this);
    };
    if (mode === 'nostream') Blob.prototype.stream = function () {
      return new ReadableStream({pull(c) { c.error(new DOMException('The I/O read operation failed.', 'NotReadableError')); }});
    };
    if (mode === 'flaky') {  // the first upload of piece 2 loses its connection
      const send = XMLHttpRequest.prototype.send, open = XMLHttpRequest.prototype.open; let failed = false;
      XMLHttpRequest.prototype.open = function (m, u) { this._u = u; return open.apply(this, arguments); };
      XMLHttpRequest.prototype.send = function (b) {
        if (!failed && /index=2/.test(this._u)) { failed = true; setTimeout(() => this.onerror(), 10); return; }
        return send.call(this, b);
      };
    }
  }, mode);
  const url = `http://127.0.0.1:${port}/kkkk/`;
  await page.goto(url);
  if (mode === 'resume') {
    // pre-send pieces 1 and 4 straight to the server, so the page must send only the rest
    const data = fs.readFileSync(src);
    for (const i of [1, 4]) {
      const r = await fetch(`${url}put?name=big.bin&size=${size}&fp=&index=${i}`, { method: 'PUT', body: data.subarray(i * CH, (i + 1) * CH) });
      if (!r.ok) throw new Error('pre-put ' + r.status);
    }
  }
  await page.setInputFiles('#p', src);
  await page.waitForFunction(() => /done|could not|error/i.test(document.querySelector('.f .s')?.textContent || ''), null, { timeout: 60000 });
  const status = await page.textContent('.f .s');
  await browser.close(); srv.kill();
  const out = path.join(tmp, 'out', 'big.bin');
  const ok = fs.existsSync(out) && crypto.createHash('sha256').update(fs.readFileSync(out)).digest('hex') ===
             crypto.createHash('sha256').update(fs.readFileSync(src)).digest('hex');
  console.log(`[${mode}] page: ${status}\n[${mode}] file identical: ${ok}  js errors: ${errors.length ? errors : 'none'}`);
  console.log(srvLog.split('\n').filter(l => /browser:.*(read|stream|piece)|complete/.test(l)).slice(0, 12).join('\n'));
  fs.rmSync(tmp, { recursive: true, force: true });
  process.exit(ok ? 0 : 1);
})();
