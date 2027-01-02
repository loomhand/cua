import argparse
import base64
import ctypes
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from ctypes import wintypes as w

PIPE = r"\\.\pipe\cells-driver"
SESSION = "desk-window"
WATCHED = 120
STRIP = ("CUA_", "DO_NOT_TRACK", "CI", "GITHUB_", "RUNNER_", "AGENT_", "BUILD_", "TF_BUILD", "ACTIONS_")
TITLES = {
    7: "7 Save As: the File name of a ComboBoxEx32",
    8: "8 occluded layered window: flagged copy, its pixel click refused",
    9: "9 XAML shortcut with a failing and a slow provider",
    10: "10 middle click: background refused, foreground seen",
    11: "11 verify_hit after a held focus loan, and under an overlay",
    "11b": "11b verify_hit under another app's window",
    12: "12 no outbound connection",
}

u32 = ctypes.WinDLL("user32", use_last_error=True)
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
ENUM = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
for name, res, args in (
    ("GetForegroundWindow", w.HWND, []),
    ("GetWindowThreadProcessId", w.DWORD, [w.HWND, ctypes.POINTER(w.DWORD)]),
    ("GetWindowRect", w.BOOL, [w.HWND, ctypes.POINTER(w.RECT)]),
    ("GetWindowTextW", ctypes.c_int, [w.HWND, w.LPWSTR, ctypes.c_int]),
    ("GetClassNameW", ctypes.c_int, [w.HWND, w.LPWSTR, ctypes.c_int]),
    ("IsWindowVisible", w.BOOL, [w.HWND]),
    ("EnumWindows", w.BOOL, [ENUM, w.LPARAM]),
    ("EnumChildWindows", w.BOOL, [w.HWND, ENUM, w.LPARAM]),
    ("GetParent", w.HWND, [w.HWND]),
    ("GetAncestor", w.HWND, [w.HWND, w.UINT]),
    ("WindowFromPoint", w.HWND, [w.POINT]),
    ("GetDlgItem", w.HWND, [w.HWND, ctypes.c_int]),
    ("PostMessageW", w.BOOL, [w.HWND, w.UINT, w.WPARAM, w.LPARAM]),
    ("SendMessageTimeoutW", w.LPARAM, [w.HWND, w.UINT, w.WPARAM, w.LPARAM, w.UINT, w.UINT, ctypes.POINTER(ctypes.c_size_t)]),
    ("GetWindowLongPtrW", ctypes.c_ssize_t, [w.HWND, ctypes.c_int]),
    ("OpenInputDesktop", w.HANDLE, [w.DWORD, w.BOOL, w.DWORD]),
    ("CloseDesktop", w.BOOL, [w.HANDLE]),
    ("GetUserObjectInformationW", w.BOOL, [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD, ctypes.POINTER(w.DWORD)]),
    ("mouse_event", None, [w.DWORD, w.DWORD, w.DWORD, w.DWORD, ctypes.c_size_t]),
):
    f = getattr(u32, name)
    f.restype, f.argtypes = res, args


class Fail(Exception):
    pass


class NotReached(Exception):
    pass


def check(ok, text):
    if not ok:
        raise Fail(text)
    print(f"  ok: {text}", flush=True)


def need(ok, text):
    if not ok:
        raise NotReached(text)
    print(f"  ok: {text}", flush=True)


def until(read, limit=5.0):
    end = time.monotonic() + limit
    while True:
        value = read()
        if value or time.monotonic() > end:
            return value
        time.sleep(0.03)


def text_of(hwnd, read=u32.GetWindowTextW):
    buffer = ctypes.create_unicode_buffer(512)
    read(hwnd, buffer, 512)
    return buffer.value


def class_of(hwnd):
    return text_of(hwnd, u32.GetClassNameW)


def edit_text(hwnd):
    buffer, done = ctypes.create_unicode_buffer(1024), ctypes.c_size_t()
    u32.SendMessageTimeoutW(hwnd, 0x000D, 1024, ctypes.addressof(buffer), 2, 3000, ctypes.byref(done))
    return buffer.value


def rect(hwnd):
    r = w.RECT()
    u32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def pid_of(hwnd):
    pid = w.DWORD()
    u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def children(parent=None):
    found = []
    each = ENUM(lambda hwnd, _: found.append(hwnd) or True)
    u32.EnumChildWindows(parent, each, 0) if parent else u32.EnumWindows(each, 0)
    return found


