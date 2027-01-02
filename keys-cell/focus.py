import datetime
import threading
import time

from Xlib import X, display, error

MODES = {X.NotifyNormal: "normal", X.NotifyGrab: "grab", X.NotifyUngrab: "ungrab", X.NotifyWhileGrabbed: "while grabbed"}


def clock(seconds):
    return datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc).strftime("%H:%M:%S.%f")


class Focus:
    def __init__(self):
        self.d, self.rows, self.names, self.chosen = display.Display(), [], {}, set()
        self.root, self.failed = self.d.screen().root, None
        self.active = self.d.intern_atom("_NET_ACTIVE_WINDOW")
        self.root.change_attributes(event_mask=X.PropertyChangeMask | X.SubstructureNotifyMask)
        threading.Thread(target=self.run, daemon=True).start()

    def add(self, number, name):
        self.names[number] = name
        self.chosen.discard(number)

    def name(self, window):
        number = getattr(window, "id", window)
        part = ""
        try:
            while number not in self.names and number not in (0, 1, self.root.id):
                window = self.d.create_resource_object("window", number).query_tree().parent
                number = getattr(window, "id", 0)
                part = "a child window of "
        except error.XError:
            return "a closed window"
        return part + self.names.get(number, {0: "none", 1: "the pointer's window", self.root.id: "the root window"}.get(number, "another window"))

    def read(self):
        active = self.root.get_full_property(self.active, X.AnyPropertyType)
        focus = self.d.get_input_focus().focus
        return {"_NET_ACTIVE_WINDOW": active.value[0] if active and len(active.value) else 0,
                "X input focus": getattr(focus, "id", focus)}

    def note(self, text):
        self.rows.append((time.time(), text))

    def event(self, e):
        if e.type == X.ClientMessage and e.client_type == self.active:
            self.note(f"request to activate {self.name(e.window)}, source {e.data[1][0]}")
        elif e.type in (X.FocusIn, X.FocusOut):
            kind = "FocusIn" if e.type == X.FocusIn else "FocusOut"
            self.note(f"{kind} {self.name(e.window)}, mode {MODES.get(e.mode, e.mode)}, detail {e.detail}")

        elif e.type == X.ConfigureNotify and e.window.id in self.names:
            self.note(f"ConfigureNotify {self.name(e.window)}, bounds {self.bounds(e.window)}")

    def bounds(self, window):
        try:
            size, origin = window.get_geometry(), self.root.translate_coords(window, 0, 0)
        except error.XError:
            return "of a closed window"
        return origin.x, origin.y, size.width, size.height

    def run(self):
        last = {}
        try:
            while True:
                for number in set(self.names) - self.chosen:
                    self.chosen.add(number)
                    window = self.d.create_resource_object("window", number)
                    window.change_attributes(event_mask=X.FocusChangeMask | X.StructureNotifyMask, onerror=error.CatchError())
                while self.d.pending_events():
                    self.event(self.d.next_event())
                now = self.read()
                for what, number in now.items():
                    if last.get(what) != number:
                        self.note(f"{what} is {self.name(number)}")
                last = now
                time.sleep(0.003)
        except Exception as failure:
            self.failed = failure

    def first(self, text, since):
        return next((when for when, row in list(self.rows) if when >= since and row == text), None)

    def chrome_back(self, call, press):
        moves = [row for row in list(self.rows) if row[0] >= call and " is " in row[1]]
        away = [text for _, text in moves if not text.endswith(" is Chrome")]
        return moves[-1][0] - press if away else 0.0

    def between(self, start, end):
        if self.failed:
            raise self.failed
        return [(clock(when), text) for when, text in list(self.rows) if start <= when <= end]
