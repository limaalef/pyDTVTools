"""O servidor de gravação (dtv_rec) visto pela GUI: processo filho, sondagem do estado e comandos de uma execução.

Mesma regra do resto da GUI: nada do dtv_rec é importado; tudo é processo filho (`python -m dtv_rec ...`, ou `DTV-Tools.exe --rec ...`
no app congelado) mais HTTP em 127.0.0.1. O arquivo de configuração é do dtv_rec (`config show` / `config set`), a mesma que o serviço lê.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

from dtv_gui_runner import hide_console

ROOT = Path(__file__).resolve().parent.parent


def rec_command():
    """(executável, argumentos iniciais, pasta de trabalho) do dtv_rec."""
    if getattr(sys, "frozen", False):
        return sys.executable, ["--rec"], str(Path(sys.executable).parent)
    exe = sys.executable
    if os.name == "nt" and exe.lower().endswith("pythonw.exe"):
        alt = exe[:-len("pythonw.exe")] + "python.exe"
        exe = alt if os.path.isfile(alt) else exe
    return exe, ["-m", "dtv_rec"], str(ROOT)


def http_json(url: str, method: str = "GET", timeout: float = 3):
    req = urllib.request.Request(url, data=b"{}" if method != "GET" else None, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


class RecController(QObject):
    reported = Signal(object)       # dict de /api/status, ou None se nada responde na porta
    exited = Signal(int)
    output = Signal(str)
    _invoke = Signal(object)        # entrega, no thread da interface, o resultado de algo feito em outro thread

    def __init__(self, parent=None):
        super().__init__(parent)
        self.proc: QProcess | None = None
        self.port = 8999
        self._polling = False
        self._invoke.connect(lambda fn: fn())

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def running(self) -> bool:
        return self.proc is not None and self.proc.state() != QProcess.ProcessState.NotRunning

    # ── processo do servidor ──
    def start(self) -> None:
        exe, pre, cwd = rec_command()
        self.proc = QProcess(self)
        self.proc.setProgram(exe)
        self.proc.setArguments(pre + ["serve", "--port", str(self.port)])
        self.proc.setWorkingDirectory(cwd)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        hide_console(self.proc)
        self.proc.readyRead.connect(lambda: self.output.emit(bytes(self.proc.readAll()).decode("utf-8", "replace")))
        self.proc.finished.connect(lambda code, _st: self.exited.emit(int(code)))
        self.proc.start()

    def stop(self, kill_after_s: int = 120) -> None:
        """Parada graciosa: o servidor para e empacota as gravações em andamento; só mata se passar de `kill_after_s`."""
        threading.Thread(target=self._shutdown_request, daemon=True).start()
        if self.proc:
            QTimer.singleShot(kill_after_s * 1000, lambda p=self.proc: p.kill() if p.state() != QProcess.ProcessState.NotRunning else None)

    def _shutdown_request(self):
        try:
            http_json(self.base + "/api/shutdown", "POST")
        except (urllib.error.URLError, OSError, ValueError):
            pass

    def shutdown_blocking(self, wait_s: int = 30) -> None:
        """Ao fechar a janela: pede a parada e espera um pouco (o servidor empacota as gravações antes de sair)."""
        if not self.running():
            return
        self._shutdown_request()
        if not self.proc.waitForFinished(wait_s * 1000):
            self.proc.kill()
            self.proc.waitForFinished(2000)

    # ── sondagem ──
    def poll(self) -> None:
        if self._polling:
            return
        self._polling = True

        def work():
            try:
                self.reported.emit(http_json(self.base + "/api/status", timeout=2))
            except (urllib.error.URLError, OSError, ValueError):
                self.reported.emit(None)
            finally:
                self._polling = False
        threading.Thread(target=work, daemon=True).start()

    def tv_action(self, action: str, done) -> None:
        """open-app / reboot: pela API do servidor se ele roda (que recusa o reboot durante uma gravação); senão pela linha de comando."""
        if self.running() or self.server_reachable():
            def work():
                try:
                    http_json(f"{self.base}/api/tv/{action}", "POST", timeout=70)
                    res = (0, "", "")
                except urllib.error.HTTPError as e:
                    try:
                        msg = json.loads(e.read().decode("utf-8")).get("error", "")
                    except (ValueError, OSError):
                        msg = ""
                    res = (1, "", msg or f"Erro {e.code}")
                except (urllib.error.URLError, OSError, ValueError) as e:
                    res = (1, "", str(e))
                self._invoke.emit(lambda: done(*res))
            threading.Thread(target=work, daemon=True).start()
        else:
            self.run_cli(["tv", action], done)

    def server_reachable(self) -> bool:
        try:
            http_json(self.base + "/api/status", timeout=1)
            return True
        except (urllib.error.URLError, OSError, ValueError):
            return False

    # ── comandos de uma execução (config, check, service) ──
    def run_cli(self, args: list, done, stdin_text: str | None = None) -> None:
        exe, pre, cwd = rec_command()
        p = QProcess(self)
        p.setProgram(exe)
        p.setArguments(pre + args)
        p.setWorkingDirectory(cwd)
        hide_console(p)
        p.finished.connect(lambda code, _st, p=p: (done(int(code), bytes(p.readAllStandardOutput()).decode("utf-8", "replace"),
                                                      bytes(p.readAllStandardError()).decode("utf-8", "replace")), p.deleteLater()))
        p.errorOccurred.connect(lambda err, p=p: done(-1, "", p.errorString()) if err == QProcess.ProcessError.FailedToStart else None)
        p.start()
        if stdin_text is not None:            # a senha do serviço vai pela entrada padrão (nunca pela linha de comando)
            p.write((stdin_text + "\n").encode("utf-8"))
            p.closeWriteChannel()