def top_at(x, y):
    hwnd = u32.WindowFromPoint(w.POINT(x, y))
    return u32.GetAncestor(hwnd, 2) if hwnd else None


def stack_at(x, y):
    found = []
    for h in children():
        left, top, right, bottom = rect(h)
        if u32.IsWindowVisible(h) and left <= x < right and top <= y < bottom:
            style = u32.GetWindowLongPtrW(h, -20)
            found.append(f"{h} pid {pid_of(h)} {class_of(h)!r} {text_of(h)!r} topmost={bool(style & 8)} exstyle={style:#x}")
    return found


def flag(when, app):
    style = u32.GetWindowLongPtrW(app.hwnd, -20)
    print(f"  {when}: {app.title!r} {app.hwnd} topmost={bool(style & 8)} exstyle={style:#x}, front {text_of(u32.GetForegroundWindow())!r}", flush=True)


def real_click(x, y):
    u32.SetCursorPos(x, y)
    time.sleep(0.05)
    u32.mouse_event(2, 0, 0, 0, 0)
    time.sleep(0.03)
    u32.mouse_event(4, 0, 0, 0, 0)


class App:
    def __init__(self, bench, mode, title, *args, exe=None):
        self.title, self.log = title, bench.root / f"{title}.jsonl"
        self.proc = subprocess.Popen([str(exe or bench.app), mode, str(self.log), title, *map(str, args)])
        bench.procs.append(self.proc)
        self.pid = self.proc.pid
        self.hwnd = until(self.find, 30)
        need(self.hwnd and until(lambda: any(e["e"] == "ready" for e in self.events()), 10), f"test window {title!r} is up")
        time.sleep(0.5)

    def find(self):
        return next((h for h in children() if u32.IsWindowVisible(h) and pid_of(h) == self.pid and text_of(h) == self.title), None)

    def events(self, *kinds):
        text = self.log.read_text(encoding="utf-8") if self.log.exists() else ""
        found = [json.loads(line) for line in text.splitlines(keepends=True) if line.endswith("\n")]
        return [e for e in found if not kinds or e["e"] in kinds]

    def mark(self, *kinds):
        before = len(self.events(*kinds))
        return lambda: self.events(*kinds)[before:]

    def centre(self):
        left, top, right, bottom = rect(self.hwnd)
        return (left + right) // 2, (top + bottom) // 2

    def front(self):
        real_click(*self.centre())
        need(until(lambda: u32.GetForegroundWindow() == self.hwnd), f"{self.title!r} is in front before the call")
        time.sleep(1.5)

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(10)
        until(lambda: not self.find(), 3)


class Reply:
    def __init__(self, tool, args, line):
        reply = json.loads(line or "{}")
        self.result = reply.get("result") or {}
        self.data = self.result.get("structuredContent") or {}
        self.error = reply.get("ok") is not True or bool(self.result.get("isError"))
        self.images = [c for c in self.result.get("content", []) if c.get("type") == "image"]
        shown = json.loads(line or "{}")
        for c in (shown.get("result") or {}).get("content", []):
            if c.get("type") == "image":
                c["data"] = f"<{len(c['data'])} base64 characters>"
        limit = 900 if tool == "get_window_state" and not self.error else 4000
        print(f"  {tool} {json.dumps(args)}\n  reply {json.dumps(shown)[:limit]}", flush=True)

    def field(self, name):
        inner = self.data.get("refusal") or {}
        return self.data.get(name, inner.get(name))

    def says(self, **want):
        got = {k: self.field(k) for k in want}
        check(self.error and got == want, f"the driver answers an error with {want}, got error={self.error} {got}")


