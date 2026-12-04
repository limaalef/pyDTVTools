"""Uma gravação = um processo `dtv_tools dash-capture ... --json --control` (como a GUI faz com as outras tarefas).

Parar: `{"cmd":"stop"}` no stdin; a captura para e ainda empacota o MP4. Se este servidor morrer, o fim do stdin tem o mesmo efeito.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

from .tv import NO_WINDOW


def dtv_tools_cmd(cfg) -> list:
    given = cfg["dtv_tools"]
    if given:
        return [sys.executable, given] if given.lower().endswith(".py") else [given]
    if getattr(sys, "frozen", False):
        return [sys.executable, "--cli"]
    return [sys.executable, str(Path(__file__).resolve().parent.parent / "dtv_tools.py")]


def hms(seconds: float) -> str:
    s = max(1, int(seconds))
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


class Capture:
    def __init__(self, cfg, url: str, save_dir, save_name: str, limit_s: float):
        self.cfg = cfg
        self.url, self.save_dir, self.save_name, self.limit_s = url, str(save_dir), save_name, limit_s
        self.proc = None
        self.live: dict = {}
        self.out = ""
        self.errors: list = []
        self.stderr_tail: deque = deque(maxlen=40)
        self.stop_sent = False
        self.started = 0.0

    def argv(self) -> list:
        a = dtv_tools_cmd(self.cfg) + ["dash-capture", self.url, "--save-dir", self.save_dir, "--save-name", self.save_name,
                                       "--live-record-limit", hms(self.limit_s)]
        if self.cfg["tmp_dir"]:
            a += ["--tmpdir", self.cfg["tmp_dir"]]
        return a + ["--json", "--control"]

    def start(self):
        Path(self.save_dir).mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        if self.cfg["tools_config"]:
            env["DTV_TOOLS_CONFIG"] = self.cfg["tools_config"]
        env["PYTHONIOENCODING"] = "utf-8"
        self.proc = subprocess.Popen(self.argv(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                                     creationflags=NO_WINDOW)
        self.started = time.time()
        threading.Thread(target=self._read_out, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()

    def _read_out(self):
        for raw in self.proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            t = ev.get("type")
            if t == "live" and ev.get("phase") == "capture":
                self.live = ev
            elif t == "result" and ev.get("out"):
                self.out = ev["out"]
            elif t == "error":
                self.errors.append(str(ev.get("message") or ev.get("kind") or "erro"))

    def _read_err(self):
        for raw in self.proc.stderr:
            self.stderr_tail.append(raw.decode("utf-8", "replace").rstrip())

    def poll(self):
        """Código de saída, ou None enquanto roda. Só considera o fim depois de lidos os eventos finais."""
        code = self.proc.poll() if self.proc else -1
        if code is not None:
            time.sleep(0.05)        # deixa o leitor de stdout drenar o `result`
        return code

    def stop(self):
        self.stop_sent = True
        try:
            self.proc.stdin.write(b'{"cmd":"stop"}\n')
            self.proc.stdin.flush()
        except (OSError, ValueError, AttributeError):
            pass

    def kill(self):
        try:
            self.proc.kill()
        except (OSError, AttributeError):
            pass

    def error_text(self) -> str:
        return (self.errors[-1] if self.errors else "") or " ".join(l for l in list(self.stderr_tail)[-3:] if l)[:300]
