import argparse
import collections
import http.server
import json
import math
import os
import pathlib
import re
import signal
import socket
import statistics
import subprocess
import sys
import threading
import time

from Xlib import X, Xatom, XK, display
from Xlib.ext import xtest
from Xlib.protocol import event

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from focus import Focus, clock

PYTHON = "/usr/bin/python3"
SERVER = "/usr/lib/xorg/Xorg"
USER_KEYBOARD = "cell user keyboard"
KEYS = 20
ARMS = ("old", "released", "base", "fix", "fix+double")
MAIN, KEY_ARMS = ARMS[1:4], ARMS[:4]
OWN_SESSION, CLEAN = ("old", "released"), ("fix", "fix+double")
BARE = "key no token"
COUNTED = ("key", BARE, "double")
THIRD_GAP_MS = 200
TIME_ROUNDS, TIME_CALLS = 5, 5
POINT_ROUNDS, POINT_CALLS = 2, 5
CRASH_ROUNDS, CRASH_CALLS = 3, 10
VETO = "revoking focus loan"
COLOUR = re.compile(r"\x1b\[[0-9;]*m")
Call = collections.namedtuple("Call", "done error ms masters pairs vetoed")
FIXED_CHROME = 160
RECEIPT = 1.5
GONE = 5.0
TEXT = "The quick 42 foxes jump over it, now?"
AT_POINT = {"type_text": ({"text": TEXT}, TEXT), "press_key": ({"key": "z"}, "z")}
ALL = {"xtest": KEYS, "uinput": KEYS}
KINDS = {
    "left": ("left-button", "click", {}, "left", False),
    "key": ("key-entry", "press_key", {"key": "x"}, "key-x", True),
    BARE: ("key-entry", "press_key", {"key": "x", "delivery_mode": "background"}, "key-x", True),
    "scroll": ("scroll-button", "scroll", {"direction": "down", "amount": 3}, "scroll", True),
    "double": ("double-button", "click", {"count": 2}, "double", True),
    "right": ("right-button", "click", {"button": "right"}, "right", True),
    "menu": ("cell-menu", "click", {}, "menu-open", True),
}


class Stop(Exception):
    status = "FAIL"


class Void(Stop):
    status = "VOID"


class NotReached(Stop):
    status = "NOT REACHED"


def until(what, seconds, read, kind=Void):
    end = time.monotonic() + seconds
    while not (value := read()):
        if time.monotonic() > end:
            raise kind(f"no {what} after {seconds} s")
        time.sleep(0.02)
    return value


def lines(path):
    text = path.read_text() if path.exists() else ""
    return [json.loads(line) for line in text.splitlines(keepends=True) if line.endswith("\n")]


