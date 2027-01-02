import argparse
import json
import os
import pathlib
import re
import shlex
import socket
import subprocess
import sys
import tempfile
import time
import traceback

HERE = pathlib.Path(__file__).resolve().parent
KEPT = {"HOME", "USER", "LOGNAME", "SHELL", "PATH", "TMPDIR", "LANG", "TZ", "__CF_USER_TEXT_ENCODING", "SSH_AUTH_SOCK"}
SESSION = "desk-window"
TEXTEDIT = "com.apple.TextEdit"
DOWN, UP, KEY_DOWN, KEY_UP, WHEEL = 1, 2, 10, 11, 22
MOUSE = {1, 2, 3, 4, 25, 26}
CURRENT = 5.0
AT_ONCE = 5.0
WATCHED = 60.0
LOCK_NOTE = "The screen is locked: this went to the app's key window as it was before the lock."
TERMINAL_NOTE = "A terminal shows what it was sent; read the screen for its answer."


class NotReached(Exception):
    pass


class Wrong(Exception):
    pass


def until(seconds, read):
    end = time.monotonic() + seconds
    while not (value := read()) and time.monotonic() < end:
        time.sleep(0.05)
    return value


class Kit:
    def __init__(self, options):
        self.bin = pathlib.Path(options.bin)
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="c-", dir=options.work))
        self.procs, self.results, self.drivers = [], {}, []

    def spawn(self, command, out, **more):
        proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=open(out, "w"), stderr=subprocess.STDOUT, **more)
        self.procs.append(proc)
        return proc

    def tool(self, *args):
        done = subprocess.run([self.bin / "tool", *args], capture_output=True, text=True, timeout=30)
        try:
            return json.loads(done.stdout)
        except ValueError:
            return {"error": f"rc {done.returncode}: {done.stdout}{done.stderr}"}

    def frontmost(self):
        return self.tool("frontmost").get("pid")

    def order(self):
        return [(w["pid"], w["id"]) for w in self.tool("windows").get("windows", []) if w["layer"] == 0 and w["pid"] not in self.drivers]

    def cell(self, name, body, *args):
        print(f"\n===== {name}", flush=True)
        try:
            verdict, why = "PASS", body(*args)
        except NotReached as error:
            verdict, why = "NOT REACHED", str(error)
        except Wrong as error:
            verdict, why = "FAIL", str(error)
        except Exception:
            verdict, why = "NOT REACHED", "the kit failed: " + traceback.format_exc()
        self.results[name] = (verdict, why)
        print(f"----- {verdict} {name}: {why}", flush=True)

    def close(self):
        for proc in reversed(self.procs):
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(5)
                except subprocess.TimeoutExpired:
                    proc.kill()


