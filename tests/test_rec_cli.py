"""Linha de comando do dtv_rec como processo de verdade (o que a GUI e o serviço executam)."""
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rec_fakes as F  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def run(args, home, **kw):
    env = dict(os.environ, DTV_REC_HOME=str(home), PYTHONPATH=str(ROOT), PYTHONIOENCODING="utf-8")
    return subprocess.run([sys.executable, "-m", "dtv_rec"] + args, capture_output=True, text=True, env=env, cwd=str(ROOT), timeout=60, **kw)


@pytest.fixture
def rig(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    adb = F.make_adb(tmp_path / "adb")
    dtv = F.make_dtv(tmp_path)
    fake = F.FakeTv(tmp_path / "adb", select_delay=0.1)
    fake.set_epg(datetime.now())
    port = fake.start()
    cfg = run(["config", "set", "device=192.168.0.20", f"adb={adb}", f"api_port={port}", f"dtv_tools={dtv}", f"save_dir={tmp_path / 'out'}"], home)
    assert cfg.returncode == 0, cfg.stderr
    yield home, fake, tmp_path
    fake.stop()


def test_config_set_validates_and_shows(rig):
    home, *_ = rig
    r = run(["config", "set", "folga_antes=999"], home)
    assert r.returncode == 2 and "folga_antes" in r.stderr
    r = run(["config", "set", "semigual"], home)
    assert r.returncode == 2
    d = json.loads(run(["config", "show"], home).stdout)
    assert d["device"] == "192.168.0.20" and d["folga_antes"] == 2 and d["tune_lead"] == 30


def test_check_json_ensures_adb_and_forward(rig):
    home, fake, tmp = rig
    r = run(["check", "--json"], home)
    d = json.loads(r.stdout)
    assert d["adb"] and d["connected"] and d["forward"] and not d["api"] and d["ok"] is False and r.returncode == 1     # app fechado
    (tmp / "adb" / "app_open").write_text("1")
    r = run(["check", "--json"], home)
    assert json.loads(r.stdout)["ok"] is True and r.returncode == 0
    assert "tcp:" in (tmp / "adb" / "forwards").read_text()


def start_server(home):
    env = dict(os.environ, DTV_REC_HOME=str(home), PYTHONPATH=str(ROOT), PYTHONIOENCODING="utf-8")
    p = subprocess.Popen([sys.executable, "-m", "dtv_rec", "serve", "--port", "0"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
                         cwd=str(ROOT))
    line = p.stdout.readline()
    m = re.search(r"http://127\.0\.0\.1:(\d+)", line)
    assert m, line
    return p, int(m.group(1))


def test_serve_stops_gracefully_through_the_api(rig):
    home, *_ = rig
    p, port = start_server(home)
    try:
        st = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=5).read())
        assert st["version"] and st["runs"] == []
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/shutdown", b"{}", {"Content-Type": "application/json"}, method="POST")
        assert urllib.request.urlopen(req, timeout=5).status == 200
        out, _ = p.communicate(timeout=20)
        assert p.returncode == 0 and "Servidor parado." in out
    finally:
        if p.poll() is None:
            p.kill()


@pytest.mark.skipif(os.name == "nt", reason="SIGINT para um filho sem console é diferente no Windows (lá o WinSW usa Ctrl+C no console)")
def test_serve_sigint_packages_a_running_recording(rig):
    home, fake, tmp = rig
    (tmp / "adb" / "app_open").write_text("1")
    p, port = start_server(home)
    try:
        now = datetime.now().replace(second=0, microsecond=0)
        body = {"nome": "Via CLI", "canal_id": "urn:tv30:globospo", "canal_nome": "Globo DTV+", "data": now.strftime("%Y-%m-%d"), "dias": [],
                "ini": now.strftime("%H:%M"), "fim": datetime.fromtimestamp(now.timestamp() + 600).strftime("%H:%M"),
                "antes": 0, "depois": 0, "ativo": True}
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/schedules", json.dumps(body).encode(), {"Content-Type": "application/json"}, method="POST")
        assert urllib.request.urlopen(req, timeout=5).status == 201
        end = time.time() + 20
        while time.time() < end:
            st = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=5).read())
            if any(r["state"] == "recording" and r["live"].get("recorded") for r in st["runs"]):
                break
            time.sleep(0.3)
        else:
            raise AssertionError("não começou a gravar")
        p.send_signal(signal.SIGINT)                      # como o Ctrl+C do WinSW / do terminal
        out, _ = p.communicate(timeout=30)
        assert p.returncode == 0 and "Servidor parado." in out
        files = list((tmp / "out").glob("*Via CLI.mp4"))
        assert len(files) == 1 and files[0].stat().st_size > 0          # a gravação foi parada e empacotada, não perdida
        hist = json.loads((home / "state.json").read_text())["history"]
        assert hist[-1]["nome"] == "Via CLI" and hist[-1]["estado"] in ("stopped", "interrupted")
    finally:
        if p.poll() is None:
            p.kill()


def test_service_xml_command_prints_valid_xml(tmp_path):
    r = run(["service", "xml"], tmp_path)
    assert r.returncode == 0 and "<id>DTVRec</id>" in r.stdout and "-m dtv_rec serve" in r.stdout
    r = run(["service", "status"], tmp_path)
    assert (r.returncode == 2 and "Windows" in r.stderr) or os.name == "nt"
