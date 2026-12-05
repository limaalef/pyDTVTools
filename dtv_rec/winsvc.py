"""Serviço do Windows via WinSW (https://github.com/winsw/winsw, v3): o programa gera o XML e o WinSW registra o serviço.

O serviço roda com a conta do próprio usuário: a chave do adb (autorização da TV) e as pastas de gravação são dele.
O WinSW não tem janela de credenciais: usuário e senha entram na linha de comando da instalação (`install --user U --pass P`) e o próprio WinSW
pede a elevação (UAC). O nome da conta vai no XML; a senha nunca é gravada em arquivo.

O WinSW (MIT, ~670 KB, usa o .NET Framework que já vem no Windows 10/11) é baixado sob demanda, com o SHA-256 conferido, como o ffmpeg.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from xml.sax.saxutils import escape

from . import __version__
from .config import data_dir, search_path

SERVICE_ID = "DTVRec"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0

WINSW_VERSION = "v3.0.0-alpha.11"
WINSW_FILE = "WinSW-net461.exe"
WINSW_URL = f"https://github.com/winsw/winsw/releases/download/{WINSW_VERSION}/{WINSW_FILE}"
WINSW_SHA256 = "91bce26b4fa3a7534e7967c1804d7417737b7169014435e5b3b31924bf19f3ee"
WINSW_MAX_BYTES = 5_000_000
WINSW_LICENSE = "MIT (Kohsuke Kawaguchi, Sun Microsystems, CloudBees, Oleg Nenashev e colaboradores) — https://github.com/winsw/winsw"


def service_dir() -> Path:
    d = data_dir() / "service"
    d.mkdir(parents=True, exist_ok=True)
    return d


def launch_command() -> tuple:
    """(executável, argumentos, pasta de trabalho) que o serviço executa."""
    if getattr(sys, "frozen", False):
        return sys.executable, "--rec serve", str(Path(sys.executable).parent)
    root = Path(__file__).resolve().parent.parent
    return sys.executable, "-m dtv_rec serve", str(root)


def local_account(name: str = "") -> str:
    """Só conta local: `.\\usuario` (a parte do domínio, se vier, é descartada)."""
    user = (name or os.environ.get("USERNAME") or os.environ.get("USER") or "").strip().split("\\")[-1].split("@")[0]
    return f".\\{user}" if user else ""


def current_account() -> str:
    return local_account()


def build_xml(executable: str, arguments: str, workdir: str, home: str, account: str = "", profile: str = "") -> str:
    """Sem `account`: o serviço roda na conta local do sistema (LocalSystem), que não tem senha nem PIN. Como ela não é a do usuário, o XML aponta
    para o perfil dele (`profile`): a chave de autorização do adb (.android) e a pasta de gravação padrão (Vídeos\\DTV) continuam sendo as dele."""
    acct = f"\n  <serviceaccount>\n    <username>{escape(account)}</username>\n    <allowservicelogon>true</allowservicelogon>\n  </serviceaccount>" if account else ""
    prof = ""
    if profile and not account:
        q = {'"': '&quot;'}
        prof = (f'\n  <env name="USERPROFILE" value="{escape(profile, q)}"/>'
                f'\n  <env name="ANDROID_USER_HOME" value="{escape(os.path.join(profile, ".android"), q)}"/>')
    return f"""<service>
  <id>{SERVICE_ID}</id>
  <name>DTV+ Recording Server</name>
  <description>DTVRS: servidor de gravação do DTV+ (pyDTVTools). dtv_rec {__version__}</description>
  <executable>{escape(executable)}</executable>
  <arguments>{escape(arguments)}</arguments>
  <workingdirectory>{escape(workdir)}</workingdirectory>
  <env name="DTV_REC_HOME" value="{escape(home, {'"': '&quot;'})}"/>
  <env name="PATH" value="{escape(search_path(), {'"': '&quot;'})}"/>{prof}
  <startmode>Automatic</startmode>
  <delayedAutoStart>true</delayedAutoStart>
  <onfailure action="restart" delay="10 sec"/>
  <onfailure action="restart" delay="30 sec"/>
  <resetfailure>1 hour</resetfailure>
  <stoptimeout>120 sec</stoptimeout>
  <log mode="roll-by-size"><sizeThreshold>5120</sizeThreshold><keepFiles>4</keepFiles></log>{acct}
