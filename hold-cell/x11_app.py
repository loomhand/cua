import json
import os
import sys
import time

from Xlib import X, Xatom, Xutil, display

log = open(sys.argv[1], "a", buffering=1)
with open("/proc/self/comm", "w") as comm:
    comm.write("hold-x11")


def note(kind, t=None):
    log.write(json.dumps({"e": kind, "t": t}) + "\n")


d = display.Display()
screen = d.screen()
window = screen.root.create_window(
    40, 420, 300, 200, 0, screen.root_depth,
    background_pixel=screen.white_pixel,
    event_mask=X.ButtonPressMask | X.ButtonReleaseMask,
)
window.set_wm_name("hold-x11")
window.set_wm_class("hold-x11", "HoldX11")
window.set_wm_normal_hints(flags=Xutil.USPosition | Xutil.USSize, x=40, y=420, width=300, height=200)
window.change_property(d.intern_atom("_NET_WM_PID"), Xatom.CARDINAL, 32, [os.getpid()])
window.map()
d.flush()
down = False
while True:
    event = d.next_event()
    now = time.monotonic() * 1000
    if event.type == X.ButtonPress and event.detail == 1:
        down = True
        note("down", now)
    elif event.type == X.ButtonRelease and event.detail == 1:
        note("up", now)
        if down:
            note("click")
        down = False