class Driver:
    def __init__(self, kit, arm):
        self.kit, self.arm = kit, arm
        home = kit.root / f"{arm}{len(kit.drivers)}"
        home.mkdir()
        self.socket, self.out = str(home / "d.sock"), home / "out.txt"
        env = {k: v for k, v in os.environ.items() if k in KEPT or k.startswith("LC_")}
        env.update(
            CUA_DRIVER_RS_TELEMETRY_ENABLED="false",
            CUA_DRIVER_ALLOW_CAPTURE_CONSENT_ALERT="1",
            CUA_DRIVER_EMBEDDED="1",
        )
        self.proc = kit.spawn([kit.bin / arm / "cua-driver", "serve", "--socket", self.socket, "--pid-file", home / "d.pid"], self.out, env=env)
        kit.drivers.append(self.proc.pid)
        if not until(20, self.listens):
            raise NotReached(f"the {arm} driver did not listen: {self.out.read_text()[-2000:]}")
        self.call("start_session", {"session": SESSION}, quiet=True)

    def listens(self):
        try:
            with socket.socket(socket.AF_UNIX) as s:
                s.connect(self.socket)
            return True
        except OSError:
            return False

    def call(self, name, args, quiet=False):
        args = {**args, "session": SESSION}
        begun = time.monotonic()
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(60)
            s.connect(self.socket)
            s.sendall(json.dumps({"method": "call", "name": name, "args": args}).encode() + b"\n")
            line = s.makefile("rb").readline().decode()
        took = time.monotonic() - begun
        if not quiet:
            print(f"[{self.arm}] {name} {json.dumps(args)}\n  {took:.2f} s {line.strip()[:4000]}", flush=True)
        reply = json.loads(line or "{}")
        result = reply.get("result") or {}
        fields = result.get("structuredContent") or {}
        return {
            "ok": reply.get("ok") is True and not result.get("isError"),
            "fields": fields,
            "text": "\n".join(c.get("text") or "" for c in result.get("content") or []) or str(reply.get("error")),
            "took": took,
        }

    def need(self, name, args, quiet=False):
        done = self.call(name, args, quiet)
        if not done["ok"]:
            raise NotReached(f"set-up {name} did not work: {done['text'][:600]}")
        return done

    def element(self, pid, window, role, word=""):
        state = self.need("get_window_state", {"pid": pid, "window_id": window, "include_screenshot": False, "max_elements": 400, "tree_format": "elements"}, quiet=True)
        listed = state["fields"].get("elements") or []
        for element in listed:
            if element.get("role") == role and word in json.dumps(element) and element.get("element_token"):
                return element
        raise NotReached(f"no {role} {word!r} in window {window}: {json.dumps(listed)[:1500]}")

    def front(self, target):
        self.need("bring_to_front", {"pid": target.pid, "window_id": target.window}, quiet=True)
        if not until(3, lambda: self.kit.order()[:1] == [(target.pid, target.window)]):
            raise NotReached(f"window {target.window} did not come to the front: {self.kit.order()}")

    def children(self):
        table = subprocess.run(["/bin/ps", "-axo", "pid=,ppid=,command="], capture_output=True, text=True, timeout=10).stdout
        rows = [line.split(None, 2) for line in table.splitlines()]
        family = {str(self.proc.pid)}
        while more := {r[0] for r in rows if r[1] in family} - family:
            family |= more
        print(f"  processes of the {self.arm} driver {self.proc.pid}: {[r for r in rows if r[0] in family]}", flush=True)

    def stop(self):
        self.children()
        self.proc.terminate()
        self.proc.wait(10)


class App:
    def __init__(self, kit, title, left, top, kind="plain"):
        self.log = kit.root / f"{title}.jsonl"
        self.proc = kit.spawn([kit.bin / "CellApp.app/Contents/MacOS/CellApp", title, self.log, str(left), str(top), kind], kit.root / f"{title}.out")
        self.pid = self.proc.pid
        ready = until(15, lambda: [e for e in self.entries() if e["e"] == "ready"])
        if not ready:
            raise NotReached(f"app {title} did not start: {(kit.root / f'{title}.out').read_text()[-800:]}")
        self.window = ready[0]["win"]
        self.left, self.top = left, top

    def entries(self, since=0):
        text = self.log.read_text() if self.log.exists() else ""
        return [json.loads(line) for line in text.splitlines(keepends=True) if line.endswith("\n")][since:]

    def mark(self):
        return len(self.entries())

    def last(self, kind, field="on"):
        seen = [e[field] for e in self.entries() if e["e"] == kind]
        return seen[-1] if seen else None


def events(app, since, types):
    return [e for e in app.entries(since) if e["e"] == "event" and e["type"] in types]


def behind(driver, scene):
    app = scene["plain"]
    driver.front(scene["front"])
    if app.last("active"):
        driver.front(app)
        driver.front(scene["front"])
        if not until(3, lambda: not app.last("active")):
            raise NotReached("the target app is still active")


def timed(driver, scene, tool, args, types, want):
    app = scene["plain"]
    behind(driver, scene)
    since = app.mark()
    done = driver.call(tool, args)
    until(2, lambda: len(events(app, since, types)) >= want)
    time.sleep(0.3)
    seen = events(app, since, types)
    print(f"  the app recorded: {json.dumps(app.entries(since))}", flush=True)
    return done, seen


def current(seen):
    return bool(seen) and all(abs(e["now"] - e["t"]) < CURRENT for e in seen)


