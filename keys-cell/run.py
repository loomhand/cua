import argparse
import http.server
import json
import os
import pathlib
import re
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time

from Xlib import X, Xatom, XK, display
from Xlib.ext import xtest
from Xlib.protocol import event

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
PYTHON = "/usr/bin/python3"
SERVER = "/usr/lib/xorg/Xorg"
USER_KEYBOARD = "cell user keyboard"
KEYS = 20
REPEATS = 10
FIXED_CHROME = 160
RECEIPT = 1.5
GONE = 5.0
TEXT = "The quick 42 foxes jump over it, now?"
AT_POINT = {"type_text": ({"text": TEXT}, TEXT), "press_key": ({"key": "z"}, "z")}
ALL = {"xtest": KEYS, "uinput": KEYS}
KINDS = {
    "left": ("left-button", "click", {}, "left", False),
    "key": ("key-entry", "press_key", {"key": "x"}, "key-x", True),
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
    def __init__(self, binary, root):
        self.sessions = 0
        home = root / "driver"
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
        )
        err = open(root / "driver.err", "w")
        self.proc = subprocess.Popen(
            [binary, "serve", "--socket", self.socket, "--pid-file", str(home / "d.pid"), "--no-overlay"],
            env=env, stdin=subprocess.DEVNULL, stdout=err, stderr=err,
        )
        until("driver socket", 20, self.listens)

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
        self.sessions += 1
        return f"{prefix}-{os.getpid()}-{self.sessions}"


