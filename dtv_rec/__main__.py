"""Linha de comando do dtv_rec.

  python -m dtv_rec serve [--port N] [--home PASTA]   servidor (página + API + agenda)
  python -m dtv_rec check [--json]                     garante adb + forward da porta 44642 e mostra o estado da TV
  python -m dtv_rec config show | set chave=valor ...
  python -m dtv_rec tv open-app | reboot                força a abertura do app DTV+ na TV / adb reboot
  python -m dtv_rec tune-test CANAL [--json]             sintoniza um canal mostrando cada passo (para investigar falhas)
  python -m dtv_rec diag [--out arquivo.json]            relatório de diagnóstico (adb, API, canais, sinal, EPG) para enviar a quem for ajudar
  python -m dtv_rec service install|uninstall|start|stop|restart|status|info|update|fetch|xml    serviço do Windows (WinSW); `update` aplica uma versão nova sem reinstalar

No programa compilado:  DTV-Tools.exe --rec <os mesmos comandos>
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import threading
from pathlib import Path

from . import __version__


def _build(args):
    from .config import Config, data_dir, search_path
    os.environ["PATH"] = search_path()                    # serviço: inclui o PATH do usuário (MP4Box, ffmpeg, adb)
    from .engine import Engine
    from .server import App
    from .store import Store
    from .tv import Tv
    cfg = Config()
    store = Store(data_dir() / "state.json")
    tv = Tv(cfg)
    return App(cfg, store, tv, Engine(cfg, store, tv))


def cmd_serve(args) -> int:
    from .server import make_server, serve_in_thread
    app = _build(args)
    try:
        srv = make_server(app, args.port)
    except OSError as e:
        print(f"Não consegui abrir a porta {args.port or app.cfg['port']}: {e}", file=sys.stderr)
        return 2
    port = srv.server_address[1]
    stop = threading.Event()
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: stop.set())
    app.engine.start()
    serve_in_thread(srv)
    lan = " + rede local (usuário e senha)" if app.cfg.lan_enabled() else ""
    print(f"dtv_rec {__version__} em http://127.0.0.1:{port}{lan}  (TV: {app.cfg['device'] or 'não configurada'}; Ctrl+C para parar)", flush=True)
    while not stop.wait(0.5) and not app.stop_event.is_set():
        pass
    print("Encerrando: parando e empacotando as gravações em andamento...", flush=True)
    srv.shutdown()
    app.engine.stop()
    print("Servidor parado.", flush=True)
    return 0


def cmd_check(args) -> int:
    from .config import Config
    from .tv import Tv
    st = Tv(Config()).link_status(repair=True)
    ok = bool(st["connected"] and st["forward"] and st["api"])
    if args.json:
        print(json.dumps(dict(st, ok=ok), ensure_ascii=False))
    else:
        mark = lambda b: "ok" if b else "FALHOU"          # noqa: E731
        print(f"adb: {mark(st['adb'])} | TV ({st['device'] or '-'}): {mark(st['connected'])} | forward {st['api_port']}: {mark(st['forward'])} | "
              f"API do player: {mark(st['api'])}" + (f"\n{st['message']}" if st["message"] else ""))
    return 0 if ok else 1


def cmd_config(args) -> int:
    from .config import Config
    cfg = Config()
    if args.action == "set":
        changes = {}
        for kv in args.pairs:
            k, sep, v = kv.partition("=")
            if not sep:
                print(f"Use chave=valor (recebi {kv!r}).", file=sys.stderr)
                return 2
            changes[k.strip()] = v
        try:
            if "lan_hash" in changes:
                raise ValueError("lan_hash não se define à mão; use lan_password=- (a senha vem da entrada padrão).")
            pw = changes.pop("lan_password", None)
            if pw is not None:
                cfg.set_lan_password(sys.stdin.readline().rstrip("\r\n") if pw == "-" else pw)
            cfg.update(changes)
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
    print(json.dumps(cfg.as_dict(), ensure_ascii=False, indent=2))
    print(f"({cfg.path})", file=sys.stderr)
    return 0


def cmd_tv(args) -> int:
    from .config import Config
    from .tv import Tv, TvError
    tv = Tv(Config())
    try:
        if args.action == "open-app":
            tv.open_app()
            print("App DTV+ aberto.")
        else:
            tv.reboot()
            print("adb reboot enviado. A TV reinicia e o servidor volta a conectar sozinho.")
        return 0
    except TvError as e:
        print(e, file=sys.stderr)
        return 1


def _resolve_channel(tv, wanted: str):
    chans = tv.channels()
    exact = [c for c in chans if c["id"] == wanted]
    if exact:
        return exact[0]
    hits = [c for c in chans if wanted.lower() in c["nome"].lower() or wanted == c["numero"]]
    if len(hits) == 1:
        return hits[0]
    raise ValueError(("Mais de um canal combina com “%s”: " % wanted + ", ".join(c["nome"] for c in hits)) if hits else
                     f"Canal não encontrado: {wanted!r}. Canais: " + ", ".join(f"{c['nome']} ({c['id']})" for c in chans))


def cmd_tune_test(args) -> int:
    from .config import Config
    from .tv import Trace, Tv, TvError
    tv = Tv(Config())
    tr = Trace("tune-test")
    msg = ""
    try:
        tv.link_status(repair=True)
        tv.ensure_app(trace=tr)                      # sem o app aberto a TV nem lista os canais
        ch = _resolve_channel(tv, args.canal)
        print(f"Sintonizando {ch['nome']} ({ch['id']})…", file=sys.stderr)
        tv.tune(ch["id"], trace=tr)
    except (TvError, ValueError) as e:
        msg = str(e)
    if args.json:
        print(json.dumps({"ok": bool(tr.ok), "mensagem": msg, "eventos": tr.events}, ensure_ascii=False, indent=1))
    else:
        print("\n".join(tr.lines()))
        print("\nRESULTADO: " + ("sintonizou e o MPD responde" if tr.ok else "FALHOU: " + msg))
    return 0 if tr.ok else 1


def cmd_diag(args) -> int:
    from . import diag
    from .config import Config
    from .tv import Tv
    path = args.out or f"dtv_rec_diag_{__import__('datetime').datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    rep = diag.collect(Tv(Config()), Config())
    with open(path, "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=1)
    print(f"Relatório salvo em {os.path.abspath(path)}")
    return 0


def cmd_service(args) -> int:
    from . import winsvc
    from .config import Config
    try:
        if args.action == "fetch":
            print(winsvc.fetch_winsw(lambda m: print(m, flush=True)))
            return 0
        if args.action == "install":
            pwd = args.password or os.environ.get("DTV_REC_SERVICE_PASSWORD", "")
            if args.password_stdin:
                pwd = sys.stdin.readline().rstrip("\r\n")
            elif args.account and not pwd and sys.stdin.isatty():
                import getpass
                pwd = getpass.getpass(f"Senha da conta {winsvc.local_account(args.account)}: ")
            print("Serviço instalado em", winsvc.install(Config(), args.account or "", pwd, lambda m: print(m, flush=True)))
            print("Inicie com: service start")
            return 0
        if args.action == "xml":
            e, a, w = winsvc.launch_command()
            from .config import data_dir
            print(winsvc.build_xml(e, a, w, str(data_dir()), winsvc.local_account(args.account) if args.account else "", str(Path.home())))
            return 0
        if args.action == "status":
            print(winsvc.status())
            return 0
        if args.action == "info":
            print(json.dumps(winsvc.info(), ensure_ascii=False))
            return 0
        if args.action == "update":
            r = winsvc.update(lambda m: print(m, flush=True))
            print("Serviço atualizado e em execução." if r["started"] else "Serviço atualizado (estava parado; inicie com: service start).")
            return 0
        return winsvc.control(args.action)
    except (RuntimeError, ValueError) as e:
        print(e, file=sys.stderr)
        return 2


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="dtv_rec", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--home", help="pasta de dados (padrão: %%APPDATA%%\\DTV\\rec ou ~/.config/dtv/rec)")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("serve")
    p.add_argument("--port", type=int, default=None)
    p.set_defaults(fn=cmd_serve)
    p = sub.add_parser("check")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_check)
    p = sub.add_parser("config")
    p.add_argument("action", choices=["show", "set"])
    p.add_argument("pairs", nargs="*")
    p.set_defaults(fn=cmd_config)
    p = sub.add_parser("tv")
    p.add_argument("action", choices=["open-app", "reboot"])
    p.set_defaults(fn=cmd_tv)
    p = sub.add_parser("tune-test")
    p.add_argument("canal", help="globalServiceID, número (5.1) ou parte do nome do canal")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_tune_test)
    p = sub.add_parser("diag")
    p.add_argument("--out", help="arquivo do relatório (padrão: dtv_rec_diag_AAAAMMDD_HHMMSS.json na pasta atual)")
    p.set_defaults(fn=cmd_diag)
    p = sub.add_parser("service")
    p.add_argument("action", choices=["install", "uninstall", "start", "stop", "restart", "status", "info", "update", "fetch", "xml"])
    p.add_argument("--account", default="", help="conta local do usuário com que o serviço roda (exige a senha; padrão: conta local do sistema, sem senha)")
    p.add_argument("--password", default="", help="senha da conta (prefira --password-stdin)")
    p.add_argument("--password-stdin", action="store_true", help="lê a senha da entrada padrão")
    p.set_defaults(fn=cmd_service)
    args = ap.parse_args(argv)
    if args.home:
        os.environ["DTV_REC_HOME"] = args.home
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