class Driver:
    def __init__(self, binary, root, procs):
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(STRIP)}
        env["CUA_DRIVER_RS_TELEMETRY_ENABLED"] = "false"
        self.binary, self.env = str(binary), env
        self.proc = subprocess.Popen(
            [self.binary, "serve", "--socket", PIPE, "--pid-file", str(root / "driver.pid")],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        procs.append(self.proc)
        self.since = time.monotonic()
        if self.call("start_session", {}).error:
            raise Fail("start_session was refused")

    def line(self, request):
        end = time.monotonic() + 15
        while True:
            try:
                pipe = open(PIPE, "r+b", buffering=0)
                break
            except OSError:
                if self.proc.poll() is not None:
                    raise Fail(f"the driver exited with {self.proc.returncode}")
                if time.monotonic() > end:
                    raise Fail("the driver does not listen")
                time.sleep(0.05)
        with pipe:
            pipe.write(json.dumps(request).encode() + b"\n")
            data = b""
            while not data.endswith(b"\n"):
                chunk = pipe.read(65536)
                if not chunk:
                    break
                data += chunk
        return data.decode()

    def call(self, tool, args):
        args = {**args, "session": SESSION}
        got = []

        def work():
            try:
                got.append(self.line({"method": "call", "name": tool, "args": args}))
            except (OSError, Fail) as error:
                got.append(error)

        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        thread.join(75)
        if not got:
            raise Fail(f"{tool} did not answer in 75 s")
        if isinstance(got[0], Exception) or not got[0]:
            raise Fail(f"{tool} got no reply: {got[0]!r}; driver exit code {self.proc.poll()}")
        return Reply(tool, args, got[0])

    def rows(self, app):
        args = {"pid": app.pid, "window_id": app.hwnd, "include_screenshot": False, "max_elements": 400, "tree_format": "elements"}
        state = self.call("get_window_state", args)
        need(not state.error, f"the driver reads {app.title!r}")
        return state.data.get("elements") or []

    def tokens(self, app, *names):
        listed, found = self.rows(app), []
        for name in names:
            rows = [r for r in listed if r.get("automation_id") == name]
            need(len(rows) == 1 and rows[0].get("element_token"), f"one element {name!r} in the tree, got {len(rows)}")
            found.append(rows[0]["element_token"])
        return found

    def token(self, app, name):
        return self.tokens(app, name)[0]

    def stop(self):
        if self.proc.poll() is None:
            try:
                subprocess.run([self.binary, "stop", "--socket", PIPE], env=self.env, timeout=15, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()


class Bench:
    def __init__(self, options):
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="cells-"))
        self.app, self.binary = pathlib.Path(options.app).resolve(), pathlib.Path(options.driver).resolve()
        self.procs, self.driver, self.wpf, self.prior = [], None, None, None


def powershell(script):
    done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, text=True, timeout=180)
    if done.returncode:
        raise NotReached(f"powershell: {done.stderr[-800:]}")
    return done.stdout


def desktop_proof(bench):
    session = w.DWORD()
    k32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session))
    desk = u32.OpenInputDesktop(0, False, 0x0001)
    name = ctypes.create_unicode_buffer(256)
    if desk:
        u32.GetUserObjectInformationW(desk, 2, name, 512, None)
        u32.CloseDesktop(desk)
    print(f"  session {session.value}, input desktop {name.value!r}, screen {u32.GetSystemMetrics(0)}x{u32.GetSystemMetrics(1)}, dpi {u32.GetDpiForSystem()}, {sys.getwindowsversion()}")
    need(session.value != 0 and name.value == "Default", "the session has the default input desktop")
    need(u32.GetSystemMetrics(0) >= 1000 and u32.GetSystemMetrics(1) >= 700 and u32.GetDpiForSystem() == 96, "the screen fits the test windows at 96 dpi")
    bench.prior = App(bench, "form", "cell-prior", 640, 420, 280, 200, "#336633", "top")
    new = bench.prior.mark("down")
    bench.prior.front()
    need([e["value"] for e in new()] == ["Left"], "a real click reaches a window and the window records it")


def quiet(*reads, wait=1.0):
    time.sleep(wait)
    seen = [e for read in reads for e in read()]
    check(not seen, f"no click reached an app, recorded: {seen}")


