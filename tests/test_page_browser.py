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


@pytest.mark.parametrize("mode, ok, expect_log", [
    ("normal", True, ""),                                 # pieces read with Blob.arrayBuffer(), 4 at a time
    # Safari, files over 4 GB: arrayBuffer() fails on pieces, but reading each piece's stream works, so
    # pieces are still read 4 at a time and only the missing ones
    ("nobuffer", True, "reading big.bin with stream"),
    ("nobufferfrom3", True, "reading big.bin with stream"),    # ... failing only past an offset
    # no way of reading a piece works: falls back to reading the whole file front to back
    ("onlyfilestream", True, "reading the whole file front to back"),
    ("resume", True, "4 of 6 pieces missing"),            # that fallback skips pieces the computer already has
    ("flaky", True, "piece 2 failed"),                    # a streamed piece whose upload fails is sent again
    ("nostream", False, ""),                              # nothing can read the file: a clear message
])
def test_page_uploads(mode, ok, expect_log):
    r = subprocess.run(["node", os.path.join(HERE, "page_check.js"), REPO, mode, expect_log],
                       capture_output=True, text=True, timeout=120)
    assert (r.returncode == 0) == ok, r.stdout + r.stderr
    if not ok:
        assert "could not read the file" in r.stdout