def serve_page(log):
    page, lock = (HERE / "page.html").read_bytes(), threading.Lock()

    class Page(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/" else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            if self.path == "/":
                self.wfile.write(page)

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"])).decode()
            with lock, open(log, "a") as out:
                out.write(body + "\n")
            self.send_response(204)
            self.end_headers()

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_address[1]


class Driver:
    sessions = 0

    def __init__(self, binary, home, **more):
        self.err, self.seen = home.with_suffix(".err"), 0
        home.mkdir()
        self.socket = str(home / "d.sock")
        env = {k: v for k, v in os.environ.items() if not k.startswith("CUA_DRIVER_") and k != "WAYLAND_DISPLAY"}
        env.update(
            HOME=str(home),
            XDG_CONFIG_HOME=str(home / "config"),
            XDG_DATA_HOME=str(home / "data"),
            XDG_STATE_HOME=str(home / "state"),
            XDG_CACHE_HOME=str(home / "cache"),
            CUA_DRIVER_RS_TELEMETRY_ENABLED="false",
            CUA_DRIVER_RS_REMOVE_MPX_MASTERS="1",
            CUA_DRIVER_RS_ENABLE_WAYLAND="0",
            **more,
        )
        err = open(self.err, "w")
        self.proc = subprocess.Popen(
            [binary, "serve", "--socket", self.socket, "--pid-file", str(home / "d.pid"), "--no-overlay"],
            env=env, stdin=subprocess.DEVNULL, stdout=err, stderr=err,
        )
        until("driver socket", 20, self.listens)

    def warnings(self):
        text = self.err.read_text(errors="replace")
        new, self.seen = COLOUR.sub("", text[self.seen:]), len(text)
        rows = (line.split(maxsplit=1) for line in new.splitlines() if VETO in line)
        return [(when.partition("T")[2].rstrip("Z"), "driver: " + said[said.index(VETO):]) for when, said in rows]

    def listens(self):
        try:
            with socket.socket(socket.AF_UNIX) as s:
                s.connect(self.socket)
            return True
        except OSError:
            return False

    def call(self, name, args):
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(30)
            s.connect(self.socket)
            s.sendall(json.dumps({"method": "call", "name": name, "args": args}).encode() + b"\n")
            line = s.makefile("rb").readline()
        reply = json.loads(line or b"{}")
        result = reply.get("result") or {}
        if reply.get("ok") is not True or result.get("isError"):
            raise Stop(f"{name} {args} answered {line.decode()[:1500]}")
        return result.get("structuredContent") or {}

    def session(self, prefix):
        Driver.sessions += 1
        return f"{prefix}-{os.getpid()}-{Driver.sessions}"


class App:
    def __init__(self, arm, log, proc):
        self.arm, self.log, self.proc, self.err = arm, log, proc, log.with_suffix(".err")

    def dead(self):
        return self.proc.poll() is not None

    def count(self, kind):
        return sum(e["e"] == kind for e in lines(self.log))

    def last_words(self):
        said = [line.strip() for line in self.err.read_text(errors="replace").splitlines()]
        said = [line for line in said if "error was" in line or "Details" in line][-2:]
        return f"code {self.proc.returncode}, {' '.join(said) or 'no X error text'}"


class Shared:
    def __init__(self):
        from masters import CORE, Devices, Watch

        self.core, self.devices, self.watch, self.focus = sorted(CORE), Devices(), Watch(), Focus()
        self.keyboard = user_keyboard(self.devices)
        self.results, self.apps, self.trials, self.back = [], [], [], []
        self.tally = collections.Counter()
        self.spent, self.failed = collections.defaultdict(list), collections.defaultdict(list)


class Desk:
    def __init__(self, options, wm, shared, root):
        self.__dict__.update(vars(shared))
        self.options, self.wm, self.base, self.made = options, wm, root / wm, 0
        self.base.mkdir()
        self.d = display.Display()
        self.root = self.d.screen().root
        self.procs, self.app, self.driver, self.arm = [], None, None, None
        self.chrome_log = self.base / "chrome.jsonl"

    def spawn(self, err, command):
        out = open(err, "w")
        env = {**os.environ, "GDK_BACKEND": "x11"}
        return subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=out)

    def start(self):
        self.procs.append(self.spawn(self.base / "wm.err", [self.wm]))
        name = until(f"{self.wm} as window manager", 15, self.manager)
        print(f"window manager: {name}", flush=True)
        port = serve_page(self.chrome_log)
        self.procs.append(self.spawn(self.base / "chrome.err", [
            self.options.chrome, f"--user-data-dir={self.base / 'chrome'}", "--no-first-run", "--no-default-browser-check",
            "--disable-background-networking", "--disable-component-update", "--disable-sync", "--disable-gpu",
            "--password-store=basic", "--ozone-platform=x11", "--force-device-scale-factor=1",
            "--window-position=600,60", "--window-size=480,380", f"--app=http://127.0.0.1:{port}/",
        ]))
        self.chrome = until("Chrome window", 60, lambda: self.find("keys-chrome"))
        self.focus.add(self.chrome.id, "Chrome")
        until("page", 30, lambda: lines(self.chrome_log))
        time.sleep(3)

    def manager(self):
        try:
            check = self.root.get_full_property(self.d.intern_atom("_NET_SUPPORTING_WM_CHECK"), X.AnyPropertyType)
            window = self.d.create_resource_object("window", check.value[0])
            name = window.get_full_property(self.d.intern_atom("_NET_WM_NAME"), X.AnyPropertyType).value
            name = name.decode() if isinstance(name, bytes) else name
            return name if name.lower() == self.wm else None
        except Exception:
            return None

    def start_app(self):
        until("end of the earlier GTK window", 10, lambda: not self.find("keys-gtk"))
        self.made += 1
        log = self.base / f"gtk-{self.made}-{self.arm}.jsonl"
        proc = self.spawn(log.with_suffix(".err"), [PYTHON, "-I", str(HERE / "gtk_app.py"), str(log)])
        self.app = App(self.arm, log, proc)
        self.apps.append(self.app)
        self.pid = proc.pid
        self.gtk = until("GTK window", 30, lambda: self.find("keys-gtk")).id
        self.focus.add(self.gtk, "GTK")

    def open(self, arm):
        self.arm = arm
        self.start_app()
        self.driver = Driver(self.options.drivers[arm], self.base / f"driver-{self.made}-{arm}")

    def end_proc(self, proc):
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(5)

    def shut(self):
        for part in (self.driver, self.app):
            if part:
                self.end_proc(part.proc)
        self.driver = self.app = None

    def stop(self):
        for proc in reversed(self.procs):
            self.end_proc(proc)

    def find(self, title):
        todo = [self.root]
        while todo:
            window = todo.pop()
            try:
                if window.get_full_text_property(Xatom.WM_NAME) == title and window.get_attributes().map_state == X.IsViewable:
                    return window
                todo.extend(window.query_tree().children)
            except Exception:
                continue
        return None

    def in_front(self):
        active = self.root.get_full_property(self.d.intern_atom("_NET_ACTIVE_WINDOW"), X.AnyPropertyType)
        if not active or active.value[0] != self.chrome.id:
            return False
        focus = self.d.get_input_focus().focus
        while hasattr(focus, "id") and focus.id != self.root.id:
            if focus.id == self.chrome.id:
                return True
            focus = focus.query_tree().parent
        return False

    def activate(self, d, window):
        atom = d.intern_atom("_NET_ACTIVE_WINDOW")
        message = event.ClientMessage(window=window, client_type=atom, data=(32, [2, X.CurrentTime, 0, 0, 0]))
        d.screen().root.send_event(message, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
        d.sync()

    def raise_chrome(self):
        self.activate(self.d, self.chrome)
        until("Chrome in front", 5, self.in_front)

    def typed(self, start):
        new = [e for e in lines(self.chrome_log)[start:] if e["e"] == "key" and e["trusted"] and not e["repeat"]]
        return {"xtest": sum(e["key"] == "a" for e in new), "uinput": sum(e["key"] == "b" for e in new)}

    def user_types(self, must_front=True):
        from keyboard import KEY_B

        if must_front and not self.in_front():
            raise Void("Chrome is not in front, so the key count says nothing")
        start = len(lines(self.chrome_log))
        code = self.d.keysym_to_keycode(XK.string_to_keysym("a"))
        for _ in range(KEYS):
            for kind in (X.KeyPress, X.KeyRelease):
                xtest.fake_input(self.d, kind, code)
                self.d.sync()
                time.sleep(0.012)
        for _ in range(KEYS):
            for value in (1, 0):
                self.keyboard.write(KEY_B, value)
                time.sleep(0.012)
        end = time.monotonic() + RECEIPT
        while (got := self.typed(start)) != ALL and time.monotonic() < end:
            time.sleep(0.02)
        return got

    def control(self, what):
        got = self.user_types()
        print(f"  {what}: Chrome got {got}", flush=True)
        if got != ALL:
            raise Void(f"{what}: Chrome got {got}, want {ALL}")

    def count(self, kind):
        return self.app.count(kind)

    def read(self, session, shot=False):
        end = time.monotonic() + 15
        while True:
            state = self.driver.call("get_window_state", {
                "pid": self.pid, "window_id": self.gtk, "session": session,
                "include_screenshot": shot, "max_elements": 300, "tree_format": "elements",
            })
            elements = state.get("elements") or []
            rows = {row.get("label"): row for row in elements if row.get("element_token")}
            missing = [label for label in (*(label for label, *_ in KINDS.values()), "point-entry") if label not in rows]
            if shot and not missing and not rows["point-entry"].get("screenshot_frame"):
                missing = ["screenshot_frame of point-entry"]
            if not missing:
                return rows
            if time.monotonic() > end:
                raise Void(f"the read shows no {missing}: {json.dumps(elements)[:1500]}")
            time.sleep(0.5)

    def send(self, kind, tool, args):
        self.driver.warnings()
        print(f"  {kind}: {tool} {args}", flush=True)
        began, start = time.time(), time.monotonic()
        done, error, self.sent = {}, None, began
        try:
            done = self.driver.call(tool, args)
        except Stop as failure:
            error = failure
        end, ended = time.monotonic(), time.time()
        masters, pairs = self.devices.masters(), self.watch.between(start, end)
        time.sleep(0.01)
        warnings = self.driver.warnings()
        rows = [(clock(began), "call starts"), (clock(ended), "call ends"), *warnings, *self.focus.between(began, ended + 0.01)]
        for when, text in sorted(rows, key=lambda row: row[0]):
            print(f"    {when} {text}", flush=True)
        ms, vetoed = 1000 * (end - start), bool(warnings) or "focus moved away" in str(error)
        self.tally[self.wm, self.arm, kind, "calls"] += 1
        self.tally[self.wm, self.arm, kind, "vetoed"] += vetoed
        print(f"  {kind}: {ms:.0f} ms, {'ERROR, ' if error else ''}{'vetoed, ' if vetoed else ''}route {done.get('route')}, "
              f"effect {done.get('effect')}, pairs during the call {pairs}, masters after it {masters}", flush=True)
        return Call(done, error, ms, masters, pairs, vetoed)

    def request(self, session, tokens, kind):
        label, tool, args, *_ = KINDS[kind]
        if kind == BARE:
            window = {"kind": "window", "pid": self.pid, "window_id": self.gtk}
            return tool, {"target": window, "session": session, **args}
        target = {"pid": self.pid, "window_id": self.gtk, "session": session}
        if tokens:
            target["element_token"] = tokens[label]["element_token"]
        return tool, {**target, **args}

    def after_error(self, call):
        if self.in_front():
            print(f"  after the failed call: Chrome got {self.user_types()}, for information", flush=True)
        else:
            print("  after the failed call: Chrome is not in front", flush=True)
        raise call.error

    def act(self, session, tokens, kind):
        seen, makes_pair = KINDS[kind][3:]
        before = self.count(seen)
        call = self.send(kind, *self.request(session, tokens, kind))
        if call.error:
            self.after_error(call)
        self.pair_check(kind, makes_pair, call)
        return call.masters, lambda: self.reached(kind, before), call.ms

    def pair_check(self, kind, makes_pair, call):
        if makes_pair and not call.pairs:
            raise NotReached(f"{kind}: no extra master with a uinput device existed during the call")
        if not makes_pair and call.pairs and self.arm in CLEAN:
            raise Stop(f"{kind}: the call made a pair: {call.pairs}")

    def reached(self, kind, before):
        seen = KINDS[kind][3]
        try:
            until(seen, RECEIPT, lambda: self.count(seen) > before)
        except Void:
            raise Stop(f"{kind}: the action did nothing in the target") from None
        time.sleep(0.1)
        got = self.count(seen) - before
        if kind != "scroll" and got != 1:
            raise Stop(f"{kind}: the target got {got}, want 1")
        print(f"  {kind}: the target got {got}", flush=True)

    def keeps_or_loses(self, what, loses, masters):
        got = self.user_types()
        print(f"  {what}: Chrome got {got}", flush=True)
        if loses:
            if masters == self.core:
                raise Void(f"{what}: the {self.arm} driver left no pair")
            if got["xtest"] == KEYS or got["uinput"] == KEYS:
                raise Void(f"{what}: Chrome lost no keys beside a pair: {got}")
        elif masters != self.core:
            raise Stop(f"{what}: masters left: {masters}")
        elif got != ALL:
            raise Stop(f"{what}: Chrome got {got}, want {ALL}")

    def close_menu(self, session, loses):
        masters = self.devices.masters()
        if masters == self.core:
            raise Stop("menu: the pair is gone while the menu is open")
        print(f"  menu open: Chrome got {self.user_types(False)}, for information", flush=True)
        before = self.count("menu-closed")
        escape = {"pid": self.pid, "window_id": self.gtk, "session": session, "key": "Escape"}
        if error := self.send("escape", "press_key", escape).error:
            raise error
        until("closed menu", 3, lambda: self.count("menu-closed") > before, Stop)
        if not loses:
            until("end of the pair after the menu closed", GONE, lambda: self.devices.masters() == self.core, Stop)
        return self.devices.masters()

    def double_faults(self, before):
        faults, since = [], self.presses()[before["press"]:]
        try:
            until("Chrome in front", RECEIPT, self.in_front)
            got = self.user_types(False)
        except Void:
            got = "no keys, as Chrome is not in front again"
        if got != ALL:
            faults.append(f"Chrome got {got}, want {ALL}")
        presses, doubles = (self.count(kind) - before[kind] for kind in ("press", "double"))
        if (presses, doubles) != (2, 1):
            faults.append(f"the target got {presses} presses and {doubles} double clicks, want 2 and 1")
        back = 1000 * self.focus.chrome_back(self.sent, since[0]) if since and "not in front" not in str(got) else None
        if back is not None:
            self.back.append(back)
        print(f"  after the double click: Chrome got {got}, the target got {presses} presses and {doubles} double clicks, "
              f"first press to Chrome in front {'not known' if back is None else f'{back:.0f} ms'}", flush=True)
        return faults

    def presses(self):
        return [e["t"] for e in lines(self.app.log) if e["e"] == "press"]

    def strict_double(self, session, tokens, what):
        before = {kind: self.count(kind) for kind in ("press", "double")}
        call = self.send("double", *self.request(session, tokens, "double"))
        faults = self.double_faults(before)
        if call.error:
            faults.insert(0, str(call.error))
        if call.masters != self.core:
            faults.append(f"masters left: {call.masters}")
        if faults:
            raise Stop(f"{what}: {'; '.join(faults)}")
        self.pair_check("double", True, call)

    def one(self, session, tokens, kind, loses, what):
        if self.arm == "fix+double" and kind == "double":
            return self.strict_double(session, tokens, what)
        masters, reached, _ = self.act(session, tokens, kind)
        if kind == "menu":
            reached()
            masters = self.close_menu(session, loses)
            self.keeps_or_loses(what, loses, masters)
        else:
            self.keeps_or_loses(what, loses, masters)
            reached()

    def begin(self):
        if any(proc.poll() is not None for proc in self.procs):
            raise Void("the window manager or Chrome ended")
        until("end of the earlier pair", GONE, lambda: self.devices.masters() == self.core)
        self.raise_chrome()
        self.control("before the first action")

    def end(self, session):
        self.driver.call("end_session", {"session": session})

    def after_end(self):
        until("end of the pair after end_session", GONE, lambda: self.devices.masters() == self.core)
        self.control("after end_session")

    def bare(self):
        self.begin()
        self.own_session(None, BARE, "after a key without a token in its own session")
        self.own_session(None, BARE, "after another one")
        self.after_end()

    def third(self):
        third = self.root.create_window(600, 480, 300, 200, 0, self.d.screen().root_depth, event_mask=X.StructureNotifyMask)
        third.set_wm_name("keys-third")
        third.map()
        self.d.sync()
        until("third window", 10, lambda: self.find("keys-third"))
        self.focus.add(third.id, "the third window")
        self.end_proc(self.driver.proc)
        self.driver = Driver(self.options.drivers[self.arm], self.base / f"driver-{self.made}-third",
                             CUA_MPX_CLICK_GAP_MS=str(THIRD_GAP_MS))
        session, other = self.driver.session("third"), display.Display()

        def steal():
            try:
                until("first press", 10, self.presses)
                self.activate(other, other.create_resource_object("window", third.id))
            except Void:
                pass

        self.begin()
        try:
            tokens, began = self.read(session), time.time()
            thread = threading.Thread(target=steal)
            thread.start()
            call = self.send("double, third window", *self.request(session, tokens, "double"))
            thread.join()
            time.sleep(0.3)
        finally:
            self.end(session)
        presses, came = self.presses(), self.focus.first("_NET_ACTIVE_WINDOW is the third window", began)
        active = self.root.get_full_property(self.d.intern_atom("_NET_ACTIVE_WINDOW"), X.AnyPropertyType).value[0]
        print(f"  the target got {len(presses)} presses; reply {call.error or call.done.get('effect')}; "
              f"now in front: {self.focus.names.get(active, active)}", flush=True)
        third.destroy()
        self.d.sync()
        other.close()
        if not presses:
            raise NotReached("no press arrived")
        if came is None or len(presses) > 1 and came > presses[1]:
            raise Void("the third window did not take the focus before the second press")
        if len(presses) > 1:
            raise Stop(f"{len(presses)} presses were sent, want 1")

    def kind(self, name):
        session = self.driver.session("kind")
        self.begin()
        try:
            tokens = self.read(session)
            loses = self.arm not in CLEAN and KINDS[name][4]
            self.one(session, tokens, name, loses, f"after {name}")
            self.one(session, tokens, name, loses, f"after {name} again, same token")
        finally:
            self.end(session)
        self.after_end()

    def whole(self):
        session, loses = self.driver.session("whole"), False
        self.begin()
        try:
            tokens = self.read(session)
            for name in (name for name in KINDS if name != BARE):
                loses |= self.arm not in CLEAN and KINDS[name][4]
                self.one(session, tokens, name, loses, f"after {name}")
        finally:
            self.end(session)
        self.after_end()

    def own_session(self, tokens, kind, what):
        short = self.driver.session("input")
        try:
            _, reached, _ = self.act(short, tokens, kind)
        finally:
            self.end(short)
        if self.arm not in CLEAN:
            until("end of the pair after end_session", GONE, lambda: self.devices.masters() == self.core, Stop)
        self.keeps_or_loses(what, False, self.devices.masters())
        reached()

    def shuttle(self):
        session = self.driver.session("computer")
        self.begin()
        try:
            tokens = self.read(session)
            self.own_session(None, "key", "after a key without a token in its own session")
            if self.arm in OWN_SESSION:
                print("  call form of 0.87.0: each token goes in a session of its own, which then ends", flush=True)
                self.own_session(tokens, "double", "after a token action in its own session")
                self.own_session(tokens, "key", "after another token of the same read in its own session")
            else:
                print("  call form of 0.92.2: each token goes in the session of the read, which stays open", flush=True)
                loses = self.arm == "base"
                self.one(session, tokens, "double", loses, "after a token action in the session of the read")
                self.one(session, tokens, "key", loses, "after another token of the same read")
        finally:
            self.end(session)
        self.after_end()

    def times(self, name):
        session, key, first = self.driver.session("times"), (self.wm, self.arm, name), None
        seen, makes_pair = KINDS[name][3:]
        self.begin()
        try:
            tokens = self.read(session)
            for number in range(1, TIME_CALLS + 1):
                self.raise_chrome()
                before = self.count(seen)
                call = self.send(name, *self.request(session, tokens, name))
                if call.error:
                    self.failed[key].append(call.ms)
                    first = first or call.error
                    if self.app.dead():
                        break
                else:
                    self.pair_check(name, makes_pair, call)
                    self.reached(name, before)
                    self.spent[key].append((number, call.ms))
                time.sleep(0.6)
        finally:
            self.end(session)
        if first:
            raise first
        self.after_end()

    def crash(self, name):
        seen, old = KINDS[name][3], self.arm in OWN_SESSION or name == BARE
        began = "press" if name == "double" else "key-x"
        reader = self.driver.session("computer")
        self.begin()
        for _ in range(CRASH_CALLS):
            self.raise_chrome()
            reader = reader if old else self.driver.session("computer")
            tokens = self.read(reader)
            session = self.driver.session("input") if old else reader
            before = {kind: self.count(kind) for kind in ("enter", began, seen)}
            pressed = self.count("press")
            app, faults = self.app, []
            try:
                call = self.send(name, *self.request(session, tokens, name))
                in_call = app.dead()
                if self.arm == "fix+double" and name == "double":
                    faults = self.double_faults(before)
            finally:
                self.end(session)
            try:
                until("end of the pair", GONE, lambda: self.devices.masters() == self.core)
                left = False
            except Void:
                left = True
            time.sleep(0.6)
            came = {kind: app.count(kind) > count for kind, count in before.items()}
            self.trials.append({
                "arm": self.arm, "kind": name, "ok": not call.error, "vetoed": call.vetoed, "entered": came["enter"],
                "delivered": came[began], "whole": came[seen], "died": app.dead(), "left": left,
                "presses": app.count("press") - pressed, "faults": faults,
                "error": app.last_words() if app.dead() else "",
            })
            print(f"  trial: {self.trials[-1]}", flush=True)
            if app.dead():
                print(f"RESULT {self.wm} {self.arm} crash {name}: the target died {'in' if in_call else 'after'} the call: "
                      f"{app.last_words()}", flush=True)
                self.start_app()
        if old:
            self.end(reader)
        self.raise_chrome()
        self.after_end()

    def fields(self):
        texts = {"key-entry": "", "point-entry": ""}
        for e in lines(self.app.log):
            if e["e"] == "text":
                texts[e["field"]] = e["text"]
        return texts

    def clear(self):
        before = self.count("reset")
        os.kill(self.pid, signal.SIGUSR1)
        until("reset of the fields", 5, lambda: self.count("reset") > before)
        last = [e for e in lines(self.app.log) if e["e"] == "reset"][-1]
        if last["other_has_focus"] or any(self.fields().values()):
            raise Void(f"the fields did not reset: {last}, {self.fields()}")

    def put(self, session, tool, point):
        args, text = AT_POINT[tool]
        self.clear()
        start_log = len(lines(self.chrome_log))
        call = self.send(f"{tool} at a point", tool,
                         {"pid": self.pid, "window_id": self.gtk, "session": session, **point, **args})
        made = {name.removesuffix(" pointer").removesuffix(" keyboard") for name in call.pairs}
        want = {"key-entry": "", "point-entry": text}
        try:
            until(text, RECEIPT, lambda: self.fields() == want)
        except Void:
            pass
        time.sleep(0.2)
        got = self.fields()
        strays = [e["key"] for e in lines(self.chrome_log)[start_log:] if e["e"] == "key"]
        print(f"  {tool} at {point}: {len(made)} pairs, fields {got}, Chrome got {strays}", flush=True)
        if call.error:
            self.after_error(call)
        if got != want or strays:
            raise Stop(f"{tool} at a point: fields {got}, want {want}; Chrome got {strays}")
        if not made:
            raise NotReached(f"{tool} at a point: no pair with a uinput device existed during the call")
        if self.arm in CLEAN and len(made) < 2:
            raise Void(f"{tool} at a point: one pair did the click and the keys, so the change of pairs was not tested")
        return call.masters, call.ms

    def at_point(self, tool):
        session, loses = self.driver.session("point"), self.arm not in CLEAN
        self.begin()
        try:
            frame = self.read(session, True)["point-entry"]["screenshot_frame"]
            point = {"x": frame["x"] + frame["w"] // 2, "y": frame["y"] + frame["h"] // 2}
            for number in range(1, POINT_CALLS + 1):
                masters, ms = self.put(session, tool, point)
                self.spent[self.wm, self.arm, f"{tool} at a point"].append((number, ms))
                if number in (1, POINT_CALLS):
                    self.keeps_or_loses(f"after {tool} at a point, call {number}", loses, masters)
                time.sleep(0.6)
        finally:
            self.end(session)
        self.after_end()

    def cell(self, arm, name, run, *args):
        print(f"{self.wm}, {arm}, {name}:", flush=True)
        status, text = "PASS", "as expected"
        try:
            if time.monotonic() > self.options.deadline:
                raise NotReached("no time left")
            self.open(arm)
            run(*args)
        except Stop as error:
            status, text = error.status, str(error)
        except Exception as error:
            status, text = "FAIL", repr(error)
        self.result(f"{self.wm} {arm} {name}", status, text)
        time.sleep(0.5)
        if self.app and self.app.dead():
            self.result(f"{self.wm} {arm} {name}, GTK app", "DIED", f"the target died: {self.app.last_words()}")
        parts = [part for part in (self.driver, self.app) if part]
        self.shut()
        if status != "PASS":
            for part in parts:
                print(f"--- {part.err.name}\n{part.err.read_text(errors='replace')[-2000:]}", flush=True)

    def result(self, name, status, text):
        self.results.append(status)
        print(f"RESULT {name}: {status}: {text}", flush=True)

    def turns(self, arms, rounds, name, run, *args):
        for number in range(rounds):
            turn = number % len(arms)
            for arm in arms[turn:] + arms[:turn]:
                self.cell(arm, f"{name}, round {number + 1}", run, *args)

    def counted_kinds(self):
        self.turns(KEY_ARMS, 1, "key", self.kind, "key")
        self.turns(KEY_ARMS, 1, BARE, self.bare)
        self.turns(ARMS, 1, "double", self.kind, "double")

    def everything(self):
        self.counted_kinds()
        self.turns(("fix+double",), 1, "double with a third window", self.third)
        for name in COUNTED:
            self.turns(ARMS, CRASH_ROUNDS, f"crash {name}", self.crash, name)
        for name in KINDS:
            if name not in COUNTED:
                self.turns(MAIN, 1, name, self.kind, name)
        self.turns(MAIN, 1, "one session, all kinds", self.whole)
        self.turns(MAIN, 1, "shuttle calls", self.shuttle)
        for tool in AT_POINT:
            self.turns(MAIN, POINT_ROUNDS, f"{tool} at a point", self.at_point, tool)
        for name in ("key", "double"):
            self.turns(MAIN, TIME_ROUNDS, f"times {name}", self.times, name)


def spread(values):
    return (f"median {statistics.median(values):.0f} ms of {len(values)}, min {min(values):.0f}, max {max(values):.0f}"
            if values else "none")


def report_times(shared):
    for key in sorted({*shared.spent, *shared.failed}):
        first = [ms for number, ms in shared.spent[key] if number == 1]
        later = [ms for number, ms in shared.spent[key] if number > 1]
        print(f"RESULT {' '.join(key)} time: first call of a session {spread(first)}; later calls {spread(later)}; "
              f"failed calls {spread(shared.failed[key])}", flush=True)


def chance(deaths, calls, other_deaths, other_calls):
    dead, every = deaths + other_deaths, calls + other_calls
    ways = sum(math.comb(calls, k) * math.comb(other_calls, dead - k) for k in range(deaths, min(dead, calls) + 1))
    return ways / math.comb(every, dead)


def report_crash(shared):
    for kind in COUNTED:
        found = {}
        for arm in ARMS:
            rows = [row for row in shared.trials if row["arm"] == arm and row["kind"] == kind]
            got = [row for row in rows if row["entered"] or row["delivered"]]
            died = [row for row in rows if row["died"]]
            found[arm] = (sum(row["died"] for row in got), len(got), len(rows))
            print(f"RESULT crash {kind} {arm}: {len(rows)} calls of {CRASH_ROUNDS * CRASH_CALLS}, "
                  f"{sum(row['ok'] for row in rows)} without an error, {sum(row['vetoed'] for row in rows)} vetoed, "
                  f"{sum(row['entered'] for row in rows)} with the pointer in the button, {sum(row['delivered'] for row in rows)} with a press or key, "
                  f"{sum(row['whole'] for row in rows)} whole, {sum(row['left'] for row in rows)} left a pair; "
                  f"presses per call {dict(collections.Counter(row['presses'] for row in rows))}; "
                  f"{len(died)} deaths: {found[arm][0]} of {len(got)} calls that reached the target, "
                  f"{sum(row['vetoed'] for row in died)} of the vetoed calls; "
                  f"{dict(collections.Counter(re.sub(r'serial [0-9]+ ', '', row['error']) for row in died))}", flush=True)
        for mine, others in (("fix", ARMS[:3]), ("fix+double", ARMS[:4])):
            for other in others:
                compare(shared, kind, mine, other, found)
    rows = [row for row in shared.trials if row["arm"] == "fix+double" and row["kind"] == "double"]
    bad = [row for row in rows if row["faults"]]
    status = "FAIL" if bad else "PASS" if len(rows) == CRASH_ROUNDS * CRASH_CALLS else "NOT REACHED"
    shared.results.append(status)
    print(f"RESULT fix+double, Chrome keeps the keys and the target gets one double click: {status}: "
          f"{len(rows) - len(bad)} of {len(rows)} calls", flush=True)
    print(f"RESULT fix+double, first press to Chrome in front again: {spread(shared.back)}, "
          f"{sum(not ms for ms in shared.back)} where Chrome never left the front", flush=True)


def compare(shared, kind, mine, other, found):
    (deaths, calls, tried), (other_deaths, other_calls, other_tried) = found[mine], found[other]
    if not calls or not other_calls or min(tried, other_tried) < CRASH_ROUNDS * CRASH_CALLS:
        status, text = "NOT REACHED", "too few calls, or none reached the target"
    else:
        status = "FAIL" if deaths / calls > other_deaths / other_calls else "PASS"
        text = (f"{mine} {deaths} of {calls}, {other} {other_deaths} of {other_calls}, "
                f"chance of this or more without a real difference {chance(deaths, calls, other_deaths, other_calls):.3f}")
    shared.results.append(status)
    print(f"RESULT crash {kind}, {mine} against {other}: {status}: {text}", flush=True)


def report_veto(shared):
    for kind in COUNTED:
        seen = {}
        for wm in ("openbox", "xfwm4"):
            counts = {arm: (shared.tally[wm, arm, kind, "vetoed"], shared.tally[wm, arm, kind, "calls"]) for arm in ARMS}
            seen[wm] = [sum(column) for column in zip(*counts.values())]
            print(f"RESULT veto {kind} {wm}: " + ", ".join(f"{arm} {a} of {b} calls" for arm, (a, b) in counts.items()), flush=True)
        (open_veto, open_calls), (other_veto, other_calls) = seen["openbox"], seen["xfwm4"]
        if not open_calls or not other_calls:
            text = "not known: no calls under one window manager"
        elif open_veto and not other_veto:
            text = f"ONLY UNDER OPENBOX ({other_calls} calls under xfwm4)"
        elif open_veto:
            text = "under openbox and xfwm4"
        else:
            text = "only under xfwm4" if other_veto else "under neither"
        print(f"RESULT veto {kind} shows: {text}", flush=True)


def user_keys_in_target(shared):
    for arm in ARMS:
        got = {key: sum(app.count(f"key-{key}") for app in shared.apps if app.arm == arm) for key in "ab"}
        status = "FAIL" if any(got.values()) else "PASS" if any(app.arm == arm for app in shared.apps) else "NOT REACHED"
        shared.results.append(status)
        print(f"RESULT {arm} user keys stay out of the target: {status}: {got}", flush=True)


def user_keyboard(devices):
    from keyboard import Keyboard

    keyboard = Keyboard(USER_KEYBOARD)
    until("uinput keyboard in this Xorg", 10, lambda: devices.user_keyboard(USER_KEYBOARD), NotReached)
    time.sleep(1)
    return keyboard


def start_xorg(root):
    try:
        with open("/dev/uinput", "rb+", buffering=0):
            pass
    except OSError as error:
        raise NotReached(f"/dev/uinput: {error}") from None
    number, err = os.environ["DISPLAY"], open(root / "xorg.err", "w")
    subprocess.Popen(
        ["sudo", "-n", SERVER, number, "-config", str(HERE / "xorg.conf"), "-logfile", str(root / "xorg-log.err"),
         "-noreset", "-ac", "-nolisten", "tcp", "-novtswitch", "-sharevts", "-keeptty"],
        stdin=subprocess.DEVNULL, stdout=err, stderr=err,
    )

    def up():
        try:
            display.Display().close()
            return True
        except Exception:
            return False

    until("Xorg", 30, up, NotReached)


def stop_xorg():
    lock = pathlib.Path(f"/tmp/.X{os.environ['DISPLAY'].lstrip(':')}-lock")
    if lock.exists():
        subprocess.Popen(["sudo", "-n", "kill", lock.read_text().strip()])


def check_chrome(chrome):
    version = subprocess.run([chrome, "--version"], capture_output=True, text=True, timeout=30).stdout.strip()
    print(f"{version}, {SERVER}", flush=True)
    major = re.search(r"(\d+)\.", version)
    if not major or int(major[1]) >= FIXED_CHROME:
        raise Void(f"{version or 'no version'}: Chrome {FIXED_CHROME} and later keep the user's keys beside a pair")


def main():
    options = argparse.ArgumentParser()
    options.add_argument("--driver", action="append", required=True)
    options.add_argument("--out", type=pathlib.Path, required=True)
    options.add_argument("--chrome", default="google-chrome")
    options.add_argument("--minutes", type=int, default=45)
    options = options.parse_args()
    options.drivers = dict(driver.split("=", 1) for driver in options.driver)
    if set(options.drivers) != set(ARMS):
        raise SystemExit(f"want one --driver for each of {ARMS}")
    options.deadline = time.monotonic() + 60 * options.minutes
    options.out.mkdir()
    shared, results = None, []
    try:
        check_chrome(options.chrome)
        start_xorg(options.out)
        shared = Shared()
        results = shared.results
        for wm, run in (("xfwm4", Desk.counted_kinds), ("openbox", Desk.everything)):
            desk = Desk(options, wm, shared, options.out)
            try:
                desk.start()
                run(desk)
            except Exception as error:
                desk.result(f"{wm} setup", getattr(error, "status", "FAIL"), repr(error))
            finally:
                desk.stop()
        report_times(shared)
        report_crash(shared)
        report_veto(shared)
        user_keys_in_target(shared)
    except Stop as error:
        results.append(error.status)
        print(f"RESULT setup: {error.status}: {error}", flush=True)
    except Exception as error:
        results.append("FAIL")
        print(f"RESULT setup: FAIL: {error!r}", flush=True)
    finally:
        if shared:
            shared.keyboard.close()
    good = bool(results) and set(results) == {"PASS"}
    if not good:
        for path in sorted([*options.out.glob("*.err"), *options.out.glob("*/wm.err"), *options.out.glob("*/chrome.err")]):
            print(f"--- {path.relative_to(options.out)}\n{path.read_text(errors='replace')[-3000:]}")
    print(f"RESULT: {dict(collections.Counter(results))}, {'every cell passes' if good else 'not proven'}")
    return 0 if good else 1


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    stop_xorg()
    os._exit(code)