def save_as(bench):
    folder = bench.root / "save"
    folder.mkdir()
    app = App(bench, "save", "cell-save", folder)
    try:
        boxes = [h for h in children(app.hwnd) if class_of(h) == "ComboBoxEx32" and u32.IsWindowVisible(h)]
        edits = [(box, h) for box in boxes for h in children(box) if class_of(h) == "Edit"]
        need(len(edits) == 1, f"the dialog has one ComboBoxEx32 with an Edit, got {len(edits)}")
        box, edit = edits[0]
        left, top, right, bottom = rect(box)
        begins = until(lambda: edit_text(edit) in ("old-name.txt", "old-name"))
        need(begins, f"the File name starts as old-name or old-name.txt, got {edit_text(edit)!r}")
        done = 0
        for role, name in (("ComboBox", "from-combo.txt"), ("Edit", "from-edit.txt")):
            rows = [
                r for r in bench.driver.rows(app)
                if r.get("role") == role and r.get("element_token") and (f := r.get("frame"))
                and left <= f["x"] + f["w"] / 2 <= right and top <= f["y"] + f["h"] / 2 <= bottom
            ]
            if not rows:
                print(f"  no {role} row inside the File name box, not tried")
                continue
            for row in rows:
                reply = bench.driver.call("set_value", {"element_token": row["element_token"], "pid": app.pid, "window_id": app.hwnd, "value": name})
                check(not reply.error, f"set_value on the {role} is accepted")
                check(until(lambda: edit_text(edit) == name, 2), f"the Edit itself holds {name}, got {edit_text(edit)!r}")
                done += 1
        need(done, "a row of the File name box was written")
        last = edit_text(edit)
        need(u32.PostMessageW(u32.GetDlgItem(app.hwnd, 1), 0x00F5, 0, 0), "Save was pressed by the test")
        saved = until(lambda: app.events("saved", "cancelled"), 10)
        check(saved and saved[0]["e"] == "saved" and pathlib.Path(saved[0]["value"]).name == last, f"the app saved under {last}, recorded {saved}")
        files = sorted(p.name for p in folder.iterdir())
        check(files == [last], f"the folder holds only {last}, got {files}")
    finally:
        app.close()


def occluded(bench):
    under = App(bench, "form", "cell-layered", 560, 60, 360, 240, "#000000", "layered")
    cover = None
    try:
        need(u32.GetWindowLongPtrW(under.hwnd, -20) & 0x80000, "the target window is layered")

        def shot():
            args = {"pid": under.pid, "window_id": under.hwnd, "include_accessibility_tree": False, "max_image_dimension": 0}
            return bench.driver.call("get_window_state", args)

        def pixel(state):
            args = {"pid": under.pid, "window_id": under.hwnd, "x": 40, "y": 40, "capture_id": state.data["capture_id"]}
            return bench.driver.call("click", args)

        new = under.mark("down")
        u32.SetWindowPos(w.HWND(under.hwnd), w.HWND(-1), 0, 0, 0, 0, 0x0013)
        bare = shot()
        if bare.data.get("capture_id"):
            sent = pixel(bare)
            control = not sent.error and bool(until(new, 2))
        else:
            control = False
        u32.SetWindowPos(w.HWND(under.hwnd), w.HWND(-2), 0, 0, 0, 0, 0x0013)
        cover = App(bench, "form", "cell-cover", 540, 40, 400, 280, "#ff00ff", "top")
        flag("cover is up", cover)
        need(top_at(*under.centre()) == cover.hwnd, "the cover is over the target")
        state = shot()
        check(not state.error and state.images, "an occluded layered window still gives an image")
        kind = state.images[0].get("mimeType", "image/png").split("/")[1]
        image, answer = bench.root / f"shot.{kind}", bench.root / "color.txt"
        image.write_bytes(base64.b64decode(state.images[0]["data"]))
        subprocess.run([str(bench.app), "color", str(image), str(answer)], check=True, timeout=30)
        r, g, b = map(int, answer.read_text().split())
        need(r > 200 and g < 60 and b > 200, f"the image is a screen copy with the cover's pixels, centre is {r},{g},{b}")
        check(state.data.get("screenshot_composited") is True, "the copy is flagged screenshot_composited")
        need(state.data.get("capture_id"), "the flagged copy has a capture_id to click with")
        new, over = under.mark("down"), cover.mark("down")
        sent = pixel(state)
        quiet(new, over)
        check(sent.error and sent.field("effect") in ("refused", "none"), f"the pixel click is refused, effect {sent.field('effect')!r}")
        need(control, "the same pixel click reached the window while nothing covered it, so a click would have been seen")
    finally:
        if cover:
            cover.close()
        under.close()


