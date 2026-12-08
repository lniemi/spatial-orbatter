"""Timings for the development tooling: how long the clock's moves take on the main
thread, panels and layers included, and how long the map canvas takes to draw a frame.
Playback and timeline scrubbing are only as smooth as these allow."""

from __future__ import annotations

import cProfile
import ctypes
import gc
import io
import pstats
import sys
import threading
import time
from collections import Counter, deque
from statistics import mean
from typing import TYPE_CHECKING

from qgis.core import QgsProject
from qgis.PyQt.QtCore import QEvent, QObject, QTimer
from qgis.utils import iface

from plugin.utils import heap

if TYPE_CHECKING:
    from plugin.remote.server import RemoteControlServer


def _summary(values: list[float]) -> dict:
    if not values:
        return {"count": 0}
    ordered = sorted(values)
    return {
        "count": len(values),
        "meanMs": round(mean(values) * 1000, 2),
        "p95Ms": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))] * 1000, 2),
        "maxMs": round(max(values) * 1000, 2),
        "totalMs": round(sum(values) * 1000, 1),
    }


class _Mallinfo2(ctypes.Structure):
    _fields_ = [
        (name, ctypes.c_size_t)
        for name in (
            "arena",
            "ordblks",
            "smblks",
            "hblks",
            "hblkhd",
            "usmblks",
            "fsmblks",
            "uordblks",
            "fordblks",
            "keepcost",
        )
    ]


def _heap() -> dict:
    """glibc's own figures: what malloc holds from the system and what of it is in use.
    Memory that was freed but not handed back shows as the difference, so a growing
    process can be told from a leaking one. Empty where there is no glibc."""
    try:
        mallinfo2 = ctypes.CDLL(None).mallinfo2
    except (AttributeError, OSError, TypeError):
        return {}
    mallinfo2.restype = _Mallinfo2
    info = mallinfo2()
    megabyte = 1024 * 1024
    return {
        "heldMb": round((info.arena + info.hblkhd) / megabyte, 1),
        "inUseMb": round((info.uordblks + info.hblkhd) / megabyte, 1),
        "freeMb": round(info.fordblks / megabyte, 1),
    }


class _MapPaints(QObject):
    """When the map canvas painted: the frames the eye gets. A clock move only asks for
    one, and several moves can share a repaint when painting is what is slow."""

    def __init__(self, viewport, parent: QObject) -> None:
        super().__init__(parent)
        self.times: deque[float] = deque(maxlen=4000)
        viewport.installEventFilter(self)

    def eventFilter(self, _watched, event) -> bool:
        if event.type() == QEvent.Type.Paint:
            self.times.append(time.monotonic())
        return False


class _WidgetPaints(QObject):
    """Counts every widget's repaints for a while: which panels a moving clock keeps
    painting, each of which waits on Qt's font lock when it draws text during a render."""

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.counts: Counter = Counter()

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Type.Paint:
            names = []
            widget = watched
            while widget is not None and len(names) < 4:
                names.append(widget.objectName() or type(widget).__name__)
                widget = widget.parent()
            self.counts[" < ".join(names)] += 1
        return False


class _StackSampler(threading.Thread):
    """Notes where the main thread is every few milliseconds, from a thread of its own:
    cProfile adds up costs, which hides the one call in five hundred that stalls."""

    def __init__(self, seconds: float, interval: float, depth: int) -> None:
        super().__init__(name="spatial-orbatter-stacks", daemon=True)
        self.samples: list[tuple[float, tuple[str, ...]]] = []
        self._main = threading.main_thread().ident
        self._until = time.monotonic() + seconds
        self._interval = interval
        self._depth = depth

    def run(self) -> None:
        while time.monotonic() < self._until:
            frame = sys._current_frames().get(self._main)
            stack = []
            while frame is not None and len(stack) < self._depth:
                code = frame.f_code
                stack.append(f"{code.co_filename.rsplit('/', 1)[-1]}:{frame.f_lineno}({code.co_name})")
                frame = frame.f_back
            self.samples.append((time.monotonic(), tuple(stack)))
            time.sleep(self._interval)


