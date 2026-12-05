"""Recursos recentes do dtv_rec: desativar/reativar, EPG x agendamentos, nome dos arquivos, sintonia ao abrir o app, PATH do serviço,
senha e acesso pela rede local, pasta de gravação, estado corrompido e a formatação do sinal na página."""
import base64
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rec_fakes as F  # noqa: E402
from test_rec_engine import SCHED, FakeCapture, env, run_of, until  # noqa: E402,F401  (env é uma fixture)

from dtv_rec import naming  # noqa: E402
from dtv_rec.config import Config, search_path  # noqa: E402
from dtv_rec.engine import Conflict, Engine  # noqa: E402
from dtv_rec.server import App, make_server, serve_in_thread  # noqa: E402
from dtv_rec.store import Store  # noqa: E402
from dtv_rec.tv import Tv, TvError  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


# ───────────── desativar e reativar ─────────────
def test_deactivate_stops_and_packages_running_recording(env):
    eng, clock, tv, store, _ = env
    s = eng.save_schedule(SCHED)
    clock.at("2026-12-01 19:20:00")
    until(eng, lambda: run_of(eng) and run_of(eng).state == "recording")
    cap = FakeCapture.made[0]
    eng.set_active(s["id"], False)
    assert cap.stop_sent and run_of(eng).state == "packaging"          # parou e está empacotando (o MP4 fica com o que já foi gravado)
    cap.finish()
    eng.tick()
    assert run_of(eng).state == "stopped" and store.get(s["id"])["ativo"] is False


def test_deactivate_before_start_cancels_the_pending_run(env):
    eng, clock, tv, store, _ = env
    s = eng.save_schedule(SCHED)
    clock.at("2026-12-01 19:07:40")
    until(eng, lambda: run_of(eng) and run_of(eng).state == "ready")
    eng.set_active(s["id"], False)
    assert run_of(eng).state == "cancelled" and not FakeCapture.made


def test_reactivate_inside_window_starts_recording(env):
    eng, clock, tv, store, _ = env
    s = eng.save_schedule(dict(SCHED, ativo=False))
    clock.at("2026-12-01 19:20:00")
    eng.tick()
    assert not eng.runs
    eng.set_active(s["id"], True)
    until(eng, lambda: run_of(eng) and run_of(eng).state == "recording")
    assert len(FakeCapture.made) == 1


def test_reactivate_does_not_start_over_another_channel_recording(env):
    eng, clock, tv, store, _ = env
    eng.save_schedule(dict(SCHED, nome="A", ini="19:00", fim="19:50", antes=0))
    clock.at("2026-12-01 19:10:00")
    until(eng, lambda: run_of(eng) and run_of(eng).state == "recording")
    b = store.add(dict(SCHED, nome="B", canal_id="urn:o", canal_nome="Outro", ativo=False, ini="19:05", fim="19:45"))
    with pytest.raises(Conflict, match="Sobrepõe"):                          # a TV só toca um canal: reativar por cima de outro canal é recusado
        eng.set_active(b["id"], True)
    eng.tick()
    assert [r.sched["nome"] for r in eng.runs.values() if r.state == "recording"] == ["A"] and len(FakeCapture.made) == 1
    assert store.get(b["id"])["ativo"] is False


# ───────────── EPG x agendamentos ─────────────
def _z(s):
    return datetime.fromisoformat(s).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _epg(eng, store, programs):
    store.set_epg({"atualizado": "2026-12-01T10:00:00", "servicos": {"urn:g": [
        {"id": f"p{i}", "programName": n, "dateTimeIni": _z(a), "dateTimeEnd": _z(b)} for i, (n, a, b) in enumerate(programs)]}})


def test_epg_marks_every_program_covered_by_a_schedule_ignoring_margins(env):
    eng, clock, tv, store, _ = env
    clock.at("2026-12-01 10:00:00")
    _epg(eng, store, [("P1", "2026-12-01 14:00", "2026-12-01 15:30"), ("P2", "2026-12-01 15:30", "2026-12-01 17:00"),
                      ("P3", "2026-12-01 17:00", "2026-12-01 18:00"), ("P0", "2026-12-01 12:30", "2026-12-01 14:00")])
    eng.save_schedule(dict(SCHED, ini="14:00", fim="17:00", antes=5, depois=5))               # as folgas não contam para marcar o programa
    got = {p["nome"]: p["estado"] for p in eng.epg("urn:g")["programas"]}
    assert got == {"P0": "", "P1": "sch", "P2": "sch", "P3": ""}