def judge_times(what, runs):
    (tip, new), (_, old) = runs["tip"], runs["control"]
    if not old or current(old):
        raise NotReached(f"void: the control driver without the patch shows no stale {what} time: {old}")
    if not tip["ok"]:
        raise Wrong(f"the tip driver refused the {what}: {tip['text'][:400]}")
    if not new:
        raise Wrong(f"the app got no {what} event from the tip driver, and {len(old)} from the control")
    if not current(new):
        raise Wrong(f"a {what} event is not current: {new}")


def times(what, runs):
    judge_times(what, runs)
    return f"every {what} event carried the uptime of its send; the control driver's did not"


def scale_of(driver, app):
    state = driver.need("get_window_state", {"pid": app.pid, "window_id": app.window, "include_screenshot": True, "max_elements": 1}, quiet=True)
    width = state["fields"].get("screenshot_width")
    print(f"  read: {json.dumps({k: v for k, v in state['fields'].items() if k != 'elements'})[:1500]}")
    if not width:
        raise NotReached("the runner cannot do this: the driver got no screenshot of the window, and a pixel aim needs one read first")
    return width / 360


def shape(app, run):
    seen = [(e["type"], e["win"], round(e["x"]), round(e["y"])) for e in run["entries"] if e["e"] == "event"]
    return {"events": seen, "pad": [e["what"] for e in run["entries"] if e["e"] == "pad"],
            "activated": any(e["e"] == "active" and e["on"] for e in run["entries"]), "order_kept": run["before"] == run["after"]}


def bare_click(driver, scene):
    app = scene["plain"]
    behind(driver, scene)
    scale = scale_of(driver, app)
    since, before, was = app.mark(), driver.kit.order(), driver.kit.frontmost()
    frame = next(w["bounds"] for w in driver.kit.tool("windows")["windows"] if w["id"] == app.window)
    x, y = frame["X"] + 270, frame["Y"] + frame["Height"] - 135
    done = driver.call("click", {"pid": app.pid, "x": x * scale, "y": y * scale})
    until(2, lambda: len(events(app, since, MOUSE)) >= 2)
    time.sleep(0.5)
    run = {"done": done, "entries": app.entries(since), "before": before, "after": driver.kit.order(), "was": was, "front": driver.kit.frontmost()}
    print(f"  aimed at screen {x},{y}; the app recorded: {json.dumps(run['entries'])}\n  order {run['before'][:6]} -> {run['after'][:6]}; frontmost process {was} -> {run['front']}", flush=True)
    return run


def windowless(scene, runs):
    tip, control = runs["tip"], runs["control"]
    took = {arm: [e for e in run["entries"] if e["e"] == "event" and e["type"] in MOUSE] for arm, run in runs.items()}
    new, old = shape(scene["plain"], tip), shape(scene["plain"], control)
    both = f"tip {new}, control {old}"
    if not control["done"]["ok"] or not took["control"]:
        raise NotReached(f"the control click did not reach the app, so there is nothing to compare: {both}; {control['done']['text'][:400]}")
    if current(took["control"]):
        raise NotReached(f"void: the control driver's click has a current time: {took['control']}")
    if not tip["done"]["ok"]:
        raise Wrong(f"only the tip driver refused the click: {tip['done']['text'][:400]}")
    if not current(took["tip"]):
        raise Wrong(f"the click's time is not current: {took['tip']}")
    if new != old:
        raise Wrong(f"the click reached the app in another way: {both}")
    if tip["was"] != scene["front"].pid:
        raise NotReached(f"process {tip['was']} was in front before the click, want {scene['front'].pid}")
    if tip["front"] != tip["was"] or not new["order_kept"]:
        raise Wrong(f"the click raised the app or changed the process in front, {tip['was']} -> {tip['front']}: {both}")
    return f"same events, view, order and activation with and without the time: {new}"


def hit(driver, app):
    field = driver.element(app.pid, app.window, "AXTextField")
    return {"pid": app.pid, "window_id": app.window, "element_token": field["element_token"], "verify_hit": True}