class Desk:
    def __init__(self, options, root):
        from masters import CORE, Devices, Watch

        self.arm, self.core = options.arm, sorted(CORE)
        self.d = display.Display()
        self.root = self.d.screen().root
        self.devices, self.watch = Devices(), Watch()
        self.logs = {name: root / f"{name}.jsonl" for name in ("gtk", "chrome")}
        self.keyboard = user_keyboard(self.devices)
        self.driver = Driver(options.driver, root)
        self.procs = [self.driver.proc]
        self.start(root, options.chrome)
        self.results = []

    def start(self, root, chrome):
        def spawn(name, command):
            err = open(root / f"{name}.err", "w")
            env = {**os.environ, "GDK_BACKEND": "x11"}
            self.procs.append(subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=err, stderr=err))
            return self.procs[-1].pid

        spawn("openbox", ["openbox"])
        time.sleep(1)
        self.pid = spawn("gtk", [PYTHON, "-I", str(HERE / "gtk_app.py"), str(self.logs["gtk"])])
        self.gtk = until("GTK window", 30, lambda: self.find("keys-gtk")).id
        port = serve_page(self.logs["chrome"])
        spawn("chrome", [
            chrome, f"--user-data-dir={root / 'chrome'}", "--no-first-run", "--no-default-browser-check",
            "--disable-background-networking", "--disable-component-update", "--disable-sync", "--disable-gpu",
            "--password-store=basic", "--ozone-platform=x11", "--force-device-scale-factor=1",
            "--window-position=600,60", "--window-size=480,380", f"--app=http://127.0.0.1:{port}/",
        ])
        self.chrome = until("Chrome window", 60, lambda: self.find("keys-chrome"))
        until("page", 30, lambda: lines(self.logs["chrome"]))
        time.sleep(3)

    def stop(self):
        self.keyboard.close()
        for proc in reversed(self.procs):
            proc.terminate()
        for proc in self.procs:
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()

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

    def raise_chrome(self):
        atom = self.d.intern_atom("_NET_ACTIVE_WINDOW")
        message = event.ClientMessage(window=self.chrome, client_type=atom, data=(32, [2, X.CurrentTime, 0, 0, 0]))
        self.root.send_event(message, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
        self.d.sync()
        until("Chrome in front", 5, self.in_front)

    def typed(self, start):
        new = [e for e in lines(self.logs["chrome"])[start:] if e["e"] == "key" and e["trusted"] and not e["repeat"]]
        return {"xtest": sum(e["key"] == "a" for e in new), "uinput": sum(e["key"] == "b" for e in new)}

    def user_types(self, must_front=True):
        from keyboard import KEY_B

        if must_front and not self.in_front():
            raise Void("Chrome is not in front, so the key count says nothing")
        start = len(lines(self.logs["chrome"]))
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
        return sum(e["e"] == kind for e in lines(self.logs["gtk"]))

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

    def act(self, session, tokens, kind):
        label, tool, args, seen, makes_pair = KINDS[kind]
        before = self.count(seen)
        target = {"pid": self.pid, "window_id": self.gtk, "session": session}
        if tokens:
            target["element_token"] = tokens[label]["element_token"]
        start = time.monotonic()
        done = self.driver.call(tool, {**target, **args})
        end = time.monotonic()
        masters = self.devices.masters()
        pairs = self.watch.between(start, end)
        print(f"  {kind}: {1000 * (end - start):.0f} ms, route {done.get('route')}, effect {done.get('effect')}, "
              f"pairs during the call {pairs}, masters after it {masters}", flush=True)
        if makes_pair and not pairs:
            raise NotReached(f"{kind}: no extra master with a uinput device existed during the call")
        if not makes_pair and pairs and self.arm == "fix":
            raise Stop(f"{kind}: the call made a pair: {pairs}")
        return masters, lambda: self.reached(kind, before), 1000 * (end - start)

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
                raise Void(f"{what}: the base driver left no pair")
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
        self.driver.call("press_key", {"pid": self.pid, "window_id": self.gtk, "session": session, "key": "Escape"})
        until("closed menu", 3, lambda: self.count("menu-closed") > before, Stop)
        if not loses:
            until("end of the pair after the menu closed", GONE, lambda: self.devices.masters() == self.core, Stop)
        return self.devices.masters()

    def one(self, session, tokens, kind, loses, what):
        masters, reached, _ = self.act(session, tokens, kind)
        if kind == "menu":
            reached()
            masters = self.close_menu(session, loses)
            self.keeps_or_loses(what, loses, masters)
        else:
            self.keeps_or_loses(what, loses, masters)
            reached()

    def begin(self):
        until("end of the earlier pair", GONE, lambda: self.devices.masters() == self.core)
        self.raise_chrome()
        self.control("before the first action")

    def end(self, session):
        self.driver.call("end_session", {"session": session})

    def after_end(self):
        until("end of the pair after end_session", GONE, lambda: self.devices.masters() == self.core)
        self.control("after end_session")

    def kind(self, name):
        session = self.driver.session("kind")
        self.begin()
        try:
            tokens = self.read(session)
            loses = self.arm == "base" and KINDS[name][4]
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
            for name in KINDS:
                loses |= self.arm == "base" and KINDS[name][4]
                self.one(session, tokens, name, loses, f"after {name}")
        finally:
            self.end(session)
        self.after_end()

    def shuttle(self):
        session, short = self.driver.session("computer"), self.driver.session("input")
        self.begin()
        try:
            tokens = self.read(session)
            try:
                _, reached, _ = self.act(short, None, "key")
            finally:
                self.end(short)
            self.keeps_or_loses("after a key without a token in its own session", False, self.devices.masters())
            reached()
            loses = self.arm == "base"
            self.one(session, tokens, "double", loses, "after a token action in the session of the read")
            self.one(session, tokens, "key", loses, "after another token of the same read")
        finally:
            self.end(session)
        self.after_end()

    def times(self, name):
        session, spent = self.driver.session("times"), []
        self.begin()
        try:
            tokens = self.read(session)
            for _ in range(REPEATS):
                _, reached, ms = self.act(session, tokens, name)
                reached()
                spent.append(ms)
                time.sleep(0.6)
        finally:
            self.end(session)
        self.after_end()
        self.spent(name, spent)

    def fields(self):
        texts = {"key-entry": "", "point-entry": ""}
        for e in lines(self.logs["gtk"]):
            if e["e"] == "text":
                texts[e["field"]] = e["text"]
        return texts

    def clear(self):
        before = self.count("reset")
        os.kill(self.pid, signal.SIGUSR1)
        until("reset of the fields", 5, lambda: self.count("reset") > before)
        last = [e for e in lines(self.logs["gtk"]) if e["e"] == "reset"][-1]
        if last["other_has_focus"] or any(self.fields().values()):
            raise Void(f"the fields did not reset: {last}, {self.fields()}")

    def put(self, session, tool, point):
        args, text = AT_POINT[tool]
        self.clear()
        start_log, start = len(lines(self.logs["chrome"])), time.monotonic()
        done = self.driver.call(tool, {"pid": self.pid, "window_id": self.gtk, "session": session, **point, **args})
        end = time.monotonic()
        masters, pairs = self.devices.masters(), self.watch.between(start, end)
        made = {name.removesuffix(" pointer").removesuffix(" keyboard") for name in pairs}
        want = {"key-entry": "", "point-entry": text}
        try:
            until(text, RECEIPT, lambda: self.fields() == want)
        except Void:
            pass
        time.sleep(0.2)
        got = self.fields()
        strays = [e["key"] for e in lines(self.logs["chrome"])[start_log:] if e["e"] == "key"]
        print(f"  {tool} at {point}: {1000 * (end - start):.0f} ms, route {done.get('route')}, effect {done.get('effect')}, "
              f"{len(made)} pairs {pairs}, masters after it {masters}, fields {got}, Chrome got {strays}", flush=True)
        if got != want or strays:
            raise Stop(f"{tool} at a point: fields {got}, want {want}; Chrome got {strays}")
        if not made:
            raise NotReached(f"{tool} at a point: no pair with a uinput device existed during the call")
        if self.arm == "fix" and len(made) < 2:
            raise Void(f"{tool} at a point: one pair did the click and the keys, so the change of pairs was not tested")
        return masters, 1000 * (end - start)

    def at_point(self, tool):
        session, spent, loses = self.driver.session("point"), [], self.arm == "base"
        self.begin()
        try:
            frame = self.read(session, True)["point-entry"]["screenshot_frame"]
            point = {"x": frame["x"] + frame["w"] // 2, "y": frame["y"] + frame["h"] // 2}
            for number in range(1, REPEATS + 1):
                masters, ms = self.put(session, tool, point)
                spent.append(ms)
                if number in (1, REPEATS):
                    self.keeps_or_loses(f"after {tool} at a point, call {number}", loses, masters)
                time.sleep(0.6)
        finally:
            self.end(session)
            self.spent(f"{tool} at a point", spent)
        self.after_end()

    def spent(self, name, spent):
        if spent:
            print(f"RESULT {self.arm} time {name}: median {statistics.median(spent):.0f} ms of {len(spent)}, "
                  f"first {spent[0]:.0f}, min {min(spent):.0f}, max {max(spent):.0f}", flush=True)

    def cell(self, name, run, *args):
        print(f"{name}:", flush=True)
        try:
            run(*args)
            status, text = "PASS", "as expected"
        except Stop as error:
            status, text = error.status, str(error)
        except Exception as error:
            status, text = "FAIL", repr(error)
        self.results.append(status)
        print(f"RESULT {self.arm} {name}: {status}: {text}", flush=True)

    def user_keys_in_target(self):
        got = {key: self.count(f"key-{key}") for key in "ab"}
        if any(got.values()):
            raise Stop(f"the target got user keys: {got}")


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
        subprocess.run(["sudo", "-n", "kill", lock.read_text().strip()], check=False)


def check_chrome(chrome):
    version = subprocess.run([chrome, "--version"], capture_output=True, text=True, timeout=30).stdout.strip()
    print(f"{version}, {SERVER}", flush=True)
    major = re.search(r"(\d+)\.", version)
    if not major or int(major[1]) >= FIXED_CHROME:
        raise Void(f"{version or 'no version'}: Chrome {FIXED_CHROME} and later keep the user's keys beside a pair")


def main():
    options = argparse.ArgumentParser()
    options.add_argument("--driver", required=True)
    options.add_argument("--arm", choices=["base", "fix"], required=True)
    options.add_argument("--chrome", default="google-chrome")
    options = options.parse_args()
    root, desk, results = pathlib.Path(tempfile.mkdtemp(prefix="keys-")), None, []
    try:
        check_chrome(options.chrome)
        start_xorg(root)
        desk = Desk(options, root)
        results = desk.results
        for name in KINDS:
            desk.cell(name, desk.kind, name)
        desk.cell("one session, all kinds", desk.whole)
        desk.cell("shuttle calls", desk.shuttle)
        for tool in AT_POINT:
            desk.cell(f"{tool} at a point", desk.at_point, tool)
        for name in ("key", "double"):
            desk.cell(f"times {name}", desk.times, name)
        desk.cell("user keys stay out of the target", desk.user_keys_in_target)
    except Stop as error:
        results.append(error.status)
        print(f"RESULT {options.arm} setup: {error.status}: {error}", flush=True)
    except Exception as error:
        results.append("FAIL")
        print(f"RESULT {options.arm} setup: FAIL: {error!r}", flush=True)
    finally:
        if desk:
            desk.stop()
        stop_xorg()
    good = bool(results) and set(results) == {"PASS"}
    if not good:
        for path in sorted(root.glob("*.err")):
            print(f"--- {path.name}\n{path.read_text(errors='replace')[-3000:]}")
    print(f"RESULT {options.arm}: {'every cell passes' if good else 'not proven'}")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
