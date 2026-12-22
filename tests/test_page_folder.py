"""Sending folders from the upload page in headless Chromium (tests/page_folder.js)."""
import os
import subprocess

from test_page_browser import HERE, REPO, pytestmark  # noqa: F401  (skips without node and playwright)


def test_folder_upload():
    r = subprocess.run(["node", os.path.join(HERE, "page_folder.js"), REPO], capture_output=True, text=True,
                       timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