class Profiler(QObject):
    """A child of the server, so a plugin reload disconnects it."""

    def __init__(self, server: RemoteControlServer, editor) -> None:
        super().__init__(server)
        self.editor = editor
        self._render_started: float | None = None
        self._render_starts = 0
        self._renders: deque[tuple[float, float]] = deque(maxlen=1000)
        self._sampler: cProfile.Profile | None = None
        self._sampled: cProfile.Profile | None = None
        self._stacks: _StackSampler | None = None
        self._widget_paints: _WidgetPaints | None = None
        canvas = iface.mapCanvas()
        self._paints = _MapPaints(canvas.viewport(), self)
        canvas.renderStarting.connect(self._on_render_starting)
        canvas.mapCanvasRefreshed.connect(self._on_render_done)
        # Python's garbage collector stops everything while it runs; a long pause is a hitch.
        self._gc_started: float | None = None
        self._collections: deque[tuple[float, float, int]] = deque(maxlen=1000)
        gc.callbacks.append(self._on_gc)
        self.destroyed.connect(lambda: gc.callbacks.remove(self._on_gc) if self._on_gc in gc.callbacks else None)

    def _on_gc(self, phase: str, info: dict) -> None:
        if phase == "start":
            self._gc_started = time.monotonic()
        elif self._gc_started is not None:
            self._collections.append((self._gc_started, time.monotonic() - self._gc_started, info["generation"]))
            self._gc_started = None

    def _on_render_starting(self) -> None:
        self._render_starts += 1
        self._render_started = time.monotonic()

    def _on_render_done(self) -> None:
        if self._render_started is not None:
            self._renders.append((self._render_started, time.monotonic() - self._render_started))
            self._render_started = None

    def sample(self, params: dict) -> dict:
        """Run cProfile over everything Python does on the main thread for ``seconds``
        (3 unless given), the panels' timers included; ``dev.sample.report`` then lists
        what cost the most."""
        if self._sampler is not None:
            return {"running": True}
        seconds = float(params.get("seconds", 3))
        self._sampled = None
        self._sampler = cProfile.Profile()
        self._sampler.enable()
        QTimer.singleShot(int(seconds * 1000), self._stop_sampling)
        return {"seconds": seconds}

    def _stop_sampling(self) -> None:
        if self._sampler is None:
            return
        self._sampler.disable()
        self._sampled = self._sampler
        self._sampler = None

    def sample_report(self, params: dict) -> dict:
        """The sampled functions by ``sort`` ("cumulative" unless given, or "tottime"),
        the ``limit`` (30) costliest, as pstats prints them."""
        if self._sampled is None:
            return {"running": self._sampler is not None, "lines": []}
        out = io.StringIO()
        stats = pstats.Stats(self._sampled, stream=out)
        stats.sort_stats(params.get("sort") or "cumulative").print_stats(int(params.get("limit", 30)))
        return {"running": False, "lines": out.getvalue().splitlines()}

    def memory(self, params: dict) -> dict:
        """What the process holds now, for finding leaks: resident memory, malloc's held
        and in-use megabytes, the Python objects alive (after a collection unless
        ``collect`` is false) with the ``limit`` (15) commonest types, the project's
        layers and the canvas's items."""
        if params.get("collect", True):
            gc.collect()
        trimmed = heap.trim() if params.get("trim") else None
        objects = gc.get_objects()
        types = Counter(type(each).__name__ for each in objects)
        return {
            **({"trim": trimmed} if trimmed is not None else {}),
            "residentMb": heap.resident_mb(),
            "heap": _heap(),
            "pythonObjects": len(objects),
            "types": dict(types.most_common(int(params.get("limit", 15)))),
            "modules": len(sys.modules),
            "layers": len(QgsProject.instance().mapLayers()),
            "canvasItems": len(iface.mapCanvas().scene().items()),
        }

    def stacks(self, params: dict) -> dict:
        """Note the main thread's Python stack every ``intervalMs`` (5) for ``seconds``
        (10), ``depth`` (8) frames of it; ``dev.stacks.report`` then says where it was
        during the slow clock moves."""
        seconds = float(params.get("seconds", 10))
        self._stacks = _StackSampler(seconds, float(params.get("intervalMs", 5)) / 1000, int(params.get("depth", 8)))
        self._stacks.start()
        return {"seconds": seconds}

    def stacks_report(self, params: dict) -> dict:
        """Each playback frame that took over ``overMs`` (50) while ``dev.stacks``
        sampled, from one clock move to the next, so the repaints between them count:
        how long the move itself took and the stacks the main thread was seen in during
        the frame, the commonest first."""
        sampler = self._stacks
        if sampler is None:
            return {"frames": []}
        samples = list(sampler.samples)
        limit = float(params.get("overMs", 50)) / 1000
        moves = list(self.editor.session.time_moves)
        slow = []
        for (started, cost), (following, _cost) in zip(moves, moves[1:]):
            if following - started < limit:
                continue
            seen = Counter(stack for at, stack in samples if started <= at <= following)
            if seen:
                slow.append(
                    {
                        "ms": round((following - started) * 1000, 1),
                        "moveMs": round(cost * 1000, 1),
                        "stacks": [{"samples": count, "stack": list(stack)} for stack, count in seen.most_common(3)],
                    }
                )
        return {"running": sampler.is_alive(), "samples": len(samples), "frames": slow}

    def repaints(self, params: dict) -> dict:
        """Count each widget's repaints for ``seconds`` (5); ``dev.repaints.report``
        then lists the ``limit`` (25) that painted most, each with its parents."""
        from qgis.PyQt.QtWidgets import QApplication

        if self._widget_paints is None:
            counter = self._widget_paints = _WidgetPaints(self)
            app = QApplication.instance()
            app.installEventFilter(counter)
            QTimer.singleShot(int(float(params.get("seconds", 5)) * 1000), lambda: app.removeEventFilter(counter))
        return {"counting": True}

    def repaints_report(self, params: dict) -> dict:
        counter, self._widget_paints = self._widget_paints, None
        if counter is None:
            return {"widgets": []}
        return {"widgets": [[count, name] for name, count in counter.counts.most_common(int(params.get("limit", 25)))]}

    def paint(self, params: dict) -> dict:
        """What one repaint of the whole map canvas costs: ``count`` (20) of them, one
        after another, the canvas items over the map included."""
        viewport = iface.mapCanvas().viewport()
        costs = []
        for _each in range(int(params.get("count", 20))):
            started = time.perf_counter()
            viewport.repaint()
            costs.append(time.perf_counter() - started)
        return _summary(costs)

    def report(self, params: dict) -> dict:
        """The clock moves, map repaints, canvas renders and garbage collections of the
        last ``seconds`` (all kept unless given); ``reset`` forgets them afterwards. A
        clock move's ``interval`` is the real time between consecutive moves, so
        playback's frame rate, and ``slow`` counts the intervals over 33, 50 and 100 ms,
        the hitches; ``mapPaints`` are the repaints that showed them. Renders ``started``
        more often than they finished were restarted by another change to a layer."""
        moves = list(self.editor.session.time_moves)
        renders = list(self._renders)
        collections = list(self._collections)
        paints = list(self._paints.times)
        if params.get("seconds"):
            since = time.monotonic() - float(params["seconds"])
            moves = [move for move in moves if move[0] >= since]
            renders = [render for render in renders if render[0] >= since]
            collections = [each for each in collections if each[0] >= since]
            paints = [painted for painted in paints if painted >= since]
        intervals = [later[0] - earlier[0] for earlier, later in zip(moves, moves[1:])]
        report = {
            "clockMoves": {
                **_summary([cost for _started, cost in moves]),
                "interval": _summary(intervals),
                "slow": {str(limit): sum(each * 1000 > limit for each in intervals) for limit in (33, 50, 100)},
            },
            "mapPaints": _summary([later - earlier for earlier, later in zip(paints, paints[1:])]),
            "renders": {**_summary([cost for _started, cost in renders]), "started": self._render_starts},
            "garbageCollections": {
                str(generation): _summary([cost for _s, cost, gen in collections if gen == generation])
                for generation in (0, 1, 2)
            },
            "layerRepaints": dict(self.editor.map_layers.repaints_asked),
            "canvasDrawing": iface.mapCanvas().isDrawing(),
            "dayNight": dict(self.editor.day_night.stats),
        }
        if params.get("reset"):
            self.editor.session.time_moves.clear()
            self._renders.clear()
            self._collections.clear()
            self._paints.times.clear()
            self.editor.map_layers.repaints_asked.clear()
            self._render_starts = 0
            for key in self.editor.day_night.stats:
                self.editor.day_night.stats[key] = 0
        return report
