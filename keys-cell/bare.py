import argparse
import collections
import os
import pathlib
import re
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import run
from front import KEY_A, GDK_LINE, Round, gdk_time
from pairs import SLAVE_KEYBOARD, SLAVE_POINTER, Pairs, Pointer
from run import Shared, lines

from keyboard import Keyboard

ROUNDS, ENOUGH, HOLD, REST, KEYS = 100, 20, 0.3, 0.3, 5
Variant = collections.namedtuple("Variant", "name master devices keys stays", defaults=(False,))
VARIANTS = (
    Variant("bare pair, user keys between", True, False, True),
    Variant("bare pair, no keys", True, False, False),
    Variant("one bare pair that stays, user keys", True, False, True, True),
    Variant("pair with uinput devices, user keys between", True, True, True),
    Variant("pair with uinput devices, no keys", True, True, False),
    Variant("uinput devices without a pair, user keys between", False, True, True),
)


class Bare(Round):
    def press_keys(self):
        for _ in range(KEYS):
            for value in (1, 0):
                self.keyboard.write(KEY_A, value)
                time.sleep(0.012)

    def fresh(self):
        self.browser.stop()
        self.browser.start()
        self.raise_chrome()
        self.control("before the first pair")

    def make(self, variant, number):
        name, parts, pointer = f"cell pair {number}", [], None
        if variant.devices:
            parts.append(Pointer(f"{name} uinput pointer"))
            self.pairs.wait(f"{name} uinput pointer", SLAVE_POINTER)
        if variant.master:
            pointer, keyboard = self.pairs.add(name)
        if variant.devices and variant.master:
            self.pairs.attach(f"{name} uinput pointer", SLAVE_POINTER, pointer)
        if variant.devices:
            parts.append(Keyboard(f"{name} uinput keyboard"))
            self.pairs.wait(f"{name} uinput keyboard", SLAVE_KEYBOARD)
        if variant.devices and variant.master:
            self.pairs.attach(f"{name} uinput keyboard", SLAVE_KEYBOARD, keyboard)
        return pointer, parts

    def ended(self):
        pass

    def drop(self, pointer, parts):
        if pointer is not None:
            self.pairs.remove(pointer)
        for part in parts:
            part.close()

    def variant(self, variant):
        self.pairs, held = Pairs(), None
        exits = made = rounds = start = 0
        print(f"{variant.name}:", flush=True)
        try:
            self.fresh()
            start = len(lines(self.chrome_log))
            while rounds < ROUNDS and exits < ENOUGH and time.monotonic() < self.options.deadline:
                began = time.time()
                if held is None:
                    held = self.make(variant, rounds)
                    made += 1
                ready = time.time()
                time.sleep(HOLD)
                if not variant.stays:
                    self.drop(*held)
                    held = None
                    time.sleep(REST)
                if variant.keys:
                    self.press_keys()
                rounds += 1
                if not self.browser.ended():
                    continue
                exits += 1
                self.ended()
                said = self.browser.said()
                at = gdk_time(said, began - began % 86400)
                print(f"  round {rounds}: CHROME ENDED, code {self.browser.proc.returncode}, {GDK_LINE} line "
                      f"{'never' if at is None else f'{1000 * (at - began):.0f} ms'} after the start, devices ready after {1000 * (ready - began):.0f} ms; {said}", flush=True)
                if held:
                    self.drop(*held)
                    held = None
                time.sleep(1)
                self.fresh()
                start = len(lines(self.chrome_log))
        finally:
            if held:
                self.drop(*held)
            keys = sum(e["e"] == "key" for e in lines(self.chrome_log)[start:])
            print(f"RESULT {self.version}, {variant.name}: {exits} Chrome exits, {made} made, {rounds} of {ROUNDS} rounds; "
                  f"the last Chrome got {keys} keys", flush=True)


def main(kind, variants):
    options = argparse.ArgumentParser()
    options.add_argument("--out", type=pathlib.Path, required=True)
    options.add_argument("--chrome", required=True)
    options.add_argument("--least", type=int, default=0)
    options.add_argument("--minutes", type=int, default=45)
    options = options.parse_args()
    options.deadline, options.drivers = time.monotonic() + 60 * options.minutes, {}
    options.out.mkdir()
    version = subprocess.run([options.chrome, "--version"], capture_output=True, text=True, timeout=30).stdout.strip()
    major = re.search(r"(\d+)\.", version)
    print(f"{version}, {run.SERVER}", flush=True)
    if not major or int(major[1]) < options.least:
        print(f"RESULT: NOT RUN: {version or 'no version'} is older than {options.least}", flush=True)
        return 0
    good, shared = True, None
    try:
        run.start_xorg(options.out)
        shared = Shared()
        desk = kind(options, "openbox", shared, options.out)
        desk.version = version
        try:
            desk.start()
            for variant in variants:
                try:
                    desk.variant(variant)
                except Exception as error:
                    good = False
                    print(f"RESULT {version}, {variant.name}: {getattr(error, 'status', 'FAIL')}: {error!r}", flush=True)
        finally:
            desk.stop()
    except Exception as error:
        good = False
        print(f"RESULT setup: {getattr(error, 'status', 'FAIL')}: {error!r}", flush=True)
    finally:
        if shared:
            shared.keyboard.close()
    return 0 if good else 1


if __name__ == "__main__":
    code = main(Bare, VARIANTS)
    sys.stdout.flush()
    run.stop_xorg()
    os._exit(code)
