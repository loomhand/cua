import collections
import os
import pathlib
import statistics
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import bare
import run
from pairs import SLAVE_KEYBOARD, SLAVE_POINTER, Pointer

from keyboard import Keyboard

PLUG_POINTER, ADD, ATTACH_POINTER, PLUG_KEYBOARD, ATTACH_KEYBOARD = AS_NOW = (
    "pointer plugged", "pair added", "pointer attached", "keyboard plugged", "keyboard attached")
PAIR_FIRST = (ADD, PLUG_POINTER, ATTACH_POINTER, PLUG_KEYBOARD, ATTACH_KEYBOARD)
PAUSE = 0.1
Variant = collections.namedtuple("Variant", "name order paused keys stays", defaults=(True, False))
VARIANTS = (
    Variant("as now", AS_NOW, ()),
    Variant("100 ms after each step", AS_NOW, AS_NOW),
    Variant("pair first, no pause", PAIR_FIRST, ()),
    Variant("100 ms between pair added and pointer attached", AS_NOW, (ADD,)),
)


class Steps(bare.Bare):
    def make(self, variant, number):
        name, parts, ids, began, self.steps = f"cell pair {number}", [], {}, time.monotonic(), []
        for step in variant.order:
            if step == PLUG_POINTER:
                parts.append(Pointer(f"{name} uinput pointer"))
                self.pairs.wait(f"{name} uinput pointer", SLAVE_POINTER)
            elif step == ADD:
                ids["pointer"], ids["keyboard"] = self.pairs.add(name)
            elif step == ATTACH_POINTER:
                self.pairs.attach(f"{name} uinput pointer", SLAVE_POINTER, ids["pointer"])
            elif step == PLUG_KEYBOARD:
                parts.append(Keyboard(f"{name} uinput keyboard"))
                self.pairs.wait(f"{name} uinput keyboard", SLAVE_KEYBOARD)
            else:
                self.pairs.attach(f"{name} uinput keyboard", SLAVE_KEYBOARD, ids["keyboard"])
            self.steps.append((step, round(1000 * (time.monotonic() - began))))
            if step in variant.paused:
                time.sleep(PAUSE)
        self.ready.append(1000 * (time.monotonic() - began))
        return ids["pointer"], parts

    def ended(self):
        print(f"  steps done at, ms: {dict(self.steps)}", flush=True)

    def variant(self, variant):
        self.ready = []
        try:
            super().variant(variant)
        finally:
            if self.ready:
                print(f"RESULT {variant.name}: ready after median {statistics.median(self.ready):.0f}, "
                      f"max {max(self.ready):.0f} ms of {len(self.ready)}", flush=True)


if __name__ == "__main__":
    code = bare.main(Steps, VARIANTS)
    sys.stdout.flush()
    run.stop_xorg()
    os._exit(code)
