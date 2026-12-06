import json
import shutil
import subprocess

import pytest

import dtv_tools as d
from conftest import need_ffmpeg, need_mp4box, run_cli


def _pts(path, stream="v:0"):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", stream, "-show_entries", "packet=pts_time",
                        "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    return sorted(float(x.strip(",")) for x in r.stdout.split() if x.strip(","))


@need_mp4box
def test_retime_from_real_pts_after_mp4box_constant_fps(tmp_path):
    """MP4Box makes a constant-fps file from a raw stream; retime must apply a gap + offset taken from the source clock."""
    raw = tmp_path / "v.h264"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=duration=4:size=320x240:rate=25",
                    "-c:v", "libx264", "-bf", "0", "-g", "25", "-pix_fmt", "yuv420p", "-f", "h264", str(raw)], check=True)
    out = tmp_path / "o.mp4"
    subprocess.run(["MP4Box", "-add", f"{raw}:fps=25", "-new", str(out)], check=True, capture_output=True)
    n = len(d.mp4_tables(str(out))[0]["sizes"])
    assert n == 100
    dts = [100.0 + i / 25 + (0.5 if i >= 50 else 0) for i in range(n)]       # a half-second hole after frame 50
    res = d.retime_mp4_tracks(str(out), {1: (dts, list(dts))}, dts[0])
    assert res == {1: "ok"}
    p = _pts(out)
    assert p[0] == pytest.approx(0.0, abs=1e-6)
    assert p[50] == pytest.approx(2.5, abs=1e-3)                               # hole preserved
    assert subprocess.run(["ffmpeg", "-v", "error", "-i", str(out), "-f", "null", "-"], capture_output=True).returncode == 0


@need_mp4box
def test_retime_refuses_sample_count_mismatch(tmp_path):
    raw = tmp_path / "v.h264"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=duration=2:size=160x120:rate=25",
                    "-c:v", "libx264", "-g", "25", "-f", "h264", str(raw)], check=True)
    out = tmp_path / "o.mp4"
    subprocess.run(["MP4Box", "-add", f"{raw}:fps=25", "-new", str(out)], check=True, capture_output=True)
    before = out.read_bytes()
    res = d.retime_mp4_tracks(str(out), {1: ([0.0, 0.04], [0.0, 0.04])}, 0.0)
    assert "differs" in res[1]
    assert out.read_bytes() == before                                           # untouched


@need_mp4box
def test_cut_timeline_and_list_idr(sample_mp4):
    idr, total, n, ts, notes = d.cut_timeline(str(sample_mp4))
    assert n == 500 and total == pytest.approx(20.0)
    assert [round(x[0], 2) for x in idr[:3]] == [0.0, 2.0, 4.0]
    assert {x[2] for x in idr} == {"IDR"}
    rc, out, ev = run_cli("mp4-cut", sample_mp4, "--list-idr", "--progress-json")
    res = [e for e in ev if e["type"] == "result"][0]
    assert rc == 0 and len(res["scan"]["idr"]) == 10 and res["scan"]["duration"] == pytest.approx(20.0)


@need_mp4box
def test_cut_lossless_snap_and_av_fix(sample_mp4, tmp_path):
    out = tmp_path / "cut.mp4"
    rc, text, ev = run_cli("mp4-cut", sample_mp4, "-s", "7.3", "-e", "15.2", "-o", out, "--progress-json")
    assert rc == 0, text
    res = [e for e in ev if e["type"] == "result"][0]
    c = res["outputs"][0]
    assert (c["kind"], c["start"], c["end"]) == ("cut", 8.0, 16.0) and c["path"] == str(out)
    assert "CORRIGIDO" in text or "em sincronia" in text                                # the 0.5 s audio delay is kept in sync
    assert "o corte começa exatamente no IDR escolhido" in text
    v = _pts(out)
    assert v[0] == pytest.approx(0.0, abs=0.1) and v[-1] == pytest.approx(7.96, abs=0.1)
    # --snap
    out2 = tmp_path / "cut2.mp4"
    rc, text, ev = run_cli("mp4-cut", sample_mp4, "-s", "7.3", "-e", "15.2", "-o", out2, "--snap", "prev", "--end-snap", "next", "--progress-json")
    c = [e for e in ev if e["type"] == "result"][0]["outputs"][0]
    assert (c["start"], c["end"]) == (6.0, 16.0)


