import gc
import http.client
import json
import socket
import sys

import pytest

tk = pytest.importorskip("tkinter")


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@pytest.fixture
def root():
    r = None
    for attempt in range(2):  # Tk occasionally fails to start right after another window was torn down
        try:
            r = tk.Tk()
            break
        except tk.TclError:
            gc.collect()
    if r is None:
        pytest.skip("no display: %s" % sys.exc_info()[1])
    yield r
    try:
        r.destroy()
    except tk.TclError:
        pass


def test_unknown_device_is_offered_and_let_in(root, tmp_path, monkeypatch):
    from dropdock import launcher as L
    monkeypatch.setattr(L, "CFG", str(tmp_path / "cfg" / "launcher.json"))
    monkeypatch.setattr(L, "local_addresses", lambda: [("127.0.0.1", "test")])
    monkeypatch.setattr(L, "reverse_name", lambda ip: "laptop")
    asked = []
    monkeypatch.setattr(L.messagebox, "askyesno", lambda *a, **k: asked.append(a[1]) or True)
    app = L.App(root, scan=False)
    port = free_port()
    app.dest.set(str(tmp_path / "in"))
    app.check.set("off")
    app.port.set(str(port))
    app.put_row("192.0.2.10", "someone else", "local network", True)   # 127.0.0.1 itself is not ticked
    log = []

    def get():
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        c.request("GET", "/" + app.cfg["key"] + "/")
        return c.getresponse().status

    def links():
        return [w.winfo_children()[0].get() for w in app.links.winfo_children() if w.winfo_children()]

    state = {"phase": "start", "proc": None}

    def step():
        ph = state["phase"]
        if ph == "start":
            app.start()
            state["phase"], state["proc"] = "wait_ready", app.proc
        elif ph == "wait_ready" and links():           # the server printed its link: it is listening
            log.append(("before", get()))
            state["phase"] = "wait_restart"
        elif ph == "wait_restart" and asked and app.proc is not state["proc"] and links():
            log.append(("after", get()))
            log.append(("links", links()))
            app.quit()
            return
        root.after(200, step)

    def watchdog():  # never hang the test run if a step fails; keep what the window showed
        state["shown"] = "phase=%s proc_changed=%s asked=%s\n%s" % (
            state["phase"], app.proc is not state["proc"], asked, app.log.get("1.0", "end"))
        root.quit()

    root.after(200, step)
    root.after(60000, watchdog)
    root.mainloop()
    if app.proc:  # the watchdog fired: don't leave a server running
        app.proc.kill()
    assert log and log[0] == ("before", 403), state.get("shown")
    assert asked and "127.0.0.1" in asked[0]
    assert len(log) > 1, state.get("shown")
    assert log[1] == ("after", 200)
    assert log[2][1] == ["http://127.0.0.1:%d/%s/" % (port, app.cfg["key"])]
    cfg = json.load(open(L.CFG, encoding="utf-8"))
    assert set(cfg["allowed"]) == {"192.0.2.10", "127.0.0.1"} and cfg["check"] == "off"


def test_server_cmd_turns_off_duplicate_check(root, tmp_path, monkeypatch):
    from dropdock import launcher as L
    monkeypatch.setattr(L, "CFG", str(tmp_path / "launcher.json"))
    monkeypatch.setattr(L, "local_addresses", lambda: [("192.168.1.20", "local network")])
    app = L.App(root, scan=False)
    app.check.set("off")
    app.whole.set(True)
    app.settings()
    cmd, allow = app.server_cmd()
    assert cmd[cmd.index("--library") + 1] == "none"
    assert allow == ["192.168.1.0/24"]
    assert cmd[cmd.index("--bind") + 1] == "192.168.1.20"


