import json
import signal
import sys
import time

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk

log = open(sys.argv[1], "a", buffering=1)


def note(kind, **more):
    log.write(json.dumps({"e": kind, "t": time.time(), **more}) + "\n")


def key(_, event):
    note(f"key-{Gdk.keyval_name(event.keyval)}")
    return False


def right(_, event):
    if event.type == Gdk.EventType.BUTTON_PRESS and event.button == 3:
        note("right")
    return False


def enter(*_):
    note("enter")
    return False


def double(_, event):
    if event.type == Gdk.EventType.BUTTON_PRESS:
        note("press")
    if event.type == Gdk.EventType._2BUTTON_PRESS and event.button == 1:
        note("double")
    return False


def scroll(*_):
    note("scroll")
    return False


def field(name):
    made = Gtk.Entry()
    made.get_accessible().set_name(name)
    made.connect("changed", lambda _: note("text", field=name, text=made.get_text()))
    box.pack_start(made, False, False, 0)
    return made


def reset():
    for made in (entry, other):
        made.set_text("")
    entry.grab_focus()
    note("reset", other_has_focus=window.get_focus() is not entry)
    return True


def button(label):
    made = Gtk.Button(label=label)
    box.pack_start(made, True, True, 0)
    return made


window = Gtk.Window(title="keys-gtk")
window.set_default_size(320, 380)
window.move(40, 60)
window.connect("key-press-event", key)
window.connect("destroy", Gtk.main_quit)
box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
window.add(box)

bar = Gtk.MenuBar()
head = Gtk.MenuItem(label="cell-menu")
menu = Gtk.Menu()
menu.append(Gtk.MenuItem(label="cell-item"))
menu.connect("show", lambda _: note("menu-open"))
menu.connect("hide", lambda _: note("menu-closed"))
head.set_submenu(menu)
bar.append(head)
box.pack_start(bar, False, False, 0)

entry, other = field("key-entry"), field("point-entry")

button("left-button").connect("clicked", lambda _: note("left"))
twice = button("double-button")
twice.connect("button-press-event", double)
twice.connect("enter-notify-event", enter)
button("right-button").connect("button-press-event", right)
wheel = button("scroll-button")
wheel.add_events(Gdk.EventMask.SCROLL_MASK | Gdk.EventMask.SMOOTH_SCROLL_MASK)
wheel.connect("scroll-event", scroll)

entry.grab_focus()
GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR1, reset)
window.show_all()
note("ready")
Gtk.main()
