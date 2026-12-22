// The upload page in headless Chromium. usage: node page_check.js <repoDir> <mode>
//        [text the receiver's log must contain]
// modes: normal | nobuffer | nobufferfrom3 | onlyfilestream | resume | flaky | nostream (see tests/test_page_browser.py)
const { chromium } = require('playwright');
const { spawn } = require('child_process');
const fs = require('fs'), path = require('path'), crypto = require('crypto'), os = require('os');
const [repo, mode, expectLog] = [process.argv[2], process.argv[3] || 'normal', process.argv[4] || ''];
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
    // Simulate Safari's read failures on big files. "part" = a slice of the picked file (or, in resume mode,
    // the duplicate-check samples built from slices), as opposed to the whole File.
    const CH = 16 << 20, slice = Blob.prototype.slice, buf = Blob.prototype.arrayBuffer, stream = Blob.prototype.stream;
    const fail = () => new DOMException('The I/O read operation failed.', 'NotReadableError');
    Blob.prototype.slice = function (a, b, c) {
      const s = slice.call(this, a, b, c); s._off = (this._off || 0) + (a || 0); s._part = true; return s;
    };
    const part = (b) => b._part || (mode === 'resume' && b.size === 12 * 65536);
    const partsOnlyStream = ['onlyfilestream', 'resume', 'flaky', 'nostream'].includes(mode);
    Blob.prototype.arrayBuffer = function () {
      if (part(this) && (mode !== 'nobufferfrom3' || this._off >= 3 * CH)) return Promise.reject(fail());
      return buf.call(this);
    };
    Blob.prototype.stream = function () {
      if ((part(this) && partsOnlyStream) || mode === 'nostream')
        return new ReadableStream({pull(c) { c.error(fail()); }});
      return stream.call(this);
    };
    const rab = FileReader.prototype.readAsArrayBuffer;
    FileReader.prototype.readAsArrayBuffer = function (b) {
      if ((part(b) && partsOnlyStream) || mode === 'nostream') {
        Object.defineProperty(this, 'error', {value: fail()}); setTimeout(() => this.onerror && this.onerror()); return;
      }
      return rab.call(this, b);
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
  console.log(srvLog.split('\n').filter(l => /browser:.*(read|stream|piece)|complete/.test(l)).slice(0, 16).join('\n'));
  fs.rmSync(tmp, { recursive: true, force: true });
  const logged = !expectLog || srvLog.includes(expectLog);
  if (!logged) console.log(`[${mode}] receiver log lacks: ${expectLog}`);
  process.exit(ok && logged ? 0 : 1);
})();
