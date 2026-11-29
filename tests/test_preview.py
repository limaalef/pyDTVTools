"""Video preview of the Cut MP4 page: filter chain, ffplay tool lookup, still frames and the player command."""
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

import dtv_tools as d
from conftest import ROOT, need_ffmpeg

SCRIPT = str(ROOT / "dtv_tools.py")


@pytest.fixture(autouse=True)
def clear_filters():
    d._FF_FILTERS.clear()
    yield
    d._FF_FILTERS.clear()


def _fake_filters(monkeypatch, names):
    monkeypatch.setattr(d, "ffmpeg_filters", lambda exe: set(names))


def test_chain_full(monkeypatch):
    _fake_filters(monkeypatch, {"lcevc", "zscale", "tonemap"})
    vf, left = d.preview_vf(["x"], 960)
    assert vf.startswith("lcevc,scale=960:-2")
    assert "tonemap=tonemap=hable" in vf and "zscale=p=bt709" in vf and vf.endswith("format=yuv420p")
    assert left == []


def test_chain_without_lcevc_and_tonemap_says_what_is_missing(monkeypatch):
    _fake_filters(monkeypatch, {"scale"})
    vf, left = d.preview_vf(["x"], 640)
    assert "lcevc" not in vf and "tonemap" not in vf and vf == "scale=640:-2:flags=bilinear"
    assert len(left) == 2 and "lcevc" in left[0] and "zscale" in left[1]


def test_chain_options_off(monkeypatch):
    _fake_filters(monkeypatch, {"lcevc", "zscale", "tonemap"})
    vf, left = d.preview_vf(["x"], 960, lcevc=False, tone=False)
    assert vf == "scale=960:-2:flags=bilinear" and left == []


def test_unlistable_build_is_trusted(monkeypatch):
    _fake_filters(monkeypatch, set())          # could not list the filters: do not drop anything silently
    vf, _ = d.preview_vf(["x"], 960)
    assert vf.startswith("lcevc,") and "tonemap" in vf


def test_play_command_is_audio_free_and_bounded():
    cmd = d.play_cmd("ffplay", "a.mp4", 12.5, 20.0, "scale=1280:-2", "t")
    assert cmd[0] == "ffplay" and "-an" in cmd and "-autoexit" in cmd
    assert cmd[cmd.index("-ss") + 1] == "12.500" and cmd[cmd.index("-t") + 1] == "7.500"
    assert cmd[-2:] == ["-i", "a.mp4"] and cmd[cmd.index("-vf") + 1] == "scale=1280:-2"
    assert "-ss" not in d.play_cmd("ffplay", "a.mp4", 0, None, "x", "t") and "-t" not in d.play_cmd("ffplay", "a.mp4", 0, None, "x", "t")


def test_ffplay_is_optional_and_found_next_to_ffmpeg(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "TOOLS_DIR", tmp_path / "nada")
    monkeypatch.setenv("PATH", str(tmp_path / "vazio"))
    assert d.TOOL_DEFS["ffplay"]["optional"] and d.optional_tool("ffplay", "") is None
    exe = ".exe" if os.name == "nt" else ""
    for n in ("ffmpeg", "ffplay"):
        f = tmp_path / "bin" / (n + exe)
        f.parent.mkdir(exist_ok=True)
        f.write_text("#!/bin/sh\n")
        f.chmod(f.stat().st_mode | stat.S_IEXEC)
    d._CFG_CACHE["cfg"] = {"ffmpeg": str(tmp_path / "bin" / ("ffmpeg" + exe))}      # ffmpeg known only through the config file
    d._TOOL_CACHE.clear()
    path, src = d.find_tool("ffplay", "")
    assert Path(path).parent == (tmp_path / "bin").resolve() and "ffmpeg" in src


def test_describe_lists_new_commands_and_tool():
    desc = d.describe()
    assert {"preview", "play"} <= set(desc["commands"])
    assert desc["tools"]["ffplay"]["flag"] == "--ffplay"
    flags = {f for o in desc["commands"]["play"]["options"] for f in o["flags"]}
    assert {"--ffplay", "--ffmpeg", "--start", "--end", "--width"} <= flags
    assert "preview" in desc["features"]


def _run(*args):
    r = subprocess.run([sys.executable, SCRIPT, *args, "--json"], capture_output=True, text=True, timeout=300)
    evs = [json.loads(x) for x in r.stdout.splitlines() if x.startswith("{")]
    return r.returncode, evs


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    t = tmp_path_factory.mktemp("pv")
    out = t / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=d=4:s=320x180:r=25", "-c:v", "libx264", "-g", "25", str(out)], check=True)
    return out


@need_ffmpeg
def test_preview_extracts_scaled_frames(clip, tmp_path):
    rc, evs = _run("preview", str(clip), "--time", "0.5", "--time", "00:00:03", "--width", "160", "--no-lcevc", "--no-tonemap", "--outdir", str(tmp_path))
    res = next(e for e in evs if e["type"] == "result")
    assert rc == 0 and [o["index"] for o in res["previews"]] == [0, 1]
    from PIL import Image
    for o in res["previews"]:
        assert os.path.isabs(o["path"]) and Image.open(o["path"]).size == (160, 90)


@need_ffmpeg
def test_preview_fails_clearly_for_missing_file(tmp_path):
    rc, evs = _run("preview", str(tmp_path / "x.mp4"), "--time", "1", "--outdir", str(tmp_path))
    assert rc != 0 and any(e["type"] == "error" and "não encontrado" in e.get("msg", e.get("message", "")) for e in evs)


@need_ffmpeg
@pytest.mark.skipif(os.name == "nt", reason="the stub player is a shell script")
def test_play_runs_player_with_the_stretch(clip, tmp_path):
    log = tmp_path / "args.txt"
    stub = tmp_path / "ffplay_stub.sh"
    stub.write_text(f"#!/bin/sh\necho \"$@\" > '{log}'\nexit 0\n")
    stub.chmod(0o755)
    rc, evs = _run("play", str(clip), "--start", "1", "--end", "3", "--ffplay", str(stub), "--no-lcevc", "--no-tonemap")
    assert rc == 0 and any(e["type"] == "result" for e in evs)
    got = log.read_text()
    assert "-ss 1.000" in got and "-t 2.000" in got and "-an" in got and "scale=1280:-2" in got


@need_ffmpeg
@pytest.mark.skipif(os.name == "nt", reason="the stub player is a shell script")
def test_play_reports_player_failure(clip, tmp_path):
    stub = tmp_path / "bad.sh"
    stub.write_text("#!/bin/sh\necho boom >&2\nexit 3\n")
    stub.chmod(0o755)
    rc, evs = _run("play", str(clip), "--ffplay", str(stub), "--no-lcevc", "--no-tonemap")
    assert rc != 0 and any("boom" in json.dumps(e) for e in evs if e["type"] == "error")


def test_play_without_ffplay_names_the_option(clip, tmp_path):
    rc, evs = _run("play", str(clip), "--ffplay", str(tmp_path / "nope"))
    assert rc != 0 and any("--ffplay" in json.dumps(e) for e in evs if e["type"] == "error")