def test_a_key_that_starts_with_a_dash_works(root, tmp_path, monkeypatch):
    """One random key in 64 does; the server then refused to start every time."""
    import subprocess
    L, app = make_app(root, tmp_path, monkeypatch, {"key": "-abc123", "dest": str(tmp_path / "in")})
    app.port.set(str(free_port()))
    app.put_row("127.0.0.1", "me", "", True)
    app.settings()
    p = subprocess.Popen(app.server_cmd()[0], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline().strip().endswith("/-abc123/")
    finally:
        p.kill()


def test_clicking_a_row_ticks_it(root, tmp_path, monkeypatch):
    L, app = make_app(root, tmp_path, monkeypatch)
    app.put_row("192.0.2.1", "d", "", False)
    root.update()
    for want in (["192.0.2.1"], []):
        x, y, w, h = app.tree.bbox(app.rows["192.0.2.1"])
        app.tree.event_generate("<Button-1>", x=x + w // 2, y=y + h // 2)
        root.update()
        assert list(app.allowed()) == want


def test_check_all_and_uncheck_all(root, tmp_path, monkeypatch):
    L, app = make_app(root, tmp_path, monkeypatch)
    for i in range(3):
        app.put_row("192.0.2.%d" % i, "d%d" % i, "", i == 0)
    calls = []
    monkeypatch.setattr(app, "restart", lambda: calls.append("restart"))
    monkeypatch.setattr(app, "stop", lambda: calls.append("stop"))
    app.proc = object()
    app.tick_all(True)
    assert len(app.allowed()) == 3 and calls == ["restart"]    # one restart, not one per device
    app.tick_all(True)
    assert calls == ["restart"]
    iid = app.rows["192.0.2.1"]
    assert app.tree.item(iid, "image")[0] == str(app.marks["TCheckbutton", True])
    app.tick_all(False)
    assert app.allowed() == {} and calls == ["restart", "stop"]  # nobody left: stop without an error box
    assert app.tree.item(iid, "image")[0] == str(app.marks["TCheckbutton", False])


def test_arp_parsing(monkeypatch):
    from dropdock import launcher as L
    win = ("Interface: 192.168.1.20 --- 0xf\n  Internet Address      Physical Address      Type\n"
           "  192.168.1.1           02-10-18-5e-8d-d8     dynamic\n"
           "  192.168.1.255         ff-ff-ff-ff-ff-ff     static\n")
    mac = "? (192.168.1.1) at 2:10:18:5e:8d:d8 on en0 ifscope [ethernet]\n? (192.168.1.7) at (incomplete) on en0\n"
    monkeypatch.setattr(L, "run", lambda cmd, timeout=10: win)
    assert L.arp_neighbours("192.168.1.20")[0] == "192.168.1.1"
    monkeypatch.setattr(L, "run", lambda cmd, timeout=10: mac)
    assert L.arp_neighbours("192.168.1.20") == ["192.168.1.1"]


def test_mac_finds_devices_by_ping_when_arp_is_empty(monkeypatch):
    from dropdock import launcher as L
    monkeypatch.setattr(L, "MAC", True)
    monkeypatch.setattr(L, "run", lambda cmd, timeout=10: "")
    monkeypatch.setattr(L, "netbios_sweep", lambda net: {"192.168.1.9": "PC"})
    monkeypatch.setattr(L, "ping_sweep", lambda net: {"192.168.1.1", "192.168.1.20", "192.168.1.255"})
    monkeypatch.setattr(L, "reverse_name", lambda ip: "router")
    monkeypatch.setattr(L, "tailscale_peers", lambda: [])
    assert L.discover([("192.168.1.20", "local network")]) == [
        ("192.168.1.1", "router", "local network"), ("192.168.1.9", "PC", "local network")]


def test_ping_packet_has_a_valid_checksum():
    import struct
    from dropdock import launcher as L
    for seq in (0, 1, 65535):
        total = sum(struct.unpack("!8H", L.ping_packet(seq)))
        while total >> 16:
            total = (total >> 16) + (total & 0xffff)
        assert total == 0xffff


def test_mac_scan_that_finds_nothing_names_the_permission_and_repeats(root, tmp_path, monkeypatch):
    from dropdock import launcher as L
    monkeypatch.setattr(L, "CFG", str(tmp_path / "launcher.json"))
    monkeypatch.setattr(L, "local_addresses", lambda: [("192.168.1.20", "local network")])
    monkeypatch.setattr(L, "MAC", True)
    app = L.App(root, scan=False)
    later, scans = [], []
    monkeypatch.setattr(app.root, "after", lambda ms, fn=None, *a: later.append((ms, fn)))
    monkeypatch.setattr(app, "scan", lambda quiet=False: scans.append(quiet))
    app.q.put(("scan", []))
    app.pump()
    assert "Local Network" in app.status.cget("text")
    [fn for ms, fn in later if ms == 5000][0]()
    assert scans == [True]
    app.retries, later[:] = 0, []
    app.q.put(("scan", []))
    app.pump()
    assert not [ms for ms, fn in later if ms == 5000]
    app.q.put(("scan", [("192.168.1.1", "router", "local network")]))
    app.pump()
    assert app.status.cget("text").startswith("Found 1 device(s)")


def test_old_mac_tk_is_refused_before_a_window_opens(monkeypatch, capsys):
    from dropdock import launcher as L
    monkeypatch.setattr(L, "MAC", True)
    monkeypatch.setattr(L.tk, "TkVersion", 8.5)
    monkeypatch.setattr(L.tk, "Tk", lambda *a, **k: pytest.fail("opened a window with Tk 8.5"))
    assert L.main() == 1
    err = capsys.readouterr().err
    assert "Tk 8.5" in err and "python.org" in err and "dropdock serve" in err


def test_new_tk_is_fine(monkeypatch):
    from dropdock import launcher as L
    monkeypatch.setattr(L, "MAC", True)
    monkeypatch.setattr(L.tk, "TkVersion", 8.6)
    assert L.old_mac_tk() is None
    monkeypatch.setattr(L.tk, "TkVersion", 9.0)
    assert L.old_mac_tk() is None


def test_status_colours_follow_mac_dark_mode(root, tmp_path, monkeypatch):
    from dropdock import launcher as L
    monkeypatch.setattr(L, "CFG", str(tmp_path / "launcher.json"))
    monkeypatch.setattr(L, "local_addresses", lambda: [])
    monkeypatch.setattr(L, "mac_dark", lambda r: True)
    app = L.App(root, scan=False)
    assert str(app.state.cget("foreground")) == L.DARK["stopped"]
    assert str(app.status.cget("foreground")) == L.DARK["hint"]


def make_app(root, tmp_path, monkeypatch, saved=None):
    from dropdock import launcher as L
    monkeypatch.setattr(L, "CFG", str(tmp_path / "launcher.json"))
    monkeypatch.setattr(L, "local_addresses", lambda: [("127.0.0.1", "test")])
    if saved is not None:
        (tmp_path / "launcher.json").write_text(json.dumps(saved), encoding="utf-8")
    return L, L.App(root, scan=False)


def test_one_folder_is_used_for_both_and_remembered(root, tmp_path, monkeypatch):
    L, app = make_app(root, tmp_path, monkeypatch)
    pick = str(tmp_path / "shows")
    monkeypatch.setattr(L.filedialog, "askdirectory", lambda **k: pick)
    app._browse(app.dest)                                   # one pick, nothing else pressed
    cmd, _ = app.server_cmd()
    assert cmd[cmd.index("--dest") + 1] == cmd[cmd.index("--library") + 1] == pick
    again = L.load_cfg()                                    # what the next start sees
    assert again["dest"] == pick and again["check"] == "same"


@pytest.mark.parametrize("dest, lib, check", [
    ("/a", "/a", "same"), ("/a", None, "same"), ("/a", "/b", "other"), ("/a", "", "off")])
def test_settings_from_older_versions(tmp_path, monkeypatch, dest, lib, check):
    from dropdock import launcher as L
    monkeypatch.setattr(L, "CFG", str(tmp_path / "launcher.json"))
    lib = L._DEST if lib is None else lib                   # None: left at the default
    (tmp_path / "launcher.json").write_text(json.dumps({"dest": dest, "library": lib, "key": "abcd"}))
    cfg = L.load_cfg()
    assert cfg["check"] == check
    assert L.library_of(cfg["check"], cfg["dest"], cfg["library"]) == {"same": dest, "other": lib, "off": ""}[check]


def row(name, state, got=0, size=100, rate=0, note="", folder=""):
    return {"from": "192.0.2.1", "dir": folder, "name": name, "size": size, "got": got, "state": state,
            "note": note, "rate": rate}


def test_incoming_files_are_listed_with_bars(root, tmp_path, monkeypatch):
    L, app = make_app(root, tmp_path, monkeypatch)
    app.put_row("192.0.2.1", "laptop", "Tailscale", True)
    app.files.update_rows([row("n%d.jpg" % i, "waiting") for i in range(5000)])
    app.files.update_rows([row("n3.jpg", "receiving", 50, rate=1e6), row("n4.jpg", "done", 100)])
    app.show_totals()
    root.update()
    assert len(app.files.rows) == 5000 and app.files.order[0]["name"] == "n3.jpg"
    assert app.files.order[-1]["name"] == "n4.jpg"
    c = app.files.canvas
    texts = [c.itemcget(i, "text") for i in c.find_all() if c.type(i) == "text"]
    assert "n3.jpg" in texts and any("from laptop" in t for t in texts)
    assert len(texts) < 200                                 # only what is in view is drawn
    assert app.summary.cget("text").startswith("1 of 5000 files here")
    app.files.interrupt("x")
    assert {r["state"] for r in app.files.rows.values()} == {"paused", "done"}
    app.files.resume("x")
    assert app.files.totals()["over"] == 1 and app.files.rows[("192.0.2.1", "", "n3.jpg", 100)]["state"] == "waiting"


def test_mac_quit_goes_through_the_window(root, tmp_path, monkeypatch):
    """Cmd+Q calls ::tk::mac::Quit, whose default just exits and would leave the server running."""
    from dropdock import launcher as L
    monkeypatch.setattr(L, "MAC", True)
    calls = []
    monkeypatch.setattr(L.App, "quit", lambda self: calls.append(1))
    make_app(root, tmp_path, monkeypatch)
    root.tk.call("::tk::mac::Quit")
    assert calls == [1]
