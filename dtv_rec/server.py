"""Servidor HTTP: API JSON + a página (dtv_rec/web). Em 127.0.0.1; com `lan` ligado também na rede local, e aí só com usuário e senha (Basic).

Proteções de um servidor local que comanda hardware: confere o cabeçalho Host (contra DNS rebinding) e, nas escritas, o Origin e o
Content-Type JSON (contra páginas de outros sites). Não envia cabeçalhos CORS.
"""
from __future__ import annotations

import base64
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import __version__
from . import naming
from .config import HOST
from .engine import Conflict
from .tv import TvError

WEB = Path(__file__).resolve().parent / "web"
WEB_CONFIG_KEYS = ("folga_antes", "folga_depois", "device", "save_dir", "tmp_dir", "file_name", "epg_horas", "open_app_on_start")      # o resto só pelo arquivo, pela GUI ou pela linha de comando
MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml",
        ".woff2": "font/woff2", ".txt": "text/plain; charset=utf-8"}


class App:
    def __init__(self, cfg, store, tv, engine):
        self.cfg, self.store, self.tv, self.engine = cfg, store, tv, engine
        self.stop_event = threading.Event()          # POST /api/shutdown liga; o `serve` encerra de forma graciosa


def make_server(app: App, port: int | None = None) -> ThreadingHTTPServer:
    port = int(app.cfg["port"]) if port is None else port
    allowed_hosts = None          # definido depois de abrir a porta (com porta 0 nos testes)
    lan = app.cfg.lan_enabled()   # decidido na abertura: ligar/desligar a rede local vale no próximo início
    fails: dict = {}              # ip -> (falhas, bloqueado_até): freia tentativa de senha
    fails_lock = threading.Lock()

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "dtv_rec/" + __version__

        def log_message(self, *a):
            pass

        # ── resposta ──
        def reply(self, code, body, ctype="application/json; charset=utf-8", extra=None):
            data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            extra = dict(extra or {})
            self.send_header("Cache-Control", extra.pop("Cache-Control", "no-store"))
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in extra.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def fail(self, code, msg):
            self.reply(code, {"error": msg})

        def is_local(self) -> bool:
            return self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

        def lan_guard(self, write: bool) -> bool:
            """Cliente de fora da máquina: precisa de `lan` ligado, de usuário e senha e (nas escritas) de mesma origem."""
            ip = self.client_address[0]
            if not (lan and app.cfg.lan_enabled()):
                self.fail(403, "Acesso pela rede local desativado.")
                return False
            with fails_lock:
                n, until = fails.get(ip, (0, 0.0))
            if until > time.time():
                self.fail(429, "Muitas tentativas. Aguarde alguns minutos.")
                return False
            user = pwd = ""
            auth = self.headers.get("Authorization") or ""
            if auth[:6].lower() == "basic ":
                try:
                    user, _, pwd = base64.b64decode(auth[6:].strip()).decode("utf-8").partition(":")
                except (ValueError, UnicodeDecodeError):
                    pass
            if not (user and app.cfg.check_lan(user, pwd)):
                with fails_lock:
                    n += 1
                    fails[ip] = (0, time.time() + 300) if n >= 8 else (n, 0.0)
                time.sleep(0.5)
                self.reply(401, {"error": "Autenticação necessária."}, extra={"WWW-Authenticate": 'Basic realm="DTV+ Recording Server", charset="UTF-8"'})
                return False
            with fails_lock:
                fails.pop(ip, None)
            if write:
                origin = self.headers.get("Origin")
                host = (self.headers.get("Host") or "").lower()
                if origin and origin.lower() not in (f"http://{host}", f"https://{host}"):
                    self.fail(403, "Origem não permitida.")
                    return False
                if not (self.headers.get("Content-Type") or "").lower().startswith("application/json"):
                    self.fail(415, "Use Content-Type: application/json.")
                    return False
            return True

        def guard(self, write: bool) -> bool:
            if not self.is_local():
                return self.lan_guard(write)
            hosts = {f"127.0.0.1:{self.server.server_address[1]}", f"localhost:{self.server.server_address[1]}"}
            if (self.headers.get("Host") or "").lower() not in hosts:
                self.fail(403, "Host não permitido.")
                return False
            if write:
                origin = self.headers.get("Origin")
                if origin and origin.lower() not in {"http://" + h for h in hosts}:
                    self.fail(403, "Origem não permitida.")
                    return False
                if not (self.headers.get("Content-Type") or "").lower().startswith("application/json"):
                    self.fail(415, "Use Content-Type: application/json.")
                    return False
            return True

        def body(self) -> dict:
            d = json.loads(self._raw.decode("utf-8") or "{}")
            if not isinstance(d, dict):
                raise ValueError("Esperava um objeto JSON.")
            return d

        # ── métodos ──
        def do_GET(self):
            self.handle_any("GET")

        def do_HEAD(self):
            self.handle_any("GET")

        def do_POST(self):
            self.handle_any("POST")

        def do_PUT(self):
            self.handle_any("PUT")

        def do_DELETE(self):
            self.handle_any("DELETE")

        def handle_any(self, method):
            try:
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    n = -1
                if not 0 <= n <= 100_000:
                    self.close_connection = True
                    return self.fail(413, "Pedido inválido ou grande demais.")
                self._raw = self.rfile.read(n) if n else b""       # sempre consome o corpo: a conexão é reaproveitada (keep-alive)
                u = urlparse(self.path)
                if not self.guard(write=method != "GET"):
                    return
                if not u.path.startswith("/api/"):
                    return self.static(u.path) if method == "GET" else self.fail(405, "Método não permitido.")
                self.api(method, u.path[5:], parse_qs(u.query))
            except json.JSONDecodeError:
                self.fail(400, "JSON inválido.")
            except ValueError as e:
                self.fail(400, str(e))
            except Conflict as e:
                self.fail(409, str(e))
            except KeyError:
                self.fail(404, "Não encontrado.")
            except TvError as e:
                self.fail(503, str(e))
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as e:      # noqa: BLE001
                app.engine.log(f"erro na API {self.command} {self.path}: {type(e).__name__}: {e}")
                self.fail(500, "Erro interno.")

        def static(self, path):
            name = "index.html" if path in ("/", "") else path.lstrip("/")
            f = (WEB / name).resolve()
            if name.startswith(".") or ".." in name or "\\" in name or not f.is_file() or WEB.resolve() not in f.parents:
                return self.fail(404, "Não encontrado.")
            cache = {"Cache-Control": "public, max-age=86400"} if f.parent.name == "fonts" else None
            self.reply(200, f.read_bytes(), MIME.get(f.suffix, "application/octet-stream"), cache)

        # ── API ──
        def api(self, method, path, q):
            e = app.engine
            if method == "GET":
                if path == "status":
                    return self.reply(200, dict(e.status(), version=__version__, port=self.server.server_address[1]))
                if path == "schedules":
                    return self.reply(200, e.schedules_view())
                if path == "history":
                    return self.reply(200, app.store.history())
                if path == "channels":
                    return self.reply(200, e.channels())
                if path == "epg":
                    cid = (q.get("canal") or [""])[0]
                    if not cid:
                        raise ValueError("Informe o canal.")
                    return self.reply(200, e.epg(cid))
                if path == "logo":
                    cid = (q.get("canal") or [""])[0]
                    data, ctype = e.channel_logo(cid)           # KeyError → 404 (a página mostra o marcador no lugar)
                    return self.reply(200, data, ctype, {"Cache-Control": "private, max-age=3600",
                                                         "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox"})
                if path == "hardware":
                    return self.reply(200, e.hardware())
                if path == "config":
                    return self.reply(200, {k: app.cfg[k] for k in WEB_CONFIG_KEYS})
                if path == "logs":
                    return self.reply(200, list(e.logs))
                if path == "tv/traces":
                    return self.reply(200, list(reversed(e.tune_traces)))
                if path == "nome-exemplo":
                    fmt = (q.get("formato") or [""])[0]
                    try:
                        naming.validate(fmt)
                        return self.reply(200, {"exemplo": naming.render(fmt, naming.example_context()) + ".mp4", "erro": "", "campos": naming.FIELDS})
                    except ValueError as err:
                        return self.reply(200, {"exemplo": "", "erro": str(err), "campos": naming.FIELDS})
            elif method == "POST" and path == "schedules":
                return self.reply(201, e.save_schedule(self.body()))
            elif method == "PUT" and path == "config":
                changes = {k: v for k, v in self.body().items() if k in WEB_CONFIG_KEYS}
                app.cfg.update(changes)
                return self.reply(200, {k: app.cfg[k] for k in WEB_CONFIG_KEYS})
            if method == "POST" and path == "epg/refresh":
                d = e.refresh_epg()
                return self.reply(200, {"atualizado": d["atualizado"]})
            if method == "POST" and path == "history/verify":
                return self.reply(200, e.verify_history())
            if method == "POST" and path == "tv/open-app":
                return self.reply(200, e.open_app())
            if method == "POST" and path == "tv/reboot":
                return self.reply(200, e.reboot_tv())
            if method == "POST" and path == "tv/tune-test":
                cid = str(self.body().get("canal_id") or "")
                if not cid:
                    raise ValueError("Escolha o canal.")
                return self.reply(200, e.tune_test(cid))
            if method == "POST" and path == "shutdown":
                app.stop_event.set()
                return self.reply(200, {"ok": True})
            m = re.fullmatch(r"schedules/([0-9a-f]{8})", path)
            if m:
                if method == "PUT":
                    return self.reply(200, e.save_schedule(self.body(), m.group(1)))
                if method == "DELETE":
                    if not e.delete_schedule(m.group(1)):
                        raise KeyError
                    return self.reply(200, {"ok": True})
            m = re.fullmatch(r"schedules/([0-9a-f]{8})/active", path)
            if m and method == "POST":
                return self.reply(200, e.set_active(m.group(1), bool(self.body().get("ativo"))))
            m = re.fullmatch(r"runs/([0-9a-f]{8})/stop", path)
            if m and method == "POST":
                res = e.stop_run(m.group(1))
                if not res:
                    raise KeyError
                return self.reply(200, res)
            self.fail(404, "Não encontrado.")

    srv = ThreadingHTTPServer(("0.0.0.0" if lan else HOST, port), H)
    srv.daemon_threads = True
    return srv


def serve_in_thread(srv: ThreadingHTTPServer) -> threading.Thread:
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return t
