"""Relatório de diagnóstico (um JSON) para entender falhas de sintonia/conexão sem estar na frente da TV."""
from __future__ import annotations

import platform
import sys
from datetime import datetime

from . import __version__
from .tv import TvError, find_adb, serial_of


def _try(fn):
    try:
        return fn()
    except TvError as e:
        return {"erro": str(e)}
    except Exception as e:      # noqa: BLE001
        return {"erro": f"{type(e).__name__}: {e}"}


def collect(tv, cfg) -> dict:
    c = cfg.as_dict()
    out = {"versao": __version__, "quando": datetime.now().isoformat(timespec="seconds"), "python": sys.version.split()[0], "sistema": platform.platform(),
           "config": {k: c[k] for k in ("device", "api_port", "port", "tune_lead", "file_name", "epg_horas", "open_app_on_start")},
           "adb": find_adb(c["adb"]) or "não encontrado", "serial": serial_of(c["device"])}
    out["vinculo"] = _try(lambda: tv.link_status(repair=True))

    def adb_text(*a, with_serial=False):
        r = tv._adb(*a, with_serial=with_serial)
        return (r.stdout or "").strip() + (("\n" + r.stderr.strip()) if r.stderr.strip() else "")
    out["adb_devices"] = _try(lambda: adb_text("devices", "-l"))
    out["adb_forwards"] = _try(lambda: adb_text("forward", "--list"))
    out["canal_atual"] = _try(lambda: tv.get("/internal/current-service", timeout=5))
    out["sinal"] = _try(tv.signal)
    out["apps_do_servico_atual"] = _try(lambda: tv.get("/tv3/current-service/apps", timeout=5))

    def lista():
        d = tv.get("/internal/service-list", {"groupBy": "noGrouping", "orderBy": "ASC"}, timeout=20)
        from .tv import flatten
        res = []
        for ch in flatten(d if isinstance(d, list) else []):
            res.append({"nome": ch.get("channelName"), "numero": f"{ch.get('majorChannelNo')}.{ch.get('minorChannelNo')}", "indice": ch.get("channelIndex"),
                        "isTv2x": ch.get("isTv2x"), "core": ch.get("layers", {}).get("core")})
        return res
    out["canais"] = _try(lista)

    def esg():
        d = tv.esg()
        return [{"servico": s.get("globalServiceID"), "programas": len(s.get("programs") or []),
                 "primeiro": (s.get("programs") or [{}])[0].get("dateTimeIni"), "ultimo": (s.get("programs") or [{}])[-1].get("dateTimeEnd")} for s in d]
    out["esg"] = _try(esg)
    return out