def stays(driver, scene):
    app = scene["plain"]

    step = {"tool": "press_key", "args": {"key": "f5", "delivery_mode": "foreground"}}
    batch = {"pid": app.pid, "window_id": app.window}
    behind(driver, scene)
    since = app.mark()
    alone = driver.call("run_steps", {**batch, "steps": [step]})
    if not alone["ok"] or not any(e["e"] == "active" and e["on"] for e in app.entries(since)):
        raise NotReached(f"the first step alone did not borrow the front: {alone['text'][:400]} {app.entries(since)}")
    if not until(3, lambda: not app.last("active")):
        raise NotReached("void: the window also stays in front after the first step alone")
    behind(driver, scene)
    since = app.mark()
    both = driver.call("run_steps", {**batch, "steps": [step, {"tool": "click", "args": hit(driver, app)}]})
    time.sleep(1.5)
    seen, order = app.entries(since), driver.kit.order()
    print(f"  the app recorded: {json.dumps(seen)}\n  order {order[:6]}", flush=True)
    if not both["ok"]:
        raise Wrong(f"the request failed: {both['text'][:600]}")
    if not events(app, since, {KEY_DOWN}):
        raise Wrong("the first step's key did not arrive")
    if not events(app, since, {DOWN}):
        raise Wrong("the verify_hit click sent no real press")
    if not app.last("active") or not app.last("key") or order[:1] != [(app.pid, app.window)]:
        raise Wrong("the window is not in front after the request ended")
    since = app.mark()
    key = driver.call("press_key", {"key": "b", "scope": "desktop", "delivery_mode": "foreground"})
    until(2, lambda: any(e["e"] == "text" for e in app.entries(since)))
    text = [e["value"] for e in app.entries(since) if e["e"] == "text"]
    print(f"  the field read: {text}", flush=True)
    if not key["ok"] or not text or "b" not in text[-1]:
        raise Wrong(f"the desktop key did not land in the field: {text} {key['text'][:400]}")
    return f"first step alone gave the front back; with verify_hit the window stayed in front and the field took {text[-1]!r}"


def refused(driver, scene, app, code, others=()):
    args = hit(driver, app)
    driver.front(scene["front"])
    marks = [(a, a.mark()) for a in (app, *others)]
    done = driver.call("click", args)
    time.sleep(1)
    got = [e for a, since in marks for e in a.entries(since)]
    print(f"  the apps recorded: {json.dumps(got)}", flush=True)
    pressed = [e for e in got if e["e"] == "button" or e["e"] == "event" and e["type"] in MOUSE]
    if pressed:
        raise Wrong(f"a click was sent: {pressed}")
    if done["ok"] or done["fields"].get("code") != code:
        raise Wrong(f"want {code}, got {done['fields'].get('code')}: {done['text'][:400]}")
    if done["fields"].get("effect") != "refused":
        raise Wrong(f"effect is {done['fields'].get('effect')}, want refused")
    return f"{code}, and no app saw a mouse button"


def covered(kit, driver, scene):
    target = scene["covered"]
    cover = App(kit, "cover", target.left - 10, target.top - 10, "cover")
    try:
        time.sleep(0.5)
        return refused(driver, scene, target, "target_occluded", [cover])
    finally:
        cover.proc.terminate()


