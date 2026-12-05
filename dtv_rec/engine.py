"""O motor: vigia a agenda, sintoniza a TV, roda as capturas e guarda o histórico.

Cada ocorrência de agendamento vira uma Run:  waiting -> tuning -> ready -> recording -> packaging -> (done | partial | stopped | failed ...)
- A sintonia começa `tune_lead` s antes do início (já descontada a folga início) e só se nenhuma gravação de OUTRO canal ocupa a TV.
- Duas gravações do MESMO canal podem rodar juntas (cada uma é um processo próprio lendo o mesmo MPD).
- Início atrasado (a janela já abriu, serviço reiniciado, agendamento criado "agora"): grava o que der, até o fim previsto.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timedelta

from . import naming, planner
from .capture import Capture
from .tv import Trace, TvError

TERMINAL = {"done", "partial", "stopped", "failed", "cancelled", "missed", "interrupted"}
HOLDS_TV = ("tuning", "ready", "recording")


class Conflict(Exception):
    pass


def safe_name(s: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", s).strip(" ._")[:80] or "gravacao"


def iso(d):
    return d.isoformat(timespec="seconds") if d else ""


class Run:
    def __init__(self, sched: dict, window: dict, key: str):
        self.id = uuid.uuid4().hex[:8]
        self.sched, self.window, self.key = sched, window, key
        self.state, self.message = "waiting", ""
        self.url = ""
        self.capture = None
        self.started_at = self.ended_at = self.stop_at = self.retry_at = None
        self.out = ""
        self.trace = None
        self.user_stop = False
        self.tune_result = None
        self.logged = False


LOGO_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp", "image/svg+xml")


class Engine:
    def __init__(self, cfg, store, tv, clock=datetime.now, capture_factory=Capture):
        self.cfg, self.store, self.tv, self.clock = cfg, store, tv, clock
        self.capture_factory = capture_factory
        self.lock = threading.RLock()
        self.runs: dict = {}
        self.link: dict = {"checked_at": "", "message": "ainda não verificado"}
        self.logs: deque = deque(maxlen=200)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._threads: list = []
        self._cache: dict = {}
        self._logos: dict = {}
        self.tune_traces: deque = deque(maxlen=20)       # últimas sintonias (com todos os passos), para investigar falhas
        self.epg_error = ""
        self.media_poll_s = 3                             # de quanto em quanto tempo o vigia confere a porta do MPD durante gravações
        self.epg_poll_s = 20                              # de quanto em quanto tempo o laço da EPG confere se já venceu o período
        self._epg_lock = threading.Lock()
        self.started_at = clock()
        self.recover_interrupted()

    # ───────────── util ─────────────
    def log(self, msg: str):
        line = f"{self.clock().strftime('%H:%M:%S')} {msg}"
        self.logs.append(line)
        print(line, flush=True)

    def wake(self):
        self._wake.set()

    @property
    def tune_lead(self) -> int:
        return int(self.cfg["tune_lead"])

    def cached(self, key, ttl, fn):
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        try:
            val = fn()
        except TvError:
            if hit:
                return hit[1]          # TV sem resposta: serve o que já tinha
            raise
        self._cache[key] = (time.time(), val)
        return val

    # ───────────── ciclo de vida ─────────────
    def start(self):
        for target in (self._loop, self._link_loop, self._media_loop, self._epg_loop, self._startup):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self, wait_s: float = 90):
        """Para o motor. Capturas em andamento são paradas e empacotadas (o que já foi gravado fica no MP4)."""
        self._stop.set()
        self.wake()
        for t in self._threads:
            t.join(timeout=5)
        with self.lock:
            active = [r for r in self.runs.values() if r.capture and r.capture.proc and r.capture.poll() is None]
            for r in active:
                r.user_stop = True
                r.capture.stop()
        deadline = time.time() + wait_s
        while time.time() < deadline and any(r.capture.poll() is None for r in active):
            time.sleep(0.3)
        with self.lock:
            now = self.clock()
            for r in active:
                if r.capture.poll() is None:
                    r.capture.kill()
                self._collect(r)
            for r in list(self.runs.values()):
                if r.state not in TERMINAL:
                    self._finish(r, "interrupted", "Servidor encerrado durante a gravação." if r.capture else "Servidor encerrado.", now,
                                 resume=True)
            self.store.set_runs({})

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as e:      # noqa: BLE001 - o motor não pode morrer por um erro isolado
                self.log(f"erro no motor: {type(e).__name__}: {e}")
            self._wake.wait(1.0)
            self._wake.clear()

    def _link_loop(self):
        while not self._stop.is_set():
            try:
                self.refresh_link()
            except Exception as e:      # noqa: BLE001
                self.log(f"erro na verificação da TV: {type(e).__name__}: {e}")
            self._stop.wait(15)

    def _media_loop(self):
        """Durante uma gravação a porta do MPD na TV pode mudar (troca de canal, falha de sinal). A URL da captura usa uma porta local FIXA
        (`media_port`); aqui só se refaz o forward para a porta nova, e a captura (que insiste em falhas) volta a receber os segmentos."""
        while not self._stop.is_set():
            try:
                self.watch_media()
            except Exception as e:      # noqa: BLE001
                self.log(f"erro ao vigiar a porta do MPD: {type(e).__name__}: {e}")
            self._stop.wait(self.media_poll_s)

    def watch_media(self) -> int:
        """Uma passada do vigia; devolve quantos forwards refez."""
        if not int(self.cfg["media_port"] or 0):
            return 0                                            # sem porta fixa a URL muda junto com a da TV: não há o que refazer aqui
        with self.lock:
            runs = [r for r in self.runs.values() if r.state in ("ready", "recording")]
        fixed = 0
        for ch in {r.sched["canal_id"] for r in runs}:
            try:
                changed = self.tv.sync_media(ch)
            except TvError:
                continue
            if changed:
                fixed += 1
                self.log(f"porta do MPD na TV mudou ({changed[0]} → {changed[1]}): forward refeito; a captura continua em 127.0.0.1:{self.cfg['media_port']}")
        return fixed

    def refresh_link(self, repair: bool = True) -> dict:
        st = self.tv.link_status(repair=repair)
        st["checked_at"] = iso(self.clock())
        was = self.link.get("message"), self.link.get("connected"), self.link.get("api")
        self.link = st
        if was != (st.get("message"), st.get("connected"), st.get("api")):
            self.log("TV: " + (st["message"] or "conectada, forward e API ok"))
        return st

    def recover_interrupted(self):
        """Gravações que estavam em andamento quando o servidor caiu: registra no histórico e, se a janela ainda está aberta, deixa o
        motor recomeçar (grava o que der)."""
        now = self.clock()
        for rid, r in self.store.runs().items():
            if r.get("state") in TERMINAL:
                continue
            self.store.add_history({"id": rid, "schedule_id": r.get("sched_id", ""), "nome": r.get("nome", ""), "canal_nome": r.get("canal_nome", ""),
                                    "canal_id": r.get("canal_id", ""), "inicio": r.get("rec_start", ""), "fim": iso(now), "duracao_s": 0,
                                    "estado": "interrupted", "mensagem": "O servidor parou durante a gravação.", "arquivo": ""})
            try:
                if datetime.fromisoformat(r["rec_end"]) > now:
                    self.store.unmark_handled(r["key"])
            except (KeyError, ValueError):
                pass
        self.store.set_runs({})

    # ───────────── agenda -> runs ─────────────
    def _spawn_runs(self, now):
        horizon = now + timedelta(days=1)
        for s in self.store.schedules():
            if not s.get("ativo", True):
                continue
            for w in planner.windows(s, now, horizon, self.tune_lead):
                key = planner.key_of(s, w["ini"])
                if s.get("pulado") == planner.ini_key(w["ini"]):
                    continue
                if w["tune_at"] <= now < w["rec_end"] and not self.store.is_handled(key):
                    self.store.mark_handled(key, iso(now))
                    run = Run(s, w, key)
                    self.runs[run.id] = run
                    self.log(f"“{s['nome']}” ({s['canal_nome']}): janela aberta, vai gravar até {w['rec_end'].strftime('%H:%M')}")
                    self._persist()

    def tick(self):
        with self.lock:
            now = self.clock()
            self._spawn_runs(now)
            self._cleanup(now)
            for run in list(self.runs.values()):
                try:
                    self._advance(run, now)
                except Exception as e:      # noqa: BLE001
                    self.log(f"“{run.sched['nome']}”: erro {type(e).__name__}: {e}")
                    self._finish(run, "failed", f"Erro interno: {e}", now)
            for rid, run in list(self.runs.items()):
                if run.state in TERMINAL and run.ended_at and (now - run.ended_at).total_seconds() > 30:
                    del self.runs[rid]

    def _blocker(self, run):
        for o in self.runs.values():
            if o is not run and o.state in HOLDS_TV and o.sched["canal_id"] != run.sched["canal_id"]:
                return o
        return None

    def _set(self, run, state, message=""):
        run.state, run.message = state, message
        self._persist()

    def _persist(self):
        self.store.set_runs({r.id: {"key": r.key, "sched_id": r.sched["id"], "nome": r.sched["nome"], "canal_id": r.sched["canal_id"],
                                    "canal_nome": r.sched["canal_nome"], "state": r.state, "rec_start": iso(r.window["rec_start"]),
                                    "rec_end": iso(r.window["rec_end"])} for r in self.runs.values() if r.state not in TERMINAL})

    def _advance(self, run, now):
        w = run.window
        if run.state in TERMINAL:
            return
        if run.state == "waiting":
            if now >= w["rec_end"]:
                return self._finish(run, "missed", run.message or "A janela terminou antes de a gravação começar.", now)
            if run.retry_at and now < run.retry_at:
                return
            other = self._blocker(run)
            if other:
                run.message = f"TV ocupada com “{other.sched['nome']}”"
                return
            run.tune_result = None
            self._set(run, "tuning", "Sintonizando")
            threading.Thread(target=self._tune_worker, args=(run,), daemon=True).start()
        elif run.state == "tuning":
            r = run.tune_result
            if r is None:
                if now >= w["rec_end"]:
                    self._finish(run, "failed", "A sintonia não terminou a tempo.", now)
                return
            run.tune_result = None
            if r[0] == "ok":
                run.url = r[1]
                self._set(run, "ready", "Sintonizado, aguardando o início")
                self.log(f"“{run.sched['nome']}”: sintonizado")
            elif now + timedelta(seconds=10) < w["rec_end"]:
                run.retry_at = now + timedelta(seconds=5)
                self._set(run, "waiting", f"Falha ao sintonizar ({r[1]}). Tentando de novo.")
                self.log(f"“{run.sched['nome']}”: {r[1]}")
            else:
                self._finish(run, "failed", f"Não foi possível sintonizar: {r[1]}", now)
        elif run.state == "ready":
            if now >= w["rec_end"]:
                self._finish(run, "missed", "A janela terminou antes de a gravação começar.", now)
            elif now >= w["rec_start"]:
                self._start_capture(run, now)
        elif run.state in ("recording", "packaging"):
            cap = run.capture
            if cap.poll() is not None:
                self._collect(run)
                return self._capture_ended(run, now)
            if run.state == "recording" and now >= w["rec_end"]:
                run.stop_at = now
                cap.stop()
                self._set(run, "packaging", "Empacotando o MP4")
            elif run.state == "packaging" and run.stop_at and (now - run.stop_at).total_seconds() > 900:
                cap.kill()

    def _tune_worker(self, run):
        tr = Trace(run.sched["nome"])
        run.trace = tr
        try:
            run.tune_result = ("ok", self.tv.tune(run.sched["canal_id"], trace=tr))
        except TvError as e:
            run.tune_result = ("err", str(e))
        except Exception as e:      # noqa: BLE001
            tr.add("excecao", erro=f"{type(e).__name__}: {e}")
            run.tune_result = ("err", f"{type(e).__name__}: {e}")
        self.tune_traces.append({"quando": iso(self.clock()), "nome": run.sched["nome"], "canal_id": run.sched["canal_id"], "canal_nome": run.sched["canal_nome"],
                                 "ok": bool(tr.ok), "linhas": tr.lines()})

    def _start_capture(self, run, now):
        remaining = (run.window["rec_end"] - now).total_seconds()
        name = naming.render(self.cfg["file_name"], naming.context(now, run.sched)) or f"{now.strftime('%Y%m%d_%H%M%S')}_{safe_name(run.sched['nome'])}"
        cap = self.capture_factory(self.cfg, run.url, self.cfg.save_dir(), name, remaining + 120)
        try:
            cap.start()
        except OSError as e:
            return self._finish(run, "failed", f"Não consegui iniciar a captura: {e}", now)
        run.capture, run.started_at = cap, now
        self._set(run, "recording", "Gravando")
        self.log(f"“{run.sched['nome']}”: gravando em {self.cfg.save_dir()}")

    def _collect(self, run):
        run.out = run.capture.out or run.out

    def _capture_ended(self, run, now):
        cap = run.capture
        if run.out:
            if run.user_stop:
                self._finish(run, "stopped", "Parada pelo usuário; MP4 gerado com o que foi gravado.", now)
            elif now >= run.window["rec_end"] - timedelta(seconds=45):
                self._finish(run, "done", "", now)
            else:
                self._finish(run, "partial", cap.error_text() or "A captura terminou antes do previsto.", now)
        else:
            self._finish(run, "failed", cap.error_text() or "A captura terminou sem gerar arquivo.", now)

    def _finish(self, run, state, message, now, resume=False):
        if run.state in TERMINAL and run.logged:
            return
        run.state, run.message, run.ended_at = state, message, now
        recorded = 0.0
        if run.capture and run.capture.live:
            recorded = float(run.capture.live.get("recorded") or 0)
        if not recorded and run.started_at:
            recorded = (now - run.started_at).total_seconds()
        if state not in ("cancelled", "missed") or run.started_at:
            self.store.add_history({"id": run.id, "schedule_id": run.sched["id"], "nome": run.sched["nome"], "canal_nome": run.sched["canal_nome"],
                                    "canal_id": run.sched["canal_id"], "inicio": iso(run.started_at or run.window["rec_start"]), "fim": iso(now),
                                    "duracao_s": round(recorded), "estado": state, "mensagem": message, "arquivo": run.out,
                                    "diagnostico": run.trace.lines() if run.trace and state == "failed" else []})
        elif state == "missed":
            self.store.add_history({"id": run.id, "schedule_id": run.sched["id"], "nome": run.sched["nome"], "canal_nome": run.sched["canal_nome"],
                                    "canal_id": run.sched["canal_id"], "inicio": iso(run.window["rec_start"]), "fim": iso(now), "duracao_s": 0,
                                    "estado": state, "mensagem": message, "arquivo": ""})
        if resume and now < run.window["rec_end"]:
            self.store.unmark_handled(run.key)
        run.logged = True
        self._persist()
        self.log(f"“{run.sched['nome']}”: {state}" + (f" ({message})" if message else ""))

    # ───────────── ações do usuário ─────────────
    def stop_run(self, rid: str):
        """Em andamento: para e empacota o que já foi gravado. Ainda sem gravar: cancela esta ocorrência (o agendamento continua).
        Se ainda está dentro do horário programado, a ocorrência fica desativada (o usuário pode reativar); ao fim da janela ela sai da lista."""
        with self.lock:
            run = self.runs.get(rid)
            if not run or run.state in TERMINAL:
                return None
            now = self.clock()
            if run.state in ("recording", "packaging"):
                if run.state == "recording":
                    run.user_stop, run.stop_at = True, now
                    run.capture.stop()
                    self._set(run, "packaging", "Empacotando o MP4")
            else:
                self._finish(run, "cancelled", "Cancelada antes de começar.", now)
            skipped = self._skip_occurrence(run, now)
        self.wake()
        return {"ok": True, "desativado": skipped}

    def _skip_occurrence(self, run, now) -> bool:
        w = run.window
        if now >= w["fim"]:
            return False
        s = self.store.get(run.sched["id"])
        if not s:
            return False
        s["pulado"] = planner.ini_key(w["ini"])
        self.store.update(s["id"], s)
        return True

    def _cleanup(self, now):
        """Agendamento único cuja janela acabou sai da lista; ocorrência desativada de um recorrente volta ao normal quando a janela acaba."""
        busy = {r.sched["id"] for r in self.runs.values() if r.state not in TERMINAL}
        for s in self.store.schedules():
            if s["id"] in busy:
                continue
            try:
                if not s.get("dias"):
                    if planner.single_window(s, self.tune_lead)["rec_end"] <= now:
                        self.store.delete(s["id"])
                        self.log(f"“{s['nome']}”: janela encerrada, removido dos agendamentos")
                elif s.get("pulado"):
                    w = planner.next_window(s, now, self.tune_lead, days=8)
                    if not w or planner.ini_key(w["ini"]) != s["pulado"]:
                        s.pop("pulado")
                        self.store.update(s["id"], s)
            except (KeyError, ValueError):
                continue

    def check_conflict(self, s: dict, now=None):
        now = now or self.clock()
        others = [o for o in self.store.schedules() if o.get("id") != s.get("id")]
        hit = planner.find_conflict(s, others, now, self.tune_lead)
        if hit:
            o, wo, _ = hit
            return (f"Sobrepõe “{o['nome']}” ({o['canal_nome']}, {wo['rec_start'].strftime('%d/%m %H:%M')}–{wo['rec_end'].strftime('%H:%M')}): "
                    f"a TV só toca um canal por vez e a sintonia começa {self.tune_lead} s antes.")
        mine = [w for w in planner.windows(s, now, now + timedelta(days=30), self.tune_lead) if w["rec_end"] > now]
        with self.lock:
            for r in self.runs.values():
                if r.state in TERMINAL or r.sched["canal_id"] == s["canal_id"] or r.sched.get("id") == s.get("id"):
                    continue
                if any(planner.overlaps(w, r.window) for w in mine):
                    return f"A TV está ocupada com “{r.sched['nome']}” até {r.window['rec_end'].strftime('%H:%M')}."
        return None

    def save_schedule(self, raw: dict, sid: str | None = None, keep_skip: bool = True) -> dict:
        s = planner.validate(raw)
        old = self.store.get(sid) if sid else None
        if sid and not old:
            raise KeyError(sid)
        if old and keep_skip and old.get("pulado") and all(old.get(k) == s.get(k) for k in ("data", "dias", "ini", "fim")):
            s["pulado"] = old["pulado"]               # a ocorrência desativada continua assim, a menos que o horário mude
        s["id"] = sid or "novo"
        if s["ativo"]:
            msg = self.check_conflict(s)
            if msg:
                raise Conflict(msg)
        saved = self.store.update(sid, s) if sid else self.store.add({k: v for k, v in s.items() if k != "id"})
        if old:
            old_on = old.get("ativo", True) and not old.get("pulado")
            new_on = s["ativo"] and not s.get("pulado")
            if old.get("ativo", True) and not s["ativo"]:
                self._stop_runs_of(sid)                       # desativar um agendamento em andamento: para e empacota
            elif new_on and not old_on:
                self._start_if_window_open(saved)             # reativado dentro do horário: grava o que der
        self.wake()
        return saved

    def _stop_runs_of(self, sid: str):
        """Desativado: a gravação em andamento é parada e empacotada (o MP4 fica com o que já foi gravado); o que ainda não gravava é cancelado."""
        with self.lock:
            now = self.clock()
            for run in list(self.runs.values()):
                if run.sched["id"] != sid or run.state in TERMINAL:
                    continue
                if run.state == "recording":
                    run.user_stop, run.stop_at = True, now
                    run.capture.stop()
                    self._set(run, "packaging", "Empacotando o MP4")
                    self.log(f"“{run.sched['nome']}”: desativado, parando e empacotando")
                elif run.state != "packaging":
                    self._finish(run, "cancelled", "Agendamento desativado antes de começar.", now)

    def _start_if_window_open(self, s: dict):
        """Agendamento reativado cuja janela está aberta: começa a gravar, se não há outra gravação em andamento (de outro canal)."""
        with self.lock:
            now = self.clock()
            w = planner.next_window(s, now, self.tune_lead)
            if not w or not (w["tune_at"] <= now < w["rec_end"]):
                return
            key = planner.key_of(s, w["ini"])
            if any(r.sched["id"] == s["id"] and r.state not in TERMINAL and r.state != "packaging" for r in self.runs.values()):
                return                                                   # já está gravando
            if self._tv_blocker(s["canal_id"]):
                self.store.mark_handled(key, iso(now))                   # TV ocupada com outro canal: não começa
                return
            self.store.unmark_handled(key)

    def set_active(self, sid: str, ativo: bool) -> dict:
        s = self.store.get(sid)
        if not s:
            raise KeyError(sid)
        if ativo:
            s.pop("pulado", None)                           # reativar vale também para a ocorrência desativada ("Parar")
        s["ativo"] = bool(ativo)
        return self.save_schedule(s, sid, keep_skip=not ativo)

    def delete_schedule(self, sid: str) -> bool:
        ok = self.store.delete(sid)
        self.wake()
        return ok

    # ───────────── leitura (API) ─────────────
    def run_public(self, run) -> dict:
        live = {}
        if run.capture and run.capture.live:
            l = run.capture.live
            live = {k: l.get(k) for k in ("elapsed", "recorded", "errors", "frames")}
            live["tracks"] = l.get("tracks") or []
        w = run.window
        return {"id": run.id, "schedule_id": run.sched["id"], "nome": run.sched["nome"], "canal_id": run.sched["canal_id"],
                "canal_nome": run.sched["canal_nome"], "state": run.state, "message": run.message, "tune_at": iso(w["tune_at"]),
                "rec_start": iso(w["rec_start"]), "rec_end": iso(w["rec_end"]), "started_at": iso(run.started_at), "out": run.out,
                "planned_s": int((w["rec_end"] - w["rec_start"]).total_seconds()), "live": live}

    def status(self) -> dict:
        with self.lock:
            runs = [self.run_public(r) for r in self.runs.values() if r.state not in TERMINAL]
        return {"now": iso(self.clock()), "link": self.link, "runs": runs, "tv_busy": any(r["state"] in HOLDS_TV for r in runs),
                "save_dir": str(self.cfg.save_dir()), "epg": {"atualizado": self.store.epg().get("atualizado", ""), "horas": int(self.cfg["epg_horas"]),
                                                               "erro": self.epg_error}}

    def schedules_view(self) -> list:
        now = self.clock()
        with self.lock:
            active = {r.sched["id"]: r for r in self.runs.values() if r.state not in TERMINAL}
        out = []
        for s in self.store.schedules():
            item = dict(s, proxima="", inicio_real="", fim_real="", run_id="", run_state="")
            w = planner.next_window(s, now, self.tune_lead)
            if w:
                item.update(proxima=w["ini"].date().isoformat(), proxima_ini=iso(w["ini"]), inicio_real=w["rec_start"].strftime("%H:%M"),
                            fim_real=w["rec_end"].strftime("%H:%M"))
            r = active.get(s["id"])
            if r:
                item.update(run_id=r.id, run_state=r.state)
            pulado = bool(w and s.get("pulado") == planner.ini_key(w["ini"]))
            item.update(pulado=pulado, ativo_efetivo=bool(s.get("ativo", True)) and not pulado)
            out.append(item)
        out.sort(key=lambda i: (i.get("proxima_ini") or "9999", i["ini"]))
        return out

    def channels(self) -> list:
        return self.cached("channels", 60, self.tv.channels)

    def channel_logo(self, channel_id: str) -> tuple[bytes, str]:
        """Logo do canal, buscada na TV (só a API dela) e guardada em memória. KeyError: canal sem logo alcançável."""
        ch = next((c for c in self.channels() if c["id"] == channel_id), None)
        if not ch or not ch.get("logo"):
            raise KeyError(channel_id)
        path = ch["logo"]
        hit = self._logos.get(path)
        if hit is None:
            data, ctype = self.tv.get_bytes(path)
            if ctype not in LOGO_TYPES or not data:
                self._logos[path] = hit = (b"", "")
            else:
                self._logos[path] = hit = (data, ctype)
            if len(self._logos) > 300:
                self._logos.pop(next(iter(self._logos)))
        if not hit[0]:
            raise KeyError(channel_id)
        return hit

    def hardware(self) -> dict:
        d = {"link": self.link, "device": self.cfg["device"], "api_port": self.cfg["api_port"]}
        try:
            cur = self.cached("current", 3, self.tv.current)
            d["canal"] = {"id": cur["id"], "nome": cur["nome"], "mpd": cur["video_url"]}
            d["sinal"] = self.cached("signal", 3, self.tv.signal)
        except TvError as e:
            d["erro"] = str(e)
        return d

    @staticmethod
    def _local(s: str) -> datetime:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone().replace(tzinfo=None)

    # ───────────── EPG em cache (atualizada de tempos em tempos enquanto o servidor roda) ─────────────
    EPG_BASE = ("id", "programName", "rating", "dateTimeIni", "dateTimeEnd", "synopsis")

    @classmethod
    def _epg_keep(cls, p: dict) -> dict:
        """Guarda os campos de sempre e, além deles, tudo o mais que a TV informa do programa (valores enormes ficam de fora)."""
        out = {k: p.get(k, "") for k in cls.EPG_BASE}
        for k, v in p.items():
            if k not in out and v not in ("", None, [], {}) and len(json.dumps(v, ensure_ascii=False)) <= 2000:
                out[k] = v
        return out

    def refresh_epg(self) -> dict:
        """Busca a EPG na TV e junta ao cache: o que a busca nova cobre substitui o antigo; o resto (programas futuros já conhecidos) fica."""
        with self._epg_lock:
            raw = self.tv.esg()                                   # TvError sobe para quem chamou
            now = self.clock()
            svcs = self.store.epg().get("servicos", {})
            for svc in raw:
                gid = svc.get("globalServiceID")
                new = []
                for p in svc.get("programs") or []:
                    try:
                        self._local(p["dateTimeIni"]), self._local(p["dateTimeEnd"])
                    except (KeyError, ValueError):
                        continue
                    new.append(self._epg_keep(p))
                if not gid or not new:
                    continue
                lo = min(self._local(p["dateTimeIni"]) for p in new)
                hi = max(self._local(p["dateTimeEnd"]) for p in new)
                keep = []
                for p in svcs.get(gid, []):
                    a, b = self._local(p["dateTimeIni"]), self._local(p["dateTimeEnd"])
                    if b < now - timedelta(days=1) or (a >= lo and b <= hi):
                        continue
                    keep.append(p)
                svcs[gid] = sorted(keep + new, key=lambda p: p["dateTimeIni"])
            data = {"atualizado": iso(now), "servicos": svcs}
            self.store.set_epg(data)
            self.epg_error = ""
            self.log(f"EPG atualizado ({sum(len(v) for v in svcs.values())} programas)")
            return data

    def _epg_loop(self):
        fails = 0
        while not self._stop.is_set():
            wait = self.epg_poll_s
            try:
                upd = self.store.epg().get("atualizado")
                due = not upd or self.clock() - datetime.fromisoformat(upd) >= timedelta(hours=int(self.cfg["epg_horas"]))
                if due:
                    self.refresh_epg()
                    fails = 0
            except TvError as e:
                fails += 1
                self.epg_error = str(e)
                wait = min(300, 30 * fails) if self.epg_poll_s >= 1 else self.epg_poll_s    # TV fora do ar: tenta de novo, sem insistir demais
            except Exception as e:      # noqa: BLE001
                self.log(f"erro no EPG: {type(e).__name__}: {e}")
                wait = 120
            self._stop.wait(wait)

    def epg(self, channel_id: str) -> dict:
        data = self.store.epg()
        if not data.get("servicos"):
            data = self.refresh_epg()                            # nunca buscou: tenta agora (TvError sobe)
        now = self.clock()
        with self.lock:
            runs = [r for r in self.runs.values() if r.state in ("recording", "packaging")]
        scheds = [s for s in self.store.schedules() if s.get("canal_id") == channel_id]
        out = []
        for p in data.get("servicos", {}).get(channel_id, []):
            try:
                ini, fim = self._local(p["dateTimeIni"]), self._local(p["dateTimeEnd"])
            except (KeyError, ValueError):
                continue
            if fim <= now:
                continue                  # já terminou (pela hora desta máquina)
            estado = ""
            for s in scheds:
                if not s.get("ativo", True):
                    continue                  # desativado não grava: o programa não conta como agendado
                # vale o horário do agendamento sem as folgas: um agendamento 14h–17h cobre os programas 14h–15h30 e 15h30–17h
                hit = next(((i, f) for i, f in planner.occurrences(s, ini, fim) if i < fim and ini < f and s.get("pulado") != planner.ini_key(i)), None)
                if hit:
                    estado = "rec" if any(r.sched["id"] == s["id"] and r.window["ini"] == hit[0] for r in runs) else "sch"
                    break
            out.append({"id": p.get("id", ""), "nome": p.get("programName", ""), "ini": iso(ini), "fim": iso(fim),
                        "duracao_min": round((fim - ini).total_seconds() / 60), "classificacao": p.get("rating", ""),
                        "sinopse": p.get("synopsis", ""), "estado": estado,
                        "extra": {k: v for k, v in p.items() if k not in self.EPG_BASE and v not in ("", None, [], {})}})
        out.sort(key=lambda x: x["ini"])
        return {"programas": out, "atualizado": data.get("atualizado", ""), "horas": int(self.cfg["epg_horas"]), "erro": self.epg_error}

    # ───────────── ações no aparelho ─────────────
    def _startup(self):
        """Ao iniciar: vínculo com a TV e, se configurado, força a abertura do app DTV+."""
        try:
            st = self.refresh_link()
            if self.cfg["open_app_on_start"] and st.get("connected") and st.get("forward"):
                self.open_app()
        except TvError as e:
            self.log(f"abertura do app ao iniciar: {e}")
        except Exception as e:      # noqa: BLE001
            self.log(f"erro ao iniciar: {type(e).__name__}: {e}")

    def open_app(self) -> dict:
        self.tv.open_app()
        self.log("app DTV+ aberto na TV")
        self.refresh_link()
        return {"ok": True}

    def _tv_blocker(self, channel_id: str = ""):
        with self.lock:
            return next((r for r in self.runs.values() if r.state in HOLDS_TV and (not channel_id or r.sched["canal_id"] != channel_id)), None)

    def reboot_tv(self) -> dict:
        busy = self._tv_blocker()
        if busy:
            raise Conflict(f"Há uma gravação em andamento (“{busy.sched['nome']}”). Pare-a antes de reiniciar o aparelho.")
        self.tv.reboot()
        self._cache.clear()
        self.log("adb reboot enviado ao aparelho")
        return {"ok": True}

    def tune_test(self, channel_id: str) -> dict:
        """Sintoniza um canal agora, com o registro de cada passo (ferramenta para entender falhas de sintonia)."""
        busy = self._tv_blocker(channel_id)
        if busy:
            raise Conflict(f"A TV está ocupada com “{busy.sched['nome']}”.")
        tr = Trace("teste")
        try:
            self.tv.tune(channel_id, trace=tr)
            ok, msg = True, ""
        except TvError as e:
            ok, msg = False, str(e)
        try:
            ch = next((c for c in self.cached("channels", 60, self.tv.channels) if c["id"] == channel_id), None)
        except TvError:
            ch = None
        self.tune_traces.append({"quando": iso(self.clock()), "nome": "Teste de sintonia", "canal_id": channel_id, "canal_nome": (ch or {}).get("nome", channel_id), "ok": ok, "linhas": tr.lines()})
        return {"ok": ok, "mensagem": msg, "linhas": tr.lines()}

    # ───────────── gravações no disco ─────────────
    def verify_history(self) -> dict:
        """Confere a lista de gravações: as que têm arquivo saem se ele sumiu da pasta; as órfãs (falha, interrompida, perdida... sem arquivo
        nenhum) também saem, porque não há o que conferir nem o que abrir."""
        hist = self.store.history()
        checked, gone, orphans = 0, [], []
        for h in hist:
            f = h.get("arquivo")
            if f:
                checked += 1
                if not os.path.isfile(f):
                    gone.append(h.get("id"))
            else:
                orphans.append(h.get("id"))
        removed = self.store.remove_history(gone + orphans)
        self.log(f"gravações verificadas: {checked}; removidas da lista: {len(gone)} sem arquivo na pasta e {len(orphans)} órfãs (sem arquivo)")
        return {"verificadas": checked, "removidas": removed, "sem_arquivo": len(gone), "orfas": len(orphans), "restantes": len(hist) - removed}