</service>
"""


def find_winsw(given: str = "") -> str:
    names = (WINSW_FILE, "WinSW-x64.exe", "WinSW.exe", "winsw.exe")
    here = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
    bases = [here, here / "tools", service_dir()]
    if getattr(sys, "_MEIPASS", None):
        bases.insert(0, Path(sys._MEIPASS) / "tools")
    cands = [given] if given else []
    for b in bases:
        cands += [str(b / n) for n in names]
    which = shutil.which("winsw")
    if which:
        cands.append(which)
    return next((c for c in cands if c and os.path.isfile(c)), "")


def sha256_of(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch_winsw(log=print, url: str = WINSW_URL, sha256: str = WINSW_SHA256) -> str:
    """Baixa o WinSW para a pasta do serviço, confere o tamanho e o SHA-256 e só então grava o arquivo definitivo."""
    dest = service_dir() / WINSW_FILE
    if dest.is_file() and sha256_of(dest) == sha256:
        return str(dest)
    log(f"Baixando o WinSW {WINSW_VERSION} ({url})…")
    log(f"Licença: {WINSW_LICENSE}")
    fd, tmp = tempfile.mkstemp(suffix=".part", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "wb") as out, urllib.request.urlopen(url, timeout=60) as r:
            total = 0
            while True:
                chunk = r.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > WINSW_MAX_BYTES:
                    raise RuntimeError("O arquivo baixado é maior que o esperado; descartado.")
                out.write(chunk)
        got = sha256_of(tmp)
        if got != sha256:
            raise RuntimeError(f"SHA-256 do WinSW não confere (esperado {sha256[:12]}…, obtido {got[:12]}…); arquivo descartado.")
        os.replace(tmp, dest)
    except (OSError, urllib.error.URLError) as e:
        raise RuntimeError(f"Não consegui baixar o WinSW: {e}") from None
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    log("WinSW baixado e verificado (SHA-256 confere).")
    return str(dest)


def parse_sc_state(text: str) -> str:
    """Saída do `sc query`: absent | stopped | running | starting | stopping | other."""
    if re.search(r"\b1060\b", text or ""):
        return "absent"
    # o rótulo da linha muda com o idioma do Windows (STATE / ESTADO / ...), mas o nome do estado que vem depois do código não
    m = re.search(r":\s*\d+\s+(RUNNING|STOPPED|START_PENDING|STOP_PENDING)\b", text or "")
    return {"RUNNING": "running", "STOPPED": "stopped", "START_PENDING": "starting", "STOP_PENDING": "stopping"}.get(m.group(1), "other") if m else "other"


def _need_windows():
    if os.name != "nt":
        raise RuntimeError("O serviço do Windows só existe no Windows. No Linux use systemd rodando `python -m dtv_rec serve`.")


def status() -> str:
    _need_windows()
    r = subprocess.run(["sc", "query", SERVICE_ID], capture_output=True, text=True, creationflags=NO_WINDOW)
    return parse_sc_state((r.stdout or "") + (r.stderr or ""))


def _winsw(args: list) -> tuple:
    exe = str(service_dir() / f"{SERVICE_ID}.exe")
    r = subprocess.run([exe] + args, capture_output=True, text=True, creationflags=NO_WINDOW)
    return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()


def install(cfg, account: str = "", password: str = "", log=print) -> str:
    """Registra o serviço. O WinSW pede a elevação (UAC) sozinho.

    Padrão: conta local do sistema (LocalSystem), sem senha: contas que entram com PIN/Windows Hello não têm senha para o logon de serviço.
    Só com `account` + `password` explícitos o serviço roda como essa conta local (`.\\usuario`)."""
    _need_windows()
    if account and not password:
        raise RuntimeError("Para rodar o serviço com uma conta de usuário é preciso a senha dela (PIN não serve); sem conta, o serviço usa a conta local do sistema.")
    profile = str(Path.home())
    if not cfg["save_dir"]:
        cfg.update({"save_dir": str(Path(profile) / "Videos" / "DTV")})      # a conta do sistema tem outro "Vídeos": fixa o do usuário
    account = local_account(account) if account else ""
    src = find_winsw(cfg["winsw"]) or fetch_winsw(log)
    d = service_dir()
    shutil.copyfile(src, d / f"{SERVICE_ID}.exe")
    exe, args, wd = launch_command()
    (d / f"{SERVICE_ID}.xml").write_text(build_xml(exe, args, wd, str(data_dir()), account, profile), encoding="utf-8")
    code, out = _winsw(["install", "--user", account, "--pass", password] if account else ["install"])
    if code != 0:
        raise RuntimeError("A instalação do serviço falhou" + (f": {out[:300].replace(password, '***') if password else out[:300]}" if out else " (confirme a janela de permissão do Windows)."))
    return str(d)


def xml_fields(xml: str) -> dict:
    """O que o XML instalado diz sobre o programa que o serviço executa (para saber se o serviço aponta para a versão atual)."""
    def tag(name):
        m = re.search(rf"<{name}>(.*?)</{name}>", xml or "", re.S)
        return m.group(1).strip() if m else ""
    home = re.search(r'<env name="DTV_REC_HOME" value="([^"]*)"', xml or "")
    ver = re.search(r"dtv_rec ([\w.\-+]+)</description>", xml or "")
    return {"version": ver.group(1) if ver else "", "executable": tag("executable"), "arguments": tag("arguments"), "workingdirectory": tag("workingdirectory"),
            "home": home.group(1) if home else "", "account": tag("username")}


def update_reasons(old_xml: str, new_xml: str) -> list:
    """Diferenças que pedem atualizar o serviço (o PATH não conta: muda de um processo para outro sem significar nada)."""
    a, b = xml_fields(old_xml), xml_fields(new_xml)
    names = {"version": "versão do programa", "executable": "executável", "arguments": "argumentos", "workingdirectory": "pasta do programa", "home": "pasta de dados"}
    return [f"{names[k]}: {a[k] or '—'} → {b[k] or '—'}" for k in names if a[k] != b[k]]


def _new_xml(old_xml: str) -> str:
    exe, args, wd = launch_command()
    return build_xml(exe, args, wd, str(data_dir()), xml_fields(old_xml)["account"], str(Path.home()))


def info() -> dict:
    """Estado do serviço e se ele precisa ser atualizado: {state, installed, reasons, version_service, version_current}."""
    state = status()
    xml_path = service_dir() / f"{SERVICE_ID}.xml"
    old = xml_path.read_text(encoding="utf-8") if xml_path.is_file() else ""
    installed = state != "absent"
    return {"state": state, "installed": installed, "version_current": __version__, "version_service": xml_fields(old)["version"],
            "reasons": update_reasons(old, _new_xml(old)) if installed and old else []}


def _wait_state(wanted, timeout: float, sleep=time.sleep) -> str:
    end = time.time() + timeout
    st = status()
    while st not in wanted and time.time() < end:
        sleep(1.0)
        st = status()
    return st


def update(log=print, sleep=time.sleep) -> dict:
    """Atualiza o serviço sem desinstalar: para (o servidor empacota o que estiver gravando), regrava o XML com o programa atual (executável, pasta,
    PATH e ambiente) e inicia de novo se estava rodando. Agendamentos, histórico e configuração ficam na pasta de dados e não são tocados.
    A conta do serviço é mantida; trocar de conta ou o modo de início exige `uninstall` + `install`."""
    _need_windows()
    d = service_dir()
    if not (d / f"{SERVICE_ID}.exe").is_file() or status() == "absent":
        raise RuntimeError("O serviço não está instalado. Use `service install`.")
    xml_path = d / f"{SERVICE_ID}.xml"
    old = xml_path.read_text(encoding="utf-8") if xml_path.is_file() else ""
    new = _new_xml(old)
    was = status()
    reasons = update_reasons(old, new)
    if was in ("running", "starting", "stopping"):
        log("Parando o serviço (o que está gravando é empacotado)…")
        code, out = _winsw(["stop"])
        if _wait_state(("stopped",), 150, sleep) != "stopped":
            raise RuntimeError("O serviço não parou a tempo" + (f": {out[:200]}" if out else "") + ". Nada foi alterado; tente `service stop` e depois `service update`.")
    xml_path.write_text(new, encoding="utf-8")
    log("XML do serviço regravado" + (": " + "; ".join(reasons) if reasons else " (sem mudanças de programa)") + ".")
    started = False
    if was in ("running", "starting", "stopping"):
        log("Iniciando o serviço…")
        code, out = _winsw(["start"])
        if code != 0 or _wait_state(("running", "starting"), 60, sleep) not in ("running", "starting"):
            raise RuntimeError("O serviço foi atualizado, mas não iniciou" + (f": {out[:200]}" if out else "") + ". Use `service start` e veja o registro em service\\DTVRec.err.log.")
        started = True
    return {"was": was, "started": started, "reasons": reasons}


def control(action: str) -> int:
    _need_windows()
    if action not in ("start", "stop", "restart", "uninstall"):
        raise ValueError(action)
    if not (service_dir() / f"{SERVICE_ID}.exe").is_file():
        raise RuntimeError("O serviço não está instalado.")
    code, out = _winsw([action])
    if code != 0 and out:
        print(out[:300], file=sys.stderr)
    return code
