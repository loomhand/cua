import argparse
import collections
import os
import pathlib
import re
import statistics
import sys
import threading
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import run
from run import ALL, GONE, RECEIPT, Desk, NotReached, Shared, Stop, Void, lines, until

ARMS = ("old", "shipped", "released", "new", "new+early", "keep")
OPEN, JUDGED, CHAIN = ("new", "new+early"), ("new", "new+early", "keep"), 5
CALLS, ROUNDS, FEW = 10, 3, ("shipped",)
KEY_A, KEY_B, USER_KEYS = 30, 48, 20
PHRASE = "The quick 42 foxes jump over it, now? "
SHORT, LONG = (PHRASE * 6)[:20], (PHRASE * 6)[:200]
POINT = {"text at a point": ("type_text", PHRASE.strip()), "key at a point": ("press_key", "z")}
FORM, FORM_LENGTHS = PHRASE[4:], (5, 6, 7, 8, 9, 10)
TEXTS = ("form text", "long text")
KINDS = ("key", "key no token", "key chain", "double", "right", "right at once", *POINT, *TEXTS)
UNDER_XFWM4 = ("key", "key chain", "double", *TEXTS)
COUNTED = {"key": "key-x", "key no token": "key-x", "key chain": "key-x", "double": "double", "right": "right", "right at once": "right"}
SEEN = ("_NET_ACTIVE_WINDOW", "X input focus")
GDK_LINE, CRASHED = "GDK_IS_DEVICE", "crashpad"
Trial = collections.namedtuple("Trial", "wm arm kind error effect whole died front40 left shown typed vetoed ms chrome_ended pair made kept")


class Chrome:
    def __init__(self, desk):
        self.desk, self.proc, self.chrome, self.made = desk, None, None, 0

    def start(self):
        desk = self.desk
        self.made += 1
        desk.chrome_log = desk.base / f"chrome-{self.made}.jsonl"
        self.err = desk.base / f"chrome-{self.made}.err"
        self.proc = desk.spawn(self.err, [
            desk.options.chrome, f"--user-data-dir={desk.base / f'chrome-{self.made}'}", "--no-first-run", "--no-default-browser-check",
            "--disable-background-networking", "--disable-component-update", "--disable-sync", "--disable-gpu",
            "--password-store=basic", "--ozone-platform=x11", "--force-device-scale-factor=1",
            "--window-position=600,60", "--window-size=480,380", f"--app=http://127.0.0.1:{run.serve_page(desk.chrome_log)}/",
        ])
        desk.chrome = until("Chrome window", 60, lambda: desk.find("keys-chrome"))
        desk.focus.add(desk.chrome.id, "Chrome")
        until("page", 30, lambda: lines(desk.chrome_log))
        time.sleep(3)

    def ended(self):
        if self.proc.poll() is None and not any(CRASHED in line for line in self.said()):
            return False
        until("end of Chrome after its crash line", 20, lambda: self.proc.poll() is not None)
        return True

    def said(self):
        text = self.err.read_text(errors="replace")
        rows = [next((line[:200] for line in text.splitlines() if word in line), None) for word in (GDK_LINE, CRASHED)]
        return [row for row in rows if row]

    def stop(self):
        if self.proc:
            self.desk.end_proc(self.proc)
            until("end of the Chrome window", 10, lambda: not self.desk.find("keys-chrome"))
        self.proc = None


def gdk_time(rows, midnight):
    for line in rows:
        if GDK_LINE in line:
            stamp = line.partition("/")[2][:13]
            return midnight + int(stamp[:2]) * 3600 + int(stamp[2:4]) * 60 + float(stamp[4:])
    return None