def test_epg_ignores_inactive_schedule_and_other_channel(env):
    eng, clock, tv, store, _ = env
    clock.at("2026-12-01 10:00:00")
    _epg(eng, store, [("P1", "2026-12-01 14:00", "2026-12-01 15:30")])
    eng.save_schedule(dict(SCHED, ini="14:00", fim="15:30", ativo=False))
    eng.save_schedule(dict(SCHED, ini="14:00", fim="15:30", canal_id="urn:outro"))
    assert eng.epg("urn:g")["programas"][0]["estado"] == ""


# ───────────── nome dos arquivos ─────────────
def test_name_tokens_hh_min_seg():
    ctx = naming.context(datetime(2026, 12, 1, 7, 5, 9), {"canal_nome": "Globo", "nome": "SP2"})
    assert (ctx["hh"], ctx["min"], ctx["seg"], ctx["hora"]) == ("07", "05", "09", "070509")
    assert naming.render("{data}_{hh}h{min}m{seg}s_{programa}", ctx) == "20261201_07h05m09s_SP2"
    naming.validate("{hh}-{min}-{seg}_{canal}")


# ───────────── PATH do serviço ─────────────
def test_search_path_keeps_process_path_without_duplicates(monkeypatch):
    sep = os.pathsep
    monkeypatch.setenv("PATH", sep.join(["/a/bin", "/b/bin", "/a/bin"]))
    parts = search_path().split(sep)
    assert parts.count("/a/bin") == 1 and parts.index("/a/bin") < parts.index("/b/bin")


# ───────────── configuração: pasta de gravação, senha da rede local ─────────────
def test_save_dir_validation(tmp_path):
    cfg = Config(tmp_path / "c.json")
    with pytest.raises(ValueError, match="caminho completo"):
        cfg.update({"save_dir": "relativa/pasta"})
    novo = tmp_path / "x" / "y"
    cfg.update({"save_dir": str(novo)})
    assert novo.is_dir() and cfg["save_dir"] == str(novo) and not (novo / ".dtv_rec_teste").exists()
    arq = tmp_path / "arquivo"
    arq.write_text("x")
    with pytest.raises(ValueError, match="Não consigo gravar"):
        cfg.update({"save_dir": str(arq / "sub")})
    cfg.update({"save_dir": ""})
    assert cfg["save_dir"] == ""


def test_lan_password_is_hashed_checked_and_never_exposed(tmp_path):
    cfg = Config(tmp_path / "c.json")
    assert not cfg.lan_enabled() and cfg.as_dict()["lan_password_set"] is False
    cfg.update({"lan": "true", "lan_user": "ana"})
    assert not cfg.lan_enabled()                                        # sem senha a rede local continua fechada
    with pytest.raises(ValueError, match="6 caracteres"):
        cfg.set_lan_password("123")
    cfg.set_lan_password("segredo1")
    assert cfg.lan_enabled()
    assert cfg.check_lan("ana", "segredo1") and not cfg.check_lan("ana", "segredo2") and not cfg.check_lan("bob", "segredo1")
    assert not cfg.check_lan("", "")
    d = cfg.as_dict()
    assert "lan_hash" not in d and d["lan_password_set"] is True
    raw = (tmp_path / "c.json").read_text(encoding="utf-8")
    assert "segredo1" not in raw and "pbkdf2$" in raw                   # só o hash vai para o arquivo
    assert Config(tmp_path / "c.json").check_lan("ana", "segredo1")     # e sobrevive a reabrir
    cfg.update({"lan_user": ""})
    assert not cfg.lan_enabled()


# ───────────── servidor: rede local ─────────────
def _lan_ip():
    for probe in (lambda: _udp_ip(), lambda: socket.gethostbyname(socket.gethostname())):
        try:
            ip = probe()
        except OSError:
            continue
        if ip and not ip.startswith("127."):
            return ip
    return ""


