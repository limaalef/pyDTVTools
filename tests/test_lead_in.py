"""Capture start: trimming what does not match between video and audio (frames before the first IRAP, audio before its first RAP)."""
import hashlib
import shutil
import subprocess

import pytest

import dtv_tools as d

need_tools = pytest.mark.skipif(not (shutil.which("MP4Box") and shutil.which("ffmpeg")), reason="precisa de MP4Box e ffmpeg")


def sh(*cmd, cwd=None):
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, cwd=cwd, timeout=300)
    assert r.returncode == 0, (cmd, r.stderr[-400:])
    return r


def fake_tables(v_sync, a_sync, v_empty=0.0, a_empty=0.0, n_v=240, n_a=300):
    """Video 60 fps (timescale 60000), audio 48 kHz / 1024: just the fields plan_lead_in reads."""
    v = {"id": 1, "handler": "vide", "ts": 60000, "mvts": 600, "elst": [], "dts": [i * 1000 for i in range(n_v)], "ctts": None,
         "sync": v_sync, "dts_end": n_v * 1000}
    a = {"id": 2, "handler": "soun", "ts": 48000, "mvts": 600, "elst": [], "dts": [i * 1024 for i in range(n_a)], "ctts": None,
         "sync": a_sync, "dts_end": n_a * 1024}
    if v_empty:
        v["elst"] = [{"seg": int(v_empty * 600), "mt": -1, "off": 0, "sz": 4}, {"seg": 999, "mt": 0, "off": 0, "sz": 4}]
    if a_empty:
        a["elst"] = [{"seg": int(a_empty * 600), "mt": -1, "off": 0, "sz": 4}, {"seg": 999, "mt": 0, "off": 0, "sz": 4}]
    return [v, a]


def test_plan_nothing_to_trim_when_both_start_on_a_random_access_point():
    assert d.plan_lead_in(fake_tables([0, 120], [0, 94])) is None


def test_plan_video_lead_in_only():
    p = d.plan_lead_in(fake_tables([35, 155], [0, 94]))
    assert p["start"][1] == 35 and p["t0"] == pytest.approx(35 / 60)
    assert p["start"][2] == 0 and p["dropped"] == {1: 35}               # audio from its sample 0: the edit list trims it


def test_plan_audio_without_access_point_moves_the_video_to_the_next_irap():
    p = d.plan_lead_in(fake_tables([0, 120, 240], [67, 161]))           # first audio RAP at 1.43 s, video IRAPs at 0 / 2.0 / 4.0 s
    assert p["t0"] == pytest.approx(2.0, abs=1e-3) and p["start"][1] == 120
    assert p["start"][2] == 67 and p["a_rap"] == pytest.approx(67 * 1024 / 48000)


def test_plan_picks_the_last_audio_rap_before_the_start():
    p = d.plan_lead_in(fake_tables([50, 170], [0, 94, 188]))            # t0 = 0.83 s; audio RAPs at 0 / 2.0 s
    assert p["start"][2] == 0


def test_plan_gives_up_without_a_usable_irap():
    assert d.plan_lead_in(fake_tables([0], [250])) is None