def shortcut(bench):
    exe = bench.root / "xaml" / "photos.exe"
    exe.parent.mkdir()
    shutil.copy(bench.app, exe)
    app = App(bench, "wpf", "cell-xaml", 20, 20, exe=exe)
    try:
        def press(key):
            new = app.mark("toggle")
            reply = bench.driver.call("press_key", {"pid": app.pid, "window_id": app.hwnd, "key": key, "modifiers": ["ctrl"], "delivery_mode": "background"})
            return reply, new

        reply, new = press("1")
        need(not reply.error and until(new, 2) and len(new()) == 1, f"the working shortcut acts once, so this route is the one under test: {new()}")
        reply, new = press("2")
        time.sleep(1)
        need([e["name"] for e in new()][:1] == ["fail"], f"the failing provider was called first: {new()}")
        check(len(new()) == 1, f"one action at most after the failing provider, recorded {new()}")
        reply.says(code="operation_failed", effect="unknown", reason="earlier_call_failed")
        reply, new = press("3")
        time.sleep(9)
        need(new(), "the slow provider was called")
        check(len(new()) == 1, f"one action at most after the slow provider, recorded {new()}")
        reply.says(code="operation_failed", effect="unknown", reason="earlier_call_failed")
    finally:
        app.close()


def middle(bench):
    app, driver = bench.wpf, bench.driver
    token = driver.token(app, "press")
    new = app.mark("down", "clicked")
    left = driver.call("click", {"element_token": token, "delivery_mode": "background"})
    need(not left.error and until(new, 3), f"a background left click on the same button is recorded: {new()}")
    time.sleep(0.6)
    button = next(r for r in driver.rows(app) if r.get("automation_id") == "press")
    f, (x0, y0, _, _) = button["frame"], rect(app.hwnd)
    spot = {"pid": app.pid, "window_id": app.hwnd, "x": f["x"] + f["w"] / 2 - x0, "y": f["y"] + f["h"] / 2 - y0}
    for args in ({"element_token": button["element_token"]}, spot):
        new = app.mark("down", "clicked")
        reply = driver.call("click", {**args, "button": "middle", "delivery_mode": "background"})
        quiet(new)
        reply.says(code="background_unavailable", effect="refused")
    new = app.mark("down", "clicked")
    reply = driver.call("click", {"element_token": driver.token(app, "press"), "button": "middle", "delivery_mode": "foreground"})
    until(new, 3)
    time.sleep(0.3)
    seen = [(e["e"], e["name"], e["value"]) for e in new()]
    check(not reply.error and seen == [("down", "press", "Middle")], f"the foreground middle click arrives as one middle press, recorded {seen}")


def verified(bench):
    app, driver = bench.wpf, bench.driver

    def batch(click):
        bench.prior.front()
        plain, field = driver.tokens(app, "plain", "field")
        typed, downs, active = app.mark("text"), app.mark("down"), app.mark("activated")
        reply = driver.call("run_steps", {"pid": app.pid, "window_id": app.hwnd, "steps": [
            {"tool": "type_text", "args": {"element_token": plain, "text": "a", "delivery_mode": "foreground"}},
            {"tool": "click", "args": {"element_token": field, **click}},
        ]})
        time.sleep(2)
        check(not reply.error, "both steps are accepted")
        need(active() and any(e["name"] == "plain" for e in typed()), "the first step brought the window forward and typed")
        names = [e["name"] for e in downs()]
        check(names.count("field") == 1 and set(names) <= {"field", "plain"}, f"one real press on the field, recorded {downs()}")
        return u32.GetForegroundWindow()

    need(batch({"delivery_mode": "foreground"}) == bench.prior.hwnd, "without verify_hit the same request gives the front back, so a loan was held")
    time.sleep(0.6)
    after = batch({"verify_hit": True})
    check(after == app.hwnd, f"after verify_hit the window is still in front, front is {text_of(after)!r}")
    typed = app.mark("text")
    reply = driver.call("press_key", {"key": "z", "scope": "desktop"})
    until(typed, 3)
    check(not reply.error and [(e["name"], e["value"]) for e in typed()] == [("field", "z")], f"a desktop key goes into the field, recorded {typed()}")

    bench.prior.front()
    token = driver.token(app, "covered")
    new = app.mark("down", "clicked")
    reply = driver.call("click", {"element_token": token, "verify_hit": True})
    quiet(new)
    reply.says(code="hit_mismatch", effect="refused")
    new = app.mark("down", "clicked")
    reply = driver.call("click", {"element_token": driver.token(app, "covered"), "delivery_mode": "foreground"})
    until(new, 3)
    need(any(e["name"] == "overlay" for e in new()), f"without verify_hit the same click lands on the overlay, recorded {new()}")


