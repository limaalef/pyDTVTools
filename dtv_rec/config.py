"""Configuração do servidor: um JSON na pasta de dados do usuário (ou DTV_REC_HOME)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import tempfile
import threading
from pathlib import Path

HOST = "127.0.0.1"          # padrão: o servidor só atende a própria máquina (a que roda o adb); a rede local é opt-in (`lan`) e exige usuário e senha

DEFAULTS = {
    "device": "",           # IP da TV (192.168.0.20 ou 192.168.0.20:5555) ou serial USB
    "adb": "",              # caminho do adb ('' = PATH / Android SDK / ./platform-tools)
    "api_port": 44642,      # API do player (na TV e, depois do forward, neste computador)
    "port": 8999,           # porta da página web
    "media_port": 33083,    # porta FIXA deste computador para o MPD da TV (a da TV muda ao trocar de canal e em falhas de sinal; 0 = a mesma da TV)
    "save_dir": "",         # onde ficam os MP4 ('' = Vídeos/DTV)
    "tmp_dir": "",          # pasta temporária do dash-capture ('' = a de saída)
    "folga_antes": 2,       # folgas padrão, em minutos (Configurações > Gravação)
    "folga_depois": 5,
    "tune_lead": 30,        # antecedência fixa da sintonia, em segundos (só quando a TV está livre)
    "file_name": "{data}_{hora}_{programa}",   # padrão do nome do arquivo gravado (campos em naming.py)
    "epg_horas": 3,         # de quantas em quantas horas buscar a EPG na TV enquanto o servidor roda
    "open_app_on_start": True,   # força a abertura do app DTV+ na TV quando o servidor inicia
    "tools_config": "",     # dtv_tools.json a usar nas capturas ('' = o padrão do dtv_tools)
    "dtv_tools": "",        # dtv_tools.py ou executável a chamar ('' = o do projeto / o app congelado com --cli)
    "winsw": "",            # WinSW-x64.exe (serviço do Windows)
    "lan": False,           # atende também a rede local (com usuário e senha); vale na próxima vez que o servidor inicia
    "lan_user": "",         # usuário do acesso pela rede local
    "lan_hash": "",         # hash PBKDF2 da senha (a senha em si nunca é gravada; ver set_lan_password)
}

LIMITS = {"api_port": (1, 65535), "port": (1, 65535), "media_port": (0, 65535), "folga_antes": (0, 120), "folga_depois": (0, 120), "tune_lead": (0, 300), "epg_horas": (1, 48)}


def data_dir() -> Path:
    env = os.environ.get("DTV_REC_HOME")
    if env:
        base = Path(env)
    elif os.name == "nt":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "DTV" / "rec"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "dtv" / "rec"
    base.mkdir(parents=True, exist_ok=True)
    return base


def search_path() -> str:
    """PATH do processo somado ao PATH do usuário e do sistema (registro do Windows). Um serviço não herda o PATH da sessão do usuário:
    sem isso o MP4Box, o ffmpeg e o adb instalados "no PATH" não são achados quando o servidor roda como serviço."""
    parts = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    if os.name == "nt":
        try:
            import winreg
            for root, sub in ((winreg.HKEY_CURRENT_USER, "Environment"),
                              (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
                try:
                    with winreg.OpenKey(root, sub) as k:
                        v, _ = winreg.QueryValueEx(k, "Path")
                    parts += [p for p in os.path.expandvars(str(v)).split(os.pathsep) if p]
                except OSError:
                    continue
        except ImportError:
            pass
    seen, out = set(), []
    for p in parts:
        key = os.path.normcase(os.path.normpath(p))
        if key not in seen:
            seen.add(key)
            out.append(p)
    return os.pathsep.join(out)


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class Config:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else data_dir() / "dtv_rec.json"
        self._lock = threading.Lock()
        self._d = dict(DEFAULTS)
        self.load()

    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        with self._lock:
            self._d = dict(DEFAULTS)
            for k, v in (raw if isinstance(raw, dict) else {}).items():
                if k in DEFAULTS:
                    try:
                        self._d[k] = self._coerce(k, v)
                    except ValueError:
                        pass

    @staticmethod
    def _coerce(key, value):
        default = DEFAULTS[key]
        if isinstance(default, bool):
            if isinstance(value, str):
                v = value.strip().lower()
                if v in ("1", "true", "sim", "yes", "on"):
                    return True
                if v in ("0", "false", "nao", "não", "no", "off", ""):
                    return False
                raise ValueError(f"{key}: use true ou false")
            return bool(value)
        if isinstance(default, int):
            v = int(value)
            lo, hi = LIMITS.get(key, (None, None))
            if lo is not None and not lo <= v <= hi:
                raise ValueError(f"{key}: use um valor entre {lo} e {hi}")
            return v
        if key == "file_name":
            from .naming import validate
            return validate(value)
        if key == "save_dir":
            v = str(value).strip().strip('"')
            if v:
                p = Path(os.path.expandvars(v)).expanduser()
                if not p.is_absolute():
                    raise ValueError("save_dir: informe o caminho completo da pasta (ex.: D:\\Gravações).")
                try:
                    p.mkdir(parents=True, exist_ok=True)
                    probe = p / ".dtv_rec_teste"
                    probe.write_text("", encoding="utf-8")
                    probe.unlink()
                except OSError as e:
                    raise ValueError(f"Não consigo gravar nessa pasta: {e.strerror or e}") from None
                return str(p)
            return ""
        return str(value).strip()

    def __getitem__(self, key):
        with self._lock:
            return self._d[key]

    def get(self, key, default=None):
        with self._lock:
            return self._d.get(key, default)

    def as_dict(self) -> dict:
        with self._lock:
            d = dict(self._d)
        d["lan_password_set"] = bool(d.pop("lan_hash", ""))          # o hash não sai do arquivo
        return d

    # ── senha do acesso pela rede local ──
    @staticmethod
    def _hash(password: str, salt: bytes | None = None, iters: int = 200_000) -> str:
        salt = salt or os.urandom(16)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iters)
        return f"pbkdf2${iters}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"

    def set_lan_password(self, password: str) -> None:
        if len(password) < 6:
            raise ValueError("A senha da rede local precisa de pelo menos 6 caracteres.")
        self.update({"lan_hash": self._hash(password)})

    def check_lan(self, user: str, password: str) -> bool:
        with self._lock:
            want_user, h = self._d["lan_user"], self._d["lan_hash"]
        try:
            _, iters, salt, dk = h.split("$")
            calc = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), base64.b64decode(salt), int(iters))
            ok_pw = hmac.compare_digest(calc, base64.b64decode(dk))
        except (ValueError, TypeError):
            return False
        return bool(want_user) and hmac.compare_digest(user.encode("utf-8"), want_user.encode("utf-8")) and ok_pw

    def lan_enabled(self) -> bool:
        """Só vale com usuário e senha definidos: sem credencial, a rede local continua fechada."""
        with self._lock:
            return bool(self._d["lan"] and self._d["lan_user"] and self._d["lan_hash"])

    def update(self, changes: dict) -> dict:
        new = {}
        for k, v in changes.items():
            if k in DEFAULTS:
                new[k] = self._coerce(k, v)
        with self._lock:
            self._d.update(new)
            snapshot = dict(self._d)
        atomic_write(self.path, json.dumps(snapshot, ensure_ascii=False, indent=2))
        return snapshot

    def save_dir(self) -> Path:
        s = self["save_dir"]
        return Path(s) if s else Path.home() / "Videos" / "DTV"
