"""Bounded read-only RM520N query; preserves terminal settings and modem config.

Only USB interface 02 of an RM520N is accepted. Does not take the QMI device
from quectel-CM, enable GNSS, lock bands, or restart the modem.
"""
import argparse
import datetime
import fcntl
import json
import os
from pathlib import Path
import select
import subprocess
import termios
import time
import tty

QUERIES = ("AT", "AT+CGMM", "AT+QNWINFO", 'AT+QENG="servingcell"', "AT+CSQ", "AT+QGPS?")


def query(fd, text):
    os.write(fd, (text + "\r").encode("ascii"))
    data = bytearray()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        ready, _, _ = select.select([fd], [], [], min(.2, max(0, deadline - time.monotonic())))
        if ready:
            data.extend(os.read(fd, 4096))
            lines = data.decode("ascii", errors="replace").replace("\r", "").split("\n")
            if any(line.strip() == "OK" or line.strip() == "ERROR" or line.startswith("+CME ERROR") for line in lines):
                break
    raw = data.decode("ascii", errors="replace")
    return {"command": text, "at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "raw": raw, "ok": "OK" in raw.replace("\r", "").split("\n")}


def collect(port):
    device = (Path("/sys/class/tty") / Path(port).name / "device").resolve(strict=True)
    ancestors = (device, *device.parents)
    number = next((p / "bInterfaceNumber").read_text().strip() for p in ancestors if (p / "bInterfaceNumber").is_file())
    product = next((p / "product").read_text().strip() for p in ancestors if (p / "product").is_file())
    if number != "02" or not product.startswith("RM520N"):
        raise ValueError("Refusing a port not verified as RM520N USB interface 02")
    owner = subprocess.run(["sudo", "-n", "fuser", port], capture_output=True, text=True, timeout=5)
    if owner.returncode != 1 or owner.stdout.strip() or owner.stderr.strip():
        raise RuntimeError("Port ownership could not be verified as idle")
    before = subprocess.check_output(["ip", "-j", "-4", "route", "show", "table", "main"], text=True)
    result = {"at": datetime.datetime.now(datetime.timezone.utc).isoformat(), "port": port,
              "usb_product": product, "usb_interface_number": number, "queries": [],
              "tty_attrs_restored": False, "scope": "fixed read-only queries; no modem configuration commands"}
    fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    previous = termios.tcgetattr(fd)
    try:
        fcntl.ioctl(fd, termios.TIOCEXCL)
        tty.setraw(fd, termios.TCSANOW)
        attrs = termios.tcgetattr(fd)
        attrs[2] |= termios.CLOCAL | termios.CREAD
        attrs[4] = attrs[5] = termios.B115200
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
        for text in QUERIES:
            answer = query(fd, text)
            result["queries"].append(answer)
            if text == "AT" and not answer["ok"]:
                break
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, previous)
        result["tty_attrs_restored"] = termios.tcgetattr(fd) == previous
        fcntl.ioctl(fd, termios.TIOCNXCL)
        os.close(fd)
    after = subprocess.check_output(["ip", "-j", "-4", "route", "show", "table", "main"], text=True)
    result["routes_unchanged"] = json.loads(before) == json.loads(after)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default="/dev/ttyUSB3")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    data = collect(args.port)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(json.dumps(data, ensure_ascii=False))