def _udp_ip():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
        sk.connect(("192.0.2.1", 9))                                    # não envia nada: só descobre qual interface sairia
        return sk.getsockname()[0]


def _app(tmp_path, lan):
    cfg = Config(tmp_path / "c.json")
    if lan:
        cfg.update({"lan": True, "lan_user": "ana"})
        cfg.set_lan_password("segredo1")
    store = Store(tmp_path / "s.json")
    tv = Tv(cfg)
    return App(cfg, store, tv, Engine(cfg, store, tv))


def _get(url, auth=None, method="GET", body=None, headers=None):
    h = dict(headers or {})
    if auth:
        h["Authorization"] = "Basic " + base64.b64encode(auth.encode()).decode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method=method, headers=h, data=body), timeout=5) as r:
            return r.status, dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers)


def test_server_binds_loopback_only_by_default(tmp_path):
    srv = make_server(_app(tmp_path, lan=False), 0)
    try:
        assert srv.server_address[0] == "127.0.0.1"
    finally:
        srv.server_close()


@pytest.mark.skipif(not _lan_ip(), reason="a máquina não tem endereço fora do loopback")
def test_lan_access_requires_credentials(tmp_path):
    srv = make_server(_app(tmp_path, lan=True), 0)
    serve_in_thread(srv)
    try:
        assert srv.server_address[0] == "0.0.0.0"
        base = f"http://{_lan_ip()}:{srv.server_address[1]}"
        st, hd = _get(base + "/api/status")
        assert st == 401 and "Basic" in hd.get("WWW-Authenticate", "")
        assert _get(base + "/api/status", "ana:errada")[0] == 401
        assert _get(base + "/api/status", "ana:segredo1")[0] == 200
        assert _get(base + "/", "ana:segredo1")[0] == 200
        json_h = {"Content-Type": "application/json"}
        assert _get(base + "/api/nada", "ana:segredo1", "POST", b"{}", json_h)[0] == 404                       # autenticou: chega na rota
        assert _get(base + "/api/nada", "ana:segredo1", "POST", b"{}", dict(json_h, Origin="http://evil.example"))[0] == 403
        assert _get(base + "/api/nada", "ana:segredo1", "POST", b"{}", {"Content-Type": "text/plain"})[0] == 415
        loop = f"http://127.0.0.1:{srv.server_address[1]}"
        assert _get(loop + "/api/status")[0] == 200                                                             # a própria máquina não precisa de senha
    finally:
        srv.shutdown()


@pytest.mark.skipif(not _lan_ip(), reason="a máquina não tem endereço fora do loopback")
def test_lan_blocks_after_repeated_failures(tmp_path, monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: None)
    srv = make_server(_app(tmp_path, lan=True), 0)
    serve_in_thread(srv)
    try:
        base = f"http://{_lan_ip()}:{srv.server_address[1]}"
        codes = [_get(base + "/api/status", "ana:x")[0] for _ in range(9)]
        assert codes[:8] == [401] * 8 and codes[8] == 429
        assert _get(base + "/api/status", "ana:segredo1")[0] == 429                                             # bloqueado mesmo com a senha certa
    finally:
        srv.shutdown()


def test_lan_off_blocks_remote_even_with_credentials_saved(tmp_path):
    app = _app(tmp_path, lan=True)
    app.cfg.update({"lan": False})
    srv = make_server(app, 0)
    try:
        assert srv.server_address[0] == "127.0.0.1"
    finally:
        srv.server_close()


# ───────────── CLI: senha da rede local ─────────────
def _cli(args, home, stdin=None):
    env_ = dict(os.environ, DTV_REC_HOME=str(home), PYTHONPATH=str(ROOT), PYTHONIOENCODING="utf-8")
    return subprocess.run([sys.executable, "-m", "dtv_rec"] + args, capture_output=True, text=True, env=env_, cwd=str(ROOT), timeout=60, input=stdin)


