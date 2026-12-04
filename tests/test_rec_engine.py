import time
from datetime import datetime, timedelta

import pytest

from dtv_rec.config import Config
from dtv_rec.engine import Conflict, Engine
from dtv_rec.store import Store
from dtv_rec.tv import TvError


def dt(s):
    return datetime.fromisoformat(s)


class Clock:
    def __init__(self, s):
        self.now = dt(s)

    def __call__(self):
        return self.now

    def at(self, s):
        self.now = dt(s)


class FakeTv:
    def __init__(self):
        self.tuned = []
        self.fail = 0
        self.delay = 0

    def tune(self, channel_id, **kw):
        time.sleep(self.delay)
        if self.fail:
            self.fail -= 1
            raise TvError("sem sinal")
        self.tuned.append(channel_id)
        return "http://127.0.0.1:33083/broadcast0/service1/mpd.mpd"

    def link_status(self, repair=True):
        return {"message": "", "connected": True, "api": True}


class FakeCapture:
    made = []

    def __init__(self, cfg, url, save_dir, save_name, limit_s):
        self.url, self.save_dir, self.save_name, self.limit_s = url, save_dir, save_name, limit_s
        self.proc, self.live, self.out, self.errors, self.code, self.stop_sent = True, {}, "", [], None, False
        FakeCapture.made.append(self)

    def start(self):
        pass

    def poll(self):
        return self.code

    def stop(self):
        self.stop_sent = True

    def finish(self, out=True, code=0):
        self.out = f"{self.save_dir}/{self.save_name}.mp4" if out else ""
        self.code = code

    def kill(self):
        self.code = -9

    def error_text(self):
        return "MP4Box não encontrado" if not self.out else ""


SCHED = {"ativo": True, "nome": "SP2", "canal_id": "urn:g", "canal_nome": "Globo", "data": "2026-12-01", "dias": [], "ini": "19:10",
         "fim": "19:40", "antes": 2, "depois": 5}


@pytest.fixture
def env(tmp_path):
    FakeCapture.made.clear()
    cfg = Config(tmp_path / "c.json")
    cfg.update({"save_dir": str(tmp_path / "out")})
    store = Store(tmp_path / "s.json")
    clock = Clock("2026-12-01 19:00:00")
    tv = FakeTv()
    eng = Engine(cfg, store, tv, clock=clock, capture_factory=FakeCapture)
    return eng, clock, tv, store, cfg


def until(eng, cond, timeout=3):
    end = time.time() + timeout
    while time.time() < end:
        eng.tick()
        if cond():
            return
        time.sleep(0.02)
    raise AssertionError("condição não aconteceu a tempo")


def run_of(eng):
    return next(iter(eng.runs.values()), None)


def test_full_cycle_tune_lead_record_stop_history(env):
    eng, clock, tv, store, _ = env
    s = eng.save_schedule(SCHED)
    clock.at("2026-12-01 19:07:29")
    eng.tick()
    assert not eng.runs                                           # ainda não é a hora da sintonia (19:07:30)
    clock.at("2026-12-01 19:07:30")
    until(eng, lambda: run_of(eng) and run_of(eng).state == "ready")
    assert tv.tuned == ["urn:g"] and not FakeCapture.made         # sintonizou 30 s antes da folga, sem gravar ainda
    clock.at("2026-12-01 19:08:00")
    until(eng, lambda: run_of(eng).state == "recording")
    cap = FakeCapture.made[0]
    assert cap.url.endswith("mpd.mpd") and cap.save_name == "20261201_190800_SP2"
    assert 37 * 60 + 100 < cap.limit_s < 37 * 60 + 140           # 37 min restantes + 2 min de segurança
    clock.at("2026-12-01 19:45:00")
    eng.tick()
    assert cap.stop_sent and run_of(eng).state == "packaging"
    cap.finish()
    eng.tick()
    r = run_of(eng)
    assert r.state == "done" and r.out.endswith("SP2.mp4")
    h = store.history()[0]
    assert h["estado"] == "done" and h["nome"] == "SP2" and h["arquivo"].endswith("SP2.mp4") and h["schedule_id"] == s["id"]
    clock.at("2026-12-01 19:46:00")
    eng.tick()
    eng.tick()
    assert not FakeCapture.made[1:] and not eng.runs or all(x.state == "done" for x in eng.runs.values())   # não grava a mesma ocorrência duas vezes


