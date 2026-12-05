"""Substitutos para testar o dtv_rec sem TV: adb falso, API do player falsa e um dash-capture falso.

Também serve para experimentar a página:  python tests/rec_fakes.py   (imprime a configuração para usar no servidor)
"""
from __future__ import annotations

import json
import os
import stat
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
MEDIA_PORT = 33083

FAKE_ADB = r'''#!/usr/bin/env python3
import os, sys
d = os.environ["FAKE_ADB_DIR"]
a = sys.argv[1:]
open(os.path.join(d, "calls.log"), "a").write(" ".join(a) + "\n")
if a[:1] == ["-s"]:
    a = a[2:]
def lines(name):
    p = os.path.join(d, name)
    return [l.strip() for l in open(p)] if os.path.exists(p) else []
def add(name, line):
    if line not in lines(name):
        open(os.path.join(d, name), "a").write(line + "\n")
if a[:1] == ["devices"]:
    print("List of devices attached")
    for s in lines("connected"):
        print(s + "\tdevice")
elif a[:1] == ["connect"]:
    add("connected", a[1]); print("connected to " + a[1])
elif a[:2] == ["forward", "--list"]:
    for l in lines("forwards"):
        print(l)
elif a[:1] == ["forward"]:
    s = (lines("connected") or ["?"])[0]
    keep = [l for l in lines("forwards") if l.split()[1:2] != [a[1]]]          # a mesma porta local é refeita (rebind), não duplicada
    open(os.path.join(d, "forwards"), "w").write("".join(l + "\n" for l in keep) + f"{s} {a[1]} {a[2]}\n")
elif a[:2] == ["shell", "am"]:
    open(os.path.join(d, "app_open"), "w").write("1"); print("Starting: Intent { cmp=com.mirakulo.tv30/.MainActivity }")
else:
    print("fake adb: comando não suportado: " + " ".join(a)); sys.exit(1)
'''

FAKE_DTV = r'''#!/usr/bin/env python3
"""dash-capture falso: eventos `live` a cada 0,3 s; para (e "empacota") com STOP / fim do stdin / limite."""
import json, os, sys, threading, time
a = sys.argv[1:]
url = a[a.index("dash-capture") + 1]
opt = lambda k, d="": a[a.index(k) + 1] if k in a else d
d, name = opt("--save-dir", "."), opt("--save-name", "capture")
h, m, s = (int(x) for x in opt("--live-record-limit", "00:10:00").split(":"))
limit = h * 3600 + m * 60 + s
ev = lambda **kw: print(json.dumps(kw), flush=True)
stop = threading.Event()
def watch():
    for line in sys.stdin:
        if "stop" in line.lower():
            break
    stop.set()
threading.Thread(target=watch, daemon=True).start()
if os.environ.get("FAKE_DTV_FAIL"):
    sys.stderr.write("MP4Box não encontrado\n"); sys.exit(2)
t0 = time.time()
while not stop.is_set() and time.time() - t0 < limit:
    el = time.time() - t0
    ev(type="live", phase="capture", elapsed=round(el, 1), recorded=round(el, 2), limit=limit, frames=int(el * 60), errors=0,
       tracks=[{"kind": "video", "state": "ok", "done": int(el), "seen": int(el), "bytes": 1000, "speed": 1900000, "dur": round(el, 2)}])
    time.sleep(0.3)
os.makedirs(d, exist_ok=True)
out = os.path.join(d, name + ".mp4")
open(out, "wb").write(b"fake mp4 of " + url.encode())
ev(type="result", out=out, outputs=[{"kind": "capture", "path": out}])
'''


def write_executable(path: Path, text: str) -> str:
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def make_adb(folder: Path) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    os.environ["FAKE_ADB_DIR"] = str(folder)
    return write_executable(folder / "adb", FAKE_ADB)


def make_dtv(folder: Path) -> str:
    return write_executable(folder / "fake_dtv.py", FAKE_DTV)


def z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082")


