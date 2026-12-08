"""Handing freed memory back to the system.

glibc keeps what a program frees for reuse, one pool per thread, and QGIS's render
threads each fill a pool and go quiet: after an hour's editing the process holds three or
four gigabytes of which one is in use. ``malloc_trim`` gives the rest back in a tenth of
a second. There is nothing to do, and nothing done, where the C library is not glibc
(Windows, macOS).
"""

from __future__ import annotations

import ctypes
import time


def resident_mb() -> float | None:
    try:
        with open("/proc/self/status", encoding="ascii") as status:
            for line in status:
                if line.startswith("VmRSS"):
                    return round(int(line.split()[1]) / 1024, 1)
    except OSError:
        pass
    return None


def trim() -> dict:
    """Give unused heap back: how long it took and what the process held before and
    after, or {} where there is no ``malloc_trim``."""
    try:
        malloc_trim = ctypes.CDLL(None).malloc_trim
    except (AttributeError, OSError, TypeError):
        return {}
    before = resident_mb()
    started = time.perf_counter()
    malloc_trim(0)
    return {
        "ms": round((time.perf_counter() - started) * 1000, 1),
        "residentBeforeMb": before,
        "residentMb": resident_mb(),
    }
