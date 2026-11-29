"""Recuperar gravação (`recover`): journal da captura, leitura da pasta _tmp, detecção do formato e montagem do MP4 final."""
import json
import os
import shutil
import struct
import subprocess
import sys

import pytest

import dtv_tools as d
from conftest import ROOT

SCRIPT = str(ROOT / "dtv_tools.py")
need_tools = pytest.mark.skipif(not (shutil.which("MP4Box") and shutil.which("ffmpeg")) or os.name == "nt",
                                reason="precisa de MP4Box e ffmpeg (e de um script posix como MP4Box falso)")
FPS, N = 25, 75


def make_folder(tmp_path, journal=True, timing=True, subs=False):
    f = tmp_path / "capture_20261128_000302_tmp"
    d.make_tmp_dir(f)                                                         # com a marca de pasta temporária, como a captura faz
    (f / "_realtime_merged.vvc").write_bytes(b"\x00\x00\x00\x01fake-vvc" * 50)
    (f / "_realtime_audio.mhas").write_bytes(b"\xC0\x01\xA5fake-mhas" * 50)
    if timing:
        (f / "_timing.f64").write_bytes(b"".join(struct.pack("<dd", 10.0 + i / FPS, 10.0 + i / FPS) for i in range(N)) + b"\x00\x01\x02")   # + a half-written record
    if journal:
        (f / "capture.json").write_text(json.dumps({
            "format": 1, "layout": "dash-capture", "state": "capturing", "name": "capture_20261128_000302", "out_mp4": str(tmp_path / "capture_20261128_000302.mp4"),
            "want_subs": False, "subtitle_format": "tx3g", "subtitle_sidecar": False, "keep_lead_in": True, "overwrite": False, "vvc_ts": 90000,
            "first_vvc_sec": 10.0, "first_aud_sec": 10.012, "has_audio": True, "subtitle": None}), encoding="utf-8")
    return f


@pytest.fixture
def fake_mp4box(tmp_path):
    """MP4Box falso: devolve um MP4 pronto (feito pelo ffmpeg) no lugar do `-new`, e mostra um progresso."""
    ready = tmp_path / "ready.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=duration=3:size=160x120:rate={FPS}",
                    "-f", "lavfi", "-i", "sine=duration=3", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(ready)], check=True, timeout=120)
    script = tmp_path / "fakebox.py"
    script.write_text(f"#!{sys.executable}\nimport shutil, sys\nprint('(50/100)', flush=True)\nout = sys.argv[sys.argv.index('-new') + 1]\nshutil.copy({str(ready)!r}, out)\n")
    script.chmod(0o755)
    return str(script)


def run(*args):
    r = subprocess.run([sys.executable, SCRIPT, "recover", *args, "--json"], capture_output=True, text=True, timeout=300)
    ev = []
    for ln in r.stdout.splitlines():
        try:
            ev.append(json.loads(ln))
        except ValueError:
            pass
    return r, ev


def test_timing_roundtrip_ignores_half_record(tmp_path):
    f = make_folder(tmp_path)
    td, tp = d.read_timing(f / "_timing.f64")
    assert len(tp) == N and tp[0] == 10.0 and tp[-1] == pytest.approx(10.0 + (N - 1) / FPS) and td == tp
    assert d.read_timing(tmp_path / "nao_existe") == ([], [])


def test_journal_is_atomic_and_updates_only_on_change(tmp_path):
    j = d.CaptureJournal(tmp_path, name="x", first_aud_sec=None)
    assert json.loads((tmp_path / "capture.json").read_text())["state"] == "capturing"
    m = (tmp_path / "capture.json").stat().st_mtime_ns
    j.update(first_aud_sec=None)                                            # igual: não regrava
    assert (tmp_path / "capture.json").stat().st_mtime_ns == m
    j.update(first_aud_sec=1.5, has_audio=True)
    assert json.loads((tmp_path / "capture.json").read_text())["first_aud_sec"] == 1.5
    assert not list(tmp_path.glob("*.part"))


def test_probe_reads_the_dash_capture_folder(tmp_path):
    src = d.recover_probe(make_folder(tmp_path))
    assert src["layout"] == "dash-capture" and src["frames"] == N and src["has_audio"] and src["first_aud_sec"] == 10.012
    assert src["out"] == tmp_path / "capture_20261128_000302.mp4" and src["duration"] == pytest.approx((N - 1) / FPS)