def test_cli_lan_password_comes_from_stdin_and_hash_is_not_settable(tmp_path):
    r = _cli(["config", "set", "lan_user=ana", "lan=true", "lan_password=-"], tmp_path, stdin="segredo1\n")
    assert r.returncode == 0, r.stderr
    d = json.loads(r.stdout)
    assert d["lan"] is True and d["lan_user"] == "ana" and d["lan_password_set"] is True and "lan_hash" not in d and "segredo1" not in r.stdout
    assert _cli(["config", "set", "lan_password=-"], tmp_path, stdin="123\n").returncode == 2
    assert _cli(["config", "set", "lan_hash=x"], tmp_path).returncode == 2


# ───────────── estado corrompido ─────────────
def test_corrupted_state_is_kept_aside(tmp_path):
    p = tmp_path / "state.json"
    p.write_text("{ isto não é json", encoding="utf-8")
    st = Store(p)
    assert st.schedules() == []
    assert list(tmp_path.glob("state.json.corrompido-*"))               # a cópia fica para análise antes da próxima gravação


# ───────────── sintonia: app recém-aberto ─────────────
@pytest.fixture
def rig(tmp_path):
    adb = F.make_adb(tmp_path / "adb")
    fake = F.FakeTv(tmp_path / "adb", select_delay=0.1)
    fake.set_epg(datetime.now())
    port = fake.start()
    cfg = Config(tmp_path / "c.json")
    cfg.update({"device": "192.168.0.20", "adb": adb, "api_port": port})
    yield Tv(cfg), fake, cfg
    fake.stop()


@pytest.mark.parametrize("raw", [None, [], "", "texto", {}, [None], 7])
def test_current_tolerates_empty_answers_of_a_fresh_app(rig, raw):
    tv, fake, _ = rig
    tv.launch_app()
    fake.raw_current = raw if raw is not None else ""
    if raw is None:
        fake.raw_current = None
        fake.current = ""
    cur = tv.current()
    assert cur["id"] == "" or raw is None
    assert set(cur) == {"id", "nome", "video_url", "programa"}


def test_current_accepts_a_list_answer(rig):
    tv, fake, _ = rig
    tv.launch_app()
    fake.raw_current = [{"channelName": "Globo DTV+", "layers": {"core": {"globalServiceID": "urn:tv30:globospo", "videoUrl": "http://x/m.mpd"}}}]
    assert tv.current()["id"] == "urn:tv30:globospo"


def test_settle_app_needs_two_equal_readings_with_video(rig):
    tv, fake, _ = rig
    tv.launch_app()
    seq = iter([{"id": "", "nome": "", "video_url": "", "programa": {}},
                {"id": "a", "nome": "A", "video_url": "u1", "programa": {}},
                {"id": "b", "nome": "B", "video_url": "u2", "programa": {}},       # mudou: recomeça a contagem
                {"id": "b", "nome": "B", "video_url": "u2", "programa": {}},
                {"id": "b", "nome": "B", "video_url": "u2", "programa": {}}])
    reads = []
    tv.current = lambda: reads.append(1) or next(seq)
    tr = __import__("dtv_rec.tv", fromlist=["Trace"]).Trace()
    tv.settle_app(settle=10, sleep=lambda s: None, trace=tr)
    assert len(reads) == 5 and tr.events[-1]["ev"] == "app_assentou"


def test_settle_app_gives_up_without_blocking_forever(rig):
    tv, fake, _ = rig
    tv.current = lambda: {"id": "", "nome": "", "video_url": "", "programa": {}}
    tr = __import__("dtv_rec.tv", fromlist=["Trace"]).Trace()
    t = time.time()
    tv.settle_app(settle=0.3, sleep=lambda s: time.sleep(0.05), trace=tr)
    assert tr.events[-1]["ev"] == "app_nao_assentou" and time.time() - t < 3


def test_ensure_app_reports_whether_it_had_to_open(rig):
    tv, fake, _ = rig
    tv.settle_app = lambda **kw: None
    assert tv.ensure_app(sleep=lambda s: time.sleep(0.05)) is True       # estava fechado: abriu agora
    assert tv.ensure_app(sleep=lambda s: time.sleep(0.05)) is False      # já aberto


