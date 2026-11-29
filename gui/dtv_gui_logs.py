"""
Registro persistente da interface, para analisar erros e bugs depois.

Cada execução da interface grava UM arquivo `dtv_gui_AAAAMMDD_HHMMSS.log` na pasta de dados do aplicativo (sobrescreva com a variável
DTV_LOG_DIR): cabeçalho com versões e sistema, cada tarefa (comando, linhas de saída com hora, código de saída e duração), erros do Qt e
exceções não tratadas. Os 20 registros mais recentes são mantidos. O menu Ajuda salva um relatório de diagnóstico (.zip) para anexar a um relato.
Caminhos da pasta do usuário são trocados por "~" e o nome do usuário é ocultado no relatório.
"""
from __future__ import annotations

import os
import platform
import sys
import threading
import time
import traceback
import zipfile
from datetime import datetime
from pathlib import Path

KEEP = 20                      # registros de sessões anteriores que ficam guardados
PROGRESS_EVERY_S = 10.0        # o progresso é gravado no máximo a cada tanto (é um evento por quadro)
QUIET_EVENTS = {"progress", "live", "tracks"}   # alto volume: só amostras

_lock = threading.Lock()
_fh = None
_path: Path | None = None
_last_progress = 0.0
_t0 = 0.0


def logs_dir() -> Path:
    env = os.environ.get("DTV_LOG_DIR")
    if env:
        return Path(env)
    try:
        from PySide6.QtCore import QStandardPaths
        base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
        if base:
            return Path(base) / "logs"
    except Exception:
        pass
    return Path.home() / ".dtv_tools" / "logs"


def redact(text: str) -> str:
    """Troca a pasta do usuário por ~ e esconde o nome do usuário (para o relatório poder ser compartilhado)."""
    home = str(Path.home())
    if home and len(home) > 3:
        text = text.replace(home, "~").replace(home.replace("\\", "/"), "~")
    user = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    if len(user) >= 3:
        text = text.replace(user, "<usuário>")
    return text


def current_path() -> Path | None:
    return _path


def write(text: str, tag: str = ""):
    """Uma ou mais linhas com carimbo de hora. Nunca levanta exceção (o registro não pode derrubar a interface)."""
    if _fh is None:
        return
    try:
        stamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        with _lock:
            for line in str(text).splitlines() or [""]:
                _fh.write(f"{stamp} {tag:<6} {line}\n")
            _fh.flush()
    except Exception:
        pass


def header(app_name: str, app_version: str) -> str:
    lines = [f"{app_name} {app_version}", f"Python {sys.version.split()[0]} ({platform.python_implementation()}) em {platform.platform()}",
             f"Executável: {sys.executable}", f"Pasta de trabalho: {os.getcwd()}"]
    try:
        import PySide6
        from PySide6.QtCore import qVersion
        lines.append(f"PySide6 {PySide6.__version__} · Qt {qVersion()}")
    except Exception:
        pass
    for k in ("DTV_TOOLS_CONFIG", "DTV_LOG_DIR", "QT_QPA_PLATFORM"):
        if os.environ.get(k):
            lines.append(f"{k}={os.environ[k]}")
    return "\n".join(lines)


def start(app_name: str = "DTV Tools", app_version: str = "") -> Path | None:
    """Abre o registro desta sessão, instala os ganchos de erro e apaga os registros antigos. Devolve o caminho (None se não deu)."""
    global _fh, _path, _t0
    if _fh is not None:
        return _path
    try:
        d = logs_dir()
        d.mkdir(parents=True, exist_ok=True)
        _path = d / f"dtv_gui_{datetime.now():%Y%m%d_%H%M%S}.log"
        _fh = open(_path, "w", encoding="utf-8", errors="replace", buffering=1)
        _t0 = time.monotonic()
    except OSError:
        _fh = None
        _path = None
        return None
    write(redact(header(app_name, app_version)), "SESSAO")
    _prune(d)
    _install_hooks()
    return _path


def stop():
    global _fh
    if _fh is not None:
        write(f"Sessão encerrada após {time.monotonic() - _t0:.0f} s", "SESSAO")
        try:
            _fh.close()
        except OSError:
            pass
        _fh = None


def _prune(d: Path):
    try:
        files = sorted(d.glob("dtv_gui_*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
        for p in files[KEEP:]:
            p.unlink(missing_ok=True)
    except OSError:
        pass


def _install_hooks():
    prev = sys.excepthook

    def hook(et, ev, tb):
        write("".join(traceback.format_exception(et, ev, tb)), "EXCEC")
        prev(et, ev, tb)

    sys.excepthook = hook
    if hasattr(threading, "excepthook"):
        prev_t = threading.excepthook

        def thook(args):
            write("".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)), "EXCEC")
            prev_t(args)

        threading.excepthook = thook
    try:
        from PySide6.QtCore import qInstallMessageHandler
        qInstallMessageHandler(lambda mode, ctx, msg: write(msg, "QT"))
    except Exception:
        pass


# ───────────── gravação das tarefas (chamado pelo Runner) ─────────────
def job_started(runner: str, job, argv: list):
    write(f"── {job.title} ──", runner)
    write("comando: " + redact(" ".join(str(a) for a in argv)), runner)


def event_line(runner: str, ev_type: str, line: str):
    """Linha da saída do filho; eventos de alto volume só entram como amostra."""
    global _last_progress
    if ev_type in QUIET_EVENTS:
        now = time.monotonic()
        if now - _last_progress < PROGRESS_EVERY_S:
            return
        _last_progress = now
    write(redact(line), runner)


def stderr_line(runner: str, line: str):
    write(redact(line), runner + "!")


def job_finished(runner: str, job, code: int, seconds: float):
    write(f"fim: código {code} em {seconds:.1f} s ({job.title})", runner)


# ───────────── relatório de diagnóstico ─────────────
def diagnostic_zip(dest: Path, app_name: str, app_version: str, extra: dict | None = None) -> Path:
    """Zip com o registro atual, os 3 anteriores e um resumo do ambiente (tudo com os caminhos do usuário ocultados)."""
    d = logs_dir()
    recent = sorted(d.glob("dtv_gui_*.log"), key=lambda p: p.stat().st_mtime, reverse=True)[:4]
    info = [header(app_name, app_version), "", f"Gerado em {datetime.now():%Y-%m-%d %H:%M:%S}"]
    for k, v in (extra or {}).items():
        info += ["", f"[{k}]", str(v)]
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("diagnostico.txt", redact("\n".join(info)))
        for p in recent:
            try:
                z.writestr("registros/" + p.name, redact(p.read_text(encoding="utf-8", errors="replace")))
            except OSError:
                pass
    return dest
