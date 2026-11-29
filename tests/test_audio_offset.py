"""Delay of the audio relative to the video, as the transcode must apply it to the rendered tracks."""
import subprocess
from pathlib import Path

import pytest

import dtv_tools as d
from conftest import need_ffmpeg


def _lav(args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    t = tmp_path_factory.mktemp("off")
    _lav(["-f", "lavfi", "-i", "testsrc=d=3:s=160x120:r=25", "-c:v", "libx264", "-g", "25", str(t / "v.mp4")])
    _lav(["-f", "lavfi", "-i", "sine=d=3", "-c:a", "ac3", str(t / "a.ac3")])
    return t


def _mux(t, name, shift):
    out = t / name
    _lav(["-i", str(t / "v.mp4"), "-itsoffset", str(shift), "-i", str(t / "a.ac3"), "-map", "0:v", "-map", "1:a", "-c", "copy",
          "-avoid_negative_ts", "disabled", str(out)])
    return out


@need_ffmpeg
@pytest.mark.parametrize("shift", [0.26, 0.5, -0.1, 0.0])
def test_offset_read_from_edit_lists(media, shift):
    f = _mux(media, f"s{shift}.mp4", shift)
    off = d.mp4_audio_offset(str(f))
    assert off == pytest.approx(shift, abs=0.002)


@need_ffmpeg
def test_offset_none_without_audio(media):
    assert d.mp4_audio_offset(str(media / "v.mp4")) is None


def _cmd(offset, n=2):
    import argparse
    a = argparse.Namespace(encoder="x265", audio="render", limit=0, container="mkv", max_bitrate=0, crf=None, preset=None,
                           encoder_params="", x265_params="", nvenc_params="", normalize="off")
    items = [{"path": f"/t/a{i}.ac3", "title": f"P{i}"} for i in range(n)]
    return d.build_transcode_cmd("ffmpeg", "/t/in.mp4", Path("/t/out.mkv"), a, dict(d.DEFAULT_HDR10), "1920x1080", False, 1, items, offset, True)


@pytest.mark.parametrize("n", [1, 3])
def test_positive_offset_goes_before_every_rendered_input(n):
    c = _cmd(0.26, n)
    assert c.count("-itsoffset") == n and "-ss" not in c
    for i, x in enumerate(c):
        if x == "-itsoffset":
            assert c[i + 1] == "0.260" and c[i + 2] == "-i" and c[i + 3].endswith(".ac3")


def test_negative_offset_adds_neither_ss_nor_itsoffset():
    c = _cmd(-0.1)
    assert "-itsoffset" not in c and "-ss" not in c    # the stretch is trimmed from the decoded PCM, not here


def test_zero_offset_adds_nothing():
    c = _cmd(0.0)
    assert "-itsoffset" not in c and "-ss" not in c


def test_probe_command_copies_one_second_and_never_encodes():
    import argparse
    a = argparse.Namespace(encoder="x265", audio="render", limit=0, container="mkv", max_bitrate=0, crf=None, preset=None,
                           encoder_params="", x265_params="", nvenc_params="", normalize="off")
    items = [{"path": "/t/a0.ac3", "title": "P0"}]
    c = d.build_transcode_cmd("ffmpeg", "/t/in.mp4", Path("/t/out.mkv"), a, dict(d.DEFAULT_HDR10), None, False, 1, items, 0.2, True,
                              target=Path("/t/x.probe"), probe=True)
    assert c[c.index("-c:v") + 1] == "copy" and "libx265" not in c and "-t" in c and c.count("-itsoffset") == 1


@need_ffmpeg
def test_hidden_preroll_is_replaced_by_a_plain_delay(media, tmp_path):
    """Audio that starts 1.3 s before the video (hidden by the edit list) freezes the picture in players: it must become a delay."""
    import shutil
    mp4box = shutil.which("MP4Box")
    if not mp4box:
        pytest.skip("MP4Box ausente")
    ac = tmp_path / "a.ac3"
    shutil.copy(media / "a.ac3", ac)
    out = tmp_path / "pre.mp4"
    subprocess.run([mp4box, "-add", str(media / "v.mp4") + "#video:id=1", "-add", f"{ac}:delay=-1328#audio:id=2", "-new", str(out)],
                   check=True, capture_output=True)
    assert d.mp4_audio_offset(str(out)) == pytest.approx(-1.328, abs=0.01)
    plan = d.fix_audio_preroll(str(out))
    if plan is None:                                    # AC-3 has no sync list: every sample is a RAP, so the fix finds one at 0
        pytest.fail("pré-roll não corrigido")
    assert d.mp4_audio_offset(str(out)) >= -0.02
    assert d.fix_audio_preroll(str(out)) is None        # idempotent


def test_rendered_audio_is_cut_at_the_end_of_the_video():
    import argparse
    a = argparse.Namespace(encoder="x265", audio="render", limit=0, container="mkv", max_bitrate=0, crf=None, preset=None,
                           encoder_params="", x265_params="", nvenc_params="", normalize="off")
    items = [{"path": "/t/a0.ac3", "title": "P0"}]
    c = d.build_transcode_cmd("ffmpeg", "/t/in.mp4", Path("/t/out.mkv"), a, dict(d.DEFAULT_HDR10), None, False, 0, items, 0.5, False,
                              target=Path("/t/o"), v_dur=20.0)
    assert c[c.index("-t") + 1] == "19.500" and c.index("-t") < c.index("-i", c.index("-itsoffset"))


def test_disk_full_detection_and_message():
    import errno
    import dtv_tools as T
    assert T.disk_full_error(OSError(errno.ENOSPC, "No space left on device"))
    assert T.disk_full_error(T.Fail("ffmpeg falhou: Error writing trailer: No space left on device"))
    assert T.disk_full_error(Exception("There is not enough space on the disk"))
    assert not T.disk_full_error(T.Fail("arquivo não encontrado"))
    assert "Sem espaço em disco" in T.disk_full_message()


def test_disk_full_reported_as_friendly_error(monkeypatch, capsys):
    import json
    import dtv_tools as T

    def boom(args):
        raise T.Fail("ffmpeg terminou com erro: [out#0] Error writing trailer: No space left on device")
    monkeypatch.setattr(T, "cmd_doctor", boom)
    rc = T.main(["doctor", "--json"])
    out = capsys.readouterr().out
    evs = [json.loads(x) for x in out.splitlines() if x.startswith("{")]
    errs = [e for e in evs if e.get("type") == "error"]
    assert rc == 2 and errs and errs[-1]["kind"] == "disk_full" and errs[-1]["message"].startswith("Sem espaço em disco")


def test_lcevc_input_check_sizes(monkeypatch):
    import types
    import dtv_tools as T
    log = ("hasEnhancement 1\nout PTS 0, 3840x2160\nhasEnhancement 1\nout PTS 1, 3840x2160\nhasEnhancement 0\n")
    monkeypatch.setattr(T, "ffmpeg_has_lcevc", lambda ff: True)
    monkeypatch.setattr(T, "sp_run", lambda *a, **k: types.SimpleNamespace(stderr=log))
    r = T.check_lcevc_input("ff", "x.mp4", 3)
    assert r == (3, 2, ["3840x2160"])
    ns = types.SimpleNamespace(size="", no_size_fix=False)
    assert T.pick_size(ns, r) == "3840x2160"
    assert T.pick_size(types.SimpleNamespace(size="", no_size_fix=True), r) is None
    assert T.pick_size(types.SimpleNamespace(size="1920x1080", no_size_fix=False), r) == "1920x1080"
    assert T.pick_size(ns, None) is None
    monkeypatch.setattr(T, "ffmpeg_has_lcevc", lambda ff: False)
    assert T.check_lcevc_input("ff", "x.mp4") is None
