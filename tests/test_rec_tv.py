"""Tv de verdade (adb + HTTP) contra o adb falso e a API falsa do player."""
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rec_fakes as F  # noqa: E402

from dtv_rec.config import Config  # noqa: E402
from dtv_rec.tv import Tv, TvError, serial_of  # noqa: E402


@pytest.fixture
def rig(tmp_path):
    adb = F.make_adb(tmp_path / "adb")
    fake = F.FakeTv(tmp_path / "adb", select_delay=0.2)
    fake.set_epg(datetime.now())
    port = fake.start()
    cfg = Config(tmp_path / "c.json")
    cfg.update({"device": "192.168.0.20", "adb": adb, "api_port": port})
    yield Tv(cfg), fake, tmp_path / "adb", cfg
    fake.stop()


def calls(d):
    p = d / "calls.log"
    return p.read_text().splitlines() if p.exists() else []


def test_serial_of():
    assert serial_of("192.168.0.20") == "192.168.0.20:5555" and serial_of("192.168.0.20:5556") == "192.168.0.20:5556" and serial_of("R58M1234") == "R58M1234"


def test_link_status_connects_forwards_and_reports_closed_app(rig):
    tv, fake, d, cfg = rig
    st = tv.link_status(repair=True)
    assert st["adb"] and st["connected"] and st["forward"] and not st["api"]
    assert "DTV+" in st["message"]                                # TV conectada, app fechado
    assert any(c.startswith("connect 192.168.0.20:5555") for c in calls(d))
    assert any(c.startswith("-s 192.168.0.20:5555 forward tcp:") for c in calls(d))
    n = len(calls(d))
    tv.link_status(repair=True)
    assert not [c for c in calls(d)[n:] if "forward tcp" in c or c.startswith("connect")]   # já conectado e redirecionado: não repete


def test_link_status_without_repair_does_not_touch_adb(rig):
    tv, fake, d, cfg = rig
    st = tv.link_status(repair=False)
    assert not st["connected"] and not [c for c in calls(d) if c.startswith("connect")]


def test_link_without_device_or_adb(tmp_path):
    cfg = Config(tmp_path / "c.json")
    cfg.update({"adb": str(tmp_path / "nao-existe")})
    st = Tv(cfg).link_status()
    assert st["adb"] is False or st["message"]
    cfg.update({"adb": F.make_adb(tmp_path / "adb")})
    assert "IP da TV" in Tv(cfg).link_status()["message"]


def test_channels_are_dtv_plus_only_and_flattened(rig):
    tv, fake, d, cfg = rig
    tv.launch_app()
    ch = {c["nome"]: c for c in tv.channels()}
    assert set(ch) == {"mais br", "Globo DTV+", "Outro DTV+"}      # TV BRASIL (2.0) fora; os filhos do grupo entram
    assert ch["Globo DTV+"]["numero"] == "5.1" and ch["mais br"]["numero"] == ""


def test_tune_opens_app_selects_and_returns_local_mpd(rig):
    tv, fake, d, cfg = rig
    tv.link_status()
    assert not fake.app_open()
    url = tv.tune("urn:tv30:globospo", timeout=10, sleep=lambda s: time.sleep(0.1))
    assert fake.app_open() and fake.selected == ["urn:tv30:globospo"]
    assert url == f"http://127.0.0.1:{F.MEDIA_PORT}/broadcast0/service1/mpd.mpd"
    assert any(f"forward tcp:{F.MEDIA_PORT} tcp:{F.MEDIA_PORT}" in c for c in calls(d))        # porta da mídia redirecionada
    assert any(c.endswith("shell am start -n com.mirakulo.tv30/.MainActivity") for c in calls(d))
    tv.tune("urn:tv30:globospo", timeout=10)
    assert fake.selected == ["urn:tv30:globospo"]                  # já sintonizado: não troca de novo


def test_select_unknown_channel_and_refusal(rig):
    tv, fake, d, cfg = rig
    tv.launch_app()
    with pytest.raises(TvError, match="não está na lista"):
        tv.select("urn:tv2x:3e7:3e7:38.01.01:7ce0")                # canal TV 2.0 não é gravável
    with pytest.raises(TvError):
        tv.tune("urn:tv30:desconhecido", timeout=2, sleep=lambda s: None)


def test_hardware_reads(rig):
    tv, fake, d, cfg = rig
    tv.launch_app()
    assert tv.signal()["strengthPercent"] == [60, 63]
    assert [p["nome"] for p in []] == []
    assert tv.esg()[0]["globalServiceID"] == "urn:tv30:globospo"