def consent(kit, driver, scene):
    path = kit.root / "consent.txt"
    path.write_text("before\n")
    path = path.resolve()
    subprocess.run(["/usr/bin/open", "-a", "TextEdit", path], check=True, timeout=30)

    def opened():
        listed = driver.call("list_windows", {"app": "TextEdit", "on_screen_only": True}, quiet=True)["fields"].get("windows") or []
        return [w for w in listed if "consent" in str(w.get("title"))]

    found = until(20, opened)
    if not found:
        raise NotReached("TextEdit showed no window for the file")
    pid, window = found[0]["pid"], found[0]["window_id"]
    state = kit.tool("permissions", TEXTEDIT)["automation"][TEXTEDIT]
    print(f"  automation status for TextEdit: {state} (-1744 is not asked yet, 0 granted, -1743 denied)", flush=True)
    if state != -1744:
        raise NotReached(f"the runner cannot do this: macOS has already decided, status {state}")
    driver.front(scene["front"])
    area = driver.element(pid, window, "AXTextArea")
    driver.need("type_text", {"pid": pid, "window_id": window, "element_token": area["element_token"], "text": "EDIT", "literal": True})
    shown = json.dumps(driver.element(pid, window, "AXTextArea"))
    if "EDIT" not in shown:
        raise NotReached(f"the edit is not in the document: {shown[:500]}")
    if "EDIT" in path.read_text():
        raise NotReached("void: TextEdit wrote the edit to the file before the Save")
    for turn in ("first", "second"):
        done = driver.call("invoke_menu", {"pid": pid, "window_id": window, "path": ["File", "Save"]})
        time.sleep(0.3)
        on_disk, fields = path.read_text(), done["fields"]
        print(f"  file after the {turn} call: {on_disk!r}; automation status {kit.tool('permissions', TEXTEDIT)['automation']}", flush=True)
        if done["ok"] and "scripting interface" not in done["text"]:
            raise NotReached("void: TextEdit's Save item took the press in the background, so no script was needed")
        if done["ok"] or fields.get("reason") != "automation_consent_pending" or fields.get("effect") != "refused":
            raise Wrong(f"{turn} call: reason {fields.get('reason')}, effect {fields.get('effect')}: {done['text'][:600]}")
        if done["took"] > AT_ONCE:
            raise Wrong(f"{turn} call held for {done['took']:.1f} s")
        if "EDIT" in on_disk:
            raise Wrong(f"the file was written during the {turn} refused Save")
    return "both calls refused at once with automation_consent_pending, and the file is unchanged"


class Capture:
    def __init__(self, kit):
        self.kit, self.out = kit, kit.root / "packets.txt"
        self.begun = time.monotonic()
        self.proc = subprocess.Popen(
            ["sudo", "-n", "/usr/sbin/tcpdump", "-i", "pktap,all", "-k", "INPD", "-n", "-l", "-q"],
            stdin=subprocess.DEVNULL, stdout=open(self.out, "w"), stderr=open(kit.root / "tcpdump.err", "w"),
            start_new_session=True,
        )
        time.sleep(2)

    def of(self, name):
        owner = re.compile(rf"\be?proc {re.escape(name)}:")
        lines = [line for line in self.out.read_text(errors="replace").splitlines() if owner.search(line)]
        return [line for line in lines if not re.search(r"\(lo\d+\b", line)]

    def stop(self):
        if self.proc.poll() is None:
            subprocess.run(["sudo", "-n", "/bin/kill", str(self.proc.pid)], timeout=10)
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                print(f"  the capture, pid {self.proc.pid}, did not end in 10 s", flush=True)


def quiet(kit, capture, driver):
    driver.children()
    time.sleep(max(0.0, WATCHED - (time.monotonic() - capture.begun)))
    kit_copy = subprocess.run([kit.bin / "cells-net", "connect"], capture_output=True, text=True, timeout=60)
    time.sleep(2)
    capture.stop()
    control, seen = capture.of("cells-net"), capture.of("cua-driver")
    err = (kit.root / "tcpdump.err").read_text()
    print(f"  processes with packets: {sorted(set(re.findall(r'proc ([^:]+):', capture.out.read_text(errors='replace'))))}", flush=True)
    print(f"  control {kit_copy.stdout.strip()}; its packets: {control[:5]}\n  tcpdump: {err[-600:]}", flush=True)
    if not control:
        sample = capture.out.read_text(errors="replace").splitlines()[:5]
        raise NotReached(f"the runner cannot do this: the capture did not see the control connection; sample {sample}")
    if seen:
        raise Wrong(f"{len(seen)} packets of cua-driver left the loopback: {seen[:10]}")
    return f"no packet outside loopback from cua-driver (pids {kit.drivers}) in {time.monotonic() - capture.begun:.0f} s; the control made {len(control)}"


