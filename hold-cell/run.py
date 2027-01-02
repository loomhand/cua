import argparse
import http.server
import json
import os
import pathlib
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time

from Xlib import X, Xatom, display

HERE = pathlib.Path(__file__).resolve().parent
ENV = "CUA_DRIVER_CLICK_GAP_MS"
ARMS = {"2": 2, "default": 28, "35": 35}
CLIENTS = {
    "gtk": ("desktop", "global_input"),
    "qt": ("desktop", "global_input"),
    "chrome": ("desktop", "global_input"),
    "x11": ("window", "synthetic_events"),
}
SPACING = 0.5
RECEIPT = 1.0
EARLY, LATE = 1.5, 5.0


class Fail(Exception):
    pass


def serve_page(log):
    page = (HERE / "page.html").read_bytes()
    lock = threading.Lock()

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
    def __init__(self, binary, arm, root):
        self.arm, self.calls = arm, 0
        self.home = root / f"driver-{arm}"
        self.home.mkdir()
        self.socket = str(self.home / "d.sock")
        env = {k: v for k, v in os.environ.items() if not k.startswith("CUA_DRIVER_") and k != "WAYLAND_DISPLAY"}
        env.update(
            HOME=str(self.home),
            XDG_CONFIG_HOME=str(self.home / "config"),
            XDG_DATA_HOME=str(self.home / "data"),
            XDG_STATE_HOME=str(self.home / "state"),
            XDG_CACHE_HOME=str(self.home / "cache"),
            CUA_DRIVER_RS_TELEMETRY_ENABLED="false",
            CUA_DRIVER_RS_REMOVE_MPX_MASTERS="1",
            CUA_DRIVER_RS_ENABLE_WAYLAND="0",
        )
        if arm != "default":
            env[ENV] = arm
        self.err = open(self.home / "stderr.txt", "w")
        self.proc = subprocess.Popen(
            [binary, "serve", "--socket", self.socket, "--pid-file", str(self.home / "d.pid"), "--no-overlay"],
            env=env, stdin=subprocess.DEVNULL, stdout=self.err, stderr=self.err,
        )
        end = time.monotonic() + 20
        while True:
            try:
                with socket.socket(socket.AF_UNIX) as s:
                    s.connect(self.socket)
                return
            except OSError:
                if self.proc.poll() is not None or time.monotonic() > end:
                    raise Fail(f"driver {arm} did not listen: {(self.home / 'stderr.txt').read_text()[-2000:]}")
                time.sleep(0.05)

    def call(self, name, args):
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(30)
            s.connect(self.socket)
            s.sendall(json.dumps({"method": "call", "name": name, "args": args}).encode() + b"\n")
            line = s.makefile("rb").readline()
        reply = json.loads(line or b"{}")
        result = reply.get("result") or {}
        if reply.get("ok") is not True or result.get("isError"):
            raise Fail(f"arm {self.arm}: {name} {args} answered {line.decode()[:1500]}")
        return result

    def click(self, client):
        self.calls += 1
        kind, _ = CLIENTS[client.name]
        if kind == "desktop":
            session = f"input-{os.getpid()}-{self.calls}"
            x, y = client.center
            args = {"x": float(x), "y": float(y), "target": {"kind": "desktop", "display_id": "primary"}, "session": session}
        else:
            session = f"desk-{os.getpid()}-window-{self.calls}"
            pair = {"pid": client.pid, "window_id": client.xid, "session": session}
            self.call("get_window_state", {**pair, "include_accessibility_tree": False, "max_image_dimension": 0})
            args = {**pair, "x": client.width / 2, "y": client.height / 2}
        result = self.call("click", args)
        self.call("end_session", {"session": session})
        return args, result.get("structuredContent") or {}