def test_immediate_start_records_what_is_left(env):
    eng, clock, tv, store, _ = env
    clock.at("2026-12-01 19:20:00")                               # janela (19:08-19:45) já aberta: grava o que der
    eng.save_schedule(SCHED)
    until(eng, lambda: run_of(eng) and run_of(eng).state == "recording")
    assert 24 * 60 < FakeCapture.made[0].limit_s < 27 * 60 + 130


def test_missed_window_is_not_recorded(env):
    eng, clock, tv, store, _ = env
    eng.save_schedule(SCHED)
    clock.at("2026-12-01 19:50:00")
    eng.tick()
    assert not eng.runs and not FakeCapture.made


def test_other_channel_waits_for_tv_but_same_channel_records_together(env):
    eng, clock, tv, store, _ = env
    a = store.add(dict(SCHED, nome="A"))
    b = store.add(dict(SCHED, nome="B", canal_id="urn:o", canal_nome="Outro"))          # sobrepõe A em outro canal (burlando a validação)
    c = store.add(dict(SCHED, nome="C"))                                                  # mesmo canal de A
    clock.at("2026-12-01 19:08:30")
    until(eng, lambda: len(FakeCapture.made) == 2)
    names = sorted(r.sched["nome"] for r in eng.runs.values() if r.state == "recording")
    assert names == ["A", "C"]                                                            # mesmo canal: duas capturas juntas
    waiting = [r for r in eng.runs.values() if r.sched["nome"] == "B"][0]
    assert waiting.state == "waiting" and "ocupada" in waiting.message


def test_stop_run_packages_and_keeps_schedule(env):
    eng, clock, tv, store, _ = env
    s = eng.save_schedule(SCHED)
    clock.at("2026-12-01 19:20:00")
    until(eng, lambda: run_of(eng) and run_of(eng).state == "recording")
    rid = run_of(eng).id
    assert eng.stop_run(rid)
    cap = FakeCapture.made[0]
    assert cap.stop_sent and run_of(eng).state == "packaging"
    cap.finish()
    eng.tick()
    assert run_of(eng).state == "stopped" and "gerado" in run_of(eng).message
    assert store.get(s["id"]) is not None
    eng.tick()
    assert len(FakeCapture.made) == 1                                                     # parar não reinicia a ocorrência


def test_cancel_before_start_leaves_no_history(env):
    eng, clock, tv, store, _ = env
    eng.save_schedule(SCHED)
    clock.at("2026-12-01 19:07:40")
    until(eng, lambda: run_of(eng) and run_of(eng).state == "ready")
    assert eng.stop_run(run_of(eng).id)
    assert run_of(eng).state == "cancelled" and not store.history()


def test_tune_failure_retries_then_works(env):
    eng, clock, tv, store, _ = env
    tv.fail = 1
    eng.save_schedule(SCHED)
    clock.at("2026-12-01 19:07:40")
    until(eng, lambda: run_of(eng) and run_of(eng).state == "waiting" and run_of(eng).retry_at)
    clock.at("2026-12-01 19:07:50")
    until(eng, lambda: run_of(eng).state == "ready")
    assert tv.tuned == ["urn:g"]


def test_tune_failure_until_the_end_fails(env):
    eng, clock, tv, store, _ = env
    tv.fail = 999
    eng.save_schedule(SCHED)
    clock.at("2026-12-01 19:44:00")
    until(eng, lambda: run_of(eng) and run_of(eng).state == "waiting" and run_of(eng).retry_at)
    clock.at("2026-12-01 19:44:55")
    until(eng, lambda: run_of(eng).state == "failed")
    assert "sintonizar" in store.history()[0]["mensagem"]


def test_capture_without_file_is_failed(env):
    eng, clock, tv, store, _ = env
    eng.save_schedule(SCHED)
    clock.at("2026-12-01 19:20:00")
    until(eng, lambda: run_of(eng) and run_of(eng).state == "recording")
    FakeCapture.made[0].finish(out=False, code=2)
    eng.tick()
    assert run_of(eng).state == "failed" and "MP4Box" in run_of(eng).message