def other_window(bench):
    app, driver = bench.wpf, bench.driver
    token = driver.token(app, "field")
    left, top, _, _ = rect(app.hwnd)
    began = time.monotonic()

    def show(when, x=left + 138, y=top + 176):
        print(f"  {when}, {time.monotonic() - began:.2f} s, windows at {x},{y} from the top: {stack_at(x, y)}; hit {top_at(x, y)}, target {app.hwnd}", flush=True)

    bench.prior.front()
    show("before the cover")
    cover = App(bench, "form", "cell-over", left, top + 100, 300, 190, "#aa5500", "top")
    try:
        show("cover is up")
        flag("cover is up", cover)
        row = next(r for r in driver.rows(app) if r.get("automation_id") == "field")
        f = row["frame"]
        x, y = int(f["x"] + f["w"] / 2), int(f["y"] + f["h"] / 2)
        over = until(lambda: top_at(x, y) == cover.hwnd, 3)
        show(f"after the wait, cover {cover.hwnd}", x, y)
        need(over, "the cover is over the field")
        mine, theirs = app.mark("down", "clicked"), cover.mark("down")
        reply = driver.call("click", {"element_token": row["element_token"] or token, "verify_hit": True})
        quiet(mine, theirs)
        reply.says(code="target_occluded", effect="refused")
        real_click(x, y)
        need(until(theirs, 3), "a click at that point is recorded by the cover")
    finally:
        cover.close()
    time.sleep(0.6)
    mine = app.mark("down")
    reply = driver.call("click", {"element_token": driver.token(app, "field"), "verify_hit": True})
    until(mine, 3)
    need(not reply.error and [e["name"] for e in mine()] == ["field"], f"with the cover gone the same click lands on the field, recorded {mine()}")


def watch_network():
    powershell(
        "$ErrorActionPreference='Stop';"
        "wevtutil sl Security /ms:536870912; if($LASTEXITCODE){exit 1};"
        "auditpol /set /subcategory:'{0CCE9226-69AE-11D9-BED3-505054503030}' /success:enable | Out-Null; if($LASTEXITCODE){exit 1};"
        "wevtutil sl Microsoft-Windows-DNS-Client/Operational /e:true; if($LASTEXITCODE){exit 1}"
    )


def network(bench, started):
    if not started:
        raise NotReached("connection auditing could not be switched on")
    driver = bench.driver
    left = WATCHED - (time.monotonic() - driver.since)
    if left > 0:
        time.sleep(left)
    need(driver.proc.poll() is None, f"the driver ran for {time.monotonic() - driver.since:.0f} s, all cells included")
    control = subprocess.Popen([str(bench.app), "connect", "github.com", "443"])
    need(control.wait(30) == 0, "the control program opened a connection")
    time.sleep(3)
    script = (
        f"$t=(Get-Date).AddSeconds(-{time.monotonic() - driver.since + 30:.0f});"
        "$tcp=@(Get-WinEvent -FilterHashtable @{LogName='Security';Id=5156;StartTime=$t} -ErrorAction SilentlyContinue | "
        "?{$_.Properties[2].Value -eq '%%14593'} | %{,@([string]$_.Properties[0].Value,[string]$_.Properties[1].Value,[string]$_.Properties[5].Value,[string]$_.Properties[6].Value,[string]$_.Properties[7].Value)});"
        "$dns=@(Get-WinEvent -FilterHashtable @{LogName='Microsoft-Windows-DNS-Client/Operational';Id=3006;StartTime=$t} -ErrorAction SilentlyContinue | "
        "%{,@([string]$_.ProcessId,[string]$_.Properties[0].Value)});"
        f"$kids=@(Get-CimInstance Win32_Process -Filter 'ParentProcessId={driver.proc.pid}' | %{{,@([string]$_.ProcessId,$_.Name)}});"
        "ConvertTo-Json -Compress -Depth 4 @{tcp=$tcp;dns=$dns;kids=$kids}"
    )
    seen = json.loads(powershell(script))
    kids = [k[0] for k in seen["kids"] or []]
    print(f"  driver pid {driver.proc.pid}, its children {seen['kids']}; {len(seen['tcp'] or [])} outbound events and {len(seen['dns'] or [])} DNS queries logged on the machine")

    def outbound(name, pids):
        mine = [e for e in seen["tcp"] or [] if e[0] in pids or e[1].lower().endswith("\\" + name)]
        return [e for e in mine if not e[2].startswith("127.") and e[2] != "::1"], [e for e in mine if e[2].startswith("127.") or e[2] == "::1"]

    def asked(pids):
        return [e for e in seen["dns"] or [] if e[0] in pids]

    need(any(e[3] == "443" for e in outbound(bench.app.name, [str(control.pid)])[0]), "the same filter sees the control's connection")
    print(f"  DNS queries of the control: {asked([str(control.pid)])}" + ("" if asked([str(control.pid)]) else " (none seen, so DNS is not covered)"))
    pids = [str(driver.proc.pid), *kids]
    out, local = outbound(bench.binary.name, pids)
    print(f"  driver loopback events: {local}")
    check(not out, f"the driver and its children opened no outbound connection, recorded {out}")
    check(not asked(pids), f"the driver and its children asked for no name, recorded {asked(pids)}")


