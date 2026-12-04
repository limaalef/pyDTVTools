"""Padrão de nome do arquivo gravado: texto com {campos}, preenchido a cada gravação.

Campos: {data} AAAAMMDD · {hora} HHMMSS · {hh} horas · {min} minutos · {seg} segundos · {ano} · {mes} · {dia} · {canal} nome do canal · {numero} número do canal (5.1) · {programa}
O padrão de fábrica reproduz o nome de sempre: {data}_{hora}_{programa}
"""
from __future__ import annotations

import re
from datetime import datetime

DEFAULT = "{data}_{hora}_{programa}"
FIELDS = {"data": "AAAAMMDD", "hora": "HHMMSS", "hh": "horas (HH)", "min": "minutos (MM)", "seg": "segundos (SS)", "ano": "ano", "mes": "mês", "dia": "dia", "canal": "nome do canal", "numero": "número do canal", "programa": "nome do programa"}
ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
TOKEN = re.compile(r"\{(\w+)\}")


def clean(value: str, limit: int = 80) -> str:
    v = ILLEGAL.sub(" ", str(value or "")).replace("\u00a0", " ")        # caracteres proibidos em nome de arquivo viram espaço
    v = re.sub(r"\s+", " ", v).strip(" ._")
    return v[:limit].strip(" ._")


def validate(pattern: str) -> str:
    p = str(pattern or "").strip()
    if not p:
        raise ValueError("O padrão do nome do arquivo não pode ficar vazio.")
    if len(p) > 120:
        raise ValueError("O padrão do nome do arquivo é longo demais (máximo 120 caracteres).")
    unknown = sorted({t for t in TOKEN.findall(p) if t not in FIELDS})
    if unknown:
        raise ValueError("Campo desconhecido: " + ", ".join("{" + t + "}" for t in unknown) + ". Use: " + ", ".join("{" + t + "}" for t in FIELDS) + ".")
    literal = TOKEN.sub("", p)
    if ILLEGAL.search(literal.replace("{", "").replace("}", "")) or "{" in literal or "}" in literal:
        raise ValueError('O padrão não pode ter / \\ : * ? " < > | nem chaves soltas.')
    if not render(p, example_context()):
        raise ValueError("O padrão gera um nome vazio.")
    return p


def context(now: datetime, sched: dict) -> dict:
    return {"data": now.strftime("%Y%m%d"), "hora": now.strftime("%H%M%S"), "hh": now.strftime("%H"), "min": now.strftime("%M"), "seg": now.strftime("%S"), "ano": now.strftime("%Y"), "mes": now.strftime("%m"), "dia": now.strftime("%d"),
            "canal": sched.get("canal_nome", ""), "numero": str(sched.get("canal_numero", "")).replace(".", "-"), "programa": sched.get("nome", "")}


def example_context() -> dict:
    return context(datetime.now(), {"canal_nome": "Globo DTV+", "canal_numero": "5.1", "nome": "Jornal da Noite"})


def render(pattern: str, ctx: dict) -> str:
    out = TOKEN.sub(lambda m: clean(ctx.get(m.group(1), "")), pattern)
    out = re.sub(r"_{2,}", "_", re.sub(r"\s+", " ", out)).strip(" ._-")
    return out[:150].strip(" ._-") or ""
