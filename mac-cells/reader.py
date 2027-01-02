import os
import sys
import tty

tty.setraw(0)
with open(sys.argv[1], "ab", buffering=0) as log:
    log.write(b"^")
    while data := os.read(0, 4096):
        log.write(data)