@need_mp4box
def test_cut_never_overwrites_without_flag(sample_mp4, tmp_path):
    out = tmp_path / "x.mp4"
    run_cli("mp4-cut", sample_mp4, "-s", "2", "-e", "6", "-o", out)
    first = out.read_bytes()
    rc, text, ev = run_cli("mp4-cut", sample_mp4, "-s", "2", "-e", "8", "-o", out)
    assert rc == 0 and out.read_bytes() == first and (tmp_path / "x (1).mp4").exists()
    rc, text, ev = run_cli("mp4-cut", sample_mp4, "-s", "2", "-e", "8", "-o", out, "--overwrite")
    assert out.read_bytes() != first
    rc, text, ev = run_cli("mp4-cut", sample_mp4, "-s", "2", "-e", "8", "-o", sample_mp4, "--overwrite")
    assert rc == 2 and "sobrescreveria o de entrada" in text


@need_mp4box
def test_cut_validations_and_odd_names(sample_mp4, tmp_path):
    rc, text, ev = run_cli("mp4-cut", sample_mp4, "-s", "30", "-e", "40", "--progress-json")
    assert rc == 2 and any(e["type"] == "error" for e in ev)
    rc, text, ev = run_cli("mp4-cut", sample_mp4, "-s", "1", "--progress-json")
    assert rc == 2 and "em pares" in next(e for e in ev if e["type"] == "error")["message"]
    odd = tmp_path / "a#b:c.mp4"
    odd.write_bytes(sample_mp4.read_bytes())
    rc, text, ev = run_cli("mp4-cut", odd, "-s", "2", "-e", "6", "--progress-json")
    assert rc == 0, text
    assert [e for e in ev if e["type"] == "result"][0]["outputs"][0]["size"] > 0


# ── corte com margem de áudio ──
def test_plan_audio_margin():
    import dtv_tools as T
    cands = [0, 40, 80, 120]
    assert T.plan_audio_margin(cands, 83, 110, 200) == (80, 120)
    assert T.plan_audio_margin(cands, 0, 30, 200) == (0, 40)           # sem ponto antes: fica o próprio início
    assert T.plan_audio_margin(cands, 85, 150, 200) == (80, 150)       # sem ponto depois: fica o próprio fim


@pytest.mark.skipif(not (shutil.which("MP4Box") and shutil.which("ffmpeg")), reason="precisa de MP4Box e ffmpeg")
def test_audio_margin_hidden_by_edit_list(tmp_path, monkeypatch):
    import subprocess
    import dtv_tools as T
    src = tmp_path / "src.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=25", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
                    "-t", "20", "-c:v", "libx264", "-g", "50", "-keyint_min", "50", "-sc_threshold", "0", "-pix_fmt", "yuv420p", "-c:a", "aac", str(src)], check=True)
    monkeypatch.setattr(T, "audio_margin_candidates", lambda path, tr, lo, hi: [k for k in range(max(0, lo), hi + 1) if k % 40 == 0])
    _, total, _, _, _ = T.cut_timeline(str(src))
    narrow, wide = tmp_path / "n.mp4", tmp_path / "w.mp4"
    ok, _ = T.cut_segment("MP4Box", src, narrow, 6.0, 12.0, total)
    assert ok
    shutil.copy(narrow, wide)
    lines = T.apply_audio_margin("MP4Box", str(src), str(wide), 6.0)
    assert any("margem de" in x for x in lines), lines
    tn = next(t for t in T.mp4_tables(str(narrow)) if t["handler"] == "soun")
    tw = next(t for t in T.mp4_tables(str(wide)) if t["handler"] == "soun")
    assert len(tw["sizes"]) > len(tn["sizes"])                         # amostras extras gravadas
    k = next(i for i in range(len(tw["sizes"])) if tw["sizes"][i:i + 6] == tn["sizes"][:6])
    assert abs(T.mp4_present(tw, k) - T.mp4_present(tn, 0)) < 0.002    # a amostra original continua tocando no mesmo instante
    vw = next(t for t in T.mp4_tables(str(wide)) if t["handler"] == "vide")
    assert abs(sum(e["seg"] for e in tw["elst"]) / tw["mvts"] - sum(e["seg"] for e in vw["elst"]) / vw["mvts"]) < 0.01   # o áudio termina com o vídeo


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="precisa do ffmpeg")
def test_encode_audio_keeps_the_playable_span(tmp_path):
    import subprocess
    import dtv_tools as T
    wav = tmp_path / "a.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "10", str(wav)], check=True)
    out = tmp_path / "a.m4a"
    T.encode_audio("ffmpeg", wav, out, "aac", None, 8.0, trim_s=2.0)     # dur = trecho que toca; o início aparado não faz parte dele
    d = T.media_duration("ffmpeg", out)
    assert 7.9 <= d <= 8.1, d


