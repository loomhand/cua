import ctypes
import json
import os
import signal
import sys

import gi

log, title, label, forks = open(sys.argv[1], "a", buffering=1), sys.argv[2], sys.argv[3], sys.argv[4] == "forks"

if forks:
    gi.require_version("Gdk", "3.0")
    from gi.repository import Gdk

    Gdk.init_check([])
    if Gdk.Display.get_default() is None:
        sys.exit("no display before the fork")
    child = os.fork()
    if child:
        os.waitpid(child, 0)
        os._exit(0)
    ctypes.CDLL(None).prctl(1, signal.SIGTERM)

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk


def note(kind):
    log.write(json.dumps({"e": kind, "pid": os.getpid()}) + "\n")


window = Gtk.Window(title=title)
window.set_default_size(300, 200)
window.move(40, 60)
button = Gtk.Button(label=label)
button.connect("clicked", lambda _: note("click"))
window.add(button)
window.connect("destroy", Gtk.main_quit)
window.show_all()
note("ready")
Gtk.main()
