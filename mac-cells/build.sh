#!/usr/bin/env bash
set -euo pipefail
out=$1
control=${2:-}
here=$(cd "$(dirname "$0")" && pwd)
rust=$here/../libs/cua-driver/rust
mkdir -p "$out/tip" "$out/control" "$out/CellApp.app/Contents/MacOS"

xcrun swiftc -swift-version 5 -O -framework AppKit -o "$out/CellApp.app/Contents/MacOS/CellApp" "$here/app.swift"
cp "$here/Info.plist" "$out/CellApp.app/Contents/Info.plist"
xcrun swiftc -swift-version 5 -O -framework AppKit -framework Carbon -o "$out/tool" "$here/tool.swift"
cp "$out/tool" "$out/cells-net"

cd "$rust"
cargo build --locked -p cua-driver
cp target/debug/cua-driver "$out/tip/cua-driver"
if [ -n "$control" ]; then
  /usr/bin/python3 -I - <<'PY'
import pathlib

base = pathlib.Path("crates/platform-macos/src/input")
for name, old, new in (
    ("keyboard.rs", "    event.set_integer_value_field(58, super::mouse::gesture_time());\n", ""),
    ("mouse.rs", "stamp.map_or_else(gesture_time, |stamp| stamp.gesture_time)", "stamp.map_or(0, |stamp| stamp.gesture_time)"),
):
    path = base / name
    text = path.read_text()
    assert text.count(old) == 1, name
    path.write_text(text.replace(old, new))
PY
  git --no-pager diff -- crates/platform-macos/src/input
  cargo build --locked -p cua-driver
  cp target/debug/cua-driver "$out/control/cua-driver"
  git checkout -- crates/platform-macos/src/input
fi
