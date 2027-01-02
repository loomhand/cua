import ctypes
import threading
import time

MASTER_POINTER, MASTER_KEYBOARD, SLAVE_POINTER, SLAVE_KEYBOARD = 1, 2, 3, 4
ALL_DEVICES = 0
CORE = {"Virtual core pointer", "Virtual core keyboard"}


class Info(ctypes.Structure):
    _fields_ = [
        ("deviceid", ctypes.c_int),
        ("name", ctypes.c_char_p),
        ("use", ctypes.c_int),
        ("attachment", ctypes.c_int),
        ("enabled", ctypes.c_int),
        ("num_classes", ctypes.c_int),
        ("classes", ctypes.c_void_p),
    ]


x11, xi = ctypes.CDLL("libX11.so.6"), ctypes.CDLL("libXi.so.6")
x11.XInitThreads()
x11.XOpenDisplay.restype = ctypes.c_void_p
x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
xi.XIQueryVersion.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
xi.XIQueryDevice.restype = ctypes.POINTER(Info)
xi.XIQueryDevice.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
xi.XIFreeDeviceInfo.argtypes = [ctypes.POINTER(Info)]


class Devices:
    def __init__(self):
        self.display = x11.XOpenDisplay(None)
        major, minor = ctypes.c_int(2), ctypes.c_int(2)
        if not self.display or xi.XIQueryVersion(self.display, ctypes.byref(major), ctypes.byref(minor)):
            raise OSError("no XInput 2 on this display")

    def read(self):
        count = ctypes.c_int()
        found = xi.XIQueryDevice(self.display, ALL_DEVICES, ctypes.byref(count))
        if not found:
            return []
        rows = [(d.deviceid, d.name.decode(errors="replace"), d.use, d.attachment) for d in found[: count.value]]
        xi.XIFreeDeviceInfo(found)
        return rows

    def masters(self):
        return sorted(name for _, name, use, _ in self.read() if use in (MASTER_POINTER, MASTER_KEYBOARD))

    def user_keyboard(self, wanted):
        rows = self.read()
        core = {number for number, name, _, _ in rows if name == "Virtual core keyboard"}
        return any(name == wanted and use == SLAVE_KEYBOARD and master in core for _, name, use, master in rows)


class Watch:
    def __init__(self):
        self.devices, self.pairs = Devices(), {}
        self.lock, self.error = threading.Lock(), None
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        try:
            while True:
                self.note(self.devices.read(), time.monotonic())
                time.sleep(0.004)
        except Exception as error:
            self.error = error

    def note(self, rows, now):
        made = {number: name for number, name, use, _ in rows if use in (MASTER_POINTER, MASTER_KEYBOARD) and name not in CORE}
        with self.lock:
            for number, name in made.items():
                pair = self.pairs.setdefault((number, name), {"first": now, "last": now, "slaves": set()})
                pair["last"] = now
                pair["slaves"] |= {name for _, name, use, master in rows
                                   if use in (SLAVE_POINTER, SLAVE_KEYBOARD) and master == number and "XTEST" not in name}

    def between(self, start, end):
        if self.error:
            raise self.error
        with self.lock:
            return {
                name: (round((pair["first"] - start) * 1000), round((pair["last"] - start) * 1000), sorted(pair["slaves"]))
                for (_, name), pair in self.pairs.items()
                if pair["first"] <= end and pair["last"] >= start and pair["slaves"]
            }
