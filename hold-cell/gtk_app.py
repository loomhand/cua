import json
import sys

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk

log = open(sys.argv[1], "a", buffering=1)


def note(kind, t=None):
    log.write(json.dumps({"e": kind, "t": t}) + "\n")


def pointer(_, event, kind):
    if event.button == 1 and event.type.value_nick in ("button-press", "button-release"):
        note(kind, event.time)
    return False


window = Gtk.Window(title="hold-gtk")
window.set_default_size(300, 200)
window.move(40, 60)
button = Gtk.Button(label="gtk")
button.connect("button-press-event", pointer, "down")
button.connect("button-release-event", pointer, "up")
button.connect("clicked", lambda _: note("click"))
window.add(button)
window.connect("destroy", Gtk.main_quit)
window.show_all()
Gtk.main()
