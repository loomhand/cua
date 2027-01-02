import json
import os
import sys

from Xlib import X, Xatom, Xutil, display

log = open(sys.argv[1], "a", buffering=1)


def note(kind):
    log.write(json.dumps({"e": kind, "pid": os.getpid()}) + "\n")


d = display.Display()
screen = d.screen()
window = screen.root.create_window(
    40, 420, 300, 200, 0, screen.root_depth,
    background_pixel=screen.white_pixel,
    event_mask=X.ButtonPressMask | X.ButtonReleaseMask,
)
window.set_wm_name("namefall-plain")
window.set_wm_class("namefall-plain", "NamefallPlain")
window.set_wm_normal_hints(flags=Xutil.USPosition | Xutil.USSize, x=40, y=420, width=300, height=200)
window.change_property(d.intern_atom("_NET_WM_PID"), Xatom.CARDINAL, 32, [os.getpid()])
window.map()
d.flush()
note("ready")
down = False
while True:
    event = d.next_event()
    if event.type == X.ButtonPress and event.detail == 1:
        down = True
    elif event.type == X.ButtonRelease and event.detail == 1:
        if down:
            note("click")
        down = False
