"""dropdock launcher: a small window for starting the dropdock server.

Pick the folder the files go to, tick the devices that may send (found on the local network and on
Tailscale), press Start. The window shows the link to open on the other device and the server's log, and
asks whether to let in a device that opens the link but isn't ticked yet.
"""
import ipaddress
import json
import os
import queue
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox, ttk

try:
    from dropdock import server as srv
except ImportError:  # run straight from a source checkout
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import server as srv

APP = "dropdock"
SERVER = os.path.abspath(srv.__file__)
WINDOWS = sys.platform == "win32"
NOWIN = 0x08000000 if WINDOWS else 0  # CREATE_NO_WINDOW
TAILNET = ipaddress.ip_network("100.64.0.0/10")
MAC = sys.platform == "darwin"
CHANGED = "Changed, restarting..."
HALTED = "stopped here, continues when you start again"

# The window's colours, for light and dark systems.
LIGHT = {"bg": "#eef2ef", "card": "#ffffff", "field": "#ffffff", "button": "#f0f4f1", "line": "#cfd8d1", "tick": "#e3f2e7",
         "bar": "#e1e8e3", "text": "#17201a", "hint": "#5d6a61", "accent": "#1f8543", "on": "#ffffff",
         "running": "#1a7339", "stopped": "#b3261e", "warn": "#96610a"}
DARK = {"bg": "#101412", "card": "#181e1b", "field": "#101412", "button": "#26302a", "line": "#38443d", "tick": "#20332a",
        "bar": "#2a332e", "text": "#edf2ee", "hint": "#98a49c", "accent": "#56c271", "on": "#07210f",
        "running": "#6fd488", "stopped": "#ff8078", "warn": "#e8b04f"}


def mac_dark(root):
    """True if this window is drawn in macOS dark mode."""
    if not MAC:
        return False
    try:
        return bool(int(root.tk.call("::tk::unsupported::MacWindowStyle", "isdark", root)))
    except (tk.TclError, ValueError):
        return False


def windows_dark():
    """True if Windows is set to dark mode for apps."""
    if not WINDOWS:
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def old_mac_tk():
    """A message if this Python's Tk can't draw the window on a Mac, else None.

    Apple's own Python (/usr/bin/python3, from the Xcode command line tools) and Pythons built against it use
    Apple's Tk 8.5, last updated in 2010. On current macOS it opens an empty window (nothing but a scrollbar
    or two) or aborts at startup, so say what to do instead of showing that."""
    if MAC and tk.TkVersion < 8.6:
        return ("dropdock can't show its window with this Python: it uses Apple's old Tk %s, which draws an "
                "empty window on current macOS.\n\n"
                "Use one of these instead:\n"
                "  - the Mac app (.dmg) from https://github.com/GustafMos/dropdock/releases/latest\n"
                "  - Python from https://www.python.org/downloads/macos/ (it comes with a working Tk), then\n"
                "    pip install git+https://github.com/GustafMos/dropdock\n"
                "  - or no window at all: dropdock serve --help\n" % tk.TkVersion)
    return None


def config_path():
    if WINDOWS:
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, APP, "launcher.json")


CFG = config_path()
_DEST = os.path.join(os.path.expanduser("~"), "Downloads", APP)
# "check" says where to look for files this computer already has: in the "same" folder the files go to, in an
# "other" folder ("library"), or "off".
DEFAULTS = {"dest": _DEST, "library": "", "check": "same", "port": 8765, "key": None, "allowed": {}, "whole_lan": False}


def load_cfg():
    cfg = dict(DEFAULTS)
    try:
        with open(CFG, encoding="utf-8") as fh:
            saved = json.load(fh)
        if "check" not in saved and "library" in saved:  # up to 0.2.0 this was a second folder to pick
            lib = saved["library"]
            # still the default although the other folder was changed: it was never picked on purpose
            saved["check"] = "off" if not lib else "same" if lib in (saved.get("dest"), _DEST) else "other"
        cfg.update(saved)
    except (OSError, ValueError):
        pass
    if not cfg.get("key"):
        cfg["key"] = secrets.token_urlsafe(9)
    return cfg


def library_of(check, dest, other):
    """The folder searched for files this computer already has; "" for none."""
    return {"same": dest, "other": other}.get(check, "")


def save_cfg(cfg):
    try:
        os.makedirs(os.path.dirname(CFG), exist_ok=True)
        tmp = CFG + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=1)
        os.replace(tmp, CFG)
    except OSError:
        pass


def run(cmd, timeout=10):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, creationflags=NOWIN).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def is_tailscale(ip):
    return ipaddress.ip_address(ip) in TAILNET


def local_addresses():
    """[(address, label)] for this computer's private IPv4 addresses (home/office network, Tailscale)."""
    out = []
    for ip in srv.local_ipv4():
        if is_tailscale(ip):
            out.append((ip, "Tailscale"))
        elif ipaddress.ip_address(ip).is_private:
            out.append((ip, "local network"))
    return out


def lan_of(ip):
    return ipaddress.ip_network(ip + "/24", strict=False)


# ---- finding devices -------------------------------------------------------------------------------------
# NetBIOS node-status query for "*": Windows machines (and Samba) answer with their name.
NBSTAT = b"\x13\x37\x00\x00\x00\x01\x00\x00\x00\x00\x00\x00\x20CK" + b"AA" * 15 + b"\x00\x00\x21\x00\x01"


def netbios_sweep(net, wait=2.0):
    """Ask every address in `net` for its machine name. Returns {ip: name} for those that answer."""
    names = {}
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.settimeout(0.2)
        for host in net.hosts():
            try:
                s.sendto(NBSTAT, (str(host), 137))
            except OSError:
                pass
        end = time.time() + wait
        while time.time() < end:
            try:
                data, (ip, _) = s.recvfrom(2048)
            except socket.timeout:
                continue
            except ConnectionResetError:  # Windows reports an ICMP "port unreachable" from one host this way
                continue
            except OSError:
                break
            try:
                for i in range(data[56]):
                    rec = data[57 + 18 * i: 57 + 18 * (i + 1)]
                    if rec[15] == 0 and not (rec[16] & 0x80):
                        names[ip] = rec[:15].decode("ascii", "replace").strip()
                        break
            except IndexError:
                pass
    finally:
        s.close()
    return names