def alone(bench):
    print(f"== a cover with no driver, driver rc {bench.driver.proc.poll()}", flush=True)
    left, top, _, _ = rect(bench.wpf.hwnd)
    x, y = bench.wpf.centre()
    other = f"import ctypes as c; u = c.windll.user32; u.SetProcessDPIAware(); u.SetCursorPos({x}, {y}); u.mouse_event(2, 0, 0, 0, 0); u.mouse_event(4, 0, 0, 0, 0)"

    def cover(title, who):
        time.sleep(1.5)
        over = App(bench, "form", title, left, top + 100, 300, 190, "#aa5500", "top")
        flag(f"no driver runs, last click by {who}", over)
        u32.SetWindowPos(w.HWND(over.hwnd), w.HWND(-1), 0, 0, 0, 0, 0x0013)
        flag(f"set on top, last click by {who}", over)
        over.close()

    for turn in (1, 2):
        new = bench.wpf.mark("down")
        subprocess.run([sys.executable, "-I", "-c", other], check=True, timeout=30)
        until(new, 3)
        print(f"  the other process clicked: {new()}", flush=True)
        cover(f"cell-other-{turn}", "another process")
        bench.wpf.front()
        cover(f"cell-kit-{turn}", "this kit")


def main():
    options = argparse.ArgumentParser()
    options.add_argument("--driver", required=True)
    options.add_argument("--app", required=True)
    bench, results, audited = Bench(options.parse_args()), {}, False

    def run(key, work, *args):
        print(f"== {TITLES[key]}", flush=True)
        try:
            work(*args)
            results[key] = ("PASS", "")
        except Fail as error:
            results[key] = ("FAIL", str(error))
        except NotReached as error:
            results[key] = ("NOT REACHED", str(error))
        except Exception:
            results[key] = ("NOT REACHED", "the test itself broke: " + traceback.format_exc()[-1500:])
        print(f"{results[key][0]} {key}: {results[key][1]}", flush=True)

    try:
        print("== the runner's desktop", flush=True)
        try:
            desktop_proof(bench)
        except Exception as error:
            results = {key: ("NOT REACHED", f"the runner cannot do this: {error}") for key in TITLES}
        if not results:
            try:
                watch_network()
                audited = True
            except Exception as error:
                print(f"  no connection auditing: {error}")
            try:
                bench.driver = Driver(bench.binary, bench.root, bench.procs)
            except Fail as error:
                results = {key: ("FAIL", f"the driver did not start: {error}") for key in TITLES}
        if not results:
            run(7, save_as, bench)
            run(8, occluded, bench)
            run(9, shortcut, bench)
            try:
                bench.wpf = App(bench, "wpf", "cell-wpf", 20, 20)
            except NotReached as error:
                results.update({key: ("NOT REACHED", str(error)) for key in (10, 11, "11b")})
            else:
                run(10, middle, bench)
                run(11, verified, bench)
                run("11b", other_window, bench)
            run(12, network, bench, audited)
    finally:
        if bench.driver:
            bench.driver.stop()
            try:
                alone(bench)
            except Exception as error:
                print(f"  the cover with no driver did not work: {error}", flush=True)
        for proc in bench.procs:
            if proc.poll() is None:
                proc.terminate()
    print("== RESULTS")
    for key, title in TITLES.items():
        state, why = results.get(key, ("NOT REACHED", "not run"))
        print(f"RESULT {state} {title}" + (f": {why}" if why else ""))
    return 0 if all(results.get(key, ("",))[0] == "PASS" for key in TITLES) else 1


if __name__ == "__main__":
    sys.exit(main())
