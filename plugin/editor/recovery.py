"""Recovery drafts: unsaved work kept on disk, so a crash or a power cut does not take it.

ORBAT Mapper writes a draft of the open scenario to the browser's database two seconds
after an edit and offers it when the scenario is next opened ("Recover draft"). Here the
draft is a file in the QGIS profile, one per scenario id, written a moment after the
last edit, removed when the scenario is saved or its changes are deliberately dropped,
and offered when its scenario is opened again or, for work that never had a file, when
the editor starts.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import threading
import time
from pathlib import Path

#: The web app's two seconds after an edit; longer for a scenario that takes long to write.
DRAFT_DELAY_MS = 2000
#: A draft is written at most this often, as a multiple of what the last one cost, so a
#: scenario of thousands of units is not stalled by its own safety copy.
DRAFT_COST_FACTOR = 100
#: A draft is written in a quiet moment: this long after the last edit, selection or
#: move of the clock, so the pause it takes falls where the user has paused.
DRAFT_QUIET_S = 1.5
DRAFT_MAX_DELAY_MS = 60_000
#: Edits that keep coming put a draft off no longer than this.
DRAFT_MAX_WAIT_S = 30.0


def default_folder() -> Path:
    from qgis.core import QgsApplication

    return Path(QgsApplication.qgisSettingsDirPath()) / "spatial_orbatter" / "drafts"


class DraftStore:
    """The drafts on disk. ``<key>.json`` is the draft of the work in hand, a scenario as
    it would be saved, with ``<key>.meta.json`` holding what the list needs without
    reading it (its id, name, file and when it was written). A draft found from an
    earlier session is set aside as ``<key>.offered-<when>.json`` before it is offered:
    from then on nothing but the user's answer removes it, and the work that goes on
    meanwhile writes drafts of its own beside it. There can be several set aside for one
    scenario, told apart by ``when``, the meta's ``offered``."""

    def __init__(self, folder: Path | str) -> None:
        self.folder = Path(folder)
        self._writer: threading.Thread | None = None
        #: What the last draft's encoding cost, which holds the interpreter though it
        #: runs in the thread; the session counts it into how long a draft takes.
        self.last_encode_s = 0.0

    @staticmethod
    def _key(scenario_id: str) -> str:
        return hashlib.sha1(str(scenario_id).encode("utf-8"), usedforsecurity=False).hexdigest()[:20]

    def _paths(self, scenario_id: str, offered: int | None = None) -> tuple[Path, Path]:
        stem = self._key(scenario_id) + (f".offered-{int(offered)}" if offered else "")
        return self.folder / f"{stem}.json", self.folder / f"{stem}.meta.json"

    @property
    def busy(self) -> bool:
        return self._writer is not None and self._writer.is_alive()

    def _write_file(self, path: Path, content: dict) -> None:
        partial = path.with_suffix(path.suffix + ".writing")
        # dumps, not dump: one pass in C instead of a Python loop per chunk, which would
        # hold the interpreter, and so the editor, ten times as long.
        text = json.dumps(content, ensure_ascii=False)
        with open(partial, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(partial, path)

    def write(self, scenario: dict, file_path: str, wait: bool = False) -> None:
        """Write ``scenario`` (as ``store.to_scenario`` returns it: nothing in it is the
        store's own) as the draft of the work in hand, in a thread unless ``wait``. Each
        file is written beside itself and moved into place, the scenario before its
        meta, so a listed draft is always whole."""
        meta = {
            "scenarioId": scenario.get("id") or "",
            "name": scenario.get("name") or "",
            "filePath": file_path,
            "savedAt": int(time.time() * 1000),
        }

        def run() -> None:
            draft_path, meta_path = self._paths(meta["scenarioId"])
            with contextlib.suppress(OSError):
                self.folder.mkdir(parents=True, exist_ok=True)
                started = time.perf_counter()
                self._write_file(draft_path, scenario)
                self.last_encode_s = time.perf_counter() - started
                self._write_file(meta_path, meta)

        if wait:
            run()
            return
        self._writer = threading.Thread(target=run, name="spatial-orbatter-draft", daemon=True)
        self._writer.start()

    def wait(self) -> None:
        if self._writer is not None:
            self._writer.join()

    def set_aside(self, scenario_id: str) -> dict | None:
        """Take the scenario's draft out of the way of the drafts the work in hand will
        write, for an offer: its new meta, or None when there is none to move. The meta
        of the set-aside draft is written first, so that a failure half way leaves a
        draft that is still listed, under one name or the other."""
        self.wait()
        draft_path, meta_path = self._paths(scenario_id)
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if not isinstance(meta, dict) or not draft_path.exists():
                return None
            stamp = int(meta.get("savedAt") or time.time() * 1000)
            kept_path, kept_meta_path = self._paths(scenario_id, stamp)
            kept = {**meta, "offered": stamp}
            self._write_file(kept_meta_path, kept)
            os.replace(draft_path, kept_path)
            meta_path.unlink()
        except (OSError, ValueError):
            return None
        return kept

    def remove(self, scenario_id: str, offered: int | None = None) -> None:
        """Delete one draft of the scenario: the one set aside at ``offered``, or without
        it the draft of the work in hand."""
        self.wait()
        for path in self._paths(scenario_id, offered):
            with contextlib.suppress(OSError):
                path.unlink()

    def exists(self, scenario_id: str, offered: int | None = None) -> bool:
        return all(path.exists() for path in self._paths(scenario_id, offered))

    def drafts(self, scenario_id: str | None = None) -> list[dict]:
        """The drafts' metas, newest first, of one scenario or of all; a meta without
        its scenario is skipped."""
        found = []
        with contextlib.suppress(OSError):
            for meta_path in self.folder.glob("*.meta.json"):
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if not isinstance(meta, dict) or (scenario_id is not None and meta.get("scenarioId") != scenario_id):
                    continue
                stamp = meta.get("offered") or None
                # A stamp that is no number is a meta gone wrong: not listed, not fatal.
                if stamp is not None and (isinstance(stamp, bool) or not isinstance(stamp, (int, float))):
                    continue
                if self._paths(meta.get("scenarioId", ""), stamp)[0].exists():
                    found.append(meta)
        return sorted(found, key=lambda meta: meta.get("savedAt") or 0, reverse=True)

    def draft(self, scenario_id: str, offered: int | None = None) -> dict | None:
        """One draft's meta: the one set aside at ``offered``, or the work in hand's."""
        return next(
            (meta for meta in self.drafts(scenario_id) if (meta.get("offered") or None) == (offered or None)), None
        )

    def load(self, scenario_id: str, offered: int | None = None) -> dict | None:
        try:
            scenario = json.loads(self._paths(scenario_id, offered)[0].read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return scenario if isinstance(scenario, dict) else None


def next_delay_ms(last_cost_s: float) -> int:
    """How long after an edit the next draft is written: the web app's two seconds, more
    when writing one takes long."""
    return int(min(DRAFT_MAX_DELAY_MS, max(DRAFT_DELAY_MS, last_cost_s * 1000 * DRAFT_COST_FACTOR)))


def same_work(draft: dict, scenario: dict) -> bool:
    """Whether a draft holds nothing the scenario does not: the two compared without the
    dates a save stamps on them (getScenarioComparisonKey)."""

    def comparable(value: dict) -> dict:
        return {key: item for key, item in value.items() if key != "meta"}

    return comparable(draft) == comparable(scenario)
