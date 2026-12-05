"""Teste funcional da página "DTV+ Recording Server": lê a configuração, garante o adb com o servidor parado, inicia o servidor como processo filho
(contra uma TV falsa), mostra o estado e para de forma graciosa. Rodar: QT_QPA_PLATFORM=offscreen python tests/gui/rec_page.py"""
import json
import os
import sys
import tempfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = Path(__file__).resolve().parent.parent.parent
sys.path[:0] = [str(ROOT / "gui"), str(ROOT / "tests"), str(ROOT)]
tmp = Path(tempfile.mkdtemp())
os.environ.update(XDG_CONFIG_HOME=str(tmp / "cfg"), HOME=str(tmp / "cfg"), DTV_REC_HOME=str(tmp / "home"), DTV_LOG_DIR=str(tmp / "logs"))
(tmp / "home").mkdir()

import rec_fakes as F  # noqa: E402
from PySide6.QtCore import QCoreApplication, QSettings  # noqa: E402

adb, dtv = F.make_adb(tmp / "adb"), F.make_dtv(tmp)
fake = F.FakeTv(tmp / "adb", select_delay=0.1)
fake.set_epg(datetime.now())
tv_port = fake.start()
(tmp / "adb" / "app_open").write_text("1")
(tmp / "home" / "dtv_rec.json").write_text(json.dumps({"device": "192.168.0.20", "adb": adb, "api_port": tv_port, "dtv_tools": dtv, "save_dir": str(tmp / "out"), "port": 18788, "media_port": 18799}))

import dtv_gui as G  # noqa: E402
QSettings.setPath(QSettings.Format.NativeFormat, QSettings.Scope.UserScope, str(tmp / "cfg"))
app = G.make_app(["x"])
QSettings().setValue("update/auto", False)
win = G.MainWindow()
win.show()
win.nav_to("rec")                      # a página só sonda o estado enquanto está visível
page = win.pages["rec"]


def pump(sec):
    end = time.time() + sec
    while time.time() < end:
        QCoreApplication.processEvents()
        time.sleep(0.02)


def until(pred, t=15):
    end = time.time() + t
    while not pred() and time.time() < end:
        pump(0.1)
    return pred()


results = []


def check(name, cond):
    results.append((name, bool(cond)))
    print(("ok   " if cond else "FALHA"), name)


D = G.StatusIcon.DONE
check("a página está no menu, na seção Servidor", "rec" in win.pages and page.title == "DTV+ Recording Server")
check("lê a configuração do dtv_rec (aparelho e porta)", until(lambda: page.device.text() == "192.168.0.20" and page.port.value() == 18788))
check("com o servidor parado a página garante adb, aparelho, forward e API", until(lambda: [r.state for r in page.rows[:4]] == [D, D, D, D]))
check("servidor aparece como parado e o botão oferece iniciar", page.rows[4].detail.text() == "Parado" and page.srv_btn.text() == "Iniciar servidor")
page.toggle_server()
check("inicia o servidor como processo filho", until(lambda: page.server_up and page.ctl.running()))
check("o botão passa a parar e 'Abrir a página' é habilitado", page.srv_btn.text() == "Parar servidor" and page.open_btn.isEnabled())
st = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{page.ctl.port}/api/status", timeout=5).read())
check("a porta fixa do MPD é lida da configuração", page.media_port.value() == 18799)
check("o servidor responde na porta configurada, em 127.0.0.1", st["port"] == 18788 and st["link"]["connected"])
check("o estado do servidor aparece nos passos", until(lambda: "Rodando em http://127.0.0.1:18788" in page.rows[4].detail.text()))
page.save_dir.setText(str(tmp / "out2"))
page.save_cfg()
cfgf = tmp / "home" / "dtv_rec.json"
check("salvar grava no arquivo do dtv_rec", until(lambda: json.loads(cfgf.read_text())["save_dir"] == str(tmp / "out2")))
page.lan.setChecked(True)
page.lan_user.setText("ana")
page.lan_pass.setText("123")
page.save_cfg()
pump(0.5)
check("rede local: senha curta é recusada e nada é gravado", "6 caracteres" in page.msg.text() and not json.loads(cfgf.read_text()).get("lan"))
page.lan_pass.setText("segredo1")
page.save_cfg()
check("rede local: usuário, senha (só o hash) e a chave ficam no arquivo",
      until(lambda: json.loads(cfgf.read_text()).get("lan") is True and json.loads(cfgf.read_text()).get("lan_hash", "").startswith("pbkdf2$")))
c = json.loads(cfgf.read_text())
check("rede local: a senha em si não é gravada", c["lan_user"] == "ana" and "segredo1" not in cfgf.read_text())
until(lambda: page.lan_pass.text() == "" and "Reinicie" in page.msg.text())          # o arquivo é gravado antes de o processo terminar e a GUI reagir
check("rede local: o campo da senha é limpo", page.lan_pass.text() == "")
check("rede local: a GUI avisa que vale ao reiniciar", "Reinicie" in page.msg.text() and "http://" in page.lan_hint.text())
# serviço do Windows: o estado vem de `service info` (JSON); desatualizado pede "Atualizar serviço"
page.IS_WIN = True
page.on_service_status(0, json.dumps({"state": "running", "installed": True, "reasons": ["versão do programa: 0.0.9 → 0.1.0"]}), "")
check("serviço: desatualizado mostra o aviso e habilita 'Atualizar serviço'", page.svc_btns["update"].isEnabled() and not page.svc_hint.isHidden() and "desatualizado" in page.svc_hint.text() and "Atualizar serviço" in page.svc_hint.text())
page.on_service_status(0, json.dumps({"state": "running", "installed": True, "reasons": []}), "")
check("serviço: em dia esconde o aviso, mas o botão continua disponível", page.svc_hint.isHidden() and page.svc_btns["update"].isEnabled() and page.svc_btns["stop"].isEnabled())
page.on_service_status(0, json.dumps({"state": "absent", "installed": False, "reasons": []}), "")
check("serviço: não instalado desabilita atualizar, parar e remover", not page.svc_btns["update"].isEnabled() and not page.svc_btns["uninstall"].isEnabled() and page.svc_btns["install"].isEnabled())
page.on_service_status(0, "stopped", "")
check("serviço: saída antiga (só o nome do estado) ainda funciona", page.svc_btns["start"].isEnabled() and page.svc_btns["update"].isEnabled())
page.IS_WIN = False
page.toggle_server()
check("para de forma graciosa", until(lambda: not page.ctl.running() and not page.server_up, 20))
check("a mensagem informa a parada", "parado" in page.msg.text().lower())
page.ctl.shutdown_blocking(3)
fake.stop()
bad = [n for n, c in results if not c]
print(f"\n{len(results) - len(bad)}/{len(results)} verificações")
sys.stdout.flush()
os._exit(1 if bad else 0)