class Client:
    def __init__(self, name, log, proc):
        self.name, self.log, self.proc = name, log, proc
        self.pid, self.last = proc.pid, 0.0

    def events(self):
        text = self.log.read_text() if self.log.exists() else ""
        return [json.loads(line) for line in text.splitlines(keepends=True) if line.endswith("\n")]


def find_window(d, title):
    todo = [d.screen().root]
    while todo:
        window = todo.pop()
        try:
            if window.get_full_text_property(Xatom.WM_NAME) == title and window.get_attributes().map_state == X.IsViewable:
                return window
            todo.extend(window.query_tree().children)
        except Exception:
            continue
    return None


def place(d, clients):
    root = d.screen().root
    for client in clients:
        end = time.monotonic() + 30
        while (window := find_window(d, f"hold-{client.name}")) is None:
            if client.proc.poll() is not None or time.monotonic() > end:
                raise Fail(f"{client.name}: no window")
            time.sleep(0.1)
        client.window, client.xid = window, window.id
    time.sleep(3)
    for client in clients:
        size = client.window.get_geometry()
        at = root.translate_coords(client.window, 0, 0)
        client.left, client.top = at.x, at.y
        client.width, client.height = size.width, size.height
        client.center = (client.left + size.width // 2, client.top + size.height // 2)
        print(f"{client.name}: window {client.xid:#x} pid {client.pid} {size.width}x{size.height} at {client.left},{client.top}", flush=True)
    for a in clients:
        for b in clients:
            x, y = a.center
            if a is not b and b.left - 20 <= x <= b.left + b.width + 20 and b.top - 40 <= y <= b.top + b.height + 20:
                raise Fail(f"{b.name} covers the centre of {a.name}")


def one(driver, client, cell):
    time.sleep(max(0.0, client.last + SPACING - time.monotonic()))
    before = len(client.events())
    args, done = driver.click(client)
    client.last = time.monotonic()
    cell["sent"] += 1
    cell["args"] = args
    route = done.get("route")
    cell["routes"].add(f"{route}/{(done.get('delivery') or {}).get('mode')}")
    if route != CLIENTS[client.name][1]:
        raise Fail(f"{driver.arm}/{client.name}: route {route}, want {CLIENTS[client.name][1]}: {json.dumps(done)[:800]}")
    end = client.last + RECEIPT
    while True:
        new = client.events()[before:]
        if any(e["e"] == "click" for e in new) or time.monotonic() > end:
            break
        time.sleep(0.005)
    clicks = sum(e["e"] == "click" for e in new)
    cell["counted"] += clicks
    if clicks > 1:
        raise Fail(f"{driver.arm}/{client.name}: one click sent, {clicks} counted")
    downs = [e["t"] for e in new if e["e"] == "down"]
    ups = [e["t"] for e in new if e["e"] == "up"]
    if len(downs) == len(ups) == 1:
        cell["holds"].append(ups[0] - downs[0])


def table(cells):
    print(f"{'client':8}{'arm':9}{'sent':>5}{'counted':>9}{'lost':>6}{'holds':>7}{'min':>8}{'median':>8}{'max':>8}  route/delivery")
    for (client, arm), c in cells.items():
        h = c["holds"]
        stats = [f"{v:.1f}" for v in (min(h), statistics.median(h), max(h))] if h else ["-"] * 3
        print(f"{client:8}{arm:9}{c['sent']:5}{c['counted']:9}{c['sent'] - c['counted']:6}{len(h):7}"
              f"{stats[0]:>8}{stats[1]:>8}{stats[2]:>8}  {','.join(sorted(c['routes']))}")


def verdict(cells, clients, count):
    for (client, arm), c in cells.items():
        want, h = ARMS[arm], c["holds"]
        if c["sent"] != count:
            raise Fail(f"{client}/{arm}: sent {c['sent']} of {count}")
        if len(h) < count / 2:
            raise Fail(f"void: {client}/{arm} saw only {len(h)} press and release pairs of {count}")
        if not want - EARLY <= statistics.median(h) <= want + LATE:
            raise Fail(f"void: {client}/{arm} median hold {statistics.median(h):.1f} ms does not follow {want} ms")
    for client in clients:
        lost = {arm: cells[client, arm]["sent"] - cells[client, arm]["counted"] for arm in ARMS}
        if lost["default"] and not lost["35"]:
            result = "28 ms loses clicks and 35 ms does not"
        elif lost["default"] or lost["35"]:
            result = "clicks lost at 28 or 35 ms, not explained by the hold alone"
        elif lost["2"]:
            result = "only 2 ms loses clicks; none lost at 28 or 35 ms"
        else:
            result = "no loss seen, the cell cannot show one"
        print(f"RESULT {client}: lost {lost}: {result}")


def main():
    options = argparse.ArgumentParser()
    options.add_argument("--driver", required=True)
    options.add_argument("--count", type=int, default=100)
    options = options.parse_args()
    root = pathlib.Path(tempfile.mkdtemp(prefix="hold-"))
    procs, cells = [], {}

    def spawn(name, command, **env):
        err = open(root / f"{name}.err", "w")
        proc = subprocess.Popen(command, env={**os.environ, "GDK_BACKEND": "x11", "QT_QPA_PLATFORM": "xcb", **env},
                                stdin=subprocess.DEVNULL, stdout=err, stderr=err)
        procs.append(proc)
        return proc

    try:
        spawn("openbox", ["openbox"])
        time.sleep(1)
        logs = {name: root / f"{name}.jsonl" for name in CLIENTS}
        port = serve_page(logs["chrome"])
        commands = {name: ["/usr/bin/python3", "-I", str(HERE / f"{name}_app.py"), str(logs[name])] for name in ("gtk", "qt", "x11")}
        commands["chrome"] = [
            "google-chrome", f"--user-data-dir={root / 'chrome'}", "--no-first-run", "--no-default-browser-check",
            "--disable-background-networking", "--disable-component-update", "--disable-sync", "--disable-gpu",
            "--password-store=basic", "--ozone-platform=x11", "--force-device-scale-factor=1",
            "--window-position=480,420", "--window-size=420,320", f"--app=http://127.0.0.1:{port}/",
        ]
        clients = [Client(name, logs[name], spawn(name, commands[name])) for name in CLIENTS]
        place(display.Display(), clients)
        drivers = []
        for arm in ARMS:
            drivers.append(Driver(options.driver, arm, root))
            procs.append(drivers[-1].proc)
        cells.update({(c.name, arm): {"sent": 0, "counted": 0, "holds": [], "routes": set(), "args": None} for c in clients for arm in ARMS})
        for n in range(options.count):
            order = drivers[n % 3:] + drivers[:n % 3]
            if n // 3 % 2:
                order.reverse()
            for driver in order:
                for client in clients:
                    one(driver, client, cells[client.name, driver.arm])
        time.sleep(RECEIPT)
        for client in clients:
            total = sum(e["e"] == "click" for e in client.events())
            counted = sum(cells[client.name, arm]["counted"] for arm in ARMS)
            sent = sum(cells[client.name, arm]["sent"] for arm in ARMS)
            if total != counted or total > sent:
                raise Fail(f"{client.name}: {total} clicks in its log, {counted} matched, {sent} sent")
        for client in clients:
            print(f"{client.name} args: {json.dumps(cells[client.name, 'default']['args'])}")
        table(cells)
        verdict(cells, [c.name for c in clients], options.count)
    except Fail as error:
        if cells:
            table(cells)
        print(f"FAIL: {error}")
        for path in sorted([*root.glob("*.err"), *root.glob("driver-*/stderr.txt")]):
            print(f"--- {path.name} {path.parent.name}\n{path.read_text(errors='replace')[-1500:]}")
        return 1
    finally:
        for proc in reversed(procs):
            proc.terminate()
        for proc in procs:
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())
