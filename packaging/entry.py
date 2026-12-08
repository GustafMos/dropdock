"""Entry point for the packaged app (PyInstaller): the window, or `dropdock serve ...`."""
import sys

from dropdock.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
