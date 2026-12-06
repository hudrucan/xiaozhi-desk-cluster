#!/usr/bin/python3
"""Keep the legacy pull boundary and schedule without launching Python each time."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import random
import signal
import socket
import threading

CONFIG = Path('/etc/desk-dns/sync-agent.json')


def pull_once(config, pull):
    # The oneshot unit had a 120-second wall budget, shorter than the
    # URL socket timeout. Preserve it without abandoning a background thread.
    signal.setitimer(signal.ITIMER_REAL, 120)
    try:
        return pull(json.loads(config.read_bytes()))
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)


def loop(config, interval, stop, pull, ready, jitter=random.uniform):
    if stop.wait(0):
        return
    while True:
        try:
            if pull_once(config, pull) == 0:
                ready()
        except (OSError, ValueError):
            print('DNS pull configuration unavailable; next interval retries', flush=True)
        if stop.wait(interval + jitter(0, 2)):
            return


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--interval', type=int, required=True)
    args = parser.parse_args()
    if args.interval < 30:
        parser.error('interval must be at least 30 seconds')

    source = Path(__file__).with_name('desk-dns-sync.py')
    spec = importlib.util.spec_from_file_location('desk_dns_sync', source)
    legacy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(legacy)

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())

    def timeout(*_):
        raise TimeoutError('DNS pull exceeded its wall budget')

    signal.signal(signal.SIGALRM, timeout)
    address = os.environ.get('NOTIFY_SOCKET')
    def ready():
        nonlocal address
        if address:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sender:
                sender.sendto(b'READY=1', '\0'+address[1:] if address.startswith('@') else address)
            address = None

    loop(CONFIG, args.interval, stop, legacy.pull, ready)


if __name__ == '__main__':
    main()
