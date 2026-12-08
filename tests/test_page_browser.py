"""The upload page in headless Chromium, including simulated Safari read failures (tests/page_check.js).
Skipped unless Node.js with the playwright package is available."""
import os
import shutil
import subprocess

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)


def _have_playwright():
    node = shutil.which("node")
    return node and subprocess.run([node, "-e", "require('playwright')"], capture_output=True).returncode == 0


pytestmark = pytest.mark.skipif(not _have_playwright(), reason="needs node and playwright")


@pytest.mark.parametrize("mode, ok", [
    ("normal", True),       # pieces read with File.slice
    ("noslice", True),      # every slice read fails (Safari, files over 4 GB): falls back to File.stream()
    ("slicefrom3", True),   # slice reads fail only past an offset
    ("resume", True),       # stream fallback skips pieces the computer already has
    ("flaky", True),        # a streamed piece whose upload fails is sent again from memory
    ("nostream", False),    # neither way can read the file: the page gives up with a clear message
])
def test_page_uploads(mode, ok):
    r = subprocess.run(["node", os.path.join(HERE, "page_check.js"), REPO, mode],
                       capture_output=True, text=True, timeout=120)
    assert (r.returncode == 0) == ok, r.stdout + r.stderr
    if not ok:
        assert "could not read the file" in r.stdout
