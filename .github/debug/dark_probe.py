"""Temporary: open the launcher window with a forced dark appearance and keep it on top for screenshots."""
import sys
import tkinter as tk
from dropdock import launcher as L

root = tk.Tk()
mode = sys.argv[1]
if mode != "default":
    root.tk.call("::tk::unsupported::MacWindowStyle", "appearance", root, mode)
L.App(root, scan=False)
root.attributes("-topmost", True)
root.lift()
root.after(500, root.focus_force)
print("Tk", root.call("info", "patchlevel"), "appearance", root.tk.call("::tk::unsupported::MacWindowStyle", "isdark", root), flush=True)
root.after(12000, root.destroy)
root.mainloop()