def test_tune_first_time_with_fresh_app_selects_the_channel(rig):
    tv, fake, _ = rig
    url = tv.tune("urn:tv30:globospo", timeout=10, sleep=lambda s: time.sleep(0.05))
    assert fake.selected == ["urn:tv30:globospo"] and url.endswith("/mpd.mpd")


def test_tune_fails_clearly_when_manifest_never_answers(rig):
    tv, fake, _ = rig
    fake.mpd_up = False
    tv.link_status()
    tv.launch_app()
    with pytest.raises(TvError, match="manifesto"):
        tv.tune("urn:tv30:globospo", timeout=2, sleep=lambda s: time.sleep(0.1))


# ───────────── página: formatação do sinal ─────────────
@pytest.mark.skipif(not shutil.which("node"), reason="node não instalado")
def test_web_signal_formatting_and_syntax():
    js = (ROOT / "dtv_rec" / "web" / "app.js").read_text(encoding="utf-8")
    assert subprocess.run(["node", "--check", str(ROOT / "dtv_rec" / "web" / "app.js")], capture_output=True).returncode == 0
    a, b = js.index("function meter("), js.index("function renderHw(")
    script = js[a:b] + """
const out = [db(12453), db(24153), db(-2000), db(null), db('x'), meter(63).includes('width:63%'), meter(150).includes('100%'), meter(-5).includes('0%'), meter(undefined)];
console.log(JSON.stringify(out));"""
    r = subprocess.run(["node", "-e", script], capture_output=True, text=True)
    assert json.loads(r.stdout) == ["12,5 dB", "24,2 dB", "-2,0 dB", "—", "—", True, True, True, "—"]


# ───────────── verificar a lista de gravações ─────────────
def test_verify_history_removes_missing_files_and_orphans(env, tmp_path):
    eng, clock, tv, store, _ = env
    ok = tmp_path / "ok.mp4"
    ok.write_bytes(b"x")
    base = {"nome": "P", "canal_nome": "Globo", "inicio": "2026-12-01T19:00:00", "fim": "2026-12-01T19:30:00", "duracao_s": 1800, "mensagem": ""}
    store.add_history(dict(base, id="ok", estado="done", arquivo=str(ok)))
    store.add_history(dict(base, id="sumiu", estado="done", arquivo=str(tmp_path / "nao_existe.mp4")))
    store.add_history(dict(base, id="falhou", estado="failed", arquivo=""))
    store.add_history(dict(base, id="interrompida", estado="interrupted"))                       # sem o campo arquivo
    store.add_history(dict(base, id="perdida", estado="missed", arquivo=""))
    r = eng.verify_history()
    assert r == {"verificadas": 2, "removidas": 4, "sem_arquivo": 1, "orfas": 3, "restantes": 1}
    assert [h["id"] for h in store.history()] == ["ok"]
    assert eng.verify_history()["removidas"] == 0                                               # repetir não muda nada


def test_verify_history_endpoint_reports_orphans(tmp_path):
    app = _app(tmp_path, lan=False)
    app.store.add_history({"id": "x1", "nome": "P", "estado": "failed", "arquivo": "", "inicio": "2026-12-01T19:00:00", "fim": "2026-12-01T19:01:00"})
    srv = make_server(app, 0)
    serve_in_thread(srv)
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/api/history/verify", b"{}", {"Content-Type": "application/json"}, method="POST")
        got = json.loads(urllib.request.urlopen(req, timeout=5).read())
        assert got["orfas"] == 1 and got["removidas"] == 1 and app.store.history() == []
    finally:
        srv.shutdown()