class Round(Desk):
    def start(self):
        self.procs.append(self.spawn(self.base / "wm.err", [self.wm]))
        print(f"window manager: {until(f'{self.wm} as window manager', 15, self.manager)}", flush=True)
        self.browser = Chrome(self)

    def stop(self):
        try:
            self.browser.stop()
        finally:
            super().stop()

    def cell(self, arm, name, test, *args):
        def fresh(*args):
            self.browser.stop()
            self.browser.start()
            test(*args)

        super().cell(arm, name, fresh, *args)

    def target_shown(self, began, ended):
        now, since, spent = {what: None for what in SEEN}, None, 0.0
        for when, text in [*self.focus.rows, (ended, "end")]:
            when = min(when, ended)
            for what in SEEN:
                if text.startswith(f"{what} is "):
                    now[what] = text.removeprefix(f"{what} is ")
            shown = "GTK" in now.values()
            if shown and since is None:
                since = when
            if since is not None and (not shown or text == "end"):
                spent += max(0.0, when - max(since, began))
                since = None
        return 1000 * spent

    def user_part(self, start, ended, sent):
        end = time.monotonic() + RECEIPT
        while True:
            rows = [e for e in lines(self.chrome_log)[start:] if e["e"] == "key" and e["trusted"] and not e["repeat"]]
            chrome = {key: sum(e["key"] == key for e in rows) for key in "ab"}
            target = {key: self.count(f"key-{key}") - self.strays[key] for key in "ab"}
            if all(chrome[key] + target[key] >= sent[key] for key in "ab") or time.monotonic() > end:
                return chrome, target
            time.sleep(0.02)

    def user_during(self, began, length, sent, stop):
        for number in range(2 * USER_KEYS):
            wait = began + length * (number + 0.5) / (2 * USER_KEYS) - time.monotonic()
            if stop.wait(max(0.0, wait)):
                return
            letter, code = ("a", KEY_A) if number < USER_KEYS else ("b", KEY_B)
            self.keyboard.write(code, 1)
            time.sleep(0.004)
            self.keyboard.write(code, 0)
            sent[letter] += 1

    def request_for(self, kind, session, rows, text):
        window = {"pid": self.pid, "window_id": self.gtk}
        if kind in TEXTS:
            return "type_text", {"target": {"kind": "window", **window}, "session": session, "text": text,
                                 "delivery_mode": "background"}
        if kind in POINT:
            tool, typed = POINT[kind]
            frame = rows["point-entry"]["screenshot_frame"]
            point = {"x": frame["x"] + frame["w"] // 2, "y": frame["y"] + frame["h"] // 2}
            return tool, {**window, "session": session, **point, "text" if tool == "type_text" else "key": typed}
        return self.request(session, rows, {"right at once": "right", "key chain": "key no token"}.get(kind, kind))

    def send_all(self, kind, request):
        calls = [self.send(kind, *request) for _ in range(CHAIN if kind == "key chain" else 1)]
        error = next((call.error for call in calls if call.error), None)
        pairs = {name: seen for call in reversed(calls) for name, seen in call.pairs.items()}
        return calls[-1]._replace(error=error, pairs=pairs, ms=sum(call.ms for call in calls), vetoed=any(call.vetoed for call in calls))

    def came(self, kind, before, text):
        if kind in COUNTED:
            got = {name: self.count(name) - number for name, number in before.items()}
            return got[COUNTED[kind]] == (CHAIN if kind == "key chain" else 1) and got["press"] == (2 if kind == "double" else 0), got
        want = {"key-entry": "", "point-entry": ""}
        want["key-entry" if kind in TEXTS else "point-entry"] = text
        got = {name: "".join(c for c in value if c not in "ab") for name, value in self.fields().items()}
        return got == want, got

    def note_late_exit(self):
        if self.trials and not self.trials[-1].chrome_ended:
            self.trials[-1] = self.trials[-1]._replace(chrome_ended=True, front40=None)
            print(f"RESULT {self.wm} {self.arm}: CHROME ENDED after the call above; {self.browser.said()}", flush=True)

    def one_call(self, kind, text="", length=None):
        own = self.arm not in OPEN or kind == "right at once"
        if self.browser.ended():
            self.note_late_exit()
            self.browser.stop()
            self.browser.start()
        self.raise_chrome()
        session = self.driver.session("call") if own or self.open_session is None else self.open_session
        if not own:
            self.open_session = session
        rows = {} if kind in ("key no token", "key chain", *TEXTS) else self.read(session, kind in POINT)
        if kind not in COUNTED:
            self.clear()
        text = text or POINT.get(kind, ("", ""))[1]
        before = {name: self.count(name) for name in ("press", *set(COUNTED.values()))}
        self.strays = {key: self.count(f"key-{key}") for key in "ab"}
        start, sent, stop = len(lines(self.chrome_log)), collections.Counter(), threading.Event()
        typist = None
        if length:
            typist = threading.Thread(target=self.user_during, args=(time.monotonic(), length, sent, stop))
            typist.start()
        began, start_at = time.time(), time.monotonic()
        call = self.send_all(kind, self.request_for(kind, session, rows, text))
        if kind == "right at once":
            self.end(session)
        ended, ended_at, in_call = time.time(), time.monotonic(), dict(sent)
        if typist:
            stop.set()
            typist.join()
        try:
            until("effect", RECEIPT, lambda: self.app.dead() or self.came(kind, before, text)[0])
        except Void:
            pass
        time.sleep(0.3)
        whole, got = self.came(kind, before, text)
        typed = None
        if length:
            chrome, target = self.user_part(start, ended, sent)
            typed = {"sent in the call": in_call, "chrome": chrome, "target": target}
        if own and kind != "right at once":
            self.end(session)
        try:
            until("end of the pair", GONE, lambda: self.devices.masters() == self.core)
            left = False
        except Void:
            left = True
        try:
            until("Chrome in front", 1, lambda: self.browser.ended() or self.in_front())
            keys = None if self.browser.ended() else self.user_types(False)
        except Void:
            keys = None
        chrome_ended = self.browser.ended()
        pair = min((first for first, _, _ in call.pairs.values()), default=None)
        lives = self.watch.between(start_at, time.monotonic())
        made = sum(name.endswith(" pointer") for name in lives)
        kept = max((last for _, last, _ in lives.values()), default=None)
        kept = None if kept is None or left else max(0.0, kept - 1000 * (ended_at - start_at))
        shown = self.target_shown(began, min(time.time(), ended + 1.3))
        died = self.app.dead()
        trial = Trial(self.wm, self.arm, f"{kind} {len(text)}" if kind == "long text" else kind,
                      str(call.error).partition(" answered ")[2][:300] or str(call.error or ""), call.done.get("effect"), whole, died, None if chrome_ended else keys == ALL, left, shown, typed, call.vetoed, call.ms, chrome_ended, pair is not None, made, kept)
        self.trials.append(trial)
        print(f"  trial: whole {whole} {got if kind in COUNTED or not whole else ''}, died {died}, keys after it {keys}, "
              f"pairs made {made}, pair left {left}, pair kept after the reply {kept} ms, target in front {shown:.0f} ms, user keys during it {typed}", flush=True)
        if chrome_ended:
            said = self.browser.said()
            at = gdk_time(said, began - began % 86400)
            print(f"RESULT {self.wm} {self.arm} {kind}: CHROME ENDED, code {self.browser.proc.returncode}; the GDK line came "
                  f"{'never' if at is None else f'{1000 * (at - began):.0f} ms after the call started'}, the pair was first seen at {pair} ms; {said}", flush=True)
        if call.error:
            print(f"  the reply was an error: {trial.error}", flush=True)
        if died:
            print(f"RESULT {self.wm} {self.arm} {kind}: the target died: {self.app.last_words()}", flush=True)
            self.start_app()
        return call

    def calls(self, kind):
        self.open_session = None
        self.begin()
        if kind == "long text":
            self.one_call(kind, SHORT)
            length = self.one_call(kind, LONG).ms / 1000
            for _ in range(CALLS // 2):
                self.one_call(kind, LONG, length)
        elif kind == "form text":
            for number in range(CALLS):
                self.one_call(kind, FORM[:FORM_LENGTHS[number % len(FORM_LENGTHS)]])
        else:
            for _ in range(CALLS):
                self.one_call(kind)
        if self.browser.ended():
            self.note_late_exit()
        if self.open_session:
            self.end(self.open_session)

    def group(self, kind):
        rounds = 2 if kind == "long text" else ROUNDS
        for number in range(rounds):
            turn = number % len(ARMS)
            for arm in ARMS[turn:] + ARMS[:turn]:
                if arm not in FEW or number == 0 or kind == "long text":
                    self.cell(arm, f"{kind}, round {number + 1}", self.calls, kind)


def spread(values):
    return f"median {statistics.median(values):.0f}, max {max(values):.0f} ms of {len(values)}" if values else "none"


def words(error):
    text = re.search(r'"text":"([^"]*)', error)
    return re.sub(r"'[^']*'|0x[0-9a-f]+|[0-9]+", "…", text[1] if text else error)[:160]


def planned(arm, kind):
    if kind.startswith("long text"):
        return 2 if kind.endswith(f" {len(SHORT)}") else 2 * (1 + CALLS // 2)
    return CALLS * (1 if arm in FEW else ROUNDS)


def report(shared, kind):
    names = [f"{kind} {len(SHORT)}", f"{kind} {len(LONG)}"] if kind == "long text" else [kind]
    for wm in ("openbox", "xfwm4") if kind in UNDER_XFWM4 else ("openbox",):
        for name in names:
            for arm in ARMS:
                rows = [row for row in shared.trials if (row.wm, row.arm, row.kind) == (wm, arm, name)]
                bad = [row for row in rows if row.error or not row.whole or row.died or row.front40 is False or row.left or row.chrome_ended]
                status = "FAIL" if bad else "PASS" if len(rows) == planned(arm, name) else "NOT REACHED"
                if arm in JUDGED:
                    shared.results.append(status)
                print(f"RESULT {wm}, {name}, {arm}: {status if arm in JUDGED else 'for comparison'}: {len(rows)} calls of {planned(arm, name)}, "
                      f"{sum(row.whole for row in rows)} whole, {sum(row.died for row in rows)} deaths, "
                      f"{sum(bool(row.error) for row in rows)} errors, {sum(row.vetoed for row in rows)} vetoed, "
                      f"{sum(row.front40 is True for row in rows)} of {sum(row.front40 is not None for row in rows)} measured with Chrome in front and 40 of 40 keys after it, "
                      f"{sum(row.chrome_ended for row in rows)} Chrome exits in {sum(row.made for row in rows)} pairs made, {sum(row.left for row in rows)} left a pair, "
                      f"effects {dict(collections.Counter(row.effect for row in rows))}; "
                      f"target in front {spread([row.shown for row in rows])}; call {spread([row.ms for row in rows])}; "
                      f"pair kept after the reply {spread([row.kept for row in rows if row.kept is not None])}", flush=True)
                said = collections.Counter(words(row.error) for row in rows if row.error)
                for text, number in said.items():
                    print(f"RESULT {wm}, {name}, {arm}, error in {number} calls: {text}", flush=True)
                typed = [row.typed for row in rows if row.typed]
                for half, key in (("first half", "a"), ("second half", "b")) if typed else ():
                    total = {side: sum(row[side].get(key, 0) for row in typed) for side in ("sent in the call", "chrome", "target")}
                    print(f"RESULT {wm}, {name}, {arm}, user keys in the {half} of {len(typed)} calls: "
                          f"{total['sent in the call']} sent, Chrome got {total['chrome']}, the target got {total['target']}", flush=True)


def main():
    options = argparse.ArgumentParser()
    options.add_argument("--driver", action="append", required=True)
    options.add_argument("--kind", choices=KINDS, required=True)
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
        run.check_chrome(options.chrome)
        run.start_xorg(options.out)
        shared = Shared()
        results = shared.results
        for wm in ("openbox", "xfwm4") if options.kind in UNDER_XFWM4 else ("openbox",):
            desk = Round(options, wm, shared, options.out)
            try:
                desk.start()
                desk.group(options.kind)
            except Exception as error:
                desk.result(f"{wm} setup", getattr(error, "status", "FAIL"), repr(error))
            finally:
                desk.stop()
        report(shared, options.kind)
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
    print(f"RESULT: {dict(collections.Counter(results))}, {'every cell passes' if good else 'not proven'}", flush=True)
    return 0 if good else 1


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    run.stop_xorg()
    os._exit(code)