def permissions(kit, driver):
    print("\n===== permissions, read only", flush=True)
    print(f"  same parent as the driver: {json.dumps(kit.tool('permissions', TEXTEDIT, 'com.apple.finder', 'com.apple.Terminal'))}")
    for base in ("/Library", str(pathlib.Path.home() / "Library")):
        query = "select service, client, auth_value from access where service in ('kTCCServiceAccessibility','kTCCServiceScreenCapture','kTCCServiceAppleEvents')"
        read = subprocess.run(["sudo", "-n", "/usr/bin/sqlite3", "-readonly", f"{base}/Application Support/com.apple.TCC/TCC.db", query], capture_output=True, text=True, timeout=20)
        print(f"  {base}: rc {read.returncode}\n{read.stdout}{read.stderr}")
    return driver.call("check_permissions", {})["fields"]


def missing(grants, *names):
    absent = [name for name in names if grants.get(name) is not True]
    if absent:
        raise NotReached(f"the runner cannot do this: the driver has no {', '.join(absent)}: {json.dumps(grants)[:600]}")


def gated(grants, names, body):
    def run(*args):
        missing(grants, *names)
        return body(*args)
    return run


def desktop(kit):
    capture = Capture(kit)
    try:
        tip = Driver(kit, "tip")
        grants = permissions(kit, tip)
        ax, shot = ("accessibility",), ("accessibility", "screen_recording")
        scene = {
            "plain": App(kit, "plain", 40, 60), "overlay": App(kit, "overlay", 440, 60, "overlay"),
            "front": App(kit, "front", 40, 360), "covered": App(kit, "covered", 440, 360),
        }
        runs = {"key": {}, "wheel": {}, "click": {}}

        def key(driver):
            app = scene["plain"]
            args = {"pid": app.pid, "window_id": app.window, "key": "a"}
            runs["key"][driver.arm] = timed(driver, scene, "press_key", args, {KEY_DOWN, KEY_UP}, 2)

        def wheel(driver):
            app = scene["plain"]
            button = driver.element(app.pid, app.window, "AXButton", "step")
            args = {"pid": app.pid, "window_id": app.window, "element_token": button["element_token"], "direction": "down", "amount": 3}
            runs["wheel"][driver.arm] = timed(driver, scene, "scroll", args, {WHEEL}, 1)

        def click(driver):
            runs["click"][driver.arm] = bare_click(driver, scene)

        kit.cell("5 verify_hit keeps the window in front", gated(grants, ax, stays), tip, scene)
        kit.cell("6 verify_hit under an overlay", gated(grants, ax, refused), tip, scene, scene["overlay"], "hit_mismatch")
        kit.cell("6b verify_hit under another app's window", gated(grants, ax, covered), kit, tip, scene)

        failed = {}

        def arm(driver):
            for name, body in (("key", key), ("wheel", wheel), ("click", click)):
                if grants.get("accessibility") is True and name not in failed:
                    try:
                        print(f"\n===== {name}, {driver.arm} driver", flush=True)
                        body(driver)
                    except Exception as error:
                        failed[name] = error

        arm(tip)
        for what, args in (("display data", {"metadata_only": "display"}), ("desktop read without an image", {"max_image_dimension": 0})):
            reads = [tip.call("get_desktop_state", args, quiet=True) for _ in range(10)]
            print(f"\nTIME {what}: {[round(1000 * r['took'], 1) for r in reads]} ms, all ok {all(r['ok'] for r in reads)}", flush=True)
        tip.stop()
        control = Driver(kit, "control")
        arm(control)
        control.stop()

        def verdict(name, body):
            def run(*args):
                if failed.get(name):
                    raise failed[name]
                return body(*args)
            return run

        kit.cell("2 key times", gated(grants, ax, verdict("key", times)), "key", runs["key"])
        kit.cell("2b wheel times", gated(grants, ax, verdict("wheel", times)), "wheel", runs["wheel"])
        kit.cell("3 click without a window (mandatory)", gated(grants, shot, verdict("click", windowless)), scene, runs["click"])
        last = Driver(kit, "tip")
        kit.cell("1 Automation consent not asked yet", gated(grants, ax, consent), kit, last, scene)
        kit.cell("12 no outbound connection", quiet, kit, capture, last)
    finally:
        capture.stop()


