import hashlib
import http.client
import json
import os
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

import pytest

from dropdock import server as S

CH = S.CHUNK
KEY = "k3yk3y"


@pytest.fixture
def server(srv):
    return srv.server


class Running(tuple):
    """(port, dest, library), with the server object as .server"""


@pytest.fixture
def srv(tmp_path):
    """A server on 127.0.0.1 with a random port; yields (port, dest, library)."""
    dest, lib = tmp_path / "dest", tmp_path / "lib"
    lib.mkdir()
    servers = S.make_servers(["127.0.0.1"], 0, ["127.0.0.0/8"], str(dest), KEY, str(lib), host_label="test<box>")
    s = servers[0]
    threading.Thread(target=s.serve_forever, daemon=True).start()
    S._states.clear()
    running = Running((s.server_address[1], dest, lib))
    running.server = s
    yield running
    s.shutdown()
    s.server_close()


def conn(port):
    return http.client.HTTPConnection("127.0.0.1", port, timeout=30)


def req(c, method, path, body=None):
    c.request(method, path, body=body)
    r = c.getresponse()
    b = r.read()
    try:
        return r.status, json.loads(b or b"null")
    except ValueError:
        return r.status, b


def q(name, size, **k):
    return urlencode({"name": name, "size": size, **k})


def put(port, name, data, i, fp=""):
    return req(conn(port), "PUT", f"/{KEY}/put?" + q(name, len(data), index=i, fp=fp), data[i * CH:(i + 1) * CH])


