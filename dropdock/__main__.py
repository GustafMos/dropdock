"""`dropdock` opens the launcher window; `dropdock serve ...` runs the server in the terminal."""
import os
import sys


def _usable_stdout():
    """An installed app on Windows has no console, so Python may start without sys.stdout even though the
    launcher passed it a pipe. Reconnect to that pipe so the server's log reaches the window."""
    for name, fd in (("stdout", 1), ("stderr", 2)):
        if getattr(sys, name) is None:
            try:
                setattr(sys, name, os.fdopen(fd, "w", encoding="utf-8", errors="backslashreplace", buffering=1))
            except OSError:
                setattr(sys, name, open(os.devnull, "w"))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "serve":
        _usable_stdout()
        from .server import main as serve
        return serve(argv[1:])
    if argv and argv[0] in ("-V", "--version"):
        _usable_stdout()
        from . import __version__
        print("dropdock", __version__)
        return 0
    if argv and argv[0] in ("-h", "--help"):
        _usable_stdout()
        print("usage: dropdock            open the launcher window\n"
              "       dropdock serve ...  run the server in this terminal (dropdock serve --help)")
        return 0
    from .launcher import main as gui
    gui()
    return 0


if __name__ == "__main__":
    sys.exit(main())