def lock(kit, driver):
    log = kit.root / "typed.bin"
    script = kit.root / "reader.command"
    script.write_text(f"#!/bin/bash\nexec /usr/bin/python3 -I {shlex.quote(str(HERE / 'reader.py'))} {shlex.quote(str(log))}\n")
    script.chmod(0o755)
    subprocess.run(["/usr/bin/open", "-a", "Terminal", script], check=True, timeout=30)
    if not until(30, lambda: log.exists() and log.read_bytes()):
        raise NotReached("the reader did not start in Terminal")
    listed = driver.call("list_windows", {"app": "Terminal", "on_screen_only": True})["fields"].get("windows") or []
    plain = [w for w in listed if not w.get("layer")]
    if len(plain) != 1:
        raise NotReached(f"Terminal has {len(plain)} windows on the screen, and locked_input needs exactly one")
    target = {"pid": plain[0]["pid"], "window_id": plain[0]["window_id"]}
    driver.need("bring_to_front", target)
    open_screen = driver.need("type_text", {**target, "text": "open", "literal": True})
    if not until(3, lambda: log.read_bytes().endswith(b"open")):
        raise NotReached(f"void: text typed before the lock did not arrive: {log.read_bytes()!r}")
    if TERMINAL_NOTE not in open_screen["text"] or LOCK_NOTE in open_screen["text"]:
        raise NotReached(f"void: the reply before the lock is not as expected: {open_screen['text'][:600]}")
    print(f"  lock: {kit.tool('lock')}", flush=True)
    if not until(15, lambda: kit.tool("permissions").get("screen_locked")):
        raise NotReached("the runner cannot do this: the screen did not lock")
    time.sleep(1)
    done = driver.call("type_text", {**target, "text": "locked", "literal": True, "locked_input": True})
    until(3, lambda: log.read_bytes().endswith(b"locked"))
    got, still = log.read_bytes(), kit.tool("permissions").get("screen_locked")
    print(f"  the terminal read {got!r}; still locked: {still}", flush=True)
    if not still:
        raise NotReached("the screen was not locked for the whole call")
    if not done["ok"]:
        raise Wrong(f"the locked send was refused: {done['text'][:600]}")
    if got != b"^openlocked":
        raise Wrong(f"the terminal read {got!r}")
    absent = [note for note in (LOCK_NOTE, TERMINAL_NOTE) if note not in done["text"]]
    if absent:
        raise Wrong(f"the reply does not say {absent}: {done['text'][:600]}")
    return "the text arrived under the lock, and the reply names the lock and the terminal"


def main():
    options = argparse.ArgumentParser()
    options.add_argument("job", choices=["desktop", "locked"])
    options.add_argument("--bin", required=True)
    options.add_argument("--work", required=True)
    options = options.parse_args()
    kit = Kit(options)
    planned = ["5 ", "6 ", "6b", "2 ", "2b", "3 ", "1 ", "12"] if options.job == "desktop" else ["4 "]
    try:
        if options.job == "desktop":
            desktop(kit)
        else:
            driver = Driver(kit, "tip")
            grants = permissions(kit, driver)
            kit.cell("4 typing into a terminal under the screen lock", gated(grants, ("accessibility",), lock), kit, driver)
    except Exception:
        print(f"the kit stopped: {traceback.format_exc()}", flush=True)
    finally:
        kit.close()
        for path in sorted(kit.root.glob("*/out.txt")):
            print(f"--- driver output {path.parent.name}\n{path.read_text(errors='replace')[-2500:]}")
    print("\n===== RESULTS")
    for start in planned:
        name = next((n for n in kit.results if n.startswith(start)), None)
        verdict, why = kit.results.get(name, ("NOT REACHED", "the kit stopped before it"))
        kit.results.setdefault(name or start, (verdict, why))
        print(f"RESULT {verdict:12} {name or start}: {why.splitlines()[0][:400]}")
        if verdict != "PASS":
            print(f"::warning::{verdict} {name or start}")
    spared = ("1 ", "4 ")
    return int(any(v[0] == "FAIL" or v[0] != "PASS" and not n.startswith(spared) for n, v in kit.results.items()))


if __name__ == "__main__":
    sys.exit(main())
