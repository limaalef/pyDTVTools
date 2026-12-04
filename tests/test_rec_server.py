"""Pilha completa: servidor HTTP + motor + Tv + adb falso + API da TV falsa + dash-capture falso (processo de verdade)."""
import http.client
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rec_fakes as F  # noqa: E402

from dtv_rec.config import Config  # noqa: E402
from dtv_rec.engine import Engine  # noqa: E402
from dtv_rec.server import App, make_server, serve_in_thread  # noqa: E402
from dtv_rec.store import Store  # noqa: E402
from dtv_rec.tv import Tv  # noqa: E402


class Client:
    def __init__(self, port):
        self.port = port

    def call(self, method, path, body=None, headers=None, host=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": host or f"127.0.0.1:{self.port}"}
        if body is not None or method != "GET":
            h["Content-Type"] = "application/json"        # como a página: sempre JSON nas escritas
        h.update(headers or {})
        c.request(method, path, json.dumps(body) if body is not None else None, h)
        r = c.getresponse()
        raw = r.read()
        c.close()
        try:
            return r.status, json.loads(raw)
        except ValueError:
            return r.status, raw


@pytest.fixture
def stack(tmp_path):
    adb = F.make_adb(tmp_path / "adb")
    dtv = F.make_dtv(tmp_path)
    tv_fake = F.FakeTv(tmp_path / "adb", select_delay=0.2)
    tv_fake.set_epg(datetime.now())
    tv_port = tv_fake.start()
    cfg = Config(tmp_path / "c.json")
    cfg.update({"device": "192.168.0.20", "adb": adb, "api_port": tv_port, "dtv_tools": dtv, "save_dir": str(tmp_path / "out"), "port": 8787})
    store = Store(tmp_path / "s.json")
    eng = Engine(cfg, store, Tv(cfg))
    srv = make_server(App(cfg, store, Tv(cfg), eng), 0)
    serve_in_thread(srv)
    eng.start()
    yield Client(srv.server_address[1]), eng, tv_fake, tmp_path, cfg
    eng.stop(wait_s=5)
    srv.shutdown()
    tv_fake.stop()


def sched(**kw):
    now = datetime.now().replace(second=0, microsecond=0)
    d = {"nome": "Programa teste", "canal_id": "urn:tv30:globospo", "canal_nome": "Globo DTV+", "data": now.strftime("%Y-%m-%d"), "dias": [],
         "ini": (now - timedelta(minutes=1)).strftime("%H:%M"), "fim": (now + timedelta(minutes=8)).strftime("%H:%M"), "antes": 0, "depois": 0, "ativo": True}
    d.update(kw)
    return d


def wait(fn, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.2)
    raise AssertionError("não aconteceu a tempo")


def test_static_page_and_guards(stack):
    c, *_ = stack
    st, body = c.call("GET", "/")
    assert st == 200 and b"DTV+ Recording Server" in body
    assert c.call("GET", "/app.js")[0] == 200 and c.call("GET", "/app.css")[0] == 200
    assert c.call("GET", "/../dtv_tools.py")[0] == 404 and c.call("GET", "/.x")[0] == 404
    assert c.call("GET", "/api/status", host="evil.example:80")[0] == 403                          # DNS rebinding
    assert c.call("POST", "/api/schedules", sched(), headers={"Origin": "https://evil.example"})[0] == 403   # outro site
    st, _ = c.call("POST", "/api/schedules", {}, headers={"Content-Type": "text/plain"})
    assert st == 415
    assert c.call("GET", "/api/nada")[0] == 404


def test_validation_and_conflict_errors(stack):
    c, *_ = stack
    st, d = c.call("POST", "/api/schedules", sched(nome=""))
    assert st == 400 and "nome" in d["error"]
    now = datetime.now()
    ok = sched(ini=(now + timedelta(hours=2)).strftime("%H:%M"), fim=(now + timedelta(hours=3)).strftime("%H:%M"), data=(now + timedelta(days=1)).strftime("%Y-%m-%d"))
    assert c.call("POST", "/api/schedules", ok)[0] == 201
    st, d = c.call("POST", "/api/schedules", dict(ok, canal_id="urn:tv30:outro", canal_nome="Outro"))
    assert st == 409 and "Sobrepõe" in d["error"]
    assert c.call("PUT", "/api/schedules/00000000", ok)[0] == 404


def test_channels_epg_hardware_config(stack):
    c, eng, tv_fake, tmp, cfg = stack
    eng.refresh_link()
    tv_fake.adb_dir.joinpath("app_open").write_text("1")
    st, ch = c.call("GET", "/api/channels")
    assert st == 200 and {x["nome"] for x in ch} == {"mais br", "Globo DTV+", "Outro DTV+"}
    st, epg = c.call("GET", "/api/epg?canal=urn:tv30:globospo")
    assert st == 200 and [p["nome"] for p in epg["programas"]] == ["Programa no ar", "Programa seguinte"]   # o encerrado não aparece
    assert epg["programas"][0]["duracao_min"] == 45
    st, hw = c.call("GET", "/api/hardware")
    assert st == 200 and hw["sinal"]["strengthPercent"] == [60, 63]
    got = c.call("PUT", "/api/config", {"folga_antes": 3, "adb": "/bin/evil", "lan": True, "lan_user": "x"})[1]
    assert got["folga_antes"] == 3 and got["folga_depois"] == 5 and got["device"] == "192.168.0.20" and got["save_dir"] == cfg["save_dir"]
    assert "adb" not in got and "lan" not in got and "lan_hash" not in got                              # a web não mexe no que é sensível
    assert cfg["adb"] != "/bin/evil" and cfg["lan"] is False                                              # a web não troca o executável do adb nem abre a rede local
    assert c.call("PUT", "/api/config", {"folga_antes": 999})[0] == 400


def test_record_now_from_api_then_stop_and_package(stack):
    c, eng, tv_fake, tmp, cfg = stack
    st, s = c.call("POST", "/api/schedules", sched())
    assert st == 201
    run = wait(lambda: next((r for r in c.call("GET", "/api/status")[1]["runs"] if r["state"] == "recording" and r["live"].get("recorded")), None))
    assert tv_fake.selected == ["urn:tv30:globospo"] and run["nome"] == "Programa teste"
    items = c.call("GET", "/api/schedules")[1]
    assert items[0]["run_state"] == "recording" and items[0]["id"] == s["id"]
    assert c.call("POST", f"/api/runs/{run['id']}/stop", {})[0] == 200
    h = wait(lambda: c.call("GET", "/api/history")[1])
    assert h[0]["estado"] == "stopped" and h[0]["nome"] == "Programa teste" and Path(h[0]["arquivo"]).is_file()
    assert "20" in Path(h[0]["arquivo"]).name and Path(h[0]["arquivo"]).parent == tmp / "out"
    assert c.call("POST", f"/api/runs/{run['id']}/stop", {})[0] == 404                                  # já terminou
    assert c.call("GET", "/api/status")[1]["tv_busy"] is False


def test_failed_capture_goes_to_history(stack, monkeypatch):
    c, eng, tv_fake, tmp, cfg = stack
    monkeypatch.setenv("FAKE_DTV_FAIL", "1")
    c.call("POST", "/api/schedules", sched())
    h = wait(lambda: c.call("GET", "/api/history")[1])
    assert h[0]["estado"] == "failed" and "MP4Box" in h[0]["mensagem"]


def test_toggle_and_delete(stack):
    c, *_ = stack
    now = datetime.now() + timedelta(days=2)
    s = c.call("POST", "/api/schedules", sched(data=now.strftime("%Y-%m-%d"), ini="10:00", fim="11:00"))[1]
    assert c.call("POST", f"/api/schedules/{s['id']}/active", {"ativo": False})[1]["ativo"] is False
    assert c.call("DELETE", f"/api/schedules/{s['id']}")[0] == 200
    assert c.call("GET", "/api/schedules")[1] == []


def test_keep_alive_connection_survives_unread_bodies(stack):
    """Regressão: o corpo de um POST não lido sujava a requisição seguinte na mesma conexão (501 '{}GET')."""
    c, *_ = stack
    conn = http.client.HTTPConnection("127.0.0.1", c.port, timeout=10)
    h = {"Content-Type": "application/json"}
    for path in ("/api/runs/00000000/stop", "/api/schedules/00000000/active", "/api/nada"):
        conn.request("POST", path, json.dumps({"ativo": True}), h)
        r = conn.getresponse()
        r.read()
        assert r.status in (404, 200)
        conn.request("GET", "/api/status")
        r = conn.getresponse()
        assert r.status == 200 and json.loads(r.read())["version"]
    conn.request("POST", "/api/schedules", "x" * 200_000, h)
    assert conn.getresponse().status == 413
    conn.close()


def test_shutdown_endpoint_sets_stop_event_and_is_guarded(stack):
    c, eng, *_ = stack
    assert c.call("POST", "/api/shutdown", {}, headers={"Origin": "https://evil.example"})[0] == 403
    assert c.call("POST", "/api/shutdown", {})[0] == 200
