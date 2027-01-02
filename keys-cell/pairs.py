import ctypes
import fcntl
import os
import struct
import time

from keyboard import BUS_USB, CREATE, EV_KEY, SET_EVENT, SET_KEY, SETUP, Keyboard
from masters import MASTER_KEYBOARD, MASTER_POINTER, SLAVE_KEYBOARD, SLAVE_POINTER, Devices, x11, xi

ADD, REMOVE, ATTACH, TO_MASTER = 1, 2, 3, 1
SET_RELATIVE, EV_REL, BUTTONS, AXES = 0x40045566, 2, (0x110, 0x111, 0x112), (0, 1, 8)


class Add(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("name", ctypes.c_char_p), ("send_core", ctypes.c_int), ("enable", ctypes.c_int)]


class Remove(ctypes.Structure):
    _fields_ = [(name, ctypes.c_int) for name in ("type", "deviceid", "return_mode", "return_pointer", "return_keyboard")]


class Attach(ctypes.Structure):
    _fields_ = [(name, ctypes.c_int) for name in ("type", "deviceid", "new_master")]


class Change(ctypes.Union):
    _fields_ = [("add", Add), ("remove", Remove), ("attach", Attach)]


xi.XIChangeHierarchy.argtypes = [ctypes.c_void_p, ctypes.POINTER(Change), ctypes.c_int]
x11.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]


class Pointer(Keyboard):
    def __init__(self, name):
        self.file = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        for kind, setter, codes in ((EV_KEY, SET_KEY, BUTTONS), (EV_REL, SET_RELATIVE, AXES)):
            fcntl.ioctl(self.file, SET_EVENT, kind)
            for code in codes:
                fcntl.ioctl(self.file, setter, code)
        fcntl.ioctl(self.file, SETUP, struct.pack("4H80sI", BUS_USB, 1, 2, 1, name.encode(), 0))
        fcntl.ioctl(self.file, CREATE)


class Pairs(Devices):
    def change(self, change):
        if xi.XIChangeHierarchy(self.display, ctypes.byref(change), 1):
            raise OSError("XIChangeHierarchy failed")
        x11.XSync(self.display, 0)

    def number(self, name, use):
        return next((number for number, seen, kind, _ in self.read() if (seen, kind) == (name, use)), None)

    def wait(self, name, use):
        end = time.monotonic() + 5
        while (number := self.number(name, use)) is None:
            if time.monotonic() > end:
                raise OSError(f"no device {name!r} in this X server")
            time.sleep(0.02)
        return number

    def add(self, name):
        self.change(Change(add=Add(ADD, name.encode(), 1, 1)))
        return self.wait(f"{name} pointer", MASTER_POINTER), self.wait(f"{name} keyboard", MASTER_KEYBOARD)

    def remove(self, pointer):
        core = self.number("Virtual core pointer", MASTER_POINTER), self.number("Virtual core keyboard", MASTER_KEYBOARD)
        self.change(Change(remove=Remove(REMOVE, pointer, TO_MASTER, *core)))

    def attach(self, name, use, master):
        self.change(Change(attach=Attach(ATTACH, self.wait(name, use), master)))