class FakeTv:
    """A API interna do player (/internal/...), com a TV 'aberta' só depois que o adb falso roda `am start`."""

    def __init__(self, adb_dir: Path, select_delay: float = 0.3):
        self.adb_dir = adb_dir
        self.select_delay = select_delay
        self.current = "urn:tv30:plataformacomum"          # o app recém-aberto já vem sintonizado (e assentado) no canal de antes
        self.raw_current = None                            # se definido, é a resposta literal de /current-service (null, [], texto...)
        self.selected: list = []
        self.programs = []
        self.channels = [
            {"channelName": "mais br", "majorChannelNo": 0, "minorChannelNo": 0, "channelIndex": 1, "isTv2x": False,
             "layers": {"core": {"globalServiceID": "urn:tv30:plataformacomum", "llsGroupId": 9001, "freqMhz": 0, "videoUrl": ""}}},
            {"channelName": "TV BRASIL", "majorChannelNo": 1, "minorChannelNo": 1, "channelIndex": 2, "isTv2x": True,
             "layers": {"core": {"globalServiceID": "urn:tv2x:3e7:3e7:38.01.01:7ce0", "freqMhz": 617, "videoUrl": ""}}},
            {"channelName": "Globo DTV+", "majorChannelNo": 5, "minorChannelNo": 1, "channelIndex": 13, "isTv2x": False,
             "channelLogo": "/internal/bootstrap-app/icon/globo.png", "category": "Esporte",
             "layers": {"core": {"globalServiceID": "urn:tv30:globospo", "llsGroupId": 0, "freqMhz": 277, "videoUrl": ""}}},
            {"channelName": "Outro DTV+", "majorChannelNo": 6, "minorChannelNo": 1, "channelIndex": 14, "isTv2x": False, "channelLogo": "file:///android_asset/outro.svg",
             "layers": {"core": {"globalServiceID": "urn:tv30:outro", "llsGroupId": 0, "freqMhz": 277, "videoUrl": ""}}},
        ]
        self.server = None
        self.media = None
        self.mpd_up = True
        self.mpd_port = MEDIA_PORT                         # porta do MPD "na TV": muda ao trocar de canal e em falha de sinal

    def app_open(self) -> bool:
        return (self.adb_dir / "app_open").exists()

    def set_epg(self, now: datetime):
        def prog(i, nome, off, dur):
            ini = now + timedelta(minutes=off)
            return {"id": f"bcast://x/Content{i}", "programName": nome, "rating": "L", "dateTimeIni": z(ini),
                    "dateTimeEnd": z(ini + timedelta(minutes=dur)), "synopsis": f"Sinopse de {nome}.", "genre": "Esporte", "audioLanguage": "por", "empty": "", "nothing": None}
        self.programs = [prog(34, "Programa encerrado", -65, 45), prog(35, "Programa no ar", -20, 45), prog(36, "Programa seguinte", 25, 30)]

    def start(self, port: int = 0) -> int:
        tv = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                u = urlparse(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                if not tv.app_open():
                    return self.send(503, {"error": "app fechado"})
                if u.path == "/internal/bootstrap-app/icon/globo.png":
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(PNG)))
                    self.end_headers()
                    return self.wfile.write(PNG)
                if u.path == "/internal/service-list":
                    return self.send(200, [tv.channels[0], tv.channels[1], {"channelName": "Grupo", "children": [tv.channels[2], tv.channels[3]]}])
                if u.path == "/internal/select-service":
                    gid = q.get("globalServiceID", "")
                    if not any(c["layers"]["core"]["globalServiceID"] == gid for c in tv.channels):
                        return self.send(200, {"ok": False, "error": "canal desconhecido"})
                    tv.selected.append(gid)

                    def later():
                        time.sleep(tv.select_delay)
                        tv.current = gid
                    threading.Thread(target=later, daemon=True).start()
                    return self.send(200, {"ok": True})
                if u.path == "/internal/current-service":
                    if tv.raw_current is not None:
                        return self.send(200, tv.raw_current)
                    c = next((c for c in tv.channels if c["layers"]["core"]["globalServiceID"] == tv.current), None)
                    if not c:
                        return self.send(200, {"channelName": "", "programs": [], "layers": {"core": {"globalServiceID": "", "videoUrl": ""}}})
                    core = dict(c["layers"]["core"], videoUrl=f"http://127.0.0.1:{tv.mpd_port}/broadcast0/service1/mpd.mpd")
                    return self.send(200, {"channelName": c["channelName"], "programs": tv.programs[1:2] if tv.current == "urn:tv30:globospo" else [],
                                           "layers": {"core": core}})
                if u.path == "/internal/tv3/all-services/info/esg":
                    return self.send(200, [{"globalServiceID": "urn:tv30:globospo", "programs": tv.programs}])
                if u.path == "/internal/signalinfo":
                    return self.send(200, {"strengthRaw": [-69000, -67000], "strengthPercent": [60, 63], "quality": [90, 100], "ber": 1000000,
                                           "per": 0, "mer": -2147483648, "snr": [12453, 24153], "demodLocked": True, "rfLocked": True,
                                           "modulationType": 0, "dttFrequency": 277, "dttSystem": "TV30"})
                self.send(404, {"error": "?"})

        class M(BaseHTTPRequestHandler):                 # a porta de mídia: o MPD que o tune confere antes de dar o canal como pronto
            def log_message(self, *a):
                pass

            def do_GET(self):
                data = b'<?xml version="1.0"?><MPD type="dynamic"></MPD>'
                self.send_response(200 if tv.mpd_up else 404)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        class Srv(ThreadingHTTPServer):
            allow_reuse_address = True
        self.server = Srv(("127.0.0.1", port), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.media = Srv(("127.0.0.1", MEDIA_PORT), M)
        threading.Thread(target=self.media.serve_forever, daemon=True).start()
        return self.server.server_address[1]

    def stop(self):
        for srv in (self.server, self.media):
            if srv:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    import tempfile
    d = Path(tempfile.mkdtemp(prefix="dtv_rec_fake_"))
    adb = make_adb(d / "adb")
    dtv = make_dtv(d)
    tv = FakeTv(d / "adb")
    tv.set_epg(datetime.now())
    port = tv.start(int(sys.argv[1]) if len(sys.argv) > 1 else 44642)
    cfg = {"device": "192.168.0.20", "adb": adb, "api_port": port, "dtv_tools": dtv, "save_dir": str(d / "gravacoes")}
    cfg_path = d / "dtv_rec.json"
    cfg_path.write_text(json.dumps(cfg, indent=2))
    print(f"TV falsa na porta {port}.\nUse:  DTV_REC_HOME={d} python -m dtv_rec serve\n(arquivo de configuração: {cfg_path})", flush=True)
    while True:
        time.sleep(3600)