def test_capture_ending_early_with_file_is_partial(env):
    eng, clock, tv, store, _ = env
    eng.save_schedule(SCHED)
    clock.at("2026-12-01 19:20:00")
    until(eng, lambda: run_of(eng) and run_of(eng).state == "recording")
    FakeCapture.made[0].finish()
    eng.tick()
    assert run_of(eng).state == "partial"


def test_save_schedule_conflict_and_toggle(env):
    eng, clock, tv, store, _ = env
    eng.save_schedule(SCHED)                                                              # Globo até 19:45
    with pytest.raises(Conflict, match="Sobrepõe"):
        eng.save_schedule(dict(SCHED, nome="X", canal_id="urn:o", canal_nome="Outro", ini="19:45", fim="20:30", antes=0, depois=0))
    ok = eng.save_schedule(dict(SCHED, nome="Y", canal_id="urn:o", canal_nome="Outro", ini="19:46", fim="20:30", antes=0, depois=0))
    off = eng.set_active(ok["id"], False)
    assert off["ativo"] is False
    store.update(ok["id"], dict(ok, ini="19:30", ativo=False))                           # desativado não conflita ao ser salvo
    eng.save_schedule(dict(ok, ini="19:30", ativo=False), ok["id"])


def test_conflict_with_running_other_channel(env):
    eng, clock, tv, store, _ = env
    eng.save_schedule(SCHED)
    clock.at("2026-12-01 19:20:00")
    until(eng, lambda: run_of(eng) and run_of(eng).state == "recording")
    with pytest.raises(Conflict, match="Sobrepõe"):              # o próprio agendamento em andamento já acusa
        eng.save_schedule(dict(SCHED, nome="Agora", canal_id="urn:o", canal_nome="Outro", ini="19:21", fim="19:50", antes=0, depois=0))
    eng.delete_schedule(run_of(eng).sched["id"])                  # apagado, a gravação continua e ainda ocupa a TV
    with pytest.raises(Conflict, match="ocupada"):
        eng.save_schedule(dict(SCHED, nome="Agora", canal_id="urn:o", canal_nome="Outro", ini="19:21", fim="19:50", antes=0, depois=0))


def test_restart_resumes_open_window_and_logs_interruption(env, tmp_path):
    eng, clock, tv, store, cfg = env
    eng.save_schedule(SCHED)
    clock.at("2026-12-01 19:20:00")
    until(eng, lambda: run_of(eng) and run_of(eng).state == "recording")
    assert store.runs()                                                                   # persistida
    store2 = Store(tmp_path / "s.json")                                                   # "servidor caiu": novo processo lê o disco
    FakeCapture.made.clear()
    eng2 = Engine(cfg, store2, tv, clock=clock, capture_factory=FakeCapture)
    assert store2.history()[0]["estado"] == "interrupted"
    until(eng2, lambda: any(r.state == "recording" for r in eng2.runs.values()))
    assert len(FakeCapture.made) == 1                                                      # recomeçou: grava o que der


def test_stop_engine_packages_running_capture(env):
    eng, clock, tv, store, _ = env
    eng.save_schedule(SCHED)
    clock.at("2026-12-01 19:20:00")
    until(eng, lambda: run_of(eng) and run_of(eng).state == "recording")
    cap = FakeCapture.made[0]
    import threading
    threading.Timer(0.2, cap.finish).start()
    eng.stop(wait_s=3)
    assert cap.stop_sent and store.history()[0]["estado"] in ("stopped", "interrupted") and store.runs() == {}


def test_views(env):
    eng, clock, tv, store, _ = env
    eng.save_schedule(SCHED)
    clock.at("2026-12-01 19:20:00")
    until(eng, lambda: run_of(eng) and run_of(eng).state == "recording")
    v = eng.schedules_view()[0]
    assert v["inicio_real"] == "19:08" and v["fim_real"] == "19:45" and v["run_state"] == "recording"
    st = eng.status()
    assert st["tv_busy"] and st["runs"][0]["planned_s"] == 37 * 60
