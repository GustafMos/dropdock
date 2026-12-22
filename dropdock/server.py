"""dropdock server: a resumable, fast upload page for sending big files to this computer.

    python server.py --allow 192.168.1.0/24 --dest ~/Downloads/dropdock

Open the printed link on the other device (phone, laptop, tablet), pick files or a folder, and they upload as 16 MB
pieces, 4 at a time, over kept-alive connections. If the connection drops or the tab reloads, pick the same
files again and only the missing pieces are sent. Partial data lives in <dest>/.partial/<name>.<size>.part
(plus a .json sidecar listing the pieces that arrived) and is moved to <dest>/<name> only when every piece
is there. .partial itself is removed when nothing is left in it. Before uploading, the page asks whether this computer already has the file (same size and 12
sampled blocks) and skips it if so.

Only clients in --allow (IP addresses or networks) may connect, and every request needs the secret key in
the URL. Traffic is plain HTTP: use it on a network you trust, or over a VPN such as Tailscale/WireGuard.

This file has no dependencies outside the Python standard library and can be copied and run on its own.
"""
import argparse
import collections
import hashlib
import html
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import socketserver
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

__version__ = "0.2.0"

CHUNK = 16 << 20
LOCK = threading.Lock()
SAMPLE_N, SAMPLE_L = 12, 65536
MAX_SIZE = 1 << 42   # 4 TB per file
MAX_CONN = 64        # connections served at once
KEEP_DAYS = 30       # an unfinished upload nobody continued for this long is deleted
SMALL = 1 << 20      # files in a folder below this size are only skipped if they are already in place

PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark light">
<title>Send to __HOST__</title>
<style>
:root{--bg:#101412;--card:#181e1b;--fg:#edf2ee;--mut:#98a49c;--line:#2a332e;--bar:#2a332e;--acc:#56c271;--on:#07210f;--soft:#1c2b21;--err:#ff8078}
@media (prefers-color-scheme: light){:root{--bg:#f4f6f4;--card:#fff;--fg:#17201a;--mut:#5d6a61;--line:#dde3de;--bar:#e3e9e4;--acc:#1f8543;--on:#fff;--soft:#e6f3ea;--err:#bf2b23}}
*{box-sizing:border-box}
body{background:var(--bg);color:var(--fg);font:16px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif;margin:0 auto;padding:28px 16px 48px;max-width:680px}
svg{display:block;width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
h1{font-size:26px;line-height:1.2;letter-spacing:-.01em;margin:0 0 20px;overflow-wrap:anywhere}
.tip{color:var(--mut);font-size:14px;margin:12px 2px 0}
.warn{color:var(--err);margin:0 0 16px}
.zone{background:var(--card);border:1.5px dashed var(--line);border-radius:16px;padding:20px}
.zone.over{border-color:var(--acc);background:var(--soft)}
.picks{display:flex;gap:10px;flex-wrap:wrap}
label.pick{flex:1 1 180px;display:flex;align-items:center;justify-content:center;gap:10px;min-height:56px;padding:12px 16px;border-radius:12px;font-weight:600;cursor:pointer;background:var(--acc);color:var(--on)}
label.pick.alt{background:var(--soft);color:var(--fg)}
label.pick:hover{filter:brightness(1.07)}
label.pick:focus-within,button:focus-visible{outline:2px solid var(--fg);outline-offset:2px}
input{position:absolute;opacity:0;width:1px;height:1px;pointer-events:none}
.drop{display:none;color:var(--mut);font-size:14px;text-align:center;margin:14px 0 0}
@media (hover:hover) and (pointer:fine){.drop{display:block}}
#sum{position:sticky;top:0;z-index:1;background:var(--bg);padding:16px 0 12px;margin-top:8px}
#sum .t{display:flex;justify-content:space-between;gap:12px;font-weight:600}
#sum .d{color:var(--mut);font-size:14px;font-variant-numeric:tabular-nums}
[hidden]{display:none!important}
#list{margin-top:16px}#sum:not([hidden])+#list{margin-top:0}
.f{margin:0 0 10px;padding:14px;background:var(--card);border:1px solid var(--line);border-radius:14px}
.top{display:flex;gap:12px;align-items:flex-start}
.ic{flex:none;color:var(--mut)}.done>.top>.ic,.skipped>.top>.ic{color:var(--acc)}.error>.top>.ic{color:var(--err)}
.x{flex:1;min-width:0}.n{overflow-wrap:anywhere;font-weight:600}
.s::first-letter{text-transform:uppercase}.s{color:var(--mut);font-size:14px;margin-top:2px;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}
.error>.top .s,.retry>.top .s{color:var(--err)}
.pc{flex:none;color:var(--mut);font-size:14px;font-variant-numeric:tabular-nums}
.b{height:6px;background:var(--bar);border-radius:3px;margin-top:10px;overflow:hidden}
.b i{display:block;height:100%;width:0;background:var(--acc);border-radius:3px;transition:width .2s}
.error>.b i{background:var(--err)}
@media (prefers-reduced-motion:reduce){.b i{transition:none}}
.acts{display:flex;gap:8px;flex-wrap:wrap}.acts button{margin-top:10px}
button{font:inherit;font-size:14px;font-weight:600;color:var(--fg);background:var(--soft);border:0;border-radius:8px;padding:8px 12px;min-height:36px;cursor:pointer}
.in{margin-top:12px;max-height:50vh;overflow:auto;border-top:1px solid var(--line)}
.in .f{border:0;border-radius:0;margin:0;padding:10px 2px;background:none}.in .ic{display:none}.in .n{font-weight:500;font-size:14px}
</style></head><body>
<svg style="display:none"><symbol id="i-file" viewBox="0 0 24 24"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z M14 3v5h5"/></symbol>
<symbol id="i-folder" viewBox="0 0 24 24"><path d="M3 7a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></symbol>
<symbol id="i-ok" viewBox="0 0 24 24"><path d="M5 12.5l4.5 4.5L19 7.5"/></symbol>
<symbol id="i-bad" viewBox="0 0 24 24"><path d="M12 7v6 M12 16.8v.2"/><circle cx="12" cy="12" r="9"/></symbol></svg>
<h1>Send to __HOST__</h1>
<div class="zone" id="zone">
<div class="picks">
<label class="pick"><svg><use href="#i-file"/></svg>Choose files<input id="p" type="file" multiple></label>
<label class="pick alt" id="dirpick"><svg><use href="#i-folder"/></svg>Choose a folder<input id="pd" type="file" webkitdirectory multiple></label>
</div>
<p class="drop">or drop files and folders here</p>
</div>
<p class="tip">Keep this tab open and the screen on while it runs. If it stops, pick the same files or folder again and it continues where it left off.</p>
<div id="sum" hidden><div class="t"><span id="sum-t"></span><span id="sum-p"></span></div><div class="d" id="sum-d"></div><div class="b"><i id="sum-b"></i></div></div>
<div id="list"></div>
<script>
const KEY = location.pathname.split('/')[1];
const HOST = __HOSTJS__;
// report what happens in the browser to the server's console (helps when a phone screen misbehaves)
const log = (m) => { try { navigator.sendBeacon('/' + KEY + '/log', String(m).slice(0, 1000)); } catch (e) {} };
window.onerror = (m, src, line) => log('JS error: ' + m + ' line ' + line);
window.onunhandledrejection = (e) => log('JS rejection: ' + (e.reason && e.reason.message || e.reason));
document.addEventListener('visibilitychange', () => log('page ' + document.visibilityState));
log('page loaded: ' + navigator.userAgent);
if (/Firefox/.test(navigator.userAgent) && /Android/.test(navigator.userAgent)) {
  const w = document.createElement('p'); w.className = 'warn';
  w.textContent = 'Firefox for Android copies every picked file before uploading, so big files freeze it. Open this link in Chrome or Samsung Internet instead.';
  document.querySelector('h1').after(w);
}
const $ = (id) => document.getElementById(id);
$('p').onclick = () => log('file picker opened');
$('pd').onclick = () => log('folder picker opened');
if (!('webkitdirectory' in $('pd'))) $('dirpick').hidden = true;  // this browser can't pick folders
// names this page in the receiving window, which marks its files as interrupted when the page closes
const TAB = Math.random().toString(36).slice(2, 12);
addEventListener('pagehide', () => { try { navigator.sendBeacon('/' + KEY + '/bye?tab=' + TAB); } catch (e) {} });
const PAR = 4;  // pieces in flight at once
const PIECE = 16 << 20;
const q = (o) => Object.entries(o).map(([k, v]) => k + '=' + encodeURIComponent(v)).join('&');
const fmt = (b) => b >= 1e9 ? (b / 1e9).toFixed(2) + ' GB' : b >= 1e6 ? (b / 1e6).toFixed(0) + ' MB' : Math.ceil(b / 1e3) + ' KB';
const left = (sec) => sec < 60 ? 'under a minute left' : sec < 5400 ? Math.ceil(sec / 60) + ' min left' : (sec / 3600).toFixed(1) + ' h left';
const files = (n) => n + (n === 1 ? ' file' : ' files');
const sleep = (ms) => new Promise(r => setTimeout(r, ms));
let queue = [], load = 0, checking = Promise.resolve();
const streamed = new WeakSet();  // files that must be read through File.stream() (see send)
// Same sample positions as the server: N blocks of L bytes spread evenly over the file (whole file if small).
const N = 12, L = 65536;
// A 64-bit fingerprint of the sampled blocks: tells two different files with the same name and size apart.
function cyrb53(b) {
  let h1 = 0xdeadbeef, h2 = 0x41c6ce57;
  for (let i = 0; i < b.length; i++) { h1 = Math.imul(h1 ^ b[i], 2654435761); h2 = Math.imul(h2 ^ b[i], 1597334677); }
  h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909);
  h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909);
  return (h2 >>> 0).toString(16).padStart(8, '0') + (h1 >>> 0).toString(16).padStart(8, '0');
}
function sampleBlob(f) {
  if (f.size <= N * L) return f.slice(0);
  const parts = [];
  for (let i = 0; i < N; i++) { const o = Math.floor(i * (f.size - L) / (N - 1)); parts.push(f.slice(o, o + L)); }
  return new Blob(parts);
}
// Reading part of a picked file. Blob.arrayBuffer() is the fast way, but Safari can refuse it on parts of
// files over 4 GB (NotReadableError) while another way of reading the same bytes still works. Try each way in
// turn, remember per file the first one that works, and log it: the receiver's log then says what this
// browser can do. When none works, the caller falls back to reading the whole file front to back.
const READERS = [
  ['arrayBuffer', (b) => b.arrayBuffer()],
  ['stream', async (b) => {
    const out = new Uint8Array(b.size), rd = b.stream().getReader();
    for (let off = 0; ;) {
      const r = await rd.read();
      if (r.done) { if (off !== b.size) throw new DOMException('short read', 'NotReadableError'); return out.buffer; }
      out.set(r.value, off); off += r.value.byteLength;
    }
  }],
  ['FileReader', (b) => new Promise((res, rej) => {
    const fr = new FileReader();
    fr.onload = () => res(fr.result);
    fr.onerror = () => rej(fr.error || new DOMException('read failed', 'NotReadableError'));
    fr.readAsArrayBuffer(b);
  })],
];
const readerOf = new WeakMap(), announced = new WeakMap();  // file -> index into READERS of the way to use
async function readBlob(f, b) {
  let err = new DOMException('no way of reading this file works', 'NotReadableError');
  for (let k = readerOf.get(f) || 0; k < READERS.length; k++) {
    try {
      const buf = await READERS[k][1](b);
      if (k && announced.get(f) !== k) { announced.set(f, k); log('reading ' + f.name + ' with ' + READERS[k][0]); }
      return buf;
    } catch (e) {
      err = e;
      if ((readerOf.get(f) || 0) <= k) {
        readerOf.set(f, k + 1);
        log(READERS[k][0] + ' could not read part of ' + f.name + ': ' + (e.name || '') + ' ' + (e.message || e));
      }
    }
  }
  throw err;
}
// ---- what the page shows. A job is one file; files picked as a folder share one card.
const jobs = [], groups = [], dirty = new Set();
let painting = false, moved = 0, marks = [];  // marks: [time, bytes sent] of the last seconds, for the speed
const icon = (el, name) => { if (el._i !== name) { el._i = name; el.innerHTML = '<svg><use href="#i-' + name + '"/></svg>'; } };
function card(name, kind) {
  const d = document.createElement('div'); d.className = 'f';
  d.innerHTML = '<div class="top"><span class="ic"></span><div class="x"><div class="n"></div><div class="s"></div></div>' +
                '<span class="pc"></span></div><div class="b"><i></i></div><div class="acts"></div>';
  d.querySelector('.n').textContent = name;
  icon(d.querySelector('.ic'), kind);
  return d;
}
function fill(d, kind, state, text, frac) {
  d.className = 'f ' + state;
  d.querySelector('.s').textContent = text;
  d.querySelector('.b i').style.width = (frac * 100).toFixed(1) + '%';
  d.querySelector('.pc').textContent = state === 'sending' || state === 'retry' ? Math.floor(frac * 100) + '%' : '';
  icon(d.querySelector('.ic'), state === 'done' || state === 'skipped' ? 'ok' : state === 'error' ? 'bad' : kind);
}
const button = (d, text, act) => {
  const b = document.createElement('button'); b.textContent = text; b.onclick = () => act(b);
  d.querySelector('.acts').appendChild(b); return b;
};
const over = (j) => j.state === 'done' || j.state === 'skipped';
const frac = (j) => over(j) ? 1 : j.f.size ? j.bytes / j.f.size : 0;
function set(j, state, text, bytes) {
  j.state = state; j.text = text;
  if (bytes !== undefined) j.bytes = bytes;
  if (over(j)) j.bytes = j.f.size;
  dirty.add(j);
  // drawn at most once per frame: a folder can hold thousands of files
  if (!painting) { painting = true; requestAnimationFrame(paint); }
}
function paint() {
  painting = false;
  const gs = new Set();
  for (const j of dirty) {
    if (j.el) {
      fill(j.el, 'file', j.state, j.text, frac(j));
      if (j.state !== 'skipped') j.el.querySelector('.acts').textContent = '';
      else if (!j.el.querySelector('button')) button(j.el, 'Send anyway', () => again([j]));
    }
    if (j.group) gs.add(j.group);
  }
  dirty.clear();
  gs.forEach(paintGroup);
  paintSum();
}
function tally(js) {
  const t = {n: js.length, size: 0, bytes: 0, done: 0, skipped: 0, error: 0, sending: 0, retry: 0, checking: 0, waiting: 0};
  for (const j of js) { t.size += j.f.size; t.bytes += j.bytes; t[j.state]++; if (j.state === 'error') t.bytes -= j.bytes; }
  t.open = t.n - t.done - t.skipped - t.error;
  return t;
}
function paintGroup(g) {
  const t = tally(g.jobs), extra = t.skipped ? ' \u00b7 ' + t.skipped + ' already there (skipped)' : '';
  const first = t.error && g.jobs.find(j => j.state === 'error');
  let state, text;
  if (t.open) {
    state = t.sending ? 'sending' : t.retry ? 'retry' : 'waiting';
    text = t.retry && !t.sending ? g.jobs.find(j => j.state === 'retry').text
      : (t.done + t.skipped) + ' of ' + files(t.n) + ' \u00b7 ' + fmt(t.bytes) + ' / ' + fmt(t.size) + extra;
  } else {
    state = t.error ? 'error' : 'done';
    text = t.done ? 'done \u00b7 ' + files(t.done) + ' saved on ' + HOST + extra
      : t.skipped ? 'all ' + files(t.skipped) + ' already there (skipped)' : '';
  }
  if (t.error) text += (text ? ' \u00b7 ' : '') + files(t.error) + ' failed: ' + first.name + ': ' + first.text;
  fill(g.el, 'folder', state, text, t.size ? t.bytes / t.size : t.open ? 0 : 1);
  g.again.hidden = !t.skipped || t.open > 0;
}
function toggleGroup(g) {
  let box = g.el.querySelector('.in');
  if (box) { box.remove(); g.jobs.forEach(j => { j.el = null; }); g.show.textContent = 'Show files'; return; }
  box = document.createElement('div'); box.className = 'in';
  const rank = {error: 0, retry: 1, sending: 1}, r = (j) => rank[j.state] ?? 2;
  const some = g.jobs.slice().sort((a, b) => r(a) - r(b)).slice(0, 300);
  for (const j of some) {
    j.el = card((j.dir + '/' + j.name).slice(g.name.length + 1), 'file');
    box.appendChild(j.el); set(j, j.state, j.text);
  }
  if (g.jobs.length > some.length) {
    const m = document.createElement('p'); m.className = 'tip'; m.textContent = 'and ' + files(g.jobs.length - some.length) + ' more';
    box.appendChild(m);
  }
  g.el.appendChild(box); g.show.textContent = 'Hide files';
}
function paintSum() {
  if (jobs.length < 2) return;
  const t = tally(jobs), now = Date.now(), f = t.size ? t.bytes / t.size : t.open ? 0 : 1;
  marks.push([now, moved]);
  while (marks.length > 2 && now - marks[0][0] > 8000) marks.shift();
  const rate = (moved - marks[0][1]) / Math.max((now - marks[0][0]) / 1000, 0.5);
  $('sum').hidden = false;
  $('sum-t').textContent = t.open ? 'Sending ' + files(t.n) : t.error ? files(t.error) + ' could not be sent' : 'All done';
  $('sum-p').textContent = Math.floor(f * 100) + '%';
  $('sum-d').textContent = (t.done + t.skipped) + ' of ' + t.n + ' finished \u00b7 ' + fmt(t.bytes) + ' / ' + fmt(t.size) +
    (t.open && rate > 1000 ? ' \u00b7 ' + (rate / 1e6).toFixed(1) + ' MB/s \u00b7 ' + left((t.size - t.bytes) / rate) : '');
  $('sum-b').style.width = (f * 100).toFixed(1) + '%';
}

// ---- picking files and folders
$('p').onchange = $('pd').onchange = (e) => {
  const picked = [...e.target.files].map(f => ({f, path: f.webkitRelativePath || f.name}));
  e.target.value = '';
  add(picked);
};
const zone = $('zone');
let hover = 0;
const dragsFiles = (e) => e.dataTransfer && [...e.dataTransfer.types].includes('Files');
addEventListener('dragenter', (e) => { if (dragsFiles(e)) { hover++; zone.classList.add('over'); } });
addEventListener('dragleave', (e) => { if (dragsFiles(e) && --hover <= 0) { hover = 0; zone.classList.remove('over'); } });
addEventListener('dragover', (e) => { if (dragsFiles(e)) e.preventDefault(); });
addEventListener('drop', async (e) => {
  if (!dragsFiles(e)) return;
  e.preventDefault(); hover = 0; zone.classList.remove('over');
  // the dropped items are only readable during this event: take them all before the first await
  const got = [...e.dataTransfer.items].filter(i => i.kind === 'file')
    .map(i => ({entry: i.webkitGetAsEntry && i.webkitGetAsEntry(), f: i.getAsFile()}));
  const out = [];
  for (const g of got) {
    if (g.entry && g.entry.isDirectory) await walk(g.entry, out);
    else if (g.f) out.push({f: g.f, path: g.f.name});
  }
  add(out);
});
async function walk(dir, out) {
  try {
    const reader = dir.createReader();
    while (true) {  // readEntries hands out at most 100 entries at a time
      const part = await new Promise((ok, no) => reader.readEntries(ok, no));
      if (!part.length) break;
      for (const x of part) {
        if (x.isDirectory) await walk(x, out);
        else out.push({f: await new Promise((ok, no) => x.file(ok, no)), path: x.fullPath.replace(/^\//, '')});
      }
    }
  } catch (err) { log('could not read all of folder ' + dir.fullPath + ': ' + (err.message || err)); alertRow(dir.name); }
}
function alertRow(name) {
  const d = card(name, 'folder');
  fill(d, 'folder', 'error', 'this browser could not read everything in this folder - drop it again to retry', 0);
  $('list').prepend(d);
}
const JUNK = /^(\.DS_Store|Thumbs\.db|desktop\.ini|\._.*)$/i;  // what the OS leaves in folders
function add(picked) {
  const fresh = [], byTop = new Map();
  for (const {f, path} of picked) {
    const cut = path.lastIndexOf('/'), dir = cut < 0 ? '' : path.slice(0, cut), name = path.slice(cut + 1);
    if (dir && JUNK.test(name)) continue;
    const j = {f, dir, name, fp: '', state: 'checking', text: '', bytes: 0, group: null, el: null};
    fresh.push(j);
    if (dir) {
      const top = dir.split('/')[0];
      if (!byTop.has(top)) byTop.set(top, []);
      byTop.get(top).push(j);
    }
  }
  log('picked ' + files(fresh.length) + ' (' + fmt(fresh.reduce((a, j) => a + j.f.size, 0)) + '): ' +
      fresh.slice(0, 20).map(j => (j.dir ? j.dir + '/' : '') + j.name + ' ' + fmt(j.f.size)).join(', '));
  if (!fresh.length) return;
  for (const [name, js] of byTop) {
    const g = {name, jobs: js, el: card(name, 'folder')};
    g.show = button(g.el, 'Show files', () => toggleGroup(g));
    g.again = button(g.el, 'Send skipped files anyway', () => again(g.jobs.filter(j => j.state === 'skipped')));
    g.again.hidden = true;
    js.forEach(j => { j.group = g; });
    groups.push(g); $('list').appendChild(g.el);
  }
  for (const j of fresh) {
    if (!j.group) { j.el = card(j.name, 'file'); $('list').appendChild(j.el); }
    jobs.push(j);
    set(j, 'checking', 'checking whether ' + HOST + ' already has it...');
  }
  checking = checking.then(() => check(fresh));
}
function again(js) { js.forEach(j => { set(j, 'waiting', 'waiting', 0); queue.push(j); }); run(); }
// Tell the receiving window what is coming, then ask for every file whether it is already there and send
// the ones that aren't. Several checks run at once: a folder can hold thousands of files.
async function check(js) {
  for (let i = 0; i < js.length; i += 500) {
    const list = js.slice(i, i + 500).map(j => [j.dir, j.name, j.f.size]);
    try { await call('/announce?tab=' + TAB, {method: 'POST', body: JSON.stringify(list)}); }
    catch (err) { log('announce failed: ' + err.message); }  // only the receiving window's list needs it
  }
  let at = 0;
  const lane = async () => { while (at < js.length) await checkOne(js[at++]); };
  await Promise.all([lane(), lane(), lane(), lane()]);
}
async function checkOne(j) {
  let r = null, body = null;
  try { body = new Uint8Array(await readBlob(j.f, sampleBlob(j.f))); j.fp = cyrb53(body); }
  catch (err) {
    // Some browsers (Safari with files over 4 GB) can't read parts of the file: skip the check, don't
    // send a body the browser can't read (that only makes the connection drop).
    log('could not read samples of ' + j.name + ': ' + (err.name || '') + ' ' + (err.message || err));
  }
  for (let t = 0; t < 5 && !r && body; t++) {
    try { r = await call('/check?' + q({dir: j.dir, name: j.name, size: j.f.size, fp: j.fp}), {method: 'POST', body: body}); }
    catch (err) {
      if (err.status === 400) break;  // a name it won't take: sending it shows the reason
      log('check failed: ' + err.message); set(j, 'retry', 'check failed, retrying...'); await sleep(2000);
    }
  }
  if (r && r.dup) set(j, 'skipped', 'already there as ' + r.dup + ' (skipped)');
  else { set(j, 'waiting', 'waiting'); queue.push(j); run(); }
}
async function call(path, opts) {
  const r = await fetch('/' + KEY + path, opts);
  if (!r.ok) {
    let msg = 'HTTP ' + r.status;
    try { const j = await r.json(); if (j.error) msg = j.error; } catch (e) {}
    const err = new Error(msg); err.status = r.status; throw err;
  }
  return r.json();
}
// One piece over XMLHttpRequest, because fetch can't report upload progress: on a slow link a 16 MB piece
// takes minutes, and without progress the page looks stuck at 0 MB/s.
function putPiece(path, body, onProgress) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open('PUT', '/' + KEY + path);
    x.upload.onprogress = (e) => onProgress(e.loaded);
    x.onload = () => {
      let j = null;
      try { j = JSON.parse(x.responseText); } catch (e) {}
      if (x.status >= 200 && x.status < 300 && j) return resolve(j);
      const err = new Error(j && j.error || 'HTTP ' + x.status); err.status = x.status; reject(err);
    };
    x.onerror = x.ontimeout = x.onabort = () => { const err = new Error('network error'); err.status = 0; reject(err); };
    x.send(body);
  });
}
// Big files go one at a time, 4 pieces at once. Files of a single piece go 4 at a time instead, so a folder
// of small files doesn't wait for one round trip after another.
function run() {
  while (queue.length) {
    const j = queue[0], w = j.f.size > PIECE ? PAR : 1;
    if (load && load + w > PAR) return;
    queue.shift(); load += w;
    send(j).catch(err => fatal(j, 'unexpected error: ' + (err.message || err))).then(() => { load -= w; run(); });
  }
}
function fatal(j, text) {
  set(j, 'error', text);
  call('/fail?' + q({dir: j.dir, name: j.name, size: j.f.size}), {method: 'POST', body: text}).catch(() => {});
}
async function send(j) {
  const f = j.f, id = {dir: j.dir, name: j.name, size: f.size, fp: j.fp};
  const finish = (note) => set(j, 'done', 'done \u00b7 ' + fmt(f.size) + ' saved on ' + HOST + (note ? ' (' + note + ')' : ''));
  let fails = 0;
  while (true) {
    let s;
    try { s = await call('/status?' + q(id)); fails = 0; }
    catch (err) {
      if (err.status === 400 || err.status === 507) { fatal(j, err.message); return; }
      fails++;
      set(j, 'retry', HOST + ' not reachable, retrying (' + fails + ')...');
      await sleep(Math.min(30000, 1000 * fails));
      continue;
    }
    if (s.done) return finish(s.note);
    const CH = s.chunk, total = s.total, todo = s.missing.slice();
    let have = total - todo.length, errs = 0, result = null, sentDone = 0, reading = 0, traced = 0;
    const flying = {};  // piece index -> bytes of it sent so far
    const t0 = Date.now();
    if (total > 1) log('sending ' + f.name + ': ' + todo.length + ' of ' + total + ' pieces missing');
    const show = () => {
      const inFlight = Object.values(flying).reduce((a, b) => a + b, 0);
      const bytes = Math.min(have * CH + inFlight, f.size), sent = sentDone + inFlight;
      const rate = sent / Math.max((Date.now() - t0) / 1000, 0.001);
      set(j, 'sending', fmt(bytes) + ' / ' + fmt(f.size) + ' \u00b7 ' + (rate / 1e6).toFixed(1) + ' MB/s' +
        (rate > 0 ? ' \u00b7 ' + left((f.size - bytes) / rate) : '') +
        (reading && !inFlight ? ' \u00b7 reading the file...' : ''), bytes);
    };
    show();
    // if nothing moves for a minute, say so on the page and in the receiver's log
    const watch = setInterval(() => {
      if (result) return clearInterval(watch);
      log('still waiting on ' + f.name + ': ' + reading + ' piece(s) being read, ' + Object.keys(flying).length +
          ' being sent (' + fmt(Object.values(flying).reduce((a, b) => a + b, 0)) + ' of them sent)');
    }, 60000);
    // Where the next piece comes from. Normally each piece is read on its own (readBlob), so 4 can be read at
    // once and a resume reads only what is missing. If no way of reading a piece works (seen in Safari with
    // files over 4 GB), this file switches to one sequential File.stream() that skips the pieces the computer
    // already has: slower, since pieces are then read one after another, but it still gets there.
    const need = new Set(todo), retry = [];
    let next = null;  // set once this file reads through a stream
    const useStream = () => {
      if (next) return;
      streamed.add(f);
      todo.length = 0;
      const reader = f.stream().getReader();
      let index = 0, pending = [], pendingLen = 0, ended = false, chain = Promise.resolve();
      const one = async () => {
        while (true) {
          if (!need.size) return null;  // nothing left to send: don't read the rest
          while (pendingLen < CH && !ended) {
            const r = await reader.read();
            if (r.done) ended = true; else { pending.push(r.value); pendingLen += r.value.byteLength; }
          }
          if (!pendingLen) return null;
          const n = Math.min(CH, pendingLen), i = index++, keep = need.delete(i);
          const out = keep ? new Uint8Array(n) : null;
          for (let off = 0; off < n;) {
            const c = pending[0], take = Math.min(c.byteLength, n - off);
            if (keep) out.set(c.subarray(0, take), off);
            off += take;
            if (take === c.byteLength) pending.shift(); else pending[0] = c.subarray(take);
          }
          pendingLen -= n;
          if (keep) return {i, buf: out.buffer};
        }
      };
      next = () => (chain = chain.then(one, one));  // one reader: callers take turns
    };
    if (streamed.has(f)) useStream();
    const nextPiece = async () => {
      if (retry.length) return retry.shift();
      while (!next && todo.length) {
        const i = todo.shift();
        need.delete(i);
        try { return {i, buf: await readBlob(f, f.slice(i * CH, Math.min((i + 1) * CH, f.size)))}; }
        catch (err) {
          if (!streamed.has(f)) log('could not read piece ' + i + ' of ' + f.name + ' any way (' + (err.name || '') +
                                    ' ' + (err.message || err) + '), reading the whole file front to back instead');
          need.add(i);
          useStream();
        }
      }
      return next ? next() : null;
    };
    const worker = async () => {
      while (!result) {
        let p;
        const trace = total > 1 && traced++ < 4;  // timings for the first pieces show where a slow upload stalls
        const tr = Date.now();
        reading++; show();
        // read the piece first: a file the browser can't read is not a network problem and must say so
        try { p = await nextPiece(); reading--; }
        catch (err) {
          reading--;
          log('could not read ' + f.name + ': ' + (err.name || '') + ' ' + (err.message || err));
          result = {fatal: 'this browser could not read the file (' + (err.name || err) + '). ' +
                    (/Safari/.test(navigator.userAgent) && !/Chrome/.test(navigator.userAgent)
                     ? 'Update Safari, or open this link in Chrome or Firefox.' : 'Try another browser.')};
          break;
        }
        if (!p || result) break;
        const i = p.i, buf = p.buf, ts = Date.now();
        if (trace) log('piece ' + i + ' read in ' + ((ts - tr) / 1000).toFixed(1) + ' s' + (next ? ' (stream)' : ''));
        try {
          flying[i] = 0;
          const r = await putPiece('/put?' + q({...id, index: i}), buf, (n) => { moved += n - flying[i]; flying[i] = n; show(); });
          if (trace) log('piece ' + i + ' sent in ' + ((Date.now() - ts) / 1000).toFixed(1) + ' s');
          delete flying[i]; sentDone += buf.byteLength;
          errs = 0; have = Math.max(have, r.have_chunks ?? have + 1); show();
          if (r.done) result = r;
        } catch (err) {
          delete flying[i];
          if (err.status === 400 || err.status === 500 || err.status === 507) { result = {fatal: err.message}; break; }
          retry.push(p); errs++;  // keep the bytes: a streamed piece can't be read again
          if (errs === 1 || errs % 10 === 0) log('piece ' + i + ' failed: ' + err.message + ' (' + errs + ')');
          set(j, 'retry', 'connection lost, retrying (' + errs + ')...');
          await sleep(Math.min(30000, 1000 * errs));
        }
      }
    };
    await Promise.all(Array.from({length: PAR}, worker));
    clearInterval(watch);
    if (result && result.fatal) { fatal(j, result.fatal + ' - pick it again to retry'); return; }
    if (result) return finish(result.note);
    // otherwise ask the server again what is still missing
  }
}
</script></body></html>"""


def stamp():
    return time.strftime("%H:%M:%S")


def clean(text, limit=300):
    """Client-supplied text made safe for a one-line log entry."""
    return re.sub(r"[\x00-\x1f\x7f]", " ", str(text))[:limit]


_out = threading.Lock()


def emit(line):
    """One whole line to the console or to the launcher's pipe, never mixed with another thread's."""
    with _out:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


def say(*parts):
    emit(" ".join([stamp(), *map(str, parts)]))


# ---- duplicate check -------------------------------------------------------------------------------------
_sample_cache = {}


def sample_bytes(path, size):
    """The same N evenly spaced L-byte blocks the page sends (whole file if small). Cached per mtime."""
    key = (path, size, os.path.getmtime(path))
    if key not in _sample_cache:
        if len(_sample_cache) > 4096:
            _sample_cache.clear()
        with open(path, "rb") as fh:
            if size <= SAMPLE_N * SAMPLE_L:
                _sample_cache[key] = fh.read()
            else:
                out = []
                for i in range(SAMPLE_N):
                    fh.seek(i * (size - SAMPLE_L) // (SAMPLE_N - 1))
                    out.append(fh.read(SAMPLE_L))
                _sample_cache[key] = b"".join(out)
    return _sample_cache[key]


class Library:
    """Files this computer already has, indexed by size. The index is rebuilt at most every 30 s."""

    def __init__(self, root):
        self.root, self.built, self.by_size, self.lock = root, 0.0, {}, threading.Lock()

    def _rebuild(self):
        by_size = {}
        for d, dirs, fs in os.walk(self.root):
            dirs[:] = [x for x in dirs if x != ".partial"]
            for f in fs:
                p = os.path.join(d, f)
                try:
                    by_size.setdefault(os.path.getsize(p), []).append(p)
                except OSError:
                    pass
        self.by_size, self.built = by_size, time.time()

    def add(self, path, size):
        with self.lock:
            if path not in self.by_size.get(size, []):
                self.by_size.setdefault(size, []).append(path)

    def find(self, size, samples):
        """A file with the same size and identical sample blocks, or None."""
        with self.lock:
            if time.time() - self.built > 30:
                self._rebuild()
            candidates = list(self.by_size.get(size, []))
        for p in candidates:
            try:
                if os.path.getsize(p) == size and sample_bytes(p, size) == samples:
                    return p
            except OSError:
                continue
        return None


def find_duplicate(library, size, samples):
    """One-off search: a file under `library` with the same size and sample blocks, or None."""
    return Library(library).find(size, samples)


# ---- file names and pieces -------------------------------------------------------------------------------
_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}
NAME_BYTES = 150   # leaves room for ".<size>.part.json.tmp" within the usual 255-byte limit


def safe_name(n):
    """A plain file name that is safe to create in the destination folder on any OS."""
    n = n.replace("\\", "/").rsplit("/", 1)[-1].strip()
    n = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", n).rstrip(". ")
    if not n or n in (".", "..") or n.lower().startswith(".partial"):
        raise ValueError("bad name")
    if n.split(".")[0].upper() in _RESERVED:
        n = "_" + n
    if len(n.encode("utf-8")) > NAME_BYTES:
        base, ext = os.path.splitext(n)
        if len(ext.encode("utf-8")) > 20:
            base, ext = n, ""
        keep = NAME_BYTES - len(ext.encode("utf-8"))
        n = base.encode("utf-8")[:keep].decode("utf-8", "ignore").rstrip(". ") + ext
    return n


def safe_dir(d):
    """The folder a file was picked from ('Trip/day 1'), made safe to create inside the destination."""
    parts = [p for p in d.split("/") if p]
    if len(parts) > 40:
        raise ValueError("too many nested folders")
    return "/".join(safe_name(p.replace("\\", "_")) for p in parts)


def n_chunks(size):
    return max(1, -(-size // CHUNK))


def chunk_len(size, i):
    return max(0, min(CHUNK, size - i * CHUNK))


_states = {}      # part path -> set of piece indices already on disk
_rate = {}        # part path -> [bytes since last report, time of last report]


def load_state(part, size):
    """Pieces already received, from the .json sidecar. Without a sidecar nothing is trusted."""
    if part in _states:
        if os.path.exists(part) or not _states[part]:
            return _states[part]
        del _states[part]  # the .part was deleted while we were running
    done = set()
    side = part + ".json"
    if os.path.exists(side) and os.path.exists(part):
        try:
            with open(side) as fh:
                st = json.load(fh)
            if st.get("chunk") == CHUNK and st.get("size") in (None, size):
                done = {i for i in st["done"] if 0 <= i < n_chunks(size)}
        except (OSError, ValueError, KeyError, TypeError):
            done = set()
    _states[part] = done
    return done


def save_state(part, size, done):
    tmp = part + ".json.tmp"
    with open(tmp, "w") as fh:
        json.dump({"chunk": CHUNK, "size": size, "done": sorted(done)}, fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, part + ".json")


# ---- tidying .partial ------------------------------------------------------------------------------------
_PART = re.compile(r"(.+\.\d+(?:\.[0-9a-f]{1,16})?(?:\.d[0-9a-f]{10})?\.part)(\.json(?:\.tmp)?)?")
_LITTER = {".ds_store", "thumbs.db", "desktop.ini"}


def remove_quietly(*paths):
    for p in paths:
        try:
            os.remove(p)
        except OSError:
            pass


def drop_part(part):
    """Forget an unfinished upload."""
    _states.pop(part, None)
    _rate.pop(part, None)
    remove_quietly(part + ".json", part + ".json.tmp", part)


def remove_partdir(partdir):
    """Remove .partial once no upload needs it (it comes back with the next one). Call with LOCK held."""
    try:
        left = os.listdir(partdir)
        if all(f.lower() in _LITTER for f in left):
            remove_quietly(*(os.path.join(partdir, f) for f in left))
            os.rmdir(partdir)
    except OSError:
        pass


def arrived_anyway(part):
    """True if the file this .part was for is in the destination by now (sent again under another fingerprint,
    say): same name and size, and the start of every received piece is the same."""
    m = re.fullmatch(r"(.+?)\.(\d+)(?:\.[0-9a-f]{1,16})?\.part", os.path.basename(part))
    if not m:
        return False
    size, final = int(m.group(2)), os.path.join(os.path.dirname(os.path.dirname(part)), m.group(1))
    if not os.path.isfile(final) or os.path.getsize(final) != size:
        return False
    done = load_state(part, size)
    with open(part, "rb") as a, open(final, "rb") as b:
        for i in sorted(done):
            a.seek(i * CHUNK)
            b.seek(i * CHUNK)
            n = min(SAMPLE_L, chunk_len(size, i))
            if a.read(n) != b.read(n):
                return False
    return True


def tidy_partdir(partdir, now=None):
    """At start: delete what can't be resumed (pieces without their record, or the other way round), what is
    in the destination by now, and uploads nobody continued for KEEP_DAYS. Files dropdock didn't make are
    left alone."""
    try:
        names = os.listdir(partdir)
    except OSError:
        return
    now, freed = now or time.time(), 0
    for name in sorted({m.group(1) for m in map(_PART.fullmatch, names) if m}):
        part = os.path.join(partdir, name)
        try:
            whole = os.path.exists(part) and os.path.exists(part + ".json")
            if whole and now - max(os.path.getmtime(part), os.path.getmtime(part + ".json")) < KEEP_DAYS * 86400 \
                    and not arrived_anyway(part):
                remove_quietly(part + ".json.tmp")
                continue
            size = os.path.getsize(part) if os.path.exists(part) else 0
        except OSError:
            continue
        drop_part(part)
        if not os.path.exists(part):
            freed += size
    if freed:
        say(f"removed leftovers of uploads that arrived, can't be continued or are over {KEEP_DAYS} days old"
            f" ({freed / 1e9:.2f} GB)")
    remove_partdir(partdir)


# ---- progress for the window ------------------------------------------------------------------------------
class Transfers:
    """Every file the senders announced or sent, and how far it is. With --window the changes are printed as
    '@dropdock [...]' lines, which the launcher turns into its list of incoming files."""
    MAX = 20000
    QUIET = 20  # seconds without data before a file counts as waiting for the sender

    def __init__(self):
        self.lock, self.rows, self.changed = threading.Lock(), {}, set()

    def _row(self, key):
        r = self.rows.get(key)
        if r is None:
            if len(self.rows) >= self.MAX:
                for k in [k for k, r in self.rows.items() if r["state"] in ("done", "skipped", "failed")]:
                    del self.rows[k]
                    self.changed.discard(k)
                while len(self.rows) >= self.MAX:
                    k = next(iter(self.rows))
                    del self.rows[k]
                    self.changed.discard(k)
            r = self.rows[key] = {"state": "waiting", "have": 0, "fly": {}, "note": "", "tab": "", "moved": 0,
                                  "last": 0.0, "marks": collections.deque()}
        self.changed.add(key)
        return r

    def announce(self, keys, tab):
        with self.lock:
            for key in keys:
                self._row(key).update(state="waiting", note="", tab=tab)

    def have(self, key, n):
        """`n` bytes of this file are safely on disk and more are coming."""
        with self.lock:
            self._row(key).update(state="receiving", have=n, note="", last=time.time())

    def piece(self, key, token, n):
        """`n` more bytes of the piece `token` arrived; None: that piece is over (stored or dropped)."""
        with self.lock:
            r = self._row(key)
            if n is None:
                r["fly"].pop(token, None)
                return
            r["fly"][token] = r["fly"].get(token, 0) + n
            r["moved"] += n
            r["last"] = time.time()
            if r["state"] not in ("done", "receiving"):
                r.update(state="receiving", note="")

    def end(self, key, state, note=""):
        with self.lock:
            r = self._row(key)
            r.update(state=state, note=note)
            if state in ("done", "skipped"):
                r["have"] = key[3]

    def bye(self, client, tab):
        """The page was closed: what it hadn't finished stays as it is until the files are picked again."""
        with self.lock:
            for key, r in self.rows.items():
                if key[0] == client and r["tab"] == tab and r["state"] in ("waiting", "receiving"):
                    r.update(state="paused", note="the sender closed the page")
                    self.changed.add(key)

    def changes(self, now=None):
        """What changed since the last call, as plain dicts."""
        now = now or time.time()
        out = []
        with self.lock:
            keep = set()
            for key in self.changed:
                r = self.rows[key]
                state, note, rate = r["state"], r["note"], 0
                marks = r["marks"]
                if state == "receiving":
                    marks.append((now, r["moved"]))
                    while len(marks) > 2 and now - marks[0][0] > 5:
                        marks.popleft()
                    dt = now - marks[0][0]
                    rate = (r["moved"] - marks[0][1]) / dt if dt > 0 else 0
                    if now - r["last"] > self.QUIET:
                        state, note, rate = "paused", "waiting for the sender", 0
                    else:
                        keep.add(key)  # the speed changes even when no data comes
                else:
                    marks.clear()
                client, folder, name, size = key
                got = r["have"] if state in ("done", "skipped") else min(size, r["have"] + sum(r["fly"].values()))
                out.append({"from": client, "dir": folder, "name": name, "size": size, "got": got,
                            "state": state, "note": note, "rate": int(rate)})
            self.changed = keep
        return out

    def print_forever(self, every=0.25):
        while True:
            time.sleep(every)
            ch = self.changes()
            for i in range(0, len(ch), 200):
                emit("@dropdock " + json.dumps(ch[i:i + 200]))


# ---- HTTP ------------------------------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "dropdock/" + __version__
    protocol_version = "HTTP/1.1"  # keep connections open between pieces
    timeout = 120                  # a stalled client must not hang a worker thread forever

    def log_message(self, fmt, *a):
        pass

    def handle(self):
        # a device that drops the connection mid-request (reload, sleep, browser read error) is routine:
        # one log line instead of a traceback
        try:
            super().handle()
        except (ConnectionError, TimeoutError) as e:
            say("connection from", self.client_address[0], "dropped:", type(e).__name__)

    def _json(self, obj, code=200, close=False):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(b)
        if close:
            self._drain()

    def _drain(self):
        """Read past the body of a refused request. Closing with it unread resets the connection, and the
        sender may then see "connection lost" instead of the reason."""
        try:
            left = int(self.headers.get("Content-Length") or 0)
            if left > CHUNK:
                return
            while left > 0:
                b = self.rfile.read1(min(left, 1 << 18))
                if not b:
                    break
                left -= len(b)
        except (OSError, ValueError):
            pass

    def _allowed(self, ip):
        a = ipaddress.ip_address(ip.split("%")[0])
        if a.version == 6 and a.ipv4_mapped:
            a = a.ipv4_mapped
        return any(a in net for net in self.server.allow)

    def _gate(self):
        """(path, query) for an allowed client with the right key; otherwise answer and return None.
        Error answers close the connection, so an unread request body never matters."""
        u = urlparse(self.path)
        parts = u.path.split("/")
        key_ok = len(parts) >= 2 and secrets.compare_digest(parts[1].encode("utf-8", "surrogateescape"),
                                                           self.server.key.encode("utf-8"))
        if not self._allowed(self.client_address[0]):
            if key_ok:  # only a device that has the link is worth reporting
                say("refused client", self.client_address[0])
            self.send_error(403)
            return None
        if not key_ok:
            self.send_error(404)
            return None
        return "/" + "/".join(parts[2:]), {k: v[0] for k, v in parse_qs(u.query).items()}

    def _paths(self, qs):
        name, size, folder = safe_name(qs["name"]), int(qs["size"]), safe_dir(qs.get("dir", ""))
        if not 0 <= size <= MAX_SIZE:
            raise ValueError("bad size")
        fp = qs.get("fp", "")  # the page's fingerprint of the file's content: keeps same-name files apart
        if not re.fullmatch(r"[0-9a-f]{0,16}", fp):
            raise ValueError("bad fingerprint")
        self.fp, self.folder = fp, folder
        self.row = (self.client_address[0], folder, name, size)
        final = os.path.join(self.server.dest, *folder.split("/"), name) if folder else \
            os.path.join(self.server.dest, name)
        if folder and os.name == "nt" and len(os.path.abspath(final)) > 240:  # room for " (2)" below 260
            raise ValueError("this folder path is too long for Windows")
        # the folder is part of the partial file's name: DCIM/1/a.jpg and DCIM/2/a.jpg are two uploads
        where = ".d" + hashlib.sha256(folder.encode()).hexdigest()[:10] if folder else ""
        part = os.path.join(self.server.partdir, f"{name}.{size}{'.' + fp if fp else ''}{where}.part")
        return name, size, part, final

    def _refuse(self, e, close=False):
        """400 for a request _paths can't accept, saying why if it isn't just a malformed one."""
        why = str(e) if isinstance(e, ValueError) and "invalid literal" not in str(e) else "bad request"
        self._json({"error": why}, 400, close=close)

    def _already_finished(self, name, size, part):
        """This exact upload was completed earlier in this run (a late retry): where it went, or None.
        Only uploads that carry a fingerprint can be recognised; others are simply received again."""
        fin = self.server.finished.get((self.folder, name, size, self.fp)) if self.fp else None
        if fin and not os.path.exists(part) and os.path.exists(fin) and os.path.getsize(fin) == size:
            return fin
        return None

    def _finish(self, name, size, part, final):
        """Move a complete .part into place, then remove .partial if that was the last one."""
        try:
            return self._place(name, size, part, final)
        finally:
            remove_partdir(self.server.partdir)

    def _place(self, name, size, part, final):
        """An identical file of the same name -> keep that one.
        A different file of the same name -> save as 'name (2).ext'."""
        _states.pop(part, None)
        _rate.pop(part, None)
        with open(part, "r+b") as fh:
            fh.truncate(size)
            fh.flush()
            os.fsync(fh.fileno())
        if os.path.exists(part + ".json"):
            os.remove(part + ".json")
        note = ""
        into = os.path.dirname(final)
        os.makedirs(into, exist_ok=True)
        if os.path.exists(final):
            same = False
            try:
                same = os.path.getsize(final) == size and sample_bytes(final, size) == sample_bytes(part, size)
            except OSError:
                pass
            if same:
                os.remove(part)
                self.server.finished[(self.folder, name, size, self.fp)] = final
                return "already there"
            base, ext = os.path.splitext(name)
            i = 2
            while os.path.exists(os.path.join(into, f"{base} ({i}){ext}")):
                i += 1
            final = os.path.join(into, f"{base} ({i}){ext}")
            note = "saved as " + os.path.basename(final)
        os.replace(part, final)
        self.server.finished[(self.folder, name, size, self.fp)] = final
        if self.server.library:
            self.server.library.add(final, size)
        say(f"complete: {final} ({size / 1e9:.2f} GB)")
        return note

    def do_GET(self):
        g = self._gate()
        if not g:
            return
        path, qs = g
        if path in ("/", ""):
            say("page opened by", self.client_address[0])
            label = self.server.host_label
            b = (PAGE.replace("__HOSTJS__", json.dumps(label).replace("<", "\\" + "u003c"))
                 .replace("__HOST__", html.escape(label))).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b)
            return
        if path == "/status":
            try:
                name, size, part, final = self._paths(qs)
            except (KeyError, ValueError) as e:
                return self._refuse(e)
            tr = self.server.transfers
            if self.folder:  # find out now, not after the last piece, that the folder can't be made
                try:
                    os.makedirs(os.path.dirname(final), exist_ok=True)
                except OSError as e:
                    why = "could not make the folder %s: %s" % (self.folder, e.strerror or e)
                    tr.end(self.row, "failed", why)
                    return self._json({"error": why}, 400)
            with LOCK:
                if self._already_finished(name, size, part):
                    tr.end(self.row, "done")
                    return self._json({"done": True, "note": "already there"})
                total = n_chunks(size)
                done = load_state(part, size)
                if size == 0 or len(done) == total and os.path.exists(part):
                    if not os.path.exists(part):
                        os.makedirs(self.server.partdir, exist_ok=True)
                        open(part, "wb").close()
                    note = self._finish(name, size, part, final)
                    tr.end(self.row, "done", note)
                    return self._json({"done": True, "note": note})
                need = size - sum(chunk_len(size, i) for i in done)
                free = shutil.disk_usage(self.server.dest).free
                if need > free:
                    why = "not enough space on %s: needs %.1f GB, %.1f GB free" % (self.server.host_label,
                                                                                  need / 1e9, free / 1e9)
                    tr.end(self.row, "failed", why)
                    return self._json({"error": why}, 507)
                tr.have(self.row, size - need)
                missing = [i for i in range(total) if i not in done]
            return self._json({"done": False, "chunk": CHUNK, "total": total, "missing": missing})
        self.send_error(404)

    def do_POST(self):
        g = self._gate()
        if not g:
            return
        path, qs = g
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0:
            return self._json({"error": "bad request"}, 400, close=True)
        if path == "/log":
            msg = self.rfile.read(min(length, 4096)).decode("utf-8", "replace")
            if length > 4096:
                self.close_connection = True
            say("browser:", clean(msg, 1000))
            self.send_response(204)
            self.end_headers()
            return
        if path == "/bye":
            self.server.transfers.bye(self.client_address[0], qs.get("tab", ""))
            self.close_connection = True  # whatever body came along stays unread
            self.send_response(204)
            self.end_headers()
            return
        if path == "/announce":
            if length > 4 << 20:
                return self._json({"error": "bad request"}, 400, close=True)
            keys = []
            try:
                for folder, name, size in json.loads(self.rfile.read(length)):
                    try:
                        keys.append((self.client_address[0], safe_dir(folder), safe_name(name), int(size)))
                    except ValueError:
                        pass  # sending it will say what is wrong with it
            except (ValueError, TypeError, AttributeError):
                return self._json({"error": "bad request"}, 400)
            self.server.transfers.announce(keys, qs.get("tab", ""))
            return self._json({})
        if path not in ("/check", "/fail"):
            return self.send_error(404)
        try:
            name, size, part, final = self._paths(qs)
        except (KeyError, ValueError) as e:
            return self._refuse(e, close=True)
        if path == "/fail":
            why = clean(self.rfile.read(min(length, 1000)).decode("utf-8", "replace"))
            self.close_connection = self.close_connection or length > 1000
            say("failed:", name, "-", why)
            self.server.transfers.end(self.row, "failed", why)
            return self._json({})
        if length != min(size, SAMPLE_N * SAMPLE_L):
            return self._json({"error": "bad sample"}, 400, close=True)
        samples = self.rfile.read(length)
        if not self.server.library:
            return self._json({"dup": None})
        dup = None
        try:
            if os.path.isfile(final) and os.path.getsize(final) == size and sample_bytes(final, size) == samples:
                dup = final
        except OSError:
            pass
        # A folder should arrive complete, so its small files are sent even if a copy exists somewhere else.
        if not dup and not (self.folder and size < SMALL):
            dup = self.server.library.find(size, samples)
        rel = None
        if dup:
            try:
                rel = os.path.relpath(dup, self.server.dest if dup == final else self.server.library.root)
            except ValueError:  # another drive (Windows)
                rel = os.path.basename(dup)
            self.server.transfers.end(self.row, "skipped", rel)
            with LOCK:  # pieces of it from an earlier try are not needed any more (unless they still come in)
                try:
                    if time.time() - os.path.getmtime(part) > 60:
                        drop_part(part)
                        remove_partdir(self.server.partdir)
                except OSError:
                    pass
            say(f"skipped (already here): {clean(qs['name'])} == {rel}")
        self._json({"dup": rel})

    def do_PUT(self):
        g = self._gate()
        if not g:
            return
        path, qs = g
        if path != "/put":
            return self.send_error(404)
        try:
            name, size, part, final = self._paths(qs)
            index, length = int(qs["index"]), int(self.headers["Content-Length"])
        except (KeyError, ValueError, TypeError) as e:
            return self._refuse(e, close=True)
        if not 0 <= index < n_chunks(size) or length != chunk_len(size, index):
            return self._json({"error": "bad piece"}, 400, close=True)
        tr, token = self.server.transfers, object()
        data, left = [], length          # read the whole piece first, outside the lock
        try:
            while left:
                b = self.rfile.read1(min(left, 1 << 18))  # what has arrived so far, so progress moves on slow links
                if not b:
                    break
                data.append(b)
                left -= len(b)
                tr.piece(self.row, token, len(b))
        except OSError:
            left = -1
        try:
            self._store(name, size, part, final, index, length, data, left)
        finally:
            tr.piece(self.row, token, None)

    def _store(self, name, size, part, final, index, length, data, left):
        tr = self.server.transfers
        if left:  # connection dropped mid-piece: keep nothing from it
            self.close_connection = True
            return
        with LOCK:
            try:
                if self._already_finished(name, size, part):
                    tr.end(self.row, "done")
                    return self._json({"done": True, "note": "already there"})
                done = load_state(part, size)
                if index not in done:
                    if not os.path.exists(part):
                        free = shutil.disk_usage(self.server.dest).free
                        if size > free:
                            why = "not enough space on %s: needs %.1f GB, %.1f GB free" % (
                                self.server.host_label, size / 1e9, free / 1e9)
                            tr.end(self.row, "failed", why)
                            return self._json({"error": why}, 507)
                        os.makedirs(self.server.partdir, exist_ok=True)
                    with open(part, "r+b" if os.path.exists(part) else "w+b") as fh:
                        fh.seek(index * CHUNK)
                        for b in data:
                            fh.write(b)
                        fh.flush()
                        os.fsync(fh.fileno())
                    done.add(index)
                    save_state(part, size, done)
                    r = _rate.setdefault(part, [0, time.time()])
                    r[0] += length
                    if r[0] >= 1 << 30:
                        dt = time.time() - r[1]
                        say(f"receiving {name}: {len(done) / n_chunks(size) * 100:.0f}%"
                            f" ({len(done) * CHUNK / 1e9:.1f} / {size / 1e9:.1f} GB),"
                            f" {r[0] / 1e6 / max(dt, 1e-3):.1f} MB/s")
                        _rate[part] = [0, time.time()]
                have = len(done)
                all_done = have == n_chunks(size)
                note = self._finish(name, size, part, final) if all_done else ""
                if all_done:
                    tr.end(self.row, "done", note)
                else:
                    tr.have(self.row, sum(chunk_len(size, i) for i in done))
            except OSError as e:
                say(f"could not write {name}: {e}")
                tr.end(self.row, "failed", "could not write: %s" % (e.strerror or e))
                return self._json({"error": "could not write on %s: %s" % (self.server.host_label, e.strerror or e)},
                                  500)
        self._json({"done": all_done, "have_chunks": have, "note": note})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"  # on Windows SO_REUSEADDR would let a second server share the port

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # HTTPServer.server_bind also looks up the host's full DNS name, which can stall for half a minute
        # (seen on macOS); that name is never used here, so bind the plain socket only.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):  # too many connections at once
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


# ---- startup ---------------------------------------------------------------------------------------------
def local_ipv4():
    """This computer's IPv4 addresses that other devices can reach (no loopback / link-local)."""
    found = []
    try:
        for *_, sa in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(sa[0])
    except OSError:
        pass
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:  # the address used for the default route; nothing is actually sent
        s.connect(("192.0.2.1", 9))
        found.append(s.getsockname()[0])
    except OSError:
        pass
    finally:
        s.close()
    out = []
    for ip in found:
        if not ip.startswith(("127.", "169.254.", "0.")) and ip not in out:
            out.append(ip)
    return out


def make_servers(binds, port, allow, dest, key, library=None, host_label=None):
    os.makedirs(dest, exist_ok=True)
    partdir = os.path.join(dest, ".partial")
    nets = [ipaddress.ip_network(x, strict=False) for x in allow]
    lib = Library(library) if library else None
    slots = threading.BoundedSemaphore(MAX_CONN)
    finished = {}
    transfers = Transfers()
    servers = []
    try:
        for b in binds:  # one process for every address, so all uploads share one write lock
            srv = Server((b, port), Handler)
            srv.allow, srv.dest, srv.partdir, srv.key = nets, dest, partdir, key
            srv.library, srv.slots, srv.finished = lib, slots, finished
            srv.transfers = transfers
            srv.host_label = host_label or socket.gethostname()
            servers.append(srv)
    except OSError:
        for srv in servers:
            srv.server_close()
        raise
    with LOCK:  # only now: the port is ours, so no other dropdock of this link is still writing
        tidy_partdir(partdir)
    return servers


def stop_with_window():
    """The launcher holds the other end of stdin: when it is gone, however it went, stop too. Otherwise the
    server would keep running unseen and hold the port. Unfinished uploads resume, as after a power cut."""
    try:
        while os.read(0, 1024):
            pass
    except OSError:
        return  # no usable stdin: nothing to watch
    os._exit(0)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):  # never crash on a file name the console can't show
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="dropdock serve", description="Receive big files from other devices "
                                 "through a resumable upload page.")
    ap.add_argument("--allow", action="append", required=True, metavar="IP_OR_NET",
                    help="client address or network allowed to connect, e.g. 192.168.1.50 or 192.168.1.0/24 "
                         "(repeatable)")
    ap.add_argument("--dest", required=True, help="folder the files are saved into")
    ap.add_argument("--library", default=None,
                    help="folder searched for files this computer already has, so they are skipped "
                         "(default: --dest; 'none' turns the check off)")
    ap.add_argument("--bind", action="append", default=None, metavar="ADDRESS",
                    help="address to listen on (repeatable; default: every address of this computer)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--key", default=None, help="secret part of the link (default: a new random one)")
    ap.add_argument("--name", default=None, help="name shown on the page (default: this computer's name)")
    ap.add_argument("--window", action="store_true", help=argparse.SUPPRESS)  # started by launcher.py
    ap.add_argument("--version", action="version", version="dropdock " + __version__)
    a = ap.parse_args(argv)
    dest = os.path.abspath(os.path.expanduser(a.dest))
    library = None if (a.library or "").lower() == "none" else os.path.abspath(os.path.expanduser(a.library or dest))
    key = a.key or secrets.token_urlsafe(9)
    if not re.fullmatch(r"[A-Za-z0-9_-]{4,64}", key):
        ap.error("--key must be 4-64 letters, digits, '-' or '_'")
    try:
        for x in a.allow:
            ipaddress.ip_network(x, strict=False)
    except ValueError as e:
        ap.error(str(e))
    binds = a.bind or ["0.0.0.0"]
    try:
        servers = make_servers(binds, a.port, a.allow, dest, key, library, a.name)
    except OSError as e:
        print(f"could not listen on port {a.port}: {e} - is it already in use?", flush=True)
        return 1
    shown = local_ipv4() if binds == ["0.0.0.0"] else binds
    for b in shown or ["127.0.0.1"]:
        print(f"URL: http://{b}:{a.port}/{key}/", flush=True)
    free = shutil.disk_usage(dest).free
    print(f"saving to {dest}  ({free / 1e9:.0f} GB free), allowed clients: {', '.join(a.allow)}", flush=True)
    if a.window:
        threading.Thread(target=stop_with_window, daemon=True).start()
        threading.Thread(target=servers[0].transfers.print_forever, daemon=True).start()
    for srv in servers[1:]:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        servers[0].serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