def ping_packet(seq):
    """An ICMP echo request."""
    body = struct.pack("!HH", 0x1337, seq) + b"dropdock"
    total = sum(struct.unpack("!6H", body)) + 0x0800
    total = (total >> 16) + (total & 0xffff)
    total += total >> 16
    return struct.pack("!BBH", 8, 0, ~total & 0xffff) + body


def ping_sweep(net, wait=1.5, rounds=2):
    """Ping every address in `net` and return those that answer. For Macs: recent macOS gives apps an empty
    `arp` table, but lets them ping without being root."""
    found = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP)
    except OSError:
        return found
    with s:
        s.settimeout(0.2)
        for seq in range(rounds):  # sleeping phones often miss the first one
            for host in net.hosts():
                if str(host) not in found:
                    try:
                        s.sendto(ping_packet(seq), (str(host), 0))
                    except OSError:
                        pass
            end = time.time() + wait
            while time.time() < end:
                try:
                    found.add(s.recvfrom(2048)[1][0])
                except socket.timeout:
                    continue
                except OSError:
                    break
    return found


def arp_neighbours(own_ip):
    """Addresses this computer has recently talked to (the sweep above fills this table)."""
    out = run(["arp", "-a", "-N", own_ip] if WINDOWS else ["arp", "-an"])
    if not out and not WINDOWS and shutil.which("ip"):
        out = run(["ip", "-4", "neigh"])
    mac = r"[0-9a-f]{1,2}(?:[:-][0-9a-f]{1,2}){5}"
    return [m.group(1) for m in re.finditer(r"\(?(\d+\.\d+\.\d+\.\d+)\)?[^\n]*?" + mac, out, re.I)]


def reverse_name(ip):
    try:
        return socket.gethostbyaddr(ip)[0].split(".")[0]
    except OSError:
        return ""


def tailscale_cli():
    for p in (shutil.which("tailscale"), r"C:\Program Files\Tailscale\tailscale.exe",
              "/Applications/Tailscale.app/Contents/MacOS/Tailscale"):
        if p and os.path.exists(p):
            return p
    return None


def tailscale_peers():
    """[(ip, name, os, online)] from `tailscale status --json`."""
    exe = tailscale_cli()
    if not exe:
        return []
    try:
        st = json.loads(run([exe, "status", "--json"]) or "{}")
    except ValueError:
        return []
    out = []
    for p in (st.get("Peer") or {}).values():
        v4 = [a for a in p.get("TailscaleIPs", []) if "." in a]
        if v4:
            name = p.get("HostName", "")
            if not name or name == "localhost":
                name = (p.get("DNSName") or "").split(".")[0] or name
            out.append((v4[0], name, p.get("OS", ""), bool(p.get("Online"))))
    return out


def discover(own):
    """Every device we can see: [(ip, name, where)]."""
    found = {}
    for ip, label in own:
        if label != "local network":
            continue
        net = lan_of(ip)
        # ping first: a Mac holds back only the newest packet for an address it doesn't know yet, so pinging at
        # the same time would swallow the name queries, and Windows PCs often answer only those
        pinged = ping_sweep(net) if MAC else set()
        names = netbios_sweep(net)
        for n in set(arp_neighbours(ip)) | set(names) | pinged:
            a = ipaddress.ip_address(n)
            if a in net and n != ip and a != net.broadcast_address and a != net.network_address:
                found[n] = names.get(n, "")
        missing = [n for n, v in found.items() if not v]
        res = {}
        threads = [threading.Thread(target=lambda n=n: res.__setitem__(n, reverse_name(n)), daemon=True)
                   for n in missing]
        for t in threads:
            t.start()
        for t in threads:
            t.join(3)
        for n in missing:
            found[n] = res.get(n, "")
    rows = [(ip, name or "(unnamed device)", "local network") for ip, name in found.items()]
    for ip, name, osname, online in tailscale_peers():
        rows.append((ip, name, "Tailscale, %s%s" % (osname, "" if online else ", offline")))
    rows.sort(key=lambda r: (r[2].startswith("Tailscale"), ipaddress.ip_address(r[0])))
    return rows


# ---- window ----------------------------------------------------------------------------------------------
def size_text(n):
    return "%.2f GB" % (n / 1e9) if n >= 1e9 else "%.0f MB" % (n / 1e6) if n >= 1e6 else "%d KB" % -(-n // 1000)


def time_left(seconds):
    if seconds < 60:
        return "under a minute left"
    return "%d min left" % -(-seconds // 60) if seconds < 5400 else "%.1f h left" % (seconds / 3600)


def count(n, word="file"):
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def open_folder(path):
    try:
        os.makedirs(path, exist_ok=True)
        if WINDOWS:
            os.startfile(path)
        else:
            subprocess.Popen(["open" if MAC else "xdg-open", path], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    except OSError as e:
        messagebox.showerror(APP, "Could not open the folder:\n%s" % e)


def mark_image(root, size, fg, on, round_=False):
    """A check box (or a round option button) as a picture, `size` pixels wide. The system's own marks can't be
    made bigger and hardly differ between ticked and not."""
    def rgb(c):
        return [int(c[i:i + 2], 16) for i in (1, 3, 5)]

    def segment(x, y, ax, ay, bx, by):  # distance from a point to a line
        dx, dy = bx - ax, by - ay
        k = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy)))
        return ((x - ax - k * dx) ** 2 + (y - ay - k * dy) ** 2) ** 0.5

    def cover(d):  # how much of a pixel lies inside a shape whose edge is d pixels away
        return max(0.0, min(1.0, 0.5 - d))
    back, edge = rgb(fg["card"]), rgb(fg["accent"] if on else fg["hint"])
    inside, mark = rgb(fg["accent"] if on else fg["field"]), rgb(fg["on"])
    half, line = size / 2, max(1.5, size / 11)
    corner = half if round_ else size / 5
    img = tk.PhotoImage(master=root, width=size, height=size)
    for py in range(size):
        for px in range(size):
            x, y = px + 0.5, py + 0.5
            qx, qy = max(abs(x - half) - half + corner, 0), max(abs(y - half) - half + corner, 0)
            d = (qx * qx + qy * qy) ** 0.5 - corner if qx or qy else -corner
            d = max(d, abs(x - half) - half, abs(y - half) - half)
            whole = cover(d)
            if not whole:
                continue  # stays transparent
            if on and round_:
                m = cover(((x - half) ** 2 + (y - half) ** 2) ** 0.5 - size * 0.2)
            elif on:
                s = size
                m = cover(min(segment(x, y, .24 * s, .53 * s, .43 * s, .71 * s),
                              segment(x, y, .43 * s, .71 * s, .77 * s, .31 * s)) - size * 0.075)
            else:
                m = 0.0
            fill = cover(d + line)
            c = [round(b + (e + (i + (k - i) * m - e) * fill - b) * whole)
                 for b, e, i, k in zip(back, edge, inside, mark)]
            img.put("#%02x%02x%02x" % tuple(c), (px, py))
    return img


