# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 TechStory LTD
"""This computer's network addresses: what to type into the phone as the Target IP. Pure Python, no bpy.

Nothing here connects out. The "outbound address" trick opens a UDP socket and `connect()`s it to a documentation
address: for UDP that only asks the operating system which local address it would use, and sends nothing.

Looking addresses up can be slow on a machine with a broken DNS setup, and the panel redraws many times a second, so the
panel only ever reads `AddressCache.get()`, which returns the last answer at once and refreshes it on a worker thread.
"""
import ipaddress
import socket
import threading
import time

LISTEN_NETWORK = "NETWORK"  # every network interface: the phone can reach it
LISTEN_LOCAL = "LOCAL"  # this computer only
MAX_ADDRESSES = 4


def bind_address(listen_on):
    """The address to bind the UDP socket to for the *Listen on* setting."""
    return "127.0.0.1" if listen_on == LISTEN_LOCAL else "0.0.0.0"


def _usable(text):
    """A unicast IPv4 address a phone could be told to send to: not loopback, link-local, unspecified or multicast."""
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return False
    return ip.version == 4 and not (ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast)


def outbound_address():
    """The address of the interface the OS would use to reach the local network, or None."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 9))  # TEST-NET-1: never routed anywhere; connect on UDP sends nothing
        return sock.getsockname()[0]
    except OSError:
        return None
    finally:
        sock.close()


def interface_addresses():
    """Addresses the host name resolves to, which on most systems are its interfaces. May block on a slow resolver."""
    try:
        return [info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        return []


def local_addresses(outbound=outbound_address, interfaces=interface_addresses):
    """Usable addresses of this computer, best first: the one the OS routes the local network through, then the other
    private (home / office) addresses, then the rest. At most MAX_ADDRESSES, no duplicates."""
    found = []
    primary = outbound()
    if primary and _usable(primary):
        found.append(primary)
    others = [a for a in interfaces() if _usable(a) and a not in found]
    others.sort(key=lambda a: not ipaddress.ip_address(a).is_private)  # stable: private ones first
    for address in others:
        if address not in found:
            found.append(address)
    return found[:MAX_ADDRESSES]


class AddressCache:
    """The last answer of `compute`, refreshed in the background when older than `ttl` seconds. `get()` never blocks."""

    def __init__(self, compute=local_addresses, ttl=30.0, clock=time.monotonic):
        self._compute = compute
        self._ttl = ttl
        self._clock = clock
        self._value = []
        self._asked_at = None
        self._lock = threading.Lock()
        self._busy = False

    def get(self):
        now = self._clock()
        with self._lock:
            stale = self._asked_at is None or now - self._asked_at > self._ttl
            if stale and not self._busy:
                self._busy = True
                self._asked_at = now
                threading.Thread(target=self._refresh, name="CameraTrackerLinkAddresses", daemon=True).start()
            return list(self._value)

    def refresh_now(self):
        """For tests and for Start: compute on the calling thread."""
        value = self._compute()
        with self._lock:
            self._value = list(value)
            self._asked_at = self._clock()

    def _refresh(self):
        try:
            value = self._compute()
        except Exception:  # a failed lookup must not take the panel down; keep the last answer
            value = None
        with self._lock:
            if value is not None:
                self._value = list(value)
            self._busy = False


cache = AddressCache()
