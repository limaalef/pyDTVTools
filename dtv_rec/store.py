"""Estado em disco (um JSON, escrita atômica): agendamentos, histórico, ocorrências já tratadas e gravações em andamento."""
from __future__ import annotations

import copy
import json
import threading
import uuid
from pathlib import Path

from .config import atomic_write

HISTORY_MAX = 300


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()
        self.d = {"schedules": [], "history": [], "handled": {}, "runs": {}, "epg": {}}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k in self.d:
                    if isinstance(raw.get(k), type(self.d[k])):
                        self.d[k] = raw[k]
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            try:                                     # ilegível: guarda uma cópia antes que a próxima gravação a sobrescreva
                import time
                self.path.replace(self.path.with_name(f"{self.path.name}.corrompido-{time.strftime('%Y%m%d_%H%M%S')}"))
            except OSError:
                pass

    def _save(self):
        atomic_write(self.path, json.dumps(self.d, ensure_ascii=False, indent=1))

    # ───────────── agendamentos ─────────────
    def schedules(self) -> list:
        with self.lock:
            return copy.deepcopy(self.d["schedules"])

    def get(self, sid: str):
        with self.lock:
            return next((copy.deepcopy(s) for s in self.d["schedules"] if s.get("id") == sid), None)

    def add(self, s: dict) -> dict:
        with self.lock:
            s = dict(s, id=uuid.uuid4().hex[:8])
            self.d["schedules"].append(s)
            self._save()
            return copy.deepcopy(s)

    def update(self, sid: str, s: dict):
        with self.lock:
            for i, old in enumerate(self.d["schedules"]):
                if old.get("id") == sid:
                    self.d["schedules"][i] = dict(s, id=sid)
                    self._save()
                    return copy.deepcopy(self.d["schedules"][i])
        return None

    def delete(self, sid: str) -> bool:
        with self.lock:
            n = len(self.d["schedules"])
            self.d["schedules"] = [s for s in self.d["schedules"] if s.get("id") != sid]
            if len(self.d["schedules"]) != n:
                self._save()
                return True
        return False

    # ───────────── histórico ─────────────
    def history(self) -> list:
        with self.lock:
            return list(reversed(copy.deepcopy(self.d["history"])))

    def add_history(self, entry: dict):
        with self.lock:
            self.d["history"].append(entry)
            del self.d["history"][:-HISTORY_MAX]
            self._save()

    def remove_history(self, ids) -> int:
        ids = set(ids)
        with self.lock:
            n = len(self.d["history"])
            self.d["history"] = [h for h in self.d["history"] if h.get("id") not in ids]
            if len(self.d["history"]) != n:
                self._save()
            return n - len(self.d["history"])

    def epg(self) -> dict:
        with self.lock:
            return copy.deepcopy(self.d["epg"])

    def set_epg(self, epg: dict):
        with self.lock:
            self.d["epg"] = epg
            self._save()

    # ───────────── ocorrências tratadas / gravações ativas ─────────────
    def is_handled(self, key: str) -> bool:
        with self.lock:
            return key in self.d["handled"]

    def mark_handled(self, key: str, when: str):
        with self.lock:
            self.d["handled"][key] = when
            old = sorted(self.d["handled"].items(), key=lambda kv: kv[1])[:-500]
            for k, _ in old:
                self.d["handled"].pop(k, None)
            self._save()

    def unmark_handled(self, key: str):
        with self.lock:
            if self.d["handled"].pop(key, None) is not None:
                self._save()

    def runs(self) -> dict:
        with self.lock:
            return copy.deepcopy(self.d["runs"])

    def set_runs(self, runs: dict):
        with self.lock:
            self.d["runs"] = runs
            self._save()