def test_resumable_parallel_upload(srv):
    port, dest, _ = srv
    data = os.urandom(5 * CH + 12345)          # 6 pieces, last one short
    name, size = "clip.mp4", len(data)
    (dest / ".partial").mkdir()
    part = dest / ".partial" / f"{name}.{size}.ab12.part"
    part.write_bytes(data[:2 * CH])            # a run that stopped after two pieces
    (dest / ".partial" / f"{name}.{size}.ab12.part.json").write_text(json.dumps({"chunk": CH, "size": size, "done": [0, 1]}))
    c = conn(port)
    s, st = req(c, "GET", f"/{KEY}/status?" + q(name, size, fp="ab12"))
    assert st["missing"] == [2, 3, 4, 5] and st["total"] == 6
    # a piece cut off halfway is not recorded
    sk = socket.create_connection(("127.0.0.1", port))
    sk.sendall((f"PUT /{KEY}/put?{q(name, size, index=3, fp='ab12')} HTTP/1.1\r\nHost: x\r\nContent-Length: {CH}\r\n\r\n")
               .encode() + data[3 * CH:3 * CH + CH // 2])
    sk.close()
    time.sleep(0.3)
    assert req(c, "GET", f"/{KEY}/status?" + q(name, size, fp="ab12"))[1]["missing"] == [2, 3, 4, 5]
    # wrong length refused
    assert req(conn(port), "PUT", f"/{KEY}/put?" + q(name, size, index=2), data[:100])[0] == 400
    # keep-alive: one connection serves several requests
    c2 = conn(port)
    assert req(c2, "GET", f"/{KEY}/status?" + q(name, size))[0] == req(c2, "GET", f"/{KEY}/status?" + q(name, size))[0] == 200
    # remaining pieces in parallel, out of order, one twice
    with ThreadPoolExecutor(4) as ex:
        res = list(ex.map(lambda i: put(port, name, data, i, 'ab12'), [5, 3, 4, 3]))
    assert all(s == 200 for s, _ in res)
    s, r = put(port, name, data, 2, 'ab12')
    assert r["done"]
    got = (dest / name).read_bytes()
    assert hashlib.sha256(got).digest() == hashlib.sha256(data).digest()
    assert not (dest / ".partial").exists()     # nothing left in it
    # a late retry after the file is finished is harmless
    s, r = put(port, name, data, 1, 'ab12')
    assert r["done"] and r["note"] == "already there"
    assert (dest / name).read_bytes() == got and not (dest / ".partial").exists()
    assert req(conn(port), "GET", f"/{KEY}/status?" + q(name, size, fp="ab12"))[1]["done"]


def test_same_name_different_content_gets_new_name(srv):
    port, dest, _ = srv
    (dest / "a.bin").write_bytes(b"old")
    data = b"new content"
    s, r = put(port, "a.bin", data, 0)
    assert r["done"]
    assert (dest / "a.bin").read_bytes() == b"old" and (dest / "a (2).bin").read_bytes() == data


def test_empty_file(srv):
    port, dest, _ = srv
    s, st = req(conn(port), "GET", f"/{KEY}/status?" + q("empty.txt", 0))
    assert st["done"] and (dest / "empty.txt").read_bytes() == b""


def samples(data):
    if len(data) <= S.SAMPLE_N * S.SAMPLE_L:
        return data
    L, N = S.SAMPLE_L, S.SAMPLE_N
    return b"".join(data[i * (len(data) - L) // (N - 1):][:L] for i in range(N))


@pytest.mark.parametrize("size", [1000, S.SAMPLE_N * S.SAMPLE_L, 3 * 1024 * 1024 + 7])
def test_duplicate_check(srv, size):
    port, _, lib = srv
    data = os.urandom(size)
    (lib / "sub").mkdir()
    (lib / "sub" / "have.mov").write_bytes(data)
    s, r = req(conn(port), "POST", f"/{KEY}/check?" + q("phone_name.mov", size), samples(data))
    assert s == 200 and r["dup"] == os.path.join("sub", "have.mov")
    other = bytearray(samples(data))
    other[len(other) // 2] ^= 0xFF
    assert req(conn(port), "POST", f"/{KEY}/check?" + q("x.mov", size), bytes(other))[1]["dup"] is None
    assert req(conn(port), "POST", f"/{KEY}/check?" + q("x.mov", size + 1),
               samples(data + b"!"))[1]["dup"] is None


def test_wrong_key_and_refused_client(srv, tmp_path):
    port, _, _ = srv
    assert req(conn(port), "GET", "/wrong/status?" + q("a", 1))[0] == 404
    servers = S.make_servers(["127.0.0.1"], 0, ["10.0.0.0/8"], str(tmp_path / "d2"), KEY)
    s = servers[0]
    threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        assert req(conn(s.server_address[1]), "GET", f"/{KEY}/")[0] == 403
    finally:
        s.shutdown()
        s.server_close()


def test_page_escapes_host_name(srv):
    port, _, _ = srv
    s, body = req(conn(port), "GET", f"/{KEY}/")
    assert s == 200
    text = body.decode()
    assert "<title>Send to test&lt;box&gt;</title>" in text
    assert 'const HOST = "test\\u003cbox>";' in text
    assert "<box>" not in text


def test_not_enough_space(srv, monkeypatch):
    port, _, _ = srv
    real = S.shutil.disk_usage
    monkeypatch.setattr(S.shutil, "disk_usage", lambda p: real(p)._replace(free=10))
    s, r = req(conn(port), "GET", f"/{KEY}/status?" + q("big.bin", 10 ** 9))
    assert s == 507 and "not enough space" in r["error"]


def test_log_is_capped(srv):
    port, _, _ = srv
    assert req(conn(port), "POST", f"/{KEY}/log", b"x" * 100000)[0] == 204


@pytest.mark.parametrize("raw,expect", [
    ("photo.jpg", "photo.jpg"),
    ("../../etc/passwd", "passwd"),
    ("C:\\Users\\x\\video.mp4", "video.mp4"),
    ("a:b?.txt", "a_b_.txt"),
    ("CON.txt", "_CON.txt"),
    ("trailing. ", "trailing"),
])
def test_safe_name(raw, expect):
    assert S.safe_name(raw) == expect


@pytest.mark.parametrize("raw", ["", "..", ".partial", "  "])
def test_safe_name_rejects(raw):
    with pytest.raises(ValueError):
        S.safe_name(raw)


def test_folder_structure_is_kept(srv):
    port, dest, _ = srv
    for folder, data in (("Trip/day 1", b"one"), ("Trip/day 2", b"two")):   # same name and size, two folders
        qs = q("a.txt", 3, dir=folder, fp="ab", index=0)
        s, r = req(conn(port), "PUT", f"/{KEY}/put?" + qs, data)
        assert s == 200 and r["done"] and r["note"] == ""
    assert (dest / "Trip" / "day 1" / "a.txt").read_bytes() == b"one"
    assert (dest / "Trip" / "day 2" / "a.txt").read_bytes() == b"two"
    s, st = req(conn(port), "GET", f"/{KEY}/status?" + q("empty", 0, dir="Trip/new"))
    assert st["done"] and (dest / "Trip" / "new" / "empty").exists()


@pytest.mark.parametrize("folder", ["../up", "a/../../b", "a\\..\\..\\b/..", ".partial", "x/" * 50])
def test_folder_cannot_leave_the_destination(srv, folder):
    port, dest, _ = srv
    s, r = req(conn(port), "PUT", f"/{KEY}/put?" + q("a.txt", 3, dir=folder, index=0), b"abc")
    assert s == 400
    assert os.listdir(dest) == []


def test_refusal_reaches_a_sender_with_a_big_body(srv):
    """The reason must arrive even though the server doesn't want the piece (closing at once can lose it)."""
    port, _, _ = srv
    for _ in range(5):
        s, r = req(conn(port), "PUT", f"/{KEY}/put?" + q("a.bin", CH, dir="..", index=0), b"x" * CH)
        assert s == 400 and r["error"] == "bad name"


def test_safe_dir_cleans_names():
    assert S.safe_dir("/C:/a\\..\\b/CON/") == "C_/a_.._b/_CON"


def test_folder_that_cannot_be_made_is_reported_first(srv):
    port, dest, _ = srv
    (dest / "Trip").write_bytes(b"a file")
    s, r = req(conn(port), "GET", f"/{KEY}/status?" + q("a.txt", 3, dir="Trip"))
    assert s == 400 and "could not make the folder Trip" in r["error"]


def test_duplicates_inside_folders(srv):
    port, dest, lib = srv
    small, big = b"x = 1", os.urandom(S.SMALL)
    (lib / "small.py").write_bytes(small)
    (lib / "big.mov").write_bytes(big)

    def dup(name, data, **k):
        return req(conn(port), "POST", f"/{KEY}/check?" + q(name, len(data), **k), samples(data))[1]["dup"]
    assert dup("big.mov", big, dir="Trip") == "big.mov"
    assert dup("small.py", small) == "small.py"
    assert dup("small.py", small, dir="Trip") is None        # the folder should arrive complete
    (dest / "Trip").mkdir()
    (dest / "Trip" / "small.py").write_bytes(small)
    assert dup("small.py", small, dir="Trip") == os.path.join("Trip", "small.py")


def test_transfers_follow_an_upload(srv, server):
    port, tr = srv[0], server.transfers
    data = os.urandom(CH + 100)
    files = [["Trip", "clip.mov", len(data)], ["Trip", "later.mov", 5], ["..", "bad", 1]]
    assert req(conn(port), "POST", f"/{KEY}/announce?tab=t1", json.dumps(files).encode())[0] == 200
    got = {c["name"]: c for c in tr.changes()}
    assert set(got) == {"clip.mov", "later.mov"} and got["clip.mov"]["state"] == "waiting"
    req(conn(port), "GET", f"/{KEY}/status?" + q("clip.mov", len(data), dir="Trip"))
    req(conn(port), "PUT", f"/{KEY}/put?" + q("clip.mov", len(data), dir="Trip", index=0), data[:CH])
    (c,) = tr.changes()
    assert c["state"] == "receiving" and c["got"] == CH and c["dir"] == "Trip"
    (c,) = tr.changes(time.time() + 100)
    assert c["state"] == "paused"                            # nothing came for a while
    req(conn(port), "PUT", f"/{KEY}/put?" + q("clip.mov", len(data), dir="Trip", index=1), data[CH:])
    (c,) = tr.changes()
    assert c["state"] == "done" and c["got"] == len(data)
    assert req(conn(port), "POST", f"/{KEY}/bye?tab=t1", b"")[0] == 204
    (c,) = tr.changes()
    assert c["name"] == "later.mov" and c["state"] == "paused"
    assert req(conn(port), "POST", f"/{KEY}/fail?" + q("later.mov", 5, dir="Trip"), b"no\nway")[0] == 200
    (c,) = tr.changes()
    assert c["state"] == "failed" and c["note"] == "no way"
    assert req(conn(port), "POST", f"/{KEY}/announce", b"[1]")[0] == 400


def test_server_stops_with_the_window(tmp_path):
    """Closing the launcher's end of stdin (it quit or crashed) stops the server and prints progress until then."""
    import subprocess
    import sys
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    p = subprocess.Popen([sys.executable, "-u", S.__file__, "--bind", "127.0.0.1", "--port", str(port), "--allow",
                          "127.0.0.1", "--dest", str(tmp_path / "in"), "--key", KEY, "--window"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline().startswith("URL: ")
        p.stdout.readline()
        assert put(port, "a.bin", b"hello", 0)[1]["done"]
        while not (line := p.stdout.readline()).startswith("@dropdock "):
            assert line
        (c,) = json.loads(line.split(" ", 1)[1])
        assert c["name"] == "a.bin" and c["state"] == "done"
        assert p.poll() is None
        p.stdin.close()
        assert p.wait(10) == 0
    finally:
        p.kill()
