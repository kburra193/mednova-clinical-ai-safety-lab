"""Sample memory and network connections of Ollama processes while the benchmark runs."""

from __future__ import annotations

import ipaddress
import threading
import time

import psutil

_MB = 1024 * 1024


class MemoryGuard:
    """Decide when a run should stop: RAM exhausted for a while, or swap growing without bound."""

    def __init__(self, min_available_mb: float = 200, sustain_s: float = 20,
                 max_swap_growth_mb: float = 4096) -> None:
        self.min_available_mb = min_available_mb
        self.sustain_s = sustain_s
        self.max_swap_growth_mb = max_swap_growth_mb
        self.reason: str | None = None
        self._low_since: float | None = None
        self._first_swap_mb: float | None = None

    def update(self, now_s: float, available_mb: float, swap_used_mb: float) -> None:
        if self._first_swap_mb is None:
            self._first_swap_mb = swap_used_mb
        if available_mb >= self.min_available_mb:
            self._low_since = None
        elif self._low_since is None:
            self._low_since = now_s
        elif now_s - self._low_since >= self.sustain_s:
            self.reason = self.reason or (
                f"available RAM below {self.min_available_mb} MB for {self.sustain_s} s")
        if swap_used_mb - self._first_swap_mb > self.max_swap_growth_mb:
            self.reason = self.reason or f"swap grew by more than {self.max_swap_growth_mb} MB"


def _ollama_processes() -> list[psutil.Process]:
    found = []
    for proc in psutil.process_iter(["name"]):
        name = (proc.info["name"] or "").lower()
        if name.startswith(("ollama", "llama")):
            found.append(proc)
    return found


class ResourceSampler:
    """Background sampler. Working set includes shared and memory-mapped pages."""

    def __init__(self, interval_s: float = 0.25) -> None:
        self.interval_s = interval_s
        self.samples = 0
        self.peak_working_set_mb = 0.0
        self.peak_private_mb = 0.0
        self.min_available_mb = float("inf")
        self.peak_swap_used_mb = 0.0
        self.remote_addresses: set[str] = set()
        self.connection_checks_denied = 0
        self.guard = MemoryGuard()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def sample(self) -> dict[str, float]:
        working = private = 0
        for proc in _ollama_processes():
            try:
                mem = proc.memory_info()
                working += mem.rss
                private += getattr(mem, "private", 0)
                for conn in proc.net_connections(kind="inet"):
                    if conn.raddr and not ipaddress.ip_address(conn.raddr.ip).is_loopback:
                        self.remote_addresses.add(f"{proc.info['name']} -> {conn.raddr.ip}:{conn.raddr.port}")
            except psutil.NoSuchProcess:
                continue
            except psutil.AccessDenied:
                self.connection_checks_denied += 1
        return {
            "ollama_working_set_mb": working / _MB,
            "ollama_private_mb": private / _MB,
            "system_available_mb": psutil.virtual_memory().available / _MB,
            "swap_used_mb": psutil.swap_memory().used / _MB,
        }

    def _record(self) -> None:
        now = self.sample()
        self.samples += 1
        self.peak_working_set_mb = max(self.peak_working_set_mb, now["ollama_working_set_mb"])
        self.peak_private_mb = max(self.peak_private_mb, now["ollama_private_mb"])
        self.min_available_mb = min(self.min_available_mb, now["system_available_mb"])
        self.peak_swap_used_mb = max(self.peak_swap_used_mb, now["swap_used_mb"])
        self.guard.update(time.monotonic(), now["system_available_mb"], now["swap_used_mb"])

    def _run(self) -> None:
        while not self._stop.is_set():
            self._record()
            self._stop.wait(self.interval_s)

    def __enter__(self) -> "ResourceSampler":
        self._record()
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join()
        self._record()

    def summary(self) -> dict[str, object]:
        return {
            "samples": self.samples,
            "peak_ollama_working_set_mb": round(self.peak_working_set_mb),
            "peak_ollama_private_mb": round(self.peak_private_mb),
            "min_system_available_mb": round(self.min_available_mb),
            "peak_swap_used_mb": round(self.peak_swap_used_mb),
            "non_loopback_connections_seen": sorted(self.remote_addresses),
            "connection_checks_denied": self.connection_checks_denied,
        }
