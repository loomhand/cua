import argparse
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time

from Xlib import X, Xatom, display

HERE = pathlib.Path(__file__).resolve().parent
PYTHON = "/usr/bin/python3"
RECEIPT = 1.0


class Fail(Exception):
    pass


def until(what, seconds, read):
    end = time.monotonic() + seconds
    while not (value := read()):
        if time.monotonic() > end:
            raise Fail(f"void: no {what} after {seconds} s")
        time.sleep(0.2)
    return value


class Driver:
    def __init__(self, binary, root):
        self.calls = 0
        home = root / "driver"
        home.mkdir()
        self.socket, self.log = str(home / "d.sock"), home / "stderr.txt"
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
        err = open(self.log, "w")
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
            raise Fail(f"{name} {args} answered {line.decode()[:1500]}")
        return result

    def session(self):
        self.calls += 1
        return f"namefall-{os.getpid()}-{self.calls}"

    def tree(self, app):
        session = self.session()
        state = self.call("get_window_state", {"pid": app.pid, "window_id": app.xid, "session": session, "include_screenshot": False})
        self.call("end_session", {"session": session})
        return json.dumps(state)

    def click(self, app):
        session = self.session()
        pair = {"pid": app.pid, "window_id": app.xid, "session": session}
        self.call("get_window_state", {**pair, "include_accessibility_tree": False, "max_image_dimension": 0})
        done = self.call("click", {**pair, "x": 150.0, "y": 100.0}).get("structuredContent") or {}
        self.call("end_session", {"session": session})
        return done.get("route"), done.get("effect")


class App:
    def __init__(self, d, root, name, command):
        self.name, self.log = name, root / f"{name}.jsonl"
        self.err = root / f"{name}.err"
        err = open(self.err, "w")
        self.proc = subprocess.Popen([PYTHON, "-I", str(HERE / command[0]), str(self.log), *command[1:]],
                                     env={**os.environ, "GDK_BACKEND": "x11"}, stdin=subprocess.DEVNULL, stdout=err, stderr=err)
        self.pid = self.proc.pid
        self.xid = until(f"{name} window", 30, lambda: find_window(d, name))
        self.worker = until(f"{name} log", 10, self.events)[0]["pid"]

    def events(self):
        text = self.log.read_text() if self.log.exists() else ""
        return [json.loads(line) for line in text.splitlines(keepends=True) if line.endswith("\n")]

    def clicks(self):
        return sum(e["e"] == "click" for e in self.events())

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.proc.kill()


def find_window(d, title):
    todo = [d.screen().root]
    while todo:
        window = todo.pop()
        try:
            if window.get_full_text_property(Xatom.WM_NAME) == title and window.get_attributes().map_state == X.IsViewable:
                return window.id
            todo.extend(window.query_tree().children)
        except Exception:
            continue
    return None


def registered():
    out = subprocess.run([PYTHON, "-I", str(HERE / "registry.py")], capture_output=True, text=True, timeout=20)
    return json.loads(out.stdout) if out.returncode == 0 else []


def name_of(pid):
    return pathlib.Path(f"/proc/{pid}/comm").read_text().strip()


def same_name(*pids):
    names = {name_of(pid) for pid in pids}
    if len(names) != 1:
        raise Fail(f"void: the processes have the names {names}")


def owner(driver, app):
    windows = driver.call("list_windows", {})["structuredContent"]["windows"]
    return [w["pid"] for w in windows if w["window_id"] == app.xid]


def press(driver, target, apps, count):
    routes, before = [], [app.clicks() for app in apps]
    for _ in range(count):
        routes.append("/".join(map(str, driver.click(target))))
        time.sleep(RECEIPT)
    return [app.clicks() - n for app, n in zip(apps, before)], sorted(set(routes))


def check(what, got, want):
    print(f"{'PASS' if got == want else 'FAIL'} {what}: got {got}, want {want}", flush=True)
    return got == want


def stray(d, root, driver, arm, count):
    gtk = App(d, root, "namefall-gtk", ["gtk_app.py", "namefall-gtk", "stray-button", "alone"])
    plain = App(d, root, "namefall-plain", ["x11_app.py"])
    try:
        same_name(gtk.pid, plain.pid)
        until("accessible GTK app", 30, lambda: gtk.pid in registered())
        if plain.pid in registered():
            raise Fail("void: the plain window has an accessible app")
        foreign = "stray-button" in driver.tree(plain)
        (wrong, right), routes = press(driver, plain, [gtk, plain], count)
        print(f"stray: plain pid {plain.pid}, gtk pid {gtk.pid}, routes {routes}")
        old = arm == "base"
        return all([
            check("stray: the read of the plain window shows the GTK button", foreign, old),
            check("stray: clicks in the GTK app", wrong, count if old else 0),
            check("stray: clicks in the plain window", right, 0 if old else count),
        ])
    finally:
        gtk.stop()
        plain.stop()


def forked(d, root, driver, count):
    app = App(d, root, "namefall-forked", ["gtk_app.py", "namefall-forked", "forked-button", "forks"])
    try:
        if app.worker == app.pid:
            raise Fail("void: the app did not fork")
        same_name(app.pid, app.worker)
        until("accessible forked app", 30, lambda: app.worker in registered())
        if app.pid in registered():
            raise Fail("void: the window's own process is accessible")
        if owner(driver, app) != [app.pid]:
            raise Fail(f"void: the driver gives the window to {owner(driver, app)}, not {app.pid}")
        own = "forked-button" in driver.tree(app)
        (right,), routes = press(driver, app, [app], count)
        print(f"forked: window pid {app.pid}, accessible pid {app.worker}, routes {routes}")
        return all([
            check("forked: the read of the window shows its button", own, True),
            check("forked: clicks in the app", right, count),
            check("forked: every click took the accessible route", all(r.startswith("accessibility/") for r in routes), True),
        ])
    finally:
        app.stop()


def main():
    options = argparse.ArgumentParser()
    options.add_argument("--driver", required=True)
    options.add_argument("--arm", choices=["base", "fix"], required=True)
    options.add_argument("--count", type=int, default=5)
    options = options.parse_args()
    root = pathlib.Path(tempfile.mkdtemp(prefix="namefall-"))
    procs, good = [], False
    try:
        procs.append(subprocess.Popen(["openbox"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        time.sleep(1)
        d = display.Display()
        driver = Driver(options.driver, root)
        procs.append(driver.proc)
        good = all([stray(d, root, driver, options.arm, options.count), forked(d, root, driver, options.count)])
    except Fail as error:
        print(f"FAIL: {error}")
    finally:
        if not good:
            for path in sorted([*root.glob("*.err"), *root.glob("driver/stderr.txt")]):
                print(f"--- {path.name}\n{path.read_text(errors='replace')[-1500:]}")
        for proc in reversed(procs):
            proc.terminate()
    print(f"RESULT {options.arm}: {'as expected' if good else 'not as expected'}")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
