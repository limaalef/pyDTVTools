"""A TV: adb (connect, forward, abrir o app) e a API interna do player DTV+ (porta 44642, só em loopback na TV).

Mesma ideia do tv_canais.py: o adb faz o forward da porta 44642 e a API troca de canal (/internal/select-service).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

PKG = "com.mirakulo.tv30"
ACTIVITY = PKG + "/.MainActivity"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0       # CREATE_NO_WINDOW: o servidor roda sem console


class TvError(Exception):
    pass


class Trace:
    """Registro passo a passo de uma sintonia (para entender por que falha): cada evento tem o tempo em segundos desde o início."""

    def __init__(self, label: str = ""):
        self.label = label
        self.t0 = time.time()
        self.events: list = []
        self.ok = None

    def add(self, ev: str, **data):
        self.events.append({"t": round(time.time() - self.t0, 1), "ev": ev, **{k: v for k, v in data.items() if v is not None}})

    def lines(self) -> list:
        out = []
        for e in self.events:
            rest = ", ".join(f"{k}={str(v)[:120]}" for k, v in e.items() if k not in ("t", "ev"))
            out.append(f"{e['t']:6.1f}s  {e['ev']}" + (f"  {rest}" if rest else ""))
        return out


def explain(tr: Trace) -> str:
    """Resume em português o motivo mais provável da falha, a partir dos eventos."""
    evs = tr.events
    last = lambda name: next((e for e in reversed(evs) if e["ev"] == name), None)          # noqa: E731
    if last("app_sem_resposta"):
        return "O app DTV+ não respondeu mesmo depois de aberto (a TV pode estar em espera, com outro app em primeiro plano ou travada)."
    sel = last("select")
    if sel and sel.get("ok") is False:
        return f"A TV recusou o comando de troca de canal ({sel.get('resposta')})."
    if last("mpd_nao_respondeu") and not last("pronto"):
        return ("O canal está selecionado e a TV informa o endereço do vídeo, mas o manifesto (MPD) não respondeu: "
                "confira o redirecionamento da porta de mídia e se há sinal.")
    polls = [e for e in evs if e["ev"] == "atual"]
    if polls and sel:
        tuned = [e for e in polls if e.get("igual")]
        if not tuned:
            return ("A TV aceitou o comando, mas o canal atual não mudou para o pedido (ficou em "
                    f"{polls[-1].get('canal') or 'nenhum'}). Pode ser o app em segundo plano, a lista de canais desatualizada ou o canal fora do ar.")
        sig = last("sinal")
        if sig and sig.get("demod") is False:
            return "O canal foi selecionado, mas não há sinal (o demodulador não travou nessa frequência)."
        return "O canal foi selecionado, mas a TV não entregou o endereço do vídeo (videoUrl vazio): serviço sem dados no momento."
    if last("lista_falhou"):
        return "Não consegui ler a lista de canais da TV."
    return "A sintonia não terminou a tempo."


def find_adb(given: str = "") -> str:
    names = ("adb.exe", "adb") if os.name == "nt" else ("adb",)
    if given:
        p = Path(given)
        if p.is_dir():
            for n in names:
                if (p / n).is_file():
                    return str(p / n)
        elif p.is_file():
            return str(p)
    w = shutil.which("adb")
    if w:
        return w
    roots = [os.environ.get(k, "") for k in ("ANDROID_HOME", "ANDROID_SDK_ROOT")]
    if os.name == "nt":
        roots.append(os.path.join(os.environ.get("LOCALAPPDATA", ""), "Android", "Sdk"))
    cands = [os.path.join(r, "platform-tools", n) for r in roots if r for n in names]
    here = Path(sys.argv[0]).resolve().parent if sys.argv and sys.argv[0] else Path.cwd()
    cands += [str(here / "platform-tools" / n) for n in names] + [str(here.parent / "platform-tools" / n) for n in names]
    return next((c for c in cands if os.path.isfile(c)), "")


def serial_of(device: str) -> str:
    d = (device or "").strip()
    if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", d):
        return d + ":5555"
    return d


def flatten(items):
    """Achata a lista de serviços (o filho vem logo depois do pai) e ignora o que não tem globalServiceID."""
    out = []
    for it in items or []:
        if isinstance(it, dict):
            if (it.get("layers") or {}).get("core", {}).get("globalServiceID"):
                out.append(it)
            out.extend(flatten(it.get("children")))
    return out


LOGO_KEYS = ("channelLogo", "channelImage", "logo", "icon", "image")
_LOGO_RE = re.compile(r"logo|icon|image", re.I)


def _local_api_path(url: str) -> str:
    """Só endereços da própria API da TV (/internal/...): vale caminho relativo ou http em 127.0.0.1/localhost; file:, outros hosts e o resto não."""
    if not isinstance(url, str) or not url.strip():
        return ""
    url = url.strip()
    if url.startswith("/"):
        path = url
    else:
        u = urllib.parse.urlparse(url)
        if u.scheme not in ("http", "https") or (u.hostname or "").lower() not in ("127.0.0.1", "localhost"):
            return ""
        path = u.path + (("?" + u.query) if u.query else "")
    return path if path.startswith("/internal/") and ".." not in path and "\\" not in path and "//" not in path else ""


def logo_path(svc: dict) -> str:
    """Caminho (na API da TV) da logo do canal, ou "" quando ela não é alcançável (ex.: file:///android_asset/…)."""
    core = (svc.get("layers") or {}).get("core") or {}
    cands = [svc.get(k) for k in LOGO_KEYS] + [core.get(k) for k in LOGO_KEYS]
    cands += [v for src in (svc, core) for k, v in src.items() if _LOGO_RE.search(k) and k not in LOGO_KEYS]
    return next((p for p in map(_local_api_path, cands) if p), "")


class Tv:
    def __init__(self, cfg):
        self.media_remote = {}            # porta local -> porta do MPD na TV, como o forward ficou da última vez
        self.media_changed = None
        self.cfg = cfg

    # ───────────── adb ─────────────
    @property
    def port(self) -> int:
        return int(self.cfg["api_port"])

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def _adb(self, *args, timeout=15, with_serial=True):
        adb = find_adb(self.cfg["adb"])
        if not adb:
            raise TvError("adb não encontrado. Instale o Android platform-tools ou informe o caminho nas configurações.")
        cmd = [adb]
        s = serial_of(self.cfg["device"])
        if with_serial and s:
            cmd += ["-s", s]
        cmd += [str(a) for a in args]
        try:
            return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise TvError(f"O adb não respondeu ({' '.join(str(a) for a in args[:2])}).") from None
        except OSError as e:
            raise TvError(f"Não consegui executar o adb: {e}") from None

    def _devices(self) -> dict:
        r = self._adb("devices", with_serial=False)
        states = {}
        for line in (r.stdout or "").splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2:
                states[parts[0]] = parts[1]
        return states

    def _has_forward(self, port: int, remote: int | None = None) -> bool:
        s = serial_of(self.cfg["device"])
        r = self._adb("forward", "--list", with_serial=False)
        for line in (r.stdout or "").splitlines():
            t = line.split()
            if len(t) >= 3 and t[0] == s and t[1] == f"tcp:{port}" and t[2] == f"tcp:{remote if remote is not None else port}":
                return True
        return False

    def ensure_forward(self, port: int, remote: int | None = None) -> bool:
        """Garante `adb forward tcp:<port> tcp:<remote>` (remote = port quando omitido). Se a porta local já aponta para outra porta da TV, refaz."""
        if self._has_forward(port, remote):
            return True
        self._adb("forward", f"tcp:{port}", f"tcp:{port if remote is None else remote}")
        return self._has_forward(port, remote)

    def link_status(self, repair: bool = True) -> dict:
        """Garante (repair=True) adb conectado + forward da porta da API e informa o estado de cada passo."""
        s = serial_of(self.cfg["device"])
        st = {"adb": False, "device": s, "connected": False, "forward": False, "api": False, "api_port": self.port, "message": ""}
        adb = find_adb(self.cfg["adb"])
        st["adb"] = bool(adb)
        if not adb:
            st["message"] = "adb não encontrado"
            return st
        if not s:
            st["message"] = "Informe o IP da TV nas configurações"
        else:
            try:
                state = self._devices().get(s)
                if state != "device" and repair:
                    self._adb("connect", s, with_serial=False, timeout=10)
                    state = self._devices().get(s)
                st["connected"] = state == "device"
                if state in ("unauthorized", "offline"):
                    st["message"] = "TV não autorizou este computador (confirme na tela da TV)" if state == "unauthorized" else "TV offline"
                elif not st["connected"]:
                    st["message"] = "TV não conectada por adb"
                if st["connected"]:
                    st["forward"] = self.ensure_forward(self.port) if repair else self._has_forward(self.port)
                    if not st["forward"]:
                        st["message"] = f"Falha no forward da porta {self.port}"
            except TvError as e:
                st["message"] = str(e)
        try:
            self.get("/internal/current-service", timeout=3)
            st["api"] = True
        except TvError:
            if st["connected"] and st["forward"] and not st["message"]:
                st["message"] = "App DTV+ fechado ou sem resposta"
        return st

    def wake(self):
        """Acorda a TV (tecla WAKEUP); um app não abre em aparelho em espera. Erros são ignorados."""
        try:
            self._adb("shell", "input", "keyevent", "KEYCODE_WAKEUP", timeout=10)
        except TvError:
            pass

    def launch_app(self):
        if not serial_of(self.cfg["device"]):
            raise TvError("Informe o IP da TV nas configurações.")
        r = self._adb("shell", "am", "start", "-n", ACTIVITY, timeout=20)
        if r.returncode != 0:
            raise TvError("Não consegui abrir o app DTV+: " + ((r.stderr or r.stdout or "").strip()[:200] or f"código {r.returncode}"))

    def _api_up(self) -> bool:
        try:
            self.get("/internal/current-service", timeout=3)
            return True
        except TvError:
            return False

    def open_app(self, timeout: float = 25, sleep=time.sleep) -> None:
        """Força a abertura do app DTV+ (acorda a TV, `am start`, espera a API) mesmo que ele já esteja aberto: traz para a frente."""
        st = self.link_status(repair=True)
        if not st["connected"]:
            raise TvError(st["message"] or "TV não conectada por adb.")
        self.wake()
        self.launch_app()
        deadline = time.time() + timeout
        while time.time() < deadline:
            sleep(1)
            if self._api_up():
                self.settle_app(sleep=sleep)
                return
        raise TvError("O app DTV+ não respondeu depois de aberto.")

    def settle_app(self, settle: float = 30, sleep=time.sleep, trace: Trace | None = None) -> None:
        """App recém-aberto: a API sobe antes de o app terminar a própria sintonia automática/diagnóstico do canal e um comando de troca
        enviado nesse intervalo se perde. Espera o app assentar (canal atual com vídeo, igual em duas leituras seguidas) antes do primeiro comando."""
        tr = trace or Trace()
        deadline = time.time() + settle
        last, same, n = None, 0, 0
        while time.time() < deadline:
            try:
                cur = self.current()
                sig = (cur["id"], cur["video_url"])
                same = same + 1 if (sig == last and cur["video_url"]) else 0
                last = sig
            except TvError:
                last, same = None, 0
            if same >= 2:
                tr.add("app_assentou", espera_s=n, canal=last[0])
                return
            sleep(1)
            n += 1
        tr.add("app_nao_assentou", espera_s=n)

    def ensure_app(self, timeout: float = 25, sleep=time.sleep, trace: Trace | None = None) -> bool:
        """Garante o app aberto. Devolve True quando precisou abri-lo agora (e esperou ele assentar)."""
        tr = trace or Trace()
        try:
            self.get("/internal/current-service", timeout=3)
            tr.add("app_ok")
            return False
        except TvError as e:
            tr.add("api_sem_resposta", erro=str(e))
        st = self.link_status(repair=True)          # a conexão adb ou o forward podem ter caído: refaz antes de culpar o app
        tr.add("vinculo", conectado=st["connected"], forward=st["forward"], api=st["api"], msg=st["message"])
        if st["api"]:
            return False
        if not st["connected"]:
            raise TvError(st["message"] or "TV não conectada por adb.")
        self.wake()
        tr.add("acordar")
        self.launch_app()
        tr.add("am_start")
        deadline = time.time() + timeout
        n = 0
        while time.time() < deadline:
            sleep(1)
            n += 1
            if self._api_up():
                tr.add("app_aberto", tentativas=n)
                self.settle_app(sleep=sleep, trace=tr)
                return True
        tr.add("app_sem_resposta", espera_s=n)
        raise TvError("O app DTV+ não respondeu depois de aberto.")

    def reboot(self) -> None:
        r = self._adb("reboot", timeout=20)
        if r.returncode != 0:
            raise TvError("O adb reboot falhou: " + ((r.stderr or r.stdout or "").strip()[:200] or f"código {r.returncode}"))

    # ───────────── API do player ─────────────
    def get(self, path, params=None, timeout=10):
        url = self.base + path + ("?" + urllib.parse.urlencode(params) if params else "")
        try:
            with urllib.request.urlopen(url, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            raise TvError(f"A TV respondeu {e.code} em {path}") from None
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise TvError(f"Sem resposta da API da TV ({getattr(e, 'reason', e)})") from None
        try:
            return json.loads(body)
        except ValueError:
            return body

    def service_list(self) -> list:
        last = None
        for _ in range(2):          # a lista é grande e a API às vezes demora: uma segunda tentativa
            try:
                d = self.get("/internal/service-list", {"groupBy": "noGrouping", "orderBy": "ASC"}, timeout=20)
            except TvError as e:
                last = e
                continue
            if isinstance(d, list):
                return [c for c in flatten(d) if not c.get("isTv2x")]          # só DTV+ (TV 3.0)
            last = TvError("Resposta inesperada da lista de canais da TV.")
        raise last

    def channels(self) -> list:
        out = []
        for c in self.service_list():
            core = c["layers"]["core"]
            major, minor = c.get("majorChannelNo") or 0, c.get("minorChannelNo") or 0
            out.append({"id": core["globalServiceID"], "nome": c.get("channelName") or core["globalServiceID"],
                        "numero": f"{major}.{minor}" if (major or minor) else "", "indice": c.get("channelIndex"),
                        "logo": logo_path(c)})
        return out

    def get_bytes(self, path: str, timeout: int = 10, limit: int = 2_000_000) -> tuple[bytes, str]:
        """Baixa um arquivo da API da TV (ex.: a logo do canal). Devolve (corpo, Content-Type)."""
        try:
            with urllib.request.urlopen(self.base + path, timeout=timeout) as resp:
                data = resp.read(limit + 1)
                ctype = resp.headers.get_content_type()
        except urllib.error.HTTPError as e:
            raise TvError(f"A TV respondeu {e.code} em {path}") from None
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise TvError(f"Sem resposta da API da TV ({getattr(e, 'reason', e)})") from None
        if len(data) > limit:
            raise TvError("Arquivo grande demais.")
        return data, ctype

    def current(self) -> dict:
        d = self.get("/internal/current-service", timeout=5)
        if isinstance(d, list):
            d = next((x for x in d if isinstance(x, dict)), None)
        if not isinstance(d, dict):
            # recém-aberto o app ainda não tem canal: a API responde vazio/null/texto. Não é erro: é "nenhum canal atual", e o tv_canais.py
            # também nunca consulta isso antes de mandar a troca.
            return {"id": "", "nome": "", "video_url": "", "programa": {}}
        core = (d.get("layers") or {}).get("core") or {}
        progs = [p for p in (d.get("programs") or []) if isinstance(p, dict) and p.get("programName")]
        return {"id": core.get("globalServiceID", ""), "nome": d.get("channelName", ""), "video_url": core.get("videoUrl", ""),
                "programa": progs[0] if progs else {}}

    def esg(self) -> list:
        d = self.get("/internal/tv3/all-services/info/esg", timeout=15)
        return d if isinstance(d, list) else []

    def signal(self) -> dict:
        d = self.get("/internal/signalinfo", timeout=5)
        return d if isinstance(d, dict) else {}

    def _core(self, channel_id: str) -> dict:
        raw = next((c for c in self.service_list() if c["layers"]["core"]["globalServiceID"] == channel_id), None)
        if raw is None:
            raise TvError("Esse canal não está na lista de canais DTV+ da TV.")
        return raw["layers"]["core"]

    def _select(self, core: dict, tr: Trace | None = None) -> None:
        params = {"globalServiceID": core["globalServiceID"], "llsGroupID": core.get("llsGroupId", 0), "freqMhz": core.get("freqMhz", 0)}
        t = time.time()
        resp = self.get("/internal/select-service", params, timeout=30)
        ok = isinstance(resp, dict) and bool(resp.get("ok"))
        if tr:
            tr.add("select", params=json.dumps(params), ok=ok, resposta=json.dumps(resp, ensure_ascii=False)[:200], levou_s=round(time.time() - t, 1))
        if not ok:
            raise TvError("A TV recusou a troca de canal: " + (str(resp.get("error")) if isinstance(resp, dict) else str(resp)[:120]))

    def select(self, channel_id: str):
        self._select(self._core(channel_id))

    def media_url(self, video_url: str) -> str:
        """O MPD fica no loopback da TV: redireciona a porta dele e devolve o endereço local."""
        u = urllib.parse.urlparse(video_url)
        remote = u.port or 80
        local = int(self.cfg["media_port"] or 0) or remote          # porta fixa aqui: a URL do MPD não muda quando a da TV muda (troca de canal, falha de sinal)
        if serial_of(self.cfg["device"]):
            if not self.ensure_forward(local, remote):
                raise TvError(f"Falha no forward da porta de mídia (aqui {local} → TV {remote})." + (" Se outro programa usa essa porta, mude 'media_port' nas configurações." if local != remote else ""))
            if self.media_remote.get(local) not in (None, remote):
                self.media_changed = (self.media_remote[local], remote)
            self.media_remote[local] = remote
        return urllib.parse.urlunparse(("http", f"127.0.0.1:{local}", u.path, u.params, u.query, ""))

    def sync_media(self, channel_id: str) -> tuple | None:
        """Com o canal ainda sendo o pedido, confere se a porta do MPD na TV mudou e, se mudou, refaz o forward da porta fixa.
        Devolve (porta_antiga, porta_nova) quando refez, senão None."""
        cur = self.current()
        if cur["id"] != channel_id or not cur["video_url"]:
            return None
        self.media_changed = None
        self.media_url(cur["video_url"])
        ch, self.media_changed = self.media_changed, None
        return ch

    def manifest_ok(self, url: str, timeout: float = 5) -> bool:
        """O MPD responde de verdade? (a TV pode informar o canal e o endereço sem estar entregando vídeo)"""
        try:
            with urllib.request.urlopen(url, timeout=timeout) as r:
                return b"<mpd" in r.read(4096).lower()
        except (urllib.error.URLError, OSError, ValueError):
            return False

    def tune(self, channel_id: str, timeout: float = 30, sleep=time.sleep, trace: Trace | None = None, resend_every: float = 8, max_selects: int = 4) -> str:
        """Abre o app se preciso, sintoniza o canal e devolve a URL local do MPD, só quando o manifesto responde.

        Como no tv_canais.py, o comando de troca é enviado mesmo que a TV já informe esse canal (ela pode informar o canal certo sem
        entregar vídeo) e é reenviado a cada `resend_every` s até o canal ficar pronto. `trace` recebe cada passo e explica uma falha."""
        tr = trace or Trace()
        tr.add("inicio", canal=channel_id)
        try:
            fresh = self.ensure_app(trace=tr, sleep=sleep)
            core = self._core(channel_id)
            tr.add("canal_na_lista", **{k: core.get(k) for k in ("routeService", "freqMhz", "llsGroupId", "serviceCategory", "esgServiceId")})
            cur = self.current()
            tr.add("atual_antes", canal=cur["id"], nome=cur["nome"], video_url=cur["video_url"])
            if cur["id"] == channel_id and cur["video_url"]:
                url = self.media_url(cur["video_url"])
                if self.manifest_ok(url):
                    tr.add("pronto", url=url, ja_sintonizado=True)
                    tr.ok = True
                    return url
                tr.add("mpd_nao_respondeu", url=url)
            self._select(core, tr)
            selects, last_select = 1, time.time()
            deadline = time.time() + timeout + (15 if fresh else 0)
            last_sig, last_sample = None, 0.0
            while True:
                try:
                    cur = self.current()
                    same = cur["id"] == channel_id
                    sig = (cur["id"], cur["video_url"])
                    if sig != last_sig or time.time() - last_sample > 5:
                        last_sig, last_sample = sig, time.time()
                        tr.add("atual", canal=cur["id"], igual=same, video_url=cur["video_url"])
                        try:
                            sg = self.signal()
                            tr.add("sinal", demod=sg.get("demodLocked"), rf=sg.get("rfLocked"), pct=sg.get("strengthPercent"), freq=sg.get("dttFrequency"))
                        except TvError:
                            pass
                    if same and cur["video_url"]:
                        url = self.media_url(cur["video_url"])
                        if self.manifest_ok(url):
                            tr.add("pronto", url=url)
                            tr.ok = True
                            return url
                        tr.add("mpd_nao_respondeu", url=url)
                    if selects < max_selects and time.time() - last_select >= resend_every:
                        selects, last_select = selects + 1, time.time()
                        tr.add("select_reenviado", n=selects)
                        self._select(core, tr)
                except TvError as e:
                    tr.add("erro_leitura", erro=str(e))
                if time.time() > deadline:
                    raise TvError(explain(tr))
                sleep(1)
        except TvError as e:
            tr.ok = False
            tr.add("falhou", motivo=str(e))
            raise
