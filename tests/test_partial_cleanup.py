"""The .partial folder tidies itself, without losing uploads that can still continue."""
import json
import os
import time

from dropdock import server as S
from test_server import CH, KEY, conn, put, q, req, samples, srv  # noqa: F401  (srv is a fixture)

DAY = 86400


def unfinished(folder, name, days=0, record=True, data=b"x" * 10):
    folder.mkdir(exist_ok=True)
    part = folder / name
    part.write_bytes(data)
    made = [part]
    if record:
        made.append(folder / (name + ".json"))
        made[-1].write_text(json.dumps({"chunk": CH, "size": 5, "done": [0]}))
    for p in made:
        os.utime(p, (time.time() - days * DAY,) * 2)


def test_folder_comes_and_goes_with_uploads(srv):
    port, dest, _ = srv
    assert os.listdir(dest) == []
    a, b = os.urandom(CH + 5), os.urandom(CH + 6)
    put(port, "a.bin", a, 0)
    put(port, "b.bin", b, 0)
    (dest / ".partial" / ".DS_Store").write_bytes(b"finder")
    assert put(port, "a.bin", a, 1)[1]["done"]
    assert len(os.listdir(dest / ".partial")) == 3       # b.bin, its record and .DS_Store: b can continue
    assert put(port, "b.bin", b, 1)[1]["done"]
    assert sorted(os.listdir(dest)) == ["a.bin", "b.bin"]


def test_start_keeps_what_can_continue(tmp_path):
    p = tmp_path / ".partial"
    unfinished(p, "new.mov.500.part", days=S.KEEP_DAYS - 1)
    unfinished(p, "folder.mov.500.ab12.d0123456789.part", days=1)
    unfinished(p, "old.mov.500.ab12.part", days=S.KEEP_DAYS + 1)
    unfinished(p, "norecord.mov.500.part", record=False)
    (p / "nopieces.mov.500.part.json").write_text("{}")
    (p / "new.mov.500.part.json.tmp").write_text("{}")
    (p / "my notes.txt").write_text("not ours")
    S.tidy_partdir(str(p))
    assert sorted(os.listdir(p)) == ["folder.mov.500.ab12.d0123456789.part", "folder.mov.500.ab12.d0123456789.part.json",
                                     "my notes.txt", "new.mov.500.part", "new.mov.500.part.json"]


def test_start_removes_an_empty_folder(tmp_path):
    (tmp_path / ".partial").mkdir()
    for s in S.make_servers(["127.0.0.1"], 0, ["127.0.0.0/8"], str(tmp_path), KEY):
        s.server_close()
    assert os.listdir(tmp_path) == []
    S.tidy_partdir(str(tmp_path / ".partial"))           # no folder at all is fine


def test_pieces_of_a_file_that_is_already_here_are_dropped(srv):
    port, dest, lib = srv
    data = os.urandom(CH + 5)
    put(port, "a.bin", data, 0, "ab12")
    (lib / "copy.bin").write_bytes(data)

    def check():
        return req(conn(port), "POST", f"/{KEY}/check?" + q("a.bin", len(data), fp="ab12"), samples(data))[1]["dup"]
    assert check() == "copy.bin" and (dest / ".partial").exists()      # may still be coming in
    for f in os.listdir(dest / ".partial"):
        os.utime(dest / ".partial" / f, (time.time() - 100,) * 2)
    assert check() == "copy.bin" and os.listdir(dest) == []


def test_start_removes_leftovers_of_files_that_arrived(tmp_path):
    p = tmp_path / ".partial"
    unfinished(p, "clip.v2.mov.5.part", data=b"hello")
    unfinished(p, "other.mov.5.ab12.part", data=b"hello")
    (tmp_path / "clip.v2.mov").write_bytes(b"hello")
    (tmp_path / "other.mov").write_bytes(b"HELLO")       # same name and size, different file: still wanted
    S.tidy_partdir(str(p))
    assert sorted(os.listdir(p)) == ["other.mov.5.ab12.part", "other.mov.5.ab12.part.json"]
