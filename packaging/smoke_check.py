"""Check a built app: start its server the way the window does (pipes, no console window), open the upload
page and send a small file through it.

    python packaging/smoke_check.py path/to/dropdock-executable
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

exe = sys.argv[1]
dest = tempfile.mkdtemp()
key, port = "smoketest123", "8799"
flags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW, as the launcher does

out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=60, creationflags=flags)
print("version:", out.stdout.strip(), out.stderr.strip())
assert out.stdout.startswith("dropdock "), "the app did not print its version"

proc = subprocess.Popen([exe, "serve", "--allow", "127.0.0.1", "--dest", dest, "--key", key, "--port", port,
                         "--bind", "127.0.0.1"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                        creationflags=flags)
try:
    line = proc.stdout.readline()
    print("server said:", line.strip())
    assert line.startswith("URL: "), "the server did not print its link through the pipe"
    base = f"http://127.0.0.1:{port}/{key}"
    page = urllib.request.urlopen(base + "/", timeout=10).read().decode()
    assert "Choose files" in page
    data = os.urandom(100_000)
    q = f"name=smoke.bin&size={len(data)}&fp="
    st = json.load(urllib.request.urlopen(base + "/status?" + q, timeout=10))
    assert st["missing"] == [0], st
    r = urllib.request.Request(base + "/put?" + q + "&index=0", data=data, method="PUT")
    res = json.load(urllib.request.urlopen(r, timeout=10))
    assert res["done"], res
    time.sleep(0.5)
    with open(os.path.join(dest, "smoke.bin"), "rb") as fh:
        assert fh.read() == data
    print("OK: page served and a file received")
finally:
    proc.terminate()
    try:
        print(proc.communicate(timeout=10)[0])
    except subprocess.TimeoutExpired:
        proc.kill()
