"""Agenda: ocorrências, janelas (com folgas e sintonia) e conflitos. Só funções puras, sem relógio nem I/O.

Horários são locais e sem fuso (datetime ingênuo). Dias da semana como no JS da página: 0 = domingo ... 6 = sábado.
Um agendamento: {id, ativo, nome, canal_id, canal_nome, data 'YYYY-MM-DD', dias [0..6], ini 'HH:MM', fim 'HH:MM', antes, depois}.
Sem `dias`, ele ocorre só em `data`; com `dias`, toda semana nesses dias a partir de `data`. fim <= ini passa da meia-noite.
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

HM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def parse_hm(s: str) -> int:
    m = HM.match(str(s or ""))
    if not m:
        raise ValueError(f"Horário inválido: {s!r} (use HH:MM)")
    return int(m.group(1)) * 60 + int(m.group(2))


def duration_min(s: dict) -> int:
    return (parse_hm(s["fim"]) - parse_hm(s["ini"])) % 1440 or 1440


def js_dow(d: date) -> int:
    return (d.weekday() + 1) % 7


def validate(raw: dict) -> dict:
    """Devolve o agendamento limpo ou levanta ValueError com a mensagem para o usuário."""
    if not isinstance(raw, dict):
        raise ValueError("Agendamento inválido.")
    nome = str(raw.get("nome") or "").strip()
    if not nome:
        raise ValueError("Informe o nome do programa.")
    if len(nome) > 120:
        raise ValueError("O nome do programa é longo demais (máximo 120 caracteres).")
    canal_id = str(raw.get("canal_id") or "").strip()
    if not canal_id:
        raise ValueError("Escolha o canal.")
    try:
        data = date.fromisoformat(str(raw.get("data") or ""))
    except ValueError:
        raise ValueError("Data inválida.") from None
    ini, fim = str(raw.get("ini") or ""), str(raw.get("fim") or "")
    parse_hm(ini), parse_hm(fim)
    if ini == fim:
        raise ValueError("O início e o fim não podem ser iguais.")
    dias = raw.get("dias") or []
    if not isinstance(dias, list) or any(not isinstance(x, int) or isinstance(x, bool) or not 0 <= x <= 6 for x in dias):
        raise ValueError("Dias da semana inválidos.")
    out = {"nome": nome, "canal_id": canal_id, "canal_nome": str(raw.get("canal_nome") or canal_id), "canal_numero": str(raw.get("canal_numero") or ""),
           "data": data.isoformat(),
           "dias": sorted(set(dias)), "ini": ini, "fim": fim, "ativo": bool(raw.get("ativo", True))}
    for k in ("antes", "depois"):
        try:
            v = int(raw.get(k, 0))
        except (TypeError, ValueError):
            raise ValueError("Folga inválida.") from None
        if not 0 <= v <= 120:
            raise ValueError("A folga deve ficar entre 0 e 120 minutos.")
        out[k] = v
    for k in ("id", "epg_id"):
        if raw.get(k):
            out[k] = str(raw[k])
    return out


def occurrences(s: dict, start_from: datetime, until: datetime):
    """(início, fim) do programa em cada ocorrência que cruza [start_from - 1 dia, until]; sem as folgas."""
    base = date.fromisoformat(s["data"])
    h, m = divmod(parse_hm(s["ini"]), 60)
    dur = timedelta(minutes=duration_min(s))
    day = (start_from - timedelta(days=1)).date()
    last = until.date()
    dias = set(s.get("dias") or [])
    while day <= last:
        if (day == base) if not dias else (day >= base and js_dow(day) in dias):
            ini = datetime.combine(day, time(h, m))
            yield ini, ini + dur
        day += timedelta(days=1)


def window(s: dict, ini: datetime, fim: datetime, tune_lead: int) -> dict:
    rec_start = ini - timedelta(minutes=int(s.get("antes", 0)))
    return {"tune_at": rec_start - timedelta(seconds=tune_lead), "rec_start": rec_start,
            "rec_end": fim + timedelta(minutes=int(s.get("depois", 0))), "ini": ini, "fim": fim}


def ini_key(ini: datetime) -> str:
    return ini.strftime("%Y-%m-%dT%H:%M")


def single_window(s: dict, tune_lead: int):
    """Janela do agendamento sem recorrência (a única ocorrência, em `data`)."""
    h, m = divmod(parse_hm(s["ini"]), 60)
    ini = datetime.combine(date.fromisoformat(s["data"]), time(h, m))
    return window(s, ini, ini + timedelta(minutes=duration_min(s)), tune_lead)


def key_of(s: dict, ini: datetime) -> str:
    return f"{s['id']}@{ini.strftime('%Y-%m-%dT%H:%M')}"


def windows(s: dict, start_from: datetime, until: datetime, tune_lead: int) -> list:
    return [window(s, i, f, tune_lead) for i, f in occurrences(s, start_from, until)]


def next_window(s: dict, now: datetime, tune_lead: int, days: int = 400):
    """Primeira ocorrência que ainda não terminou (já com a folga fim): a em andamento ou a próxima."""
    for w in windows(s, now, now + timedelta(days=days), tune_lead):
        if w["rec_end"] > now:
            return w
    return None


def overlaps(a: dict, b: dict) -> bool:
    """Duas janelas [sintonia, fim da gravação] se sobrepõem."""
    return a["tune_at"] < b["rec_end"] and b["tune_at"] < a["rec_end"]


def find_conflict(new: dict, others, now: datetime, tune_lead: int, horizon_days: int = 30):
    """A TV só toca um canal por vez: acusa o primeiro agendamento ativo de OUTRO canal cuja janela bate com a do novo.
    No mesmo canal não há conflito (duas capturas leem o mesmo stream). Devolve (outro, janela_do_outro, janela_do_novo) ou None."""
    until = now + timedelta(days=horizon_days)
    mine = [w for w in windows(new, now, until, tune_lead) if w["rec_end"] > now]
    for o in others:
        if not o.get("ativo", True) or o.get("canal_id") == new.get("canal_id") or o.get("id") == new.get("id"):
            continue
        for wo in windows(o, now, until, tune_lead):
            if wo["rec_end"] <= now or o.get("pulado") == ini_key(wo["ini"]):
                continue                      # já passou, ou essa ocorrência foi desativada pelo usuário
            for wn in mine:
                if overlaps(wn, wo):
                    return o, wo, wn
    return None