# ── atraso manual do áudio no corte ──
def _audio_play(path):
    """(silêncio no começo, duração que toca do áudio, duração que toca do vídeo) em segundos."""
    tabs = d.mp4_tables(str(path))
    a = next(t for t in tabs if t["handler"] == "soun")
    v = next(t for t in tabs if t["handler"] == "vide")
    empty = d.mp4_edit_info(a)[0]
    return empty, sum(e["seg"] for e in a["elst"]) / a["mvts"], sum(e["seg"] for e in v["elst"]) / v["mvts"]


@need_mp4box
@pytest.mark.parametrize("ms", [300, -300, 2500, -2500])
def test_cut_manual_audio_offset_picks_audio_from_source_without_gaps(sample_mp4, tmp_path, ms):
    out = tmp_path / "o.mp4"
    rc, text, ev = run_cli("mp4-cut", sample_mp4, "-s", "6", "-e", "14", "-o", out, "--audio-offset", str(ms), "--progress-json")
    assert rc == 0, text
    sync = [e for e in ev if e["type"] == "result"][0]["sync"]
    assert any("atraso manual" in x and "sem silêncio" in x for x in sync), sync
    rel, _ = d.av_measure(str(sample_mp4), str(out), 8.0)
    drift = next(r["drift_ms"] for r in rel if r["handler"] == "soun")
    assert drift == pytest.approx(ms, abs=2.0)                       # +ms = áudio ms mais tarde que na origem (pega o de ms antes)
    empty, a_len, v_len = _audio_play(out)
    assert empty == 0                                                # nada de silêncio no começo
    assert a_len == pytest.approx(v_len, abs=0.002)                  # e o áudio vai até o fim do vídeo
    assert _pts(out)[0] == pytest.approx(0.0, abs=0.1)               # o vídeo não mexe


@need_mp4box
def test_cut_manual_audio_offset_works_without_audio_margin_and_zero_is_default(sample_mp4, tmp_path):
    out = tmp_path / "o.mp4"
    rc, text, ev = run_cli("mp4-cut", sample_mp4, "-s", "6", "-e", "14", "-o", out, "--no-audio-margin", "--audio-offset", "120", "--progress-json")
    assert rc == 0, text
    rel, _ = d.av_measure(str(sample_mp4), str(out), 8.0)
    assert next(r["drift_ms"] for r in rel if r["handler"] == "soun") == pytest.approx(120, abs=2.0)
    assert _audio_play(out)[0] == 0
    p = d.build_parser()
    assert p.parse_args(["mp4-cut", "x.mp4"]).audio_offset == 0.0
    assert p.parse_args(["mp4-cut", "x.mp4", "--audio-offset", "-120"]).audio_offset == -120.0
    assert p.parse_args(["mp4-cut", "x.mp4", "--atraso-audio", "35.5"]).audio_offset == 35.5


@need_mp4box
def test_cut_manual_audio_offset_beyond_source_is_reported_not_silent(sample_mp4, tmp_path):
    out = tmp_path / "o.mp4"
    rc, text, ev = run_cli("mp4-cut", sample_mp4, "-s", "6", "-e", "14", "-o", out, "--audio-offset", "30000", "--progress-json")
    assert rc == 0, text
    sync = [e for e in ev if e["type"] == "result"][0]["sync"]
    assert any("fora do áudio da origem" in x for x in sync), sync
    # perto do começo: a origem não tem áudio antes de 0, então o relatório diz quanto fica em silêncio
    out2 = tmp_path / "o2.mp4"
    rc, text, ev = run_cli("mp4-cut", sample_mp4, "-s", "0", "-e", "8", "-o", out2, "--audio-offset", "800", "--progress-json")
    sync = [e for e in ev if e["type"] == "result"][0]["sync"]
    assert any("silêncio só onde a origem não tem áudio" in x for x in sync), sync


@need_mp4box
def test_cut_falls_back_to_preroll_fix_when_margin_fails(sample_mp4, tmp_path, monkeypatch):
    """Sem a margem (MP4Box recuou demais, etc.), o áudio escondido que sobrou no começo é aparado, em vez de ficar segundos de pré-roll."""
    import dtv_tools as T
    calls = []
    monkeypatch.setattr(T, "apply_audio_margin", lambda *a, **k: ["áudio 2: margem não aplicada (o áudio da origem não cobre os pontos de sincronismo necessários)"])
    real = T.fix_audio_preroll
    monkeypatch.setattr(T, "fix_audio_preroll", lambda path, *a, **k: calls.append(path) or real(path, *a, **k))
    out = tmp_path / "o.mp4"
    args = T.build_parser().parse_args(["mp4-cut", str(sample_mp4), "-s", "6", "-e", "14", "-o", str(out)])
    T.cmd_mp4_cut(args)
    assert calls == [str(out)] and out.exists()
