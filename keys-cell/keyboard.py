import fcntl
import os
import struct

SET_EVENT, SET_KEY, SETUP, CREATE = 0x40045564, 0x40045565, 0x405C5503, 0x5501
EV_SYN, EV_KEY, BUS_USB = 0, 1, 3
KEY_ESC, KEY_B, KEY_F10 = 1, 48, 68


class Keyboard:
    def __init__(self, name):
        self.file = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        fcntl.ioctl(self.file, SET_EVENT, EV_KEY)
        for key in range(KEY_ESC, KEY_F10 + 1):
            fcntl.ioctl(self.file, SET_KEY, key)
        fcntl.ioctl(self.file, SETUP, struct.pack("4H80sI", BUS_USB, 1, 1, 1, name.encode(), 0))
        fcntl.ioctl(self.file, CREATE)

    def write(self, key, down):
        for kind, code, value in ((EV_KEY, key, down), (EV_SYN, 0, 0)):
            os.write(self.file, struct.pack("llHHi", 0, 0, kind, code, value))

    def close(self):
        os.close(self.file)