# ───────────── atualização do serviço ─────────────
@pytest.fixture
def svc(tmp_path, monkeypatch):
    """O serviço do Windows simulado: `sc query` e o WinSW viram uma máquina de estados em memória (roda em qualquer sistema)."""
    from dtv_rec import winsvc
    monkeypatch.setenv("DTV_REC_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(winsvc, "_need_windows", lambda: None)
    sd = winsvc.service_dir()
    (sd / f"{winsvc.SERVICE_ID}.exe").write_bytes(b"MZ")
    state = {"s": "running", "calls": []}
    monkeypatch.setattr(winsvc, "status", lambda: state["s"])

    def fake_winsw(args):
        state["calls"].append(args[0])
        state["s"] = {"stop": "stopped", "start": "running"}.get(args[0], state["s"])
        return 0, ""
    monkeypatch.setattr(winsvc, "_winsw", fake_winsw)
    return winsvc, state, sd


def _old_xml(winsvc, version="0.0.9", exe=r"C:\velho\DTV-Tools.exe", account=""):
    return winsvc.build_xml(exe, "--rec serve", r"C:\velho", r"C:\Users\a\AppData\Roaming\DTV\rec", account, r"C:\Users\a").replace(f"dtv_rec {winsvc.__version__}", f"dtv_rec {version}")


def test_xml_fields_and_update_reasons_ignore_path(svc):
    winsvc, _, _ = svc
    old = _old_xml(winsvc)
    f = winsvc.xml_fields(old)
    assert f["version"] == "0.0.9" and f["executable"].endswith("DTV-Tools.exe") and f["arguments"] == "--rec serve" and f["account"] == ""
    assert winsvc.xml_fields(_old_xml(winsvc, account=r".\ana"))["account"] == r".\ana"
    same = old.replace("<env name=\"PATH\" value=\"", "<env name=\"PATH\" value=\"C:\\\\outra;")      # só o PATH mudou: não é motivo para atualizar
    assert winsvc.update_reasons(old, same) == []
    reasons = winsvc.update_reasons(old, _old_xml(winsvc, version="0.1.0", exe=r"C:\novo\DTV-Tools.exe"))
    assert any("versão" in r for r in reasons) and any("executável" in r for r in reasons) and len(reasons) == 2


def test_update_stops_rewrites_xml_and_restarts(svc):
    winsvc, state, sd = svc
    xml = sd / f"{winsvc.SERVICE_ID}.xml"
    xml.write_text(_old_xml(winsvc, account=r".\ana"), encoding="utf-8")
    msgs = []
    r = winsvc.update(msgs.append, sleep=lambda s: None)
    assert state["calls"] == ["stop", "start"] and state["s"] == "running"          # a ordem importa: o XML só é trocado com o serviço parado
    assert r["started"] and r["was"] == "running" and any("versão" in x for x in r["reasons"])
    new = xml.read_text(encoding="utf-8")
    assert f"dtv_rec {winsvc.__version__}" in new and r"<username>.\ana</username>" in new          # a conta é mantida
    assert "0.0.9" not in new


def test_update_keeps_a_stopped_service_stopped(svc):
    winsvc, state, sd = svc
    state["s"] = "stopped"
    (sd / f"{winsvc.SERVICE_ID}.xml").write_text(_old_xml(winsvc), encoding="utf-8")
    r = winsvc.update(lambda m: None, sleep=lambda s: None)
    assert state["calls"] == [] and not r["started"] and state["s"] == "stopped"


def test_update_fails_clearly_when_not_installed_or_not_stopping(svc, monkeypatch):
    winsvc, state, sd = svc
    (sd / f"{winsvc.SERVICE_ID}.xml").write_text(_old_xml(winsvc), encoding="utf-8")
    monkeypatch.setattr(winsvc, "_winsw", lambda args: (0, ""))                      # o "stop" não faz nada: o serviço continua rodando
    t = [0.0]
    monkeypatch.setattr(winsvc.time, "time", lambda: t.__setitem__(0, t[0] + 100) or t[0])
    with pytest.raises(RuntimeError, match="não parou a tempo"):
        winsvc.update(lambda m: None, sleep=lambda s: None)
    assert "0.0.9" in (sd / f"{winsvc.SERVICE_ID}.xml").read_text(encoding="utf-8")      # nada foi alterado
    state["s"] = "absent"
    with pytest.raises(RuntimeError, match="não está instalado"):
        winsvc.update(lambda m: None)


def test_info_reports_outdated_service(svc):
    winsvc, state, sd = svc
    assert winsvc.info()["installed"] and winsvc.info()["reasons"] == []              # sem XML: nada a comparar
    (sd / f"{winsvc.SERVICE_ID}.xml").write_text(_old_xml(winsvc), encoding="utf-8")
    i = winsvc.info()
    assert i["state"] == "running" and i["version_service"] == "0.0.9" and i["version_current"] == winsvc.__version__ and i["reasons"]
    winsvc.update(lambda m: None, sleep=lambda s: None)
    assert winsvc.info()["reasons"] == []
    state["s"] = "absent"
    assert winsvc.info()["installed"] is False and winsvc.info()["reasons"] == []


# ───────────── porta fixa do MPD ─────────────
def _free_port():
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        return sk.getsockname()[1]


def _forwards(fake, local=None):
    """Forwards do adb falso (sem o da API do player); com `local`, só os dessa porta local."""
    p = fake.adb_dir / "forwards"
    rows = [l.split()[1:] for l in p.read_text().splitlines()] if p.exists() else []
    return [r for r in rows if (r[0] == f"tcp:{local}" if local else r[0] != f"tcp:{fake.server.server_address[1]}")]


def _mpd_listener(port):
    """O lado de cá do `adb forward`: em produção o adb entrega a conexão à TV; no teste um servidor local responde no lugar."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class M(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = b'<?xml version="1.0"?><MPD type="dynamic"></MPD>'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    srv = ThreadingHTTPServer(("127.0.0.1", port), M)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_media_url_uses_a_fixed_local_port(rig):
    tv, fake, cfg = rig
    local = _free_port()
    cfg.update({"media_port": local})
    tv.link_status()
    url = tv.media_url(f"http://127.0.0.1:{F.MEDIA_PORT}/broadcast0/service1/mpd.mpd?x=1")
    assert url == f"http://127.0.0.1:{local}/broadcast0/service1/mpd.mpd?x=1"
    assert _forwards(fake, local) == [[f"tcp:{local}", f"tcp:{F.MEDIA_PORT}"]]


def test_media_port_zero_keeps_the_tv_port(rig):
    tv, fake, cfg = rig
    cfg.update({"media_port": 0})
    tv.link_status()
    assert tv.media_url("http://127.0.0.1:41234/m.mpd") == "http://127.0.0.1:41234/m.mpd"
    assert [f"tcp:41234", "tcp:41234"] in _forwards(fake)


def test_tv_port_change_remaps_the_same_local_port(rig):
    tv, fake, cfg = rig
    local = _free_port()
    cfg.update({"media_port": local})
    srv = _mpd_listener(local)
    try:
        tv.link_status()
        url = tv.tune("urn:tv30:globospo", timeout=10, sleep=lambda s: time.sleep(0.05))
        assert url.startswith(f"http://127.0.0.1:{local}/") and tv.sync_media("urn:tv30:globospo") is None      # nada mudou
        fake.mpd_port = 33999                                                                                 # a TV passou a entregar o MPD em outra porta
        assert tv.sync_media("urn:tv30:globospo") == (F.MEDIA_PORT, 33999)
        assert _forwards(fake, local) == [[f"tcp:{local}", "tcp:33999"]]                                              # a mesma porta local, agora apontando para a nova
        assert tv.sync_media("urn:tv30:globospo") is None                                                      # e só avisa uma vez
        assert tv.media_url(f"http://127.0.0.1:33999/broadcast0/service1/mpd.mpd") == url                      # a URL da captura continua a mesma
    finally:
        srv.shutdown()
        srv.server_close()


def test_sync_media_ignores_other_channel(rig):
    tv, fake, cfg = rig
    local = _free_port()
    cfg.update({"media_port": local})
    tv.link_status()
    tv.launch_app()
    fake.current = "urn:tv30:outro"
    fake.mpd_port = 33999
    assert tv.sync_media("urn:tv30:globospo") is None and _forwards(fake, local) == []          # outro canal na tela: não mexe no forward da gravação


def test_engine_watch_media_remaps_only_for_active_runs(env):
    eng, clock, tv, store, _ = env
    calls = []
    eng.tv.sync_media = lambda ch: calls.append(ch) or (111, 222)
    eng.cfg.update({"media_port": 40123})
    assert eng.watch_media() == 0 and calls == []                                          # sem gravação: nada a vigiar
    eng.save_schedule(SCHED)
    clock.at("2026-12-01 19:20:00")
    until(eng, lambda: run_of(eng) and run_of(eng).state == "recording")
    assert eng.watch_media() == 1 and calls == [SCHED["canal_id"]]
    assert any("porta do MPD na TV mudou (111 → 222)" in l for l in eng.logs)
    eng.cfg.update({"media_port": 0})
    assert eng.watch_media() == 0                                                          # sem porta fixa a URL muda junto: não há o que refazer


def test_media_port_config_is_validated(tmp_path):
    cfg = Config(tmp_path / "c.json")
    assert cfg["media_port"] == 33083
    cfg.update({"media_port": "38983"})
    assert cfg["media_port"] == 38983
    with pytest.raises(ValueError):
        cfg.update({"media_port": 70000})


# ───────────── EPG: detalhes do programa e logo do canal ─────────────
def test_logo_path_only_accepts_the_tv_api():
    from dtv_rec.tv import logo_path
    ok = "/internal/bootstrap-app/icon/a.png"
    assert logo_path({"channelLogo": ok}) == ok
    assert logo_path({"channelLogo": "http://127.0.0.1:44642" + ok + "?v=2"}) == ok + "?v=2"
    assert logo_path({"layers": {"core": {"channelImage": "http://localhost:1" + ok}}}) == ok          # também no core e sob outro nome
    assert logo_path({"someIconUrl": ok}) == ok
    for bad in ("file:///android_asset/x.svg", "http://evil.example" + ok, "/etc/passwd", "/internal/../x", "/internal//x", "", None, 5):
        assert logo_path({"channelLogo": bad}) == ""


def test_channels_expose_only_the_logo_path_not_technical_data(rig):
    tv, fake, _ = rig
    tv.launch_app()
    by = {c["id"]: c for c in tv.channels()}
    assert by["urn:tv30:globospo"]["logo"] == "/internal/bootstrap-app/icon/globo.png"
    assert "info" not in by["urn:tv30:globospo"]
    assert by["urn:tv30:outro"]["logo"] == ""                       # file:///android_asset não é alcançável


def test_epg_keeps_every_field_the_tv_sends(rig):
    tv, fake, cfg = rig
    tv.launch_app()
    p = Engine._epg_keep(fake.programs[1])
    assert p["genre"] == "Esporte" and p["audioLanguage"] == "por" and "empty" not in p and "nothing" not in p
    assert p["programName"] == "Programa no ar" and p["synopsis"]
    assert Engine._epg_keep({"id": "1", "x": 1})["x"] == 1
    assert "big" not in Engine._epg_keep({"id": "1", "big": "y" * 5000})


def test_epg_output_has_the_extra_fields(env, tmp_path):
    eng, clock, tv, store, _ = env
    clock.at("2026-12-01 10:00:00")
    _epg(eng, store, [("P1", "2026-12-01 14:00", "2026-12-01 15:30")])
    data = store.epg()
    data["servicos"]["urn:g"][0]["genre"] = "Esporte"
    store.set_epg(data)
    got = eng.epg("urn:g")["programas"][0]
    assert got["extra"] == {"genre": "Esporte"}


def test_logo_endpoint_serves_image_caches_and_404s_otherwise(tmp_path):
    adb = F.make_adb(tmp_path / "adb")
    fake = F.FakeTv(tmp_path / "adb", select_delay=0.1)
    fake.set_epg(datetime.now())
    port = fake.start()
    (tmp_path / "adb" / "app_open").write_text("1")
    cfg = Config(tmp_path / "c.json")
    cfg.update({"device": "192.168.0.20", "adb": adb, "api_port": port, "save_dir": str(tmp_path / "out")})
    eng = Engine(cfg, Store(tmp_path / "state.json"), tv=Tv(cfg))
    try:
        data, ctype = eng.channel_logo("urn:tv30:globospo")
        assert ctype == "image/png" and data == F.PNG
        fake.stop()                                               # TV sumiu: a logo já guardada continua saindo
        assert eng.channel_logo("urn:tv30:globospo")[0] == F.PNG
        with pytest.raises(KeyError):
            eng.channel_logo("urn:tv30:outro")                   # sem logo alcançável
        with pytest.raises(KeyError):
            eng.channel_logo("urn:nao-existe")
    finally:
        fake.stop()
