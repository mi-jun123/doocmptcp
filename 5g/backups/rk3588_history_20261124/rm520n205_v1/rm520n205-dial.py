#!/usr/bin/python3
"""Identify one RM520N-CN by USB ancestry before invoking the existing QMI CM."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import time

APPROVAL = Path('/etc/rm520n205/activation-approved')


def usb_identity(device):
    for parent in (device, *device.parents):
        if (parent / 'idVendor').is_file() and (parent / 'idProduct').is_file():
            return parent, {
                key: (parent / key).read_text().strip()
                for key in ('idVendor', 'idProduct', 'product')
            }
    return None, {}


def discover(sysfs=Path('/sys')):
    found = {}
    for kind, location, pattern in (
        ('at', 'class/tty', 'ttyUSB*'),
        ('qmi', 'class/usbmisc', 'cdc-wdm*'),
        ('net', 'class/net', '*'),
    ):
        for node in (sysfs / location).glob(pattern):
            link = node / 'device'
            if not link.exists():
                continue
            device = link.resolve(strict=True)
            parent, identity = usb_identity(device)
            if identity != dict(idVendor='2c7c', idProduct='0801', product='RM520N-CN'):
                continue
            interface = next((p for p in (device, *device.parents)
                              if (p / 'bInterfaceNumber').is_file()), None)
            if interface is None:
                continue
            number = (interface / 'bInterfaceNumber').read_text().strip()
            driver = (interface / 'driver').resolve().name
            if kind == 'at' and number != '02':
                continue
            if kind in ('qmi', 'net') and (number != '04' or driver != 'qmi_wwan'):
                continue
            item = found.setdefault(str(parent), {'usb_parent': str(parent), 'identity': identity})
            if kind in item:
                raise RuntimeError('Ambiguous ' + kind + ' nodes on the same modem')
            item[kind] = node.name
            if kind in ('qmi', 'net'):
                item[kind + '_interface'] = str(interface)
    complete = [x for x in found.values() if all(k in x for k in ('at', 'qmi', 'net'))]
    if len(complete) != 1:
        raise RuntimeError('Expected exactly one complete RM520N-CN AT/QMI/net mapping')
    mapping = complete[0]
    if mapping['qmi_interface'] != mapping['net_interface']:
        raise RuntimeError('Control port and data interface have different USB interfaces')
    return mapping


def ensure_idle(mapping):
    result = subprocess.run(['fuser', '/dev/' + mapping['qmi']],
                            capture_output=True, text=True, timeout=5)
    if result.returncode != 1 or result.stdout.strip() or result.stderr.strip():
        raise RuntimeError('QMI port busy or ownership cannot be established')
    for proc in Path('/proc').glob('[0-9]*'):
        try:
            name = (proc / 'comm').read_text().strip()
            if name in ('quectel-CM', 'ModemManager'):
                raise RuntimeError('Existing modem manager process; refusing competing dialer')
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if args.check:
        mapping = discover()
        ensure_idle(mapping)
        print(json.dumps({'mapping': mapping, 'dialing_started': False}), flush=True)
        return
    if not APPROVAL.is_file():
        raise RuntimeError('Activation not approved; no QMI request sent')
    deadline = time.monotonic() + 40
    while True:
        try:
            mapping = discover()
            break
        except (OSError, RuntimeError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(1)
    ensure_idle(mapping)
    print(json.dumps({'verified_mapping': mapping, 'apn_override': False}), flush=True)
    # No -s: keep the current profile/APN. -i selects the verified interface;
    # the existing CM derives its control node from this interface's sysfs.
    os.execv('/usr/local/bin/quectel-CM', [
        '/usr/local/bin/quectel-CM', '-i', mapping['net'],
        '-f', '/var/log/rm520n205/quectel-CM.log',
    ])


if __name__ == '__main__':
    main()