class Bar(tk.Canvas):
    """A plain progress bar."""

    def __init__(self, parent, fg, height):
        super().__init__(parent, height=height, width=50, background=fg["bar"], highlightthickness=0, borderwidth=0)
        self.part, self.bar = 0.0, self.create_rectangle(0, 0, 0, 0, fill=fg["accent"], width=0)
        self.bind("<Configure>", lambda _: self.show(self.part))

    def show(self, part):
        self.part = part
        self.coords(self.bar, 0, 0, self.winfo_width() * part, self.winfo_height())


class TransferList(ttk.Frame):
    """The incoming files, each with its own progress bar. Only the rows in view are drawn, so a folder with
    thousands of files stays quick."""
    RANK = {"receiving": 0, "paused": 1, "failed": 2, "waiting": 3}

    def __init__(self, parent, fg, px, fonts, device_name):
        super().__init__(parent, style="Card.TFrame")
        self.fg, self.px, self.fonts, self.device_name = fg, px, fonts, device_name
        self.rows, self.order, self.seq, self.pending = {}, [], 0, False
        self.canvas = tk.Canvas(self, background=fg["card"], highlightthickness=0, borderwidth=0,
                                height=px(160), yscrollincrement=px(18))
        self.sb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self._scrolled)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.sb.pack(side="right", fill="y")
        self.row_h = fonts["bold"].metrics("linespace") + fonts["small"].metrics("linespace") + px(27)
        self.canvas.bind("<Configure>", lambda _: self.redraw())
        self.canvas.bind("<MouseWheel>", self._wheel)
        self.canvas.bind("<Button-4>", lambda _: self.canvas.yview_scroll(-2, "units"))
        self.canvas.bind("<Button-5>", lambda _: self.canvas.yview_scroll(2, "units"))

    def _wheel(self, ev):
        step = ev.delta / 40 if abs(ev.delta) >= 40 else ev.delta  # Windows sends 120s, a Mac small numbers
        self.canvas.yview_scroll(int(-step) or (-1 if ev.delta > 0 else 1), "units")

    def _scrolled(self, a, b):
        self.sb.set(a, b)
        self.redraw(sort=False)

    # -- data
    def update_rows(self, changes):
        for c in changes:
            key = (c["from"], c["dir"], c["name"], c["size"])
            old = self.rows.get(key)
            if not old or old["state"] != c["state"]:
                self.seq += 1
                c["seq"] = self.seq
            else:
                c["seq"] = old["seq"]
            self.rows[key] = c
        self.redraw()

    def interrupt(self, note):
        """The server stopped: nothing is moving any more."""
        for r in self.rows.values():
            if r["state"] in ("receiving", "waiting"):
                r.update(state="paused", note=note, rate=0)
        self.redraw()

    def resume(self, note):
        """The server is back: what `interrupt` stopped is expected again."""
        for r in self.rows.values():
            if r["state"] == "paused" and r["note"] == note:
                r.update(state="waiting", note="")
        self.redraw()

    def clear_finished(self):
        self.rows = {k: r for k, r in self.rows.items() if r["state"] not in ("done", "skipped", "failed")}
        self.redraw()

    def totals(self):
        t = {"n": len(self.rows), "size": 0, "got": 0, "rate": 0, "over": 0, "failed": 0, "receiving": 0}
        for r in self.rows.values():
            if r["state"] == "failed":
                t["failed"] += 1
                continue
            t["size"] += r["size"]
            t["got"] += r["got"]
            t["rate"] += r["rate"]
            t["over"] += r["state"] in ("done", "skipped")
            t["receiving"] += r["state"] == "receiving"
        return t

    # -- drawing
    def redraw(self, sort=True):
        self.resort = getattr(self, "resort", False) or sort
        if not self.pending:
            self.pending = True
            self.after_idle(self._draw)

    def _fit(self, text, font, width, tail=False):
        """`text` cut to `width` pixels; `tail` keeps the end (a file's extension) as well."""
        if font.measure(text) <= width:
            return text
        lo, hi = 0, len(text)
        cut = (lambda n: text[:n - n // 3] + "\u2026" + text[len(text) - n // 3:]) if tail else \
            (lambda n: text[:n] + "\u2026")
        while lo < hi:
            mid = (lo + hi + 1) // 2
            lo, hi = (mid, hi) if font.measure(cut(mid)) <= width else (lo, mid - 1)
        return cut(lo)

    def _describe(self, r):
        """(right-hand text, its colour, second line)"""
        where = [r["dir"]] if r["dir"] else []
        size, st, fg = size_text(r["size"]), r["state"], self.fg
        pct = "%d%%" % (100 * r["got"] // r["size"]) if r["size"] else ""
        if st == "receiving":
            where.append("%s of %s" % (size_text(r["got"]), size))
            right, colour = "%s   %.1f MB/s" % (pct, r["rate"] / 1e6), fg["text"]
        elif st == "done":
            right, colour = "Received", fg["running"]
            where += [size] + ([r["note"]] if r["note"] else [])
        elif st == "skipped":
            right, colour = "Already here", fg["running"]
            where += [size, "same as " + r["note"]]
        elif st == "failed":
            right, colour = "Failed", fg["stopped"]
            where = [r["note"]] + where
        elif st == "paused":
            right, colour = ("Interrupted %s" % pct if r["got"] else "Interrupted"), fg["warn"]
            where = [r["note"], size] + where
        else:
            right, colour = "Waiting", fg["hint"]
            where.append(size)
        where.append("from " + self.device_name(r["from"]))
        return right, colour, "  \u00b7  ".join(where)

    def _draw(self):
        self.pending = False
        c, px, fg = self.canvas, self.px, self.fg
        if self.resort:
            self.resort = False
            self.order = sorted(self.rows.values(), key=lambda r: (self.RANK.get(r["state"], 4),
                                                                   r["seq"] if r["state"] in self.RANK else -r["seq"]))
            region = (0, 0, 1, max(len(self.order) * self.row_h, c.winfo_height()))
            if region != getattr(self, "region", None):
                self.region = region
                c.configure(scrollregion=region)
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if not self.order:
            c.create_text(w // 2, h // 2, text="Files show up here as soon as someone picks them.",
                          fill=fg["hint"], font=self.fonts["normal"], width=max(w - px(40), 50), justify="center")
            return
        top = int(c.canvasy(0))
        x0, x1 = px(4), w - px(12)
        for i in range(max(0, top // self.row_h), min(len(self.order), (top + h) // self.row_h + 1)):
            r, y = self.order[i], i * self.row_h
            right, colour, second = self._describe(r)
            rw = self.fonts["small"].measure(right)
            c.create_text(x0, y + px(7), anchor="nw", fill=fg["text"], font=self.fonts["bold"],
                          text=self._fit(r["name"], self.fonts["bold"], x1 - x0 - rw - px(16), tail=True))
            c.create_text(x1, y + px(8), anchor="ne", text=right, fill=colour, font=self.fonts["small"])
            y2 = y + px(8) + self.fonts["bold"].metrics("linespace")
            c.create_text(x0, y2, anchor="nw", fill=fg["hint"], font=self.fonts["small"],
                          text=self._fit(second, self.fonts["small"], x1 - x0))
            yb = y2 + self.fonts["small"].metrics("linespace") + px(5)
            over = r["state"] in ("done", "skipped")
            part = 1.0 if over else r["got"] / r["size"] if r["size"] else 0.0
            c.create_rectangle(x0, yb, x1, yb + px(4), fill=fg["bar"], width=0)
            if part:
                fill = fg["stopped"] if r["state"] == "failed" else fg["warn"] if r["state"] == "paused" else fg["accent"]
                c.create_rectangle(x0, yb, x0 + (x1 - x0) * part, yb + px(4), fill=fill, width=0)


class App:
    def __init__(self, root, scan=True):
        self.root, self.cfg = root, load_cfg()
        self.proc, self.q, self.asked, self.closing = None, queue.Queue(), set(), False
        self.retries = 12  # scans that may still follow by themselves when a Mac finds nothing
        self.own = local_addresses()
        self.fg = DARK if mac_dark(root) or windows_dark() else LIGHT
        self.scale = max(1.0, root.winfo_fpixels("1i") / 96)
        px = self.px
        self.look()
        root.title("dropdock")
        w, h = min(px(1000), root.winfo_screenwidth() - 40), min(px(700), root.winfo_screenheight() - 90)
        root.geometry("%dx%d" % (w, h))
        root.minsize(min(w, px(860)), min(h, px(620)))
        root.protocol("WM_DELETE_WINDOW", self.quit)
        if MAC:  # Cmd+Q, the app menu and the Dock: Tk's own handler exits at once and leaves the server running
            root.createcommand("::tk::mac::Quit", self.quit)

        page = ttk.Frame(root, padding=px(16))
        page.pack(fill="both", expand=True)
        page.columnconfigure(0, weight=2, uniform="c")
        page.columnconfigure(1, weight=3, uniform="c")
        page.rowconfigure(1, weight=1)

        f = ttk.Frame(page)
        f.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, px(12)))
        ttk.Label(f, text="dropdock", font=self.fonts["title"]).pack(side="left")
        self.state = ttk.Label(f, text="Stopped", foreground=self.fg["stopped"], font=self.fonts["bold"])
        self.state.pack(side="left", padx=px(14), pady=(px(5), 0))
        self.go = ttk.Button(f, text="Start", command=self.start_stop, style="Go.TButton", width=10)
        self.go.pack(side="right")

        left, right = ttk.Frame(page), ttk.Frame(page)
        left.grid(row=1, column=0, sticky="nsew", padx=(0, px(12)))
        right.grid(row=1, column=1, sticky="nsew")

        # -- folder
        f = self.card(left, "Where should the files go?")
        f.columnconfigure(0, weight=1)
        self.dest = tk.StringVar(value=self.cfg["dest"])
        self.lib = tk.StringVar(value=self.cfg["library"])
        self.check = tk.StringVar(value=self.cfg["check"])
        self._folder_row(f, self.dest, 1)
        ttk.Label(f, text="Skip files I already have", style="Card.TLabel").grid(row=2, column=0, columnspan=2,
                                                                                sticky="w", pady=(px(10), 0))
        for i, (value, text) in enumerate((("same", "Look in this same folder"),
                                           ("other", "Look in another folder"),
                                           ("off", "Don't check, always receive"))):
            ttk.Radiobutton(f, text=text, value=value, variable=self.check, command=self.check_changed,
                            style="Card.TRadiobutton").grid(row=3 + i if i < 2 else 6, column=0, columnspan=2,
                                                            sticky="w")
        self.lib_row = self._folder_row(f, self.lib, 5)
        self.show_lib_row()

        # -- devices
        f = self.card(left, "Who may send?", expand=True)
        row = ttk.Frame(f, style="Card.TFrame")
        row.grid(row=0, column=1, columnspan=2, sticky="e", pady=(0, px(8)))
        ttk.Button(row, text="Check all", command=lambda: self.tick_all(True)).pack(side="left")
        ttk.Button(row, text="Uncheck all", command=lambda: self.tick_all(False)).pack(side="left", padx=(px(6), 0))
        cols = ("allow", "name", "ip", "where")
        box = ttk.Frame(f, style="Card.TFrame")
        box.grid(row=1, column=0, columnspan=3, sticky="nsew")
        self.tree = ttk.Treeview(box, columns=cols, displaycolumns=cols[1:], show="tree headings", height=4,
                                 selectmode="none")
        self.tree.column("#0", width=px(50), minwidth=px(50), stretch=False)  # the check mark
        for c, t, wd in zip(cols[1:], ("Name", "Address", "Network"), (88, 112, 62)):
            self.tree.heading(c, text=t, anchor="w")
            self.tree.column(c, width=px(wd), minwidth=px(34), stretch=c != "ip")
        self.tree.bind("<Button-1>", self.toggle)
        self.tree.tag_configure("on", background=self.fg["tick"])
        sb = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        sb.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.configure(yscrollcommand=sb.set)
        self.status = ttk.Label(f, text="Click a row to tick or untick it.", style="Hint.TLabel",
                                foreground=self.fg["hint"])
        self.status.grid(row=2, column=0, columnspan=4, sticky="ew", pady=(px(6), px(6)))
        self.wrap(self.status)
        self.manual = tk.StringVar()
        e = ttk.Entry(f, textvariable=self.manual, width=16)
        e.grid(row=3, column=0, sticky="ew")
        e.bind("<Return>", lambda _: self.add_manual())
        ttk.Button(f, text="Add address", command=self.add_manual).grid(row=3, column=1, padx=px(6))
        self.scan_btn = ttk.Button(f, text="Scan again", command=self.scan)
        self.scan_btn.grid(row=3, column=2, sticky="e")
        self.lans = sorted({str(lan_of(ip)) for ip, lab in self.own if lab == "local network"})
        self.whole = tk.BooleanVar(value=self.cfg.get("whole_lan", False))
        ttk.Checkbutton(f, variable=self.whole, command=self.changed, style="Card.TCheckbutton",
                        text="Any device on my local network").grid(row=4, column=0, columnspan=4, sticky="w",
                                                                    pady=(px(8), 0))
        ttk.Label(f, text="%s. They still need the link." % ", ".join(self.lans or ["None found"]),
                  style="Hint.TLabel").grid(row=5, column=0, columnspan=4, sticky="w", padx=(px(31), 0))
        f.columnconfigure(0, weight=1)
        f.rowconfigure(1, weight=1)
        self.rows = {}
        for ip, (name, where) in self.cfg["allowed"].items():
            self.put_row(ip, name, where, True)

        # -- link
        f = self.card(right, "Open this link on the other device")
        f.columnconfigure(0, weight=1)
        self.links = ttk.Frame(f, style="Card.TFrame")
        self.links.grid(row=1, column=0, sticky="ew")
        self.no_link()
        row = ttk.Frame(f, style="Card.TFrame")
        row.grid(row=2, column=0, sticky="ew", pady=(px(8), 0))
        ttk.Button(row, text="New link", command=self.new_key).pack(side="left")
        self.port = tk.StringVar(value=str(self.cfg["port"]))
        ttk.Entry(row, textvariable=self.port, width=6).pack(side="right")
        ttk.Label(row, text="Port", style="Hint.TLabel").pack(side="right", padx=px(6))

        # -- incoming files
        f = self.card(right, "Incoming files", expand=True)
        f.columnconfigure(0, weight=1)
        f.rowconfigure(3, weight=1)
        self.summary = ttk.Label(f, text="", style="Hint.TLabel")
        self.summary.grid(row=1, column=0, sticky="ew")
        self.total = Bar(f, self.fg, px(8))
        self.total.grid(row=2, column=0, sticky="ew", pady=(px(6), px(6)))
        self.files = TransferList(f, self.fg, px, self.fonts, self.device_name)
        self.files.grid(row=3, column=0, sticky="nsew")
        row = ttk.Frame(f, style="Card.TFrame")
        row.grid(row=4, column=0, sticky="ew", pady=(px(8), 0))
        ttk.Button(row, text="Open folder", command=lambda: open_folder(self.dest.get().strip())).pack(side="left")
        ttk.Button(row, text="Clear finished", command=self.clear_finished).pack(side="left", padx=px(6))
        self.log_btn = ttk.Button(row, text="Show log", command=self.toggle_log)
        self.log_btn.pack(side="right")

        # -- log, in place of the list when asked for
        self.log_box = ttk.Frame(f, style="Card.TFrame")
        self.log = tk.Text(self.log_box, height=8, wrap="word", state="disabled", font="TkFixedFont", relief="flat",
                           borderwidth=0, highlightthickness=0, background=self.fg["card"],
                           foreground=self.fg["text"])
        self.log.pack(fill="both", expand=True, side="left")
        sb = ttk.Scrollbar(self.log_box, command=self.log.yview)
        sb.pack(side="right", fill="y")
        self.log.configure(yscrollcommand=sb.set)

        self.show_totals()
        root.after(200, self.pump)
        if scan:
            self.scan()

    # -- look
    def px(self, n):
        return round(n * self.scale)

    def look(self):
        fg, px = self.fg, self.px
        base = tkfont.nametofont("TkDefaultFont")
        n = abs(base.cget("size")) or 10
        sign = -1 if base.cget("size") < 0 else 1  # negative sizes are pixels

        def font(size, weight="normal"):
            f = base.copy()
            f.configure(size=sign * size, weight=weight)
            return f
        self.fonts = {"normal": base, "small": font(n), "bold": font(n, "bold"), "head": font(n + 1, "bold"),
                      "title": font(n + 9, "bold")}
        self.root.configure(background=fg["bg"])
        st = ttk.Style(self.root)
        st.theme_use("clam")  # the one theme whose colours can be set on every system
        st.configure(".", background=fg["bg"], foreground=fg["text"], fieldbackground=fg["field"],
                     bordercolor=fg["line"], lightcolor=fg["field"], darkcolor=fg["field"], troughcolor=fg["bar"],
                     insertcolor=fg["text"], selectbackground=fg["accent"], selectforeground=fg["on"],
                     focuscolor=fg["accent"], font=base)
        st.configure("Card.TFrame", background=fg["card"])
        st.configure("Card.TLabel", background=fg["card"])
        st.configure("Head.TLabel", background=fg["card"], font=self.fonts["head"])
        st.configure("Hint.TLabel", background=fg["card"], foreground=fg["hint"], font=self.fonts["small"])
        st.configure("TEntry", padding=px(5))
        st.map("TEntry", bordercolor=[("focus", fg["accent"])], lightcolor=[("focus", fg["accent"])],
               fieldbackground=[("readonly", fg["field"])], foreground=[("readonly", fg["text"])])
        st.configure("TButton", background=fg["button"], bordercolor=fg["line"], lightcolor=fg["button"],
                     darkcolor=fg["button"], padding=(px(10), px(4)), width=0, anchor="center")
        st.map("TButton", background=[("active", fg["line"])], foreground=[("disabled", fg["hint"])])
        st.configure("Go.TButton", background=fg["accent"], foreground=fg["on"], bordercolor=fg["accent"],
                     lightcolor=fg["accent"], darkcolor=fg["accent"], font=self.fonts["bold"],
                     padding=(px(16), px(7)))
        st.map("Go.TButton", background=[("active", fg["running"])])
        size = px(20)
        self.marks = {(kind, on): mark_image(self.root, size, fg, on, kind == "TRadiobutton")
                      for kind in ("TCheckbutton", "TRadiobutton") for on in (False, True)}
        for s in ("TCheckbutton", "TRadiobutton"):
            name = "Card." + s
            if name + ".mark" not in st.element_names():
                st.element_create(name + ".mark", "image", self.marks[s, False], ("selected", self.marks[s, True]),
                                  width=size + px(8), sticky="w")
            st.layout(name, [("Checkbutton.padding", {"sticky": "nswe", "children": [
                (name + ".mark", {"side": "left", "sticky": ""}),
                ("Checkbutton.focus", {"side": "left", "sticky": "w", "children": [
                    ("Checkbutton.label", {"sticky": "nswe"})]})]})])
            st.configure(name, background=fg["card"], padding=px(3))
            st.map(name, background=[("active", fg["card"])])
        st.configure("Treeview", background=fg["card"], fieldbackground=fg["card"], foreground=fg["text"],
                     bordercolor=fg["card"], lightcolor=fg["card"], borderwidth=0,
                     rowheight=max(base.metrics("linespace") + px(9), size + px(10)))
        st.configure("Treeview.Heading", background=fg["card"], foreground=fg["hint"], relief="flat",
                     bordercolor=fg["card"], lightcolor=fg["card"], darkcolor=fg["card"], font=self.fonts["small"])
        st.map("Treeview.Heading", background=[("active", fg["card"])])
        st.configure("Vertical.TScrollbar", background=fg["line"], troughcolor=fg["card"], bordercolor=fg["card"],
                     lightcolor=fg["line"], darkcolor=fg["line"], arrowcolor=fg["hint"], gripcount=0)
        st.map("Vertical.TScrollbar", background=[("disabled", fg["card"])], arrowcolor=[("disabled", fg["card"])],
               lightcolor=[("disabled", fg["card"])], darkcolor=[("disabled", fg["card"])])
        st.layout("Vertical.TScrollbar", [("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
            ("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})])  # no arrow buttons
        if WINDOWS and fg is DARK:  # a dark title bar to match
            try:
                from ctypes import byref, c_int, windll
                self.root.update_idletasks()
                windll.dwmapi.DwmSetWindowAttribute(windll.user32.GetParent(self.root.winfo_id()), 20,
                                                    byref(c_int(1)), 4)
            except Exception:
                pass

    def card(self, parent, title, expand=False):
        f = ttk.Frame(parent, style="Card.TFrame", padding=self.px(14))
        f.pack(fill="both" if expand else "x", expand=expand, pady=(0 if not parent.winfo_children()[:-1]
                                                                    else self.px(12), 0))
        ttk.Label(f, text=title, style="Head.TLabel").grid(row=0, column=0, columnspan=4, sticky="w",
                                                           pady=(0, self.px(8)))
        return f

    def wrap(self, label):
        label.bind("<Configure>", lambda ev: label.configure(wraplength=max(ev.width - 4, 80)))

    # -- helpers
    def _folder_row(self, f, var, r):
        row = ttk.Frame(f, style="Card.TFrame")
        row.grid(row=r, column=0, columnspan=2, sticky="ew", pady=self.px(2))
        row.columnconfigure(0, weight=1)
        e = ttk.Entry(row, textvariable=var, width=10)
        e.grid(row=0, column=0, sticky="ew")
        for ev in ("<Return>", "<FocusOut>"):
            e.bind(ev, lambda _: self.folders_changed())
        ttk.Button(row, text="Browse...", command=lambda: self._browse(var)).grid(row=0, column=1,
                                                                                 padx=(self.px(6), 0))
        return row

    def _browse(self, var):
        d = filedialog.askdirectory(initialdir=var.get() if os.path.isdir(var.get()) else None)
        if d:
            var.set(os.path.normpath(d))
            self.folders_changed()

    def show_lib_row(self):
        if self.check.get() == "other":
            self.lib_row.grid()
        else:
            self.lib_row.grid_remove()

    def check_changed(self):
        self.show_lib_row()
        self.folders_changed()

    def folders(self):
        return self.dest.get().strip(), library_of(self.check.get(), self.dest.get().strip(), self.lib.get().strip())

    def folders_changed(self):
        """Remember the folders at once, and let a running server use them."""
        if not self.dest.get().strip():
            return  # half-typed; Start asks for it
        self.settings()
        if self.proc and self.folders() != self.running_folders:
            self.changed()

    def write(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text.rstrip("\n") + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def toggle_log(self):
        if self.log_box.winfo_manager():
            self.log_box.grid_remove()
            self.files.grid()
            self.log_btn.configure(text="Show log")
        else:
            self.files.grid_remove()
            self.log_box.grid(row=3, column=0, sticky="nsew")
            self.log_btn.configure(text="Show files")

    def device_name(self, ip):
        iid = self.rows.get(ip)
        name = self.tree.set(iid, "name") if iid else ""
        return ip if not name or name.startswith("(") else name

    def clear_finished(self):
        self.files.clear_finished()
        self.show_totals()

    def show_totals(self):
        t = self.files.totals()
        if not t["n"]:
            self.summary.configure(text="Nothing yet")
        else:
            bits = ["%d of %s here" % (t["over"], count(t["n"])),
                    "%s of %s" % (size_text(t["got"]), size_text(t["size"]))]
            if t["failed"]:
                bits.append("%d failed" % t["failed"])
            if t["rate"] > 1000:
                bits += ["%.1f MB/s" % (t["rate"] / 1e6), time_left((t["size"] - t["got"]) / t["rate"])]
            self.summary.configure(text="  \u00b7  ".join(bits))
        done = t["n"] and t["over"] + t["failed"] == t["n"]
        self.total.show(t["got"] / t["size"] if t["size"] else 1.0 if done else 0.0)

    def put_row(self, ip, name, where, allowed=None):
        if ip in self.rows:
            iid = self.rows[ip]
            if name and name != "(unnamed device)":
                self.tree.set(iid, "name", name)
            if where:
                self.tree.set(iid, "where", where)
            if allowed is not None:
                self.tick(iid, allowed)
            return
        self.rows[ip] = self.tree.insert("", "end", values=("", name, ip, where))
        self.tick(self.rows[ip], allowed)

    def tick(self, iid, on):
        self.tree.set(iid, "allow", "yes" if on else "")
        self.tree.item(iid, image=self.marks["TCheckbutton", bool(on)], tags=("on",) if on else ())

    def tick_all(self, on):
        rows = [i for i in self.tree.get_children() if bool(self.tree.set(i, "allow")) != on]
        for iid in rows:
            self.tick(iid, on)
        if rows:
            self.changed()

    def allowed(self):
        return {self.tree.set(i, "ip"): (self.tree.set(i, "name"), self.tree.set(i, "where"))
                for i in self.tree.get_children() if self.tree.set(i, "allow")}

    def toggle(self, ev):
        iid = self.tree.identify_row(ev.y)
        if iid:
            self.tick(iid, not self.tree.set(iid, "allow"))
            self.changed()

    def changed(self):
        if self.proc and not (self.allowed() or self.whole.get() and self.lans):
            self.stop()
            self.settings()
            self.status.configure(text="Nobody may send now, so receiving has stopped. Tick a device and press Start.")
        elif self.proc:
            self.status.configure(text=CHANGED)
            self.restart()

    def add_manual(self):
        txt = self.manual.get().strip()
        try:
            ipaddress.ip_network(txt, strict=False)
        except ValueError:
            messagebox.showerror(APP, "'%s' is not an address like 192.168.1.50 or a network like "
                                      "192.168.1.0/24" % txt)
            return
        self.put_row(txt, "(added by hand)", "", True)
        self.manual.set("")
        self.changed()

    def new_key(self):
        if messagebox.askyesno(APP, "Make a new link? The old link stops working."):
            self.cfg["key"] = secrets.token_urlsafe(9)
            save_cfg(self.cfg)
            self.changed()

    # -- discovery
    def scan(self, quiet=False):
        self.scan_btn.configure(state="disabled")
        if not quiet:
            self.status.configure(text="Looking for devices on the network...")

        def work():
            try:
                rows = discover(self.own)
            except Exception as e:  # discovery is best effort
                rows = []
                self.q.put(("line", "scan failed: %s" % e, None))
            self.q.put(("scan", rows))
        threading.Thread(target=work, daemon=True).start()

    # -- server
    def settings(self):
        self.cfg.update(dest=self.dest.get().strip(), library=self.lib.get().strip(), check=self.check.get(),
                        allowed={ip: list(v) for ip, v in self.allowed().items()}, whole_lan=self.whole.get())
        try:
            self.cfg["port"] = int(self.port.get())
        except ValueError:
            pass
        save_cfg(self.cfg)

    def start_stop(self):
        if self.proc:
            self.stop()
        else:
            self.start()

    def server_cmd(self):
        allow = list(self.cfg["allowed"])
        if self.whole.get():
            allow += self.lans
        if getattr(sys, "frozen", False):  # installed app: the same executable runs the server ("dropdock serve")
            start = [sys.executable, "serve"]
        else:
            py = sys.executable
            if WINDOWS and py.lower().endswith("pythonw.exe"):
                py = py[:-len("pythonw.exe")] + "python.exe"
            start = [py, "-u", SERVER]
        cmd = start + ["--port", str(self.cfg["port"]), "--dest", self.cfg["dest"],
               "--key=" + self.cfg["key"],  # one word: a random key may start with "-"
               "--library", self.folders()[1] or "none", "--window"]
        for b in [ip for ip, _ in self.own] or ["0.0.0.0"]:
            cmd += ["--bind", b]
        for a in allow:
            cmd += ["--allow", a]
        return cmd, allow

    def start(self):
        self.settings()
        cmd, allow = self.server_cmd()
        if not allow:
            messagebox.showinfo(APP, "Tick at least one device (or the local-network box) first.\n\n"
                                     "Can't find the device in the list? Tick any row, start, then open the "
                                     "link on it - this window will ask whether to let it in.")
            return
        if not self.cfg["dest"]:
            messagebox.showerror(APP, "Choose the folder the files should go to.")
            return
        try:
            env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
            # the server stops when its stdin closes, so it never outlives this window, even if that crashes
            self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
                                         creationflags=NOWIN, bufsize=1, encoding="utf-8", errors="replace")
        except OSError as e:
            messagebox.showerror(APP, "Could not start the server:\n%s" % e)
            return
        self.running_folders = self.folders()
        self.write("--- started %s" % time.strftime("%H:%M:%S"))
        threading.Thread(target=self.reader, args=(self.proc,), daemon=True).start()
        self.go.configure(text="Stop")
        self.state.configure(text="Running", foreground=self.fg["running"])
        self.files.resume(HALTED)
        for w in self.links.winfo_children():
            w.destroy()

    def no_link(self):
        for w in self.links.winfo_children():
            w.destroy()
        ttk.Label(self.links, text="Press Start to get the link.", style="Hint.TLabel").pack(anchor="w")

    def stopped(self):
        """What the window shows once the server is gone."""
        self.go.configure(text="Start")
        self.state.configure(text="Stopped", foreground=self.fg["stopped"])
        self.no_link()
        self.files.interrupt(HALTED)
        self.show_totals()

    def reader(self, proc):
        for line in proc.stdout:
            self.q.put(("line", line, proc))
        self.q.put(("exit", proc.wait(), proc))

    def stop(self):
        p, self.proc = self.proc, None
        if p:
            p.terminate()
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()
        self.stopped()

    def restart(self):
        self.stop()
        self.start()

    def link_row(self, url, where):
        row = ttk.Frame(self.links, style="Card.TFrame")
        row.pack(fill="x", pady=self.px(2))
        e = ttk.Entry(row, font="TkFixedFont")
        e.insert(0, url)
        e.configure(state="readonly")
        e.pack(side="left", fill="x", expand=True)
        ttk.Label(row, text=where, style="Hint.TLabel").pack(side="left", padx=self.px(8))

        def copy():
            self.root.clipboard_clear()
            self.root.clipboard_append(url)
            self.status.configure(text="Link copied.")
        ttk.Button(row, text="Copy", command=copy).pack(side="left")

    def pump(self):
        changes = []
        try:
            while True:
                msg = self.q.get_nowait()
                if msg[0] == "scan":
                    for ip, name, where in msg[1]:
                        self.put_row(ip, name, where)
                    n = sum(1 for r in msg[1] if r[2] == "local network")
                    if MAC and not n:  # most likely macOS is still asking whether dropdock may use the network
                        self.status.configure(text="No devices found. If macOS asks, let dropdock find devices, or "
                                                   "allow it in System Settings > Privacy & Security > Local "
                                                   "Network. You can also open the link on the device anyway.")
                        if self.retries:
                            self.retries -= 1
                            self.root.after(5000, lambda: self.scan(quiet=True))
                    else:
                        self.status.configure(text="Found %d device(s) on the local network. Click a row to tick it. "
                                                   "Don't see the device? Open the link on it anyway - this window "
                                                   "will ask." % n)
                    self.scan_btn.configure(state="normal")
                elif msg[0] == "line":
                    line, proc = msg[1], msg[2]
                    if proc is not None and proc is not self.proc:
                        continue
                    if line.startswith("@dropdock "):
                        try:
                            changes += json.loads(line[len("@dropdock "):])
                        except ValueError:
                            pass
                        continue
                    self.write(line)
                    m = re.match(r"URL: (http://([\d.]+):\d+/\S+)", line)
                    if m:
                        if self.status.cget("text") == CHANGED:
                            self.status.configure(text="Changed. Uploads in progress continue by themselves.")
                        where = dict(self.own).get(m.group(2), "")
                        self.link_row(m.group(1), where)
                    m = re.search(r"refused client ([\d.]+)", line)
                    if m and m.group(1) not in self.asked:
                        self.asked.add(m.group(1))
                        ip = m.group(1)  # look the name up off the UI thread, then ask
                        threading.Thread(target=lambda ip=ip: self.q.put(("ask", ip, reverse_name(ip))),
                                         daemon=True).start()
                elif msg[0] == "ask":
                    self.ask_allow(msg[1], msg[2])
                elif msg[0] == "exit":
                    if msg[2] is self.proc:
                        self.write("--- server stopped (exit code %s). Is the port already in use? Try another "
                                   "port." % msg[1])
                        self.proc = None
                        self.stopped()
        except queue.Empty:
            pass
        if changes:
            if not self.proc:  # read just before the server went away
                for c in changes:
                    if c["state"] in ("receiving", "waiting"):
                        c.update(state="paused", note=HALTED, rate=0)
            self.files.update_rows(changes)
            self.show_totals()
        self.root.after(200, self.pump)

    def ask_allow(self, ip, name=""):
        if messagebox.askyesno(APP, "%s (%s) opened the link but isn't allowed yet.\n\nLet it send files?"
                               % (name or "A device", ip)):
            self.put_row(ip, name or "(unnamed device)", "", True)
            self.changed()

    def quit(self):
        if self.closing:  # Cmd+Q again while the question is open
            return
        self.closing = True
        if self.proc and not messagebox.askyesno(APP, "Stop receiving and close? Unfinished uploads can be "
                                                      "resumed later."):
            self.closing = False
            return
        self.settings()
        self.stop()
        self.root.destroy()


def main():
    problem = old_mac_tk()
    if problem:  # check before tk.Tk(): Apple's Tk can abort the whole process while starting
        sys.stderr.write(problem)
        return 1
    if WINDOWS:
        try:
            from ctypes import windll
            windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    root = tk.Tk()
    App(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
