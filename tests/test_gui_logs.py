"""Registro persistente da interface: arquivo da sessão, amostragem do progresso, rotação e o relatório de diagnóstico."""
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "gui"))
import dtv_gui_logs as L  # noqa: E402


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setenv("DTV_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    L._fh = None
    p = L.start("DTV Tools", "9.9")
    yield p
    L.stop()


def test_session_file_has_header_jobs_and_errors(session):
    class J:
        title = "Teste"
    L.job_started("main", J, ["python", "dtv_tools.py", "doctor"])
    L.event_line("main", "log", '{"type":"log","msg":"oi"}')
    L.stderr_line("main", "boom")
    L.job_finished("main", J, 3, 1.5)
    L.stop()
    t = session.read_text(encoding="utf-8")
    assert "DTV Tools 9.9" in t and "comando: python dtv_tools.py doctor" in t and "main!" in t and "fim: código 3 em 1.5 s" in t


def test_progress_is_sampled(session):
    for i in range(500):
        L.event_line("main", "progress", f'{{"type":"progress","pct":{i}}}')
    L.stop()
    assert session.read_text(encoding="utf-8").count('"type":"progress"') <= 2


def test_old_sessions_are_pruned(tmp_path, monkeypatch):
    d = tmp_path / "logs"
    d.mkdir()
    for i in range(L.KEEP + 5):
        (d / f"dtv_gui_20200101_0000{i:02d}.log").write_text("x")
    monkeypatch.setenv("DTV_LOG_DIR", str(d))
    L._fh = None
    L.start("x", "1")
    L.stop()
    assert len(list(d.glob("dtv_gui_*.log"))) <= L.KEEP + 1


def test_diagnostic_zip_hides_the_user_path(session, tmp_path):
    L.write(f"arquivo em {Path.home()}/Vídeos/x.mp4", "main")
    out = L.diagnostic_zip(tmp_path / "d.zip", "DTV Tools", "9.9", {"Ferramentas": f"{Path.home()}/tools/MP4Box"})
    with zipfile.ZipFile(out) as z:
        names = z.namelist()
        text = "".join(z.read(n).decode("utf-8") for n in names)
    assert "diagnostico.txt" in names and any(n.startswith("registros/") for n in names)
    assert str(Path.home()) not in text and "~/Vídeos/x.mp4" in text


def test_exceptions_reach_the_log(session):
    try:
        raise ValueError("falha de teste")
    except ValueError:
        sys.excepthook(*sys.exc_info())
    L.stop()
    assert "falha de teste" in session.read_text(encoding="utf-8")