def frame_hashes(ff, path, n=3):
    r = subprocess.run([ff, "-v", "error", "-i", str(path), "-map", "0:v:0", "-frames:v", str(n), "-vf", "scale=64:36,format=gray", "-f", "rawvideo", "-"],
                       capture_output=True, timeout=120)
    raw = r.stdout
    sz = 64 * 36
    return [hashlib.md5(raw[i * sz:(i + 1) * sz]).hexdigest() for i in range(len(raw) // sz)]


@need_tools
def test_trim_keeps_tracks_together_and_drops_the_bytes(tmp_path):
    ff = shutil.which("ffmpeg")
    sh(ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=30:duration=12", "-f", "lavfi", "-i", "sine=duration=12",
       "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "30", "-keyint_min", "30", "-sc_threshold", "0", "-bf", "2", "-c:a", "aac", "v.mp4", cwd=tmp_path)
    (tmp_path / "s.srt").write_text("1\n00:00:01,000 --> 00:00:03,000\nA\n\n2\n00:00:05,000 --> 00:00:07,000\nB\n\n3\n00:00:09,000 --> 00:00:11,000\nC\n", encoding="utf-8")
    sh("MP4Box", "-add", "v.mp4", "-add", "s.srt:lang=por:hdlr=sbtl", "-new", "full.mp4", cwd=tmp_path)
    full = tmp_path / "full.mp4"
    want = frame_hashes(ff, full, 200)
    tabs = d.mp4_tables(str(full))
    vt = next(t for t in tabs if t["handler"] == "vide")
    at = next(t for t in tabs if t["handler"] == "soun")
    j = next(k for k in vt["sync"] if d.mp4_present(vt, k) >= 3.0 - 1e-6)           # IRAP at 3.0 s
    st = next(t for t in tabs if t["handler"] == "sbtl")
    t0 = d.mp4_present(vt, j)
    plan = {"t0": t0, "start": {vt["id"]: j, at["id"]: 0, st["id"]: d.text_track_start(st, t0)}, "dropped": {vt["id"]: j}}
    out = tmp_path / "cut.mp4"
    shutil.copy(full, out)
    d.mp4_trim_head(str(out), plan)
    gone = sum(vt["sizes"][:j])
    assert out.stat().st_size <= full.stat().st_size - gone * 0.8                      # the dropped samples are not left behind
    t2 = d.mp4_tables(str(out))
    v2 = next(t for t in t2 if t["handler"] == "vide")
    a2 = next(t for t in t2 if t["handler"] == "soun")
    s2 = next(t for t in t2 if t["handler"] == "sbtl")
    assert len(v2["dts"]) == len(vt["dts"]) - j and d.mp4_present(v2, v2["sync"][0]) == pytest.approx(0.0, abs=1e-3)
    assert d.mp4_present(a2, 0) == pytest.approx(-plan["t0"], abs=0.03)               # audio from its sample 0, hidden by the edit
    assert d.mp4_audio_offset(str(out)) == pytest.approx(-plan["t0"], abs=0.03)       # what the transcode reads: drop that stretch
    assert [round(x / 1000, 1) for x in s2["dts"]][:2] == pytest.approx([0.0, 2.0], abs=0.05)   # cue B at 5 s -> 2 s; A (1-3 s) ends before the start
    got = frame_hashes(ff, out, 200)
    assert got[:3] == want[j:j + 3]                                                    # same pictures, starting at the IRAP
    r = subprocess.run([ff, "-v", "error", "-i", str(out), "-f", "null", "-"], capture_output=True, text=True)
    assert r.returncode == 0 and not r.stderr.strip()
    info = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,start_time", "-of", "csv=p=0", str(out)], capture_output=True, text=True).stdout
    for line in info.split():
        assert abs(float(line.split(",")[1])) < 0.05


@need_tools
def test_trim_lead_in_is_a_noop_on_a_clean_file(tmp_path):
    ff = shutil.which("ffmpeg")
    sh(ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=30:duration=3", "-c:v", "libx264", "-g", "30", "v.mp4", cwd=tmp_path)
    before = (tmp_path / "v.mp4").read_bytes()
    assert d.trim_lead_in(str(tmp_path / "v.mp4")) is None
    assert (tmp_path / "v.mp4").read_bytes() == before


@need_tools
def test_trim_lead_in_end_to_end_on_a_capture_that_starts_mid_gop(tmp_path):
    """Starts a file at a non-IRAP frame (like a capture) and lets trim_lead_in find and remove the lead-in by itself."""
    ff = shutil.which("ffmpeg")
    sh(ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=30:duration=10", "-f", "lavfi", "-i", "sine=duration=10",
       "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "30", "-keyint_min", "30", "-sc_threshold", "0", "-bf", "0", "-c:a", "aac", "v.mp4", cwd=tmp_path)
    (tmp_path / "s.srt").write_text("1\n00:00:01,000 --> 00:00:03,000\nA\n\n2\n00:00:05,000 --> 00:00:07,000\nB\n", encoding="utf-8")
    sh("MP4Box", "-add", "v.mp4", "-add", "s.srt:lang=por:hdlr=sbtl", "-new", "full.mp4", cwd=tmp_path)
    tabs = d.mp4_tables(str(tmp_path / "full.mp4"))
    vt = next(t for t in tabs if t["handler"] == "vide")
    at = next(t for t in tabs if t["handler"] == "soun")
    st = next(t for t in tabs if t["handler"] == "sbtl")
    t0 = d.mp4_present(vt, 15)
    mid = tmp_path / "mid.mp4"                                           # begins 15 frames into the first GOP
    shutil.copy(tmp_path / "full.mp4", mid)
    d.mp4_trim_head(str(mid), {"t0": t0, "start": {vt["id"]: 15, at["id"]: 0, st["id"]: d.text_track_start(st, t0)}, "dropped": {vt["id"]: 15}})
    assert d.mp4_tables(str(mid))[0]["sync"][0] == 15                    # the lead-in a capture has
    plan = d.trim_lead_in(str(mid))
    assert plan and plan["dropped"][1] == 15 and "quadro(s) de vídeo" in plan["text"]
    t2 = d.mp4_tables(str(mid))
    v2 = next(t for t in t2 if t["handler"] == "vide")
    assert v2["sync"][0] == 0 and d.mp4_present(v2, 0) == pytest.approx(0.0, abs=1e-3)
    assert d.trim_lead_in(str(mid)) is None                              # nothing left to trim: the second pass is a no-op
    r = subprocess.run([ff, "-v", "error", "-i", str(mid), "-f", "null", "-"], capture_output=True, text=True)
    assert r.returncode == 0 and not r.stderr.strip()
    assert not (tmp_path / "mid.mp4.trimmed").exists()


def test_verify_trim_flags_a_file_that_does_not_start_on_an_irap():
    tabs = [{"id": 1, "handler": "vide", "ts": 60000, "mvts": 600, "elst": [], "dts": [0, 1000, 2000], "ctts": None, "sync": [1]}]
    bad = d.verify_trim(tabs, {"start": {}}, {1: 3})
    assert any("IRAP" in b for b in bad)
