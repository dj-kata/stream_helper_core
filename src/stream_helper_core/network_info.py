"""IPv4 address discovery for local viewers, using only the standard library.

Adapted from inf_daken_counter_obsw (Apache-2.0). App URL policy is omitted.
See _licenses/Network-NOTICE.txt.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import subprocess
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from math import isfinite
from queue import Empty, SimpleQueue
from threading import Thread
from time import monotonic


@dataclass(frozen=True)
class NetworkInterface:
    name: str
    address: str


def get_local_ipv4_addresses() -> list[str]:
    """Return candidate IPv4 addresses in display order."""
    interfaces = get_local_ipv4_interfaces()
    if interfaces:
        return [interface.address for interface in interfaces]

    return _fallback_local_ipv4_addresses()


def get_local_ipv4_interfaces() -> list[NetworkInterface]:
    """Return display names and IPv4 addresses. Use from settings, never per frame."""
    if sys.platform.startswith("win"):
        interfaces = _windows_ipconfig_interfaces()
        if interfaces:
            return interfaces

    return [
        NetworkInterface(name=address, address=address)
        for address in _fallback_local_ipv4_addresses()
    ]


def _fallback_local_ipv4_addresses() -> list[str]:
    addresses: list[str] = []

    def add_address(address: str) -> None:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return
        if ip.version != 4 or ip.is_loopback or ip.is_link_local:
            return
        if address not in addresses:
            addresses.append(address)

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            add_address(info[4][0])
    except OSError:
        pass

    if addresses:
        return sorted(addresses, key=_address_sort_key)

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            add_address(sock.getsockname()[0])
    except OSError:
        pass

    return sorted(addresses, key=_address_sort_key)


def _windows_ipconfig_interfaces() -> list[NetworkInterface]:
    try:
        result = subprocess.run(
            ["ipconfig"],
            capture_output=True,
            text=True,
            encoding="mbcs",
            errors="replace",
            timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return []

    interfaces: list[NetworkInterface] = []
    current_name = ""
    for raw_line in result.stdout.splitlines():
        line = raw_line.rstrip()
        if not line:
            continue

        if not raw_line.startswith((" ", "\t")) and line.endswith(":"):
            current_name = line[:-1].strip()
            continue

        match = re.search(r"IPv4[^:]*:\s*([0-9]+(?:\.[0-9]+){3})", line)
        if not match or not current_name:
            continue

        address = match.group(1)
        if _is_usable_ipv4(address) and not any(
            item.name == current_name and item.address == address for item in interfaces
        ):
            interfaces.append(NetworkInterface(current_name, address))

    return sorted(interfaces, key=lambda item: (_address_sort_key(item.address), item.name))


def _is_usable_ipv4(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return ip.version == 4 and not ip.is_loopback and not ip.is_link_local


def _address_sort_key(address: str) -> tuple[int, str]:
    ip = ipaddress.ip_address(address)
    return (0 if ip.is_private else 1, address)


def _collect_interfaces(
    enumerate_interfaces: Callable[[], Iterable[NetworkInterface]],
    output: SimpleQueue[tuple[NetworkInterface, ...]],
) -> None:
    # A late lookup owns only its result queue, not the poller or GUI.
    try:
        interfaces = tuple(enumerate_interfaces())
    except Exception:
        interfaces = ()
    output.put(interfaces)


class IPv4Discovery:
    """Single-flight IPv4 discovery for a polling UI, without callbacks or joins.

    Use poll() and close() from the same owner thread. An injected enumerator runs
    on a daemon worker, so it must not touch UI objects or call this poller.
    """

    def __init__(
        self, *,
        refresh_interval: float = 5.0,
        clock: Callable[[], float] = monotonic,
        enumerate_interfaces: Callable[[], Iterable[NetworkInterface]] = get_local_ipv4_interfaces,
    ):
        if not isfinite(refresh_interval) or refresh_interval <= 0:
            raise ValueError("refresh_interval must be finite and positive")
        self._refresh_interval = refresh_interval
        self._clock = clock
        self._enumerate = enumerate_interfaces
        self._enabled = False
        self._generation = 0
        self._interfaces: tuple[NetworkInterface, ...] = ()
        self._next_refresh = float("-inf")
        self._job: tuple[int, Thread, SimpleQueue[tuple[NetworkInterface, ...]]] | None = None
        self._closed = False

    def poll(
        self, enabled: bool = True, *, refresh: bool = False,
    ) -> tuple[NetworkInterface, ...]:
        """Return the latest immutable snapshot; start a lookup when due.

        Set refresh=True once on an app setting change. This clears the snapshot
        and makes the next lookup due immediately, without replacing a running
        worker. Any result started before a reset or disable is ignored.
        """
        if self._closed:
            return ()

        if enabled != self._enabled or refresh:
            self._enabled = enabled
            self._generation += 1
            self._interfaces = ()
            self._next_refresh = float("-inf")

        if self._job is not None:
            generation, worker, output = self._job
            if not worker.is_alive():
                self._job = None
                if enabled and generation == self._generation:
                    try:
                        interfaces = output.get_nowait()
                    except Empty:
                        interfaces = ()
                    if interfaces != self._interfaces:
                        self._interfaces = interfaces

        if enabled and self._job is None:
            now = self._clock()
            if now >= self._next_refresh:
                self._next_refresh = now + self._refresh_interval
                output = SimpleQueue()
                worker = Thread(
                    target=_collect_interfaces, args=(self._enumerate, output),
                    name="ipv4-discovery", daemon=True,
                )
                try:
                    worker.start()
                except RuntimeError:
                    self._interfaces = ()
                else:
                    self._job = (self._generation, worker, output)

        return self._interfaces

    def close(self) -> None:
        """Permanently discard results without waiting for a running lookup."""
        self._closed = True
        self._interfaces = ()
        self._job = None