def test_probe_without_journal_is_a_legacy_folder_with_a_warning(tmp_path):
    src = d.recover_probe(make_folder(tmp_path, journal=False, timing=False))
    assert src["frames"] is None and src["timing_p"] == [] and src["name"] == "capture_20261128_000302" and src["out"].parent == tmp_path
    assert any("anterior" in n for n in src["notes"])


def test_unknown_folder_lists_the_accepted_formats(tmp_path):
    (tmp_path / "vazia").mkdir()
    with pytest.raises(d.Fail) as e:
        d.recover_probe(tmp_path / "vazia")
    assert "Captura DASH" in str(e.value)


def test_a_new_layout_is_just_one_more_registered_function(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "RECOVER_LAYOUTS", list(d.RECOVER_LAYOUTS))

    @d.recover_layout("outro", "Outro formato")
    def _outro(folder):
        return {"folder": folder, "marker": True, "notes": []} if (folder / "outro.txt").exists() else None
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "outro.txt").write_text("x")
    src = d.recover_probe(tmp_path / "p")
    assert src["layout"] == "outro" and src["marker"]


@need_tools
def test_scan_reports_without_writing_anything(tmp_path):
    f = make_folder(tmp_path)
    r, ev = run(str(f), "--scan")
    res = next(e for e in ev if e.get("type") == "result")
    info = res["outputs"][0]
    assert r.returncode == 0 and info["kind"] == "recover-scan" and info["frames"] == N and info["audio"] and info["has_timing"]
    assert not (tmp_path / "capture_20261128_000302.mp4").exists()


@need_tools
def test_recover_builds_the_mp4_applies_the_real_timing_and_keeps_the_folder(tmp_path, fake_mp4box):
    f = make_folder(tmp_path)
    r, ev = run(str(f), "--mp4box", fake_mp4box, "--keep-lead-in")
    assert r.returncode == 0, r.stdout[-800:] + r.stderr[-400:]
    res = next(e for e in ev if e.get("type") == "result")
    out = tmp_path / "capture_20261128_000302.mp4"
    assert res["out"] == str(out) and out.is_file() and out.stat().st_size > 1000
    assert not any("Real PTS timing not applied" in n for n in res.get("notes", []))
    assert f.is_dir() and (f / "_realtime_merged.vvc").exists()             # a pasta é mantida por padrão
    rows = dict(res["rows"])
    assert rows["Taxa de quadros"].startswith("25") and "ms" in rows["Atraso do áudio"]


@need_tools
def test_recover_legacy_folder_uses_constant_fps_and_can_delete_the_folder(tmp_path, fake_mp4box):
    f = make_folder(tmp_path, journal=False, timing=False)
    r, ev = run(str(f), "--mp4box", fake_mp4box, "--fps", "50", "--keep-lead-in", "--delete-temp", "-o", str(tmp_path / "saida.mp4"))
    assert r.returncode == 0, r.stdout[-800:]
    res = next(e for e in ev if e.get("type") == "result")
    assert (tmp_path / "saida.mp4").is_file() and not f.exists()
    assert any("tempos reais" in n or "anterior" in n for n in res["notes"])
    assert dict(res["rows"])["Taxa de quadros"].startswith("50")


@need_tools
def test_recover_does_not_overwrite_an_existing_mp4(tmp_path, fake_mp4box):
    f = make_folder(tmp_path)
    (tmp_path / "capture_20261128_000302.mp4").write_bytes(b"meu arquivo")
    r, ev = run(str(f), "--mp4box", fake_mp4box, "--keep-lead-in")
    res = next(e for e in ev if e.get("type") == "result")
    assert r.returncode == 0 and res["out"].endswith("capture_20261128_000302 (1).mp4")
    assert (tmp_path / "capture_20261128_000302.mp4").read_bytes() == b"meu arquivo"


def test_both_layouts_are_registered_and_an_unrelated_folder_lists_them(tmp_path):
    assert [x[0] for x in d.RECOVER_LAYOUTS] == ["dash-capture", "dash-parts"]
    (tmp_path / "Parte 1").mkdir()                       # partes sem segmentos nem MPD: não é uma gravação
    with pytest.raises(d.Fail, match="particionadas"):
        d.recover_probe(tmp_path)
