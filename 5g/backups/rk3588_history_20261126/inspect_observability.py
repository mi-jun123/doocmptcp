"""Read-only inventory for topology and real-world DQN input availability.

Does not send modem AT commands, change routes, or read VPN secrets.
Interface byte rates are aggregate traffic rates, not available RF capacity.
"""
import argparse
import datetime
import glob
import json
from pathlib import Path
import shutil
import subprocess
import time


def command(argv, timeout=8):
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return {"argv": argv, "exit": p.returncode, "stdout": p.stdout, "stderr": p.stderr}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"argv": argv, "exit": None, "error": str(exc)}


def counters():
    result = {}
    for name in ("eth0", "eth1", "wwan0", "wg0", "wlan0"):
        base = Path("/sys/class/net") / name
        values = {}
        for key in ("rx_bytes", "tx_bytes", "rx_packets", "tx_packets", "rx_errors", "tx_errors"):
            try:
                values[key] = int((base / "statistics" / key).read_text())
            except (OSError, ValueError):
                values[key] = None
        try:
            values["operstate"] = (base / "operstate").read_text().strip()
        except OSError:
            values["operstate"] = None
        result[name] = values
    return {"monotonic_s": time.monotonic(), "interfaces": result}


def inspect(role):
    peer = "10.0.0.2" if role == "client" else "10.0.0.4"
    radio_peer = "192.168.1.204" if role == "client" else "192.168.1.206"
    commands = [
        ["ip", "-j", "-4", "addr", "show"],
        ["ip", "-j", "-4", "route", "show", "table", "main"],
        ["ip", "route", "get", peer],
        ["ip", "route", "get", "47.102.118.202"],
        ["ip", "route", "get", radio_peer],
        ["ip", "rule", "show"],
        ["ip", "neigh", "show", "dev", "eth1"],
    ]
    result = {
        "schema_version": 1, "role": role,
        "at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "scope": "read-only; no active traffic test or modem command",
        "commands": [command(argv) for argv in commands],
        "tools": {name: shutil.which(name) for name in
                  ("ping", "ethtool", "iw", "qmicli", "mbimcli", "mmcli", "nmcli", "gpspipe", "iperf3", "fuser")},
        "serial_devices": [],
        "sensor_device_candidates": sorted(set(glob.glob("/dev/pps*") + glob.glob("/dev/gnss*") + glob.glob("/sys/bus/iio/devices/*"))),
    }
    for entry in sorted(Path("/sys/class/tty").glob("ttyUSB*")):
        device = (entry / "device").resolve()
        interface_number = None
        product = None
        for parent in (device, *device.parents):
            if interface_number is None and (parent / "bInterfaceNumber").is_file():
                interface_number = (parent / "bInterfaceNumber").read_text().strip()
            if product is None and (parent / "product").is_file():
                product = (parent / "product").read_text().strip()
        result["serial_devices"].append({"path": "/dev/" + entry.name,
                                         "usb_interface_number": interface_number, "usb_product": product})
    devices = [item["path"] for item in result["serial_devices"]]
    if devices and shutil.which("fuser"):
        result["serial_ownership"] = command(["sudo", "-n", "fuser", "-v", *devices, "/dev/cdc-wdm0"])
    result["wireless_extensions"] = command(["cat", "/proc/net/wireless"])
    result["service_state"] = command(["systemctl", "is-active", "ModemManager", "NetworkManager", "quectel-CM"])
    before = counters()
    time.sleep(1)
    after = counters()
    result["counter_samples"] = [before, after]
    result["counter_note"] = "Whole-interface byte counters include background traffic/encapsulation; neither goodput nor available bandwidth."
    result["rf_rss_dbm"] = None
    result["serving_rat"] = None
    result["speed_mps"] = None
    result["height_m"] = None
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--role", choices=("client", "peer"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    data = inspect(args.role)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(json.dumps({"at": data["at"], "role": args.role, "output": str(args.output)}, ensure_ascii=False))
