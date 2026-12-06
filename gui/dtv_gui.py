#!/usr/bin/env python3
"""
dtv_gui.py - interface gráfica nativa (Qt 6 / PySide6) para o dtv_tools.py.

  python gui/dtv_gui.py             abre a interface
  python gui/dtv_gui.py --cli ...   (só no app congelado) executa o dtv_tools.py embutido: é como as tarefas rodam em segundo plano
  python gui/dtv_gui.py --rec ...   (só no app congelado) executa o servidor de gravação (dtv_rec): `--rec serve`, `--rec check`, ...
  python gui/dtv_gui.py --selftest  abre e fecha a janela (teste de fumaça para a CI)

A GUI não importa o dtv_tools: ela monta a linha de comando, roda o subcomando como processo filho com
`--json --control` (protocolo v2, docs/PROTOCOL.md) e desenha os eventos (etapas e pesos vêm do evento `begin`).
"""
import os
import sys

APP_NAME = "DTV Tools"
APP_VERSION = "1.6.3"


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "--cli":
    # app congelado: o executável é a própria GUI, então ele roda o script embutido (em modo fonte o Runner chama o script direto)
    import dtv_tools as _dtv
    sys.exit(_dtv.main(sys.argv[2:]))

if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "--rec":
    # app congelado: o servidor de gravação (módulo dtv_rec, separado do dtv_tools) roda neste mesmo executável; é também o que o serviço do Windows chama
    import dtv_rec.__main__ as _rec
    sys.exit(_rec.main(sys.argv[2:]))

import json  # noqa: E402
import socket  # noqa: E402
import time  # noqa: E402
import re  # noqa: E402
from datetime import datetime  # noqa: E402
from pathlib import Path  # noqa: E402

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QRectF, QSettings, QSize, QStandardPaths, Qt, QTime, QTimer, QUrl, Signal  # noqa: E402
from PySide6.QtGui import QAction, QActionGroup, QColor, QDesktopServices, QFont, QGuiApplication, QIcon, QPainter, QPalette  # noqa: E402
from PySide6.QtWidgets import QSizePolicy  # noqa: E402
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,  # noqa: E402
                               QFrame, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow,
                               QMessageBox, QPushButton, QRadioButton, QScrollArea, QSpinBox, QStackedWidget, QStyle, QStyledItemDelegate, QTableWidget, QTableWidgetItem, QTimeEdit, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget, QListWidget, QListWidgetItem, QFileDialog, QInputDialog, QMenu)

import cutmath  # noqa: E402
from dtv_gui_notify import Notifier, summarize
from dtv_gui_presets import PresetStore  # noqa: E402
from dtv_gui_dash import DashLiveCard  # noqa: E402
from dtv_gui_rec import RecController  # noqa: E402
from dtv_gui_update import build_dialog as build_update_dialog, due as update_due, worth_showing as update_worth  # noqa: E402
import dtv_gui_logs as logs  # noqa: E402
from dtv_gui_runner import PROTOCOL, Job, Runner, core_fingerprint, hide_console, program_and_prefix  # noqa: E402
from dtv_gui_style import AccentButton, FluentStyle, accent_of, apply_backdrop, apply_fluent, mica_supported  # noqa: E402
from dtv_gui_widgets import FormLayout as QFormLayout  # noqa: E402,F811  (formulários com o texto centralizado na linha)
from dtv_gui_widgets import (CardBox, WheelGuard, svg_icon, fit_view, AvailabilityChart, Collapsible, Colors, CutTimeline, FileEdit, ImagePreview, ItemList,  # noqa: E402
                             SpeakerDiagram, StatusIcon, TaskPanel, TracksChart, fmt_clock, fmt_hms, muted_label, mix, ActionBar, ContentFrame, set_px, tone)


def pair_grid(rows, label_w=132) -> QGridLayout:
    """
    Grade de duas colunas (rótulo + campo | rótulo + campo) com as duas colunas de campo sempre do mesmo tamanho, qualquer que seja a largura
    da janela. Cada linha é (esquerda, direita); cada lado é None, ("Rótulo", campo) ou um widget solto (caixa de seleção: fica na coluna
    do campo; sem nada do outro lado, ocupa as duas colunas). "botão" = ("<", widget): botão alinhado à margem direita, na linha toda.
    """
    g = QGridLayout()
    g.setContentsMargins(0, 0, 0, 0)
    g.setHorizontalSpacing(12)
    g.setVerticalSpacing(12)
    g.setColumnMinimumWidth(0, label_w)
    g.setColumnMinimumWidth(3, label_w)
    g.setColumnMinimumWidth(2, 12)
    g.setColumnStretch(1, 1)
    g.setColumnStretch(4, 1)

    def side(r, item, c_label, c_field, span=1):
        if item is None:
            return
        if isinstance(item, tuple):
            lb = item[0] if isinstance(item[0], QLabel) else QLabel(item[0])
            lb.setFixedWidth(label_w)
            lb.setWordWrap(True)
            set_px(lb, 13)
            lb.setProperty("formLabel", True)
            tone(lb, 0.77)
            g.addWidget(lb, r, c_label, Qt.AlignmentFlag.AlignVCenter)
            item = item[1]
            item.setSizePolicy(QSizePolicy.Policy.Ignored, item.sizePolicy().verticalPolicy())
            item.setMaximumWidth(16777215)                         # os campos numéricos têm largura máxima própria: aqui seguem a coluna
        g.addWidget(item, r, c_field, 1, span, Qt.AlignmentFlag.AlignVCenter)

    for r, (lf, rt) in enumerate(rows):
        if lf == "<":                                              # botão à direita
            g.addWidget(rt, r, 0, 1, 5, Qt.AlignmentFlag.AlignRight)
            continue
        side(r, lf, 0, 1, 1 if rt is not None else 4)
        side(r, rt, 3, 4)
    return g


def left(*widgets) -> QHBoxLayout:
    """Botões com largura natural, alinhados à esquerda (em vez de esticados pela coluna do formulário)."""
    h = QHBoxLayout()
    h.setContentsMargins(0, 0, 0, 0)
    for w in widgets:
        h.addWidget(w)
    h.addStretch(1)
    return h


class UserError(Exception):
    """Entrada incompleta/inválida: mostrada junto ao botão, sem abrir diálogo."""


VIDEO_FILTER = "Vídeo MP4 (*.mp4 *.m4v *.mov);;Todos os arquivos (*)"
TMPDIR_CMDS = {"ts-tv3", "mpegh-scan", "mpegh-audio", "transcode", "frame", "dash-capture"}
CACHE_CMDS = {"mpegh-scan", "mpegh-audio", "transcode"}
NATIVE_LAYOUTS = [("Detectar do stream", 0), ("2.0 (estéreo)", 2), ("5.1", 6), ("5.1.4", 16), ("7.1.4", 19)]
TOOL_ROWS = [("mp4box", "MP4Box"), ("ffmpeg", "ffmpeg (com suporte ao LCEVC e MPEG-H)"), ("mpegh_ui", "mpeghUiManager"), ("mpegh_decoder", "mpeghDecoder"),
             ("ffplay", "ffplay")]


# usado só se o dtv_tools não informar a tabela de codificadores no `describe` (versão antiga)
FALLBACK_ENCODERS = {"x265": {"label": "x265 (CPU)", "crf": 18, "crf_range": [0, 51], "step": 0.5, "preset_default": "", "params_hint": "key=value:key=value",
                              "presets": ["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow", "placebo"]}}


def bundled_tools_dir() -> Path:
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).parent
        cands = [exe / "tools", exe / "_internal" / "tools", exe.parent / "Resources" / "tools", exe.parent / "Frameworks" / "tools"]
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            cands.insert(0, Path(meipass) / "tools")
    else:
        cands = [Path(__file__).resolve().parent.parent / "tools"]      # modo fonte: tools/ na raiz do projeto, ao lado do dtv_tools.py
    return next((c for c in cands if c.is_dir()), cands[0])


def presets_path() -> Path:
    return config_path().parent / "transcode_presets.json"


def config_path() -> Path:
    d = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppConfigLocation) or Path.home() / ".dtv_tools")
    d.mkdir(parents=True, exist_ok=True)
    return d / "dtv_tools.json"


# ═════════════════════════════ base das páginas ═════════════════════════════
class Page(QWidget):
    title = ""
    subtitle = ""

    def __init__(self, win):
        super().__init__()
        self.win = win
        self._busy = False
        self.action_buttons: list = []
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        head = QWidget()
        hl = QVBoxLayout(head)
        hl.setContentsMargins(32, 24, 32, 0)          # mockup: página com 24 × 32
        hl.setSpacing(4)
        t = QLabel(self.title)
        set_px(t, 28, QFont.Weight.DemiBold)          # título 28/36 seminegrito
        t.setMinimumHeight(36)
        hl.addWidget(t)
        sub = QLabel(self.subtitle)                   # subtítulo 14/20, cinza claro
        sub.setWordWrap(True)
        set_px(sub, 14)
        tone(sub, 0.75)
        hl.addWidget(sub)
        self.title_lb, self.subtitle_lb = t, sub
        root.addWidget(head)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().setAutoFillBackground(False)
        self.body = QWidget()
        self.body_lay = QVBoxLayout(self.body)
        self.body_lay.setContentsMargins(32, 16, 32, 24)
        self.body_lay.setSpacing(16)
        self.scroll.setWidget(self.body)
        self.body.setAutoFillBackground(False)      # QScrollArea.setWidget liga o preenchimento: sem desligar, o conteúdo fica opaco e esconde o Mica
        root.addWidget(self.scroll, 1)
        self.bar = ActionBar()                        # barra de comandos fixa: dica, Atividade, Parar, secundário, principal
        self.footer = self.bar.lay
        self.msg = self.bar.hint
        self.stop_btn = self.bar.stop
        self.stop_btn.clicked.connect(self._stop_clicked)
        self.bar.activity.clicked.connect(lambda: self.win.toggle_activity())
        root.addWidget(self.bar)
        self.build(self.body_lay)
        self.body_lay.addStretch(1)

    # ── a implementar ──
    def build(self, lay):
        pass

    def handle_result(self, job, res):
        pass

    def handle_log(self, job, line):
        pass

    def handle_error(self, job, msg):
        pass

    # ── comum ──
    def primary(self, text: str, slot, default: bool = True) -> QPushButton:
        b = AccentButton(text)
        b.clicked.connect(slot)
        if default:
            b.setDefault(True)
        self.bar.set_primary(b)
        self.action_buttons.append(b)
        return b

    def secondary(self, b: QPushButton) -> QPushButton:
        """Botão secundário da barra de comandos (à esquerda do principal)."""
        self.bar.add_secondary(b)
        self.action_buttons.append(b)
        return b

    def set_hint(self, text: str, warn: bool = False):
        """Dica à esquerda da barra: cinza; amarela quando explica por que o botão principal está desabilitado."""
        self.bar.set_hint(text, "warn" if warn else "")

    def show_error(self, text: str):
        self.bar.set_hint(text, "err" if text else "")

    def set_running(self, on: bool, label: str = ""):
        self.bar.stop.setVisible(on)
        if on:
            self.bar.stop.setText(label or "Parar")

    def _stop_clicked(self):
        self.win.panel._stop_clicked()
        self.bar.stop.setText(self.win.panel.stop_btn.text())

    def set_busy(self, busy: bool):
        self._busy = busy
        self.body.setEnabled(not busy)
        self.update_buttons()

    def update_buttons(self):
        for b in self.action_buttons:
            b.setEnabled(not self._busy)

    def run(self, jobs):
        self.show_error("")
        self.win.run(jobs)

    def run_built(self, builder):
        try:
            jobs = builder()
        except UserError as e:
            self.show_error(str(e))
            return
        self.run(jobs)

    label_w = 0                                    # largura da coluna de rótulos desta página (0 = 130 px do mockup)

    def group(self, title: str, label_w: int = 0) -> tuple:
        g = CardBox(title)
        return g, g.form(label_w or self.label_w)

    def remember(self, prefix: str, widgets: dict):
        """Guarda e restaura, sem o usuário pedir, o valor dos campos (QSettings 'prefix/nome'). Valor ausente = fica o padrão do campo."""
        st = QSettings()

        def hook(name, w):
            k = f"{prefix}/{name}"
            try:
                if isinstance(w, (QCheckBox, QRadioButton)):
                    if st.contains(k):
                        w.setChecked(st.value(k, False, bool))
                    w.toggled.connect(lambda v, k=k: QSettings().setValue(k, bool(v)))
                elif isinstance(w, (QSpinBox, QDoubleSpinBox)):
                    if st.contains(k):
                        w.setValue(st.value(k, w.value(), float if isinstance(w, QDoubleSpinBox) else int))
                    w.valueChanged.connect(lambda v, k=k: QSettings().setValue(k, v))
                elif isinstance(w, QComboBox):
                    if st.contains(k):
                        i = w.findData(st.value(k, "", str))
                        if i >= 0:
                            w.setCurrentIndex(i)
                    w.currentIndexChanged.connect(lambda _i, k=k, w=w: QSettings().setValue(k, str(w.currentData())))
                elif isinstance(w, QLineEdit):
                    if st.contains(k):
                        w.setText(st.value(k, "", str))
                    w.textChanged.connect(lambda v, k=k: QSettings().setValue(k, v))
            except (TypeError, ValueError):
                pass
        for n, w in widgets.items():
            hook(n, w)

    @staticmethod
    def spin(lo, hi, val, step=1, dec=0, special="", suffix=""):
        s = QDoubleSpinBox() if dec else QSpinBox()
        if dec:
            s.setDecimals(dec)
        s.setRange(lo, hi)
        s.setValue(val)
        s.setSingleStep(step)
        if special:
            s.setSpecialValueText(special)
        if suffix:
            s.setSuffix(suffix)
        s.setMaximumWidth(200)
        return s

    def extra(self, cmd: str) -> list:
        return self.win.extra_args(cmd)


# ═════════════════════════════ TS → MP4 ═════════════════════════════
class TsPage(Page):
    title = "MPEG-TS → MP4"
    subtitle = "Padroniza uma captura MPEG-TS -> MP4 com áudio MPEG-H em duas opções de formato: single-track (LCEVC embutido na trilha VVC) e/ou dual-track (VVC e LCEVC de trilhas separadas)"

    def build(self, lay):
        g = CardBox("Capturas de entrada")
        gl = g.body
        self.files = ItemList("files", "Capturas TS (*.ts *.mts *.m2ts *.trp *.mpg);;Todos os arquivos (*)", key="ts_in")
        gl.addWidget(self.files)
        gl.addWidget(muted_label("Se vários arquivos forem selecionados, serão processados em sequência. Arraste arquivos para a lista."))
        lay.addWidget(g)

        g_fmt, f_fmt = self.group("Formato", 60)
        self.chk_single = QCheckBox("Single-track (VVC com LCEVC embutido, SEI T.35)")
        self.chk_dual = QCheckBox("Dual-track (VVC e LCEVC em trilhas separadas)")
        self.chk_single.setChecked(True)
        self.chk_dual.setChecked(False)
        f_fmt.addRow("", self.chk_single)
        f_fmt.addRow("", self.chk_dual)
        g, f = self.group("Saída", 110)
        self.outdir = FileEdit("dir", placeholder="Mesma pasta do arquivo de entrada", key="ts_out")
        f.addRow("Pasta de saída", self.outdir)
        self.name = QLineEdit()
        self.name.setPlaceholderText("Nome do arquivo de entrada")
        f.addRow("Nome base", self.name)
        self.overwrite = QCheckBox("Substituir arquivos existentes")
        f.addRow("", self.overwrite)
        pair = QHBoxLayout()                                           # Formato e Saída lado a lado, como na captura DASH
        pair.setSpacing(16)
        pair.addWidget(g_fmt, 2)
        pair.addWidget(g, 3)
        lay.addLayout(pair)
        self.files.changed.connect(lambda: self.name.setEnabled(len(self.files.values()) <= 1))

        adv = Collapsible("Avançado: programa, PIDs e frame rate")
        self.adv = adv
        self.inspect_btn = QPushButton("Inspecionar PIDs do 1º arquivo")
        self.inspect_btn.clicked.connect(self.inspect)
        self.secondary(self.inspect_btn)                               # ação secundária na barra inferior
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["PID", "stream_type", "Provável", "Papel"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        fit_view(self.table, 60)
        adv.content.addWidget(self.table)
        adv.content.addWidget(muted_label("Caso não seja possível identificar corretamente os PIDs de cada trilha, escolha o 'Papel' correto de cada trilha"))
        f2 = QFormLayout()
        self.program = self.spin(0, 65535, 0, special="Automático (primeiro da PAT)")
        self.fps = self.spin(0, 240, 0, 0.01, 3, special="Medido da captura")
        self.lcevc_size = QLineEdit("3840x2160")
        f2.addRow("Programa", self.program)
        f2.addRow("Frame rate", self.fps)
        f2.addRow("Tamanho da trilha lvc1", self.lcevc_size)
        adv.content.addLayout(f2)
        lay.addWidget(adv)
        for w_ in (self.program, self.fps):
            w_.valueChanged.connect(self._adv_summary)
        self.lcevc_size.textChanged.connect(self._adv_summary)
        self._adv_summary()
        self.primary("Converter", lambda: self.run_built(self.build_jobs))
        self._inspect_lines: list = []

    def _adv_summary(self, *_):
        prog = f"programa {self.program.value()}" if self.program.value() else "programa automático"
        fps = f"{self.fps.value():.3f} fps".replace(".", ",") if self.fps.value() else "frame rate medido"
        self.adv.set_summary(f"{prog} · {fps} · lvc1 {self.lcevc_size.text().strip() or '—'}")

    def _role_args(self) -> list:
        a = []
        for r in range(self.table.rowCount()):
            cb = self.table.cellWidget(r, 3)
            flag = {"VVC": "--vvc-pid", "LCEVC": "--lcevc-pid", "MPEG-H": "--mpegh-pid"}.get(cb.currentText())
            if flag:
                a += [flag, self.table.item(r, 0).text()]
        return a

    def inspect(self):
        files = self.files.values()
        if not files:
            self.show_error("Adicione ao menos um arquivo TS para inspecionar.")
            return
        self._inspect_lines = []
        self.run([Job("Inspecionando PIDs", ["ts-tv3", files[0], "--dry-run"], kind="ts-inspect", page=self, meta={"quiet": True})])

    def build_jobs(self):
        files = self.files.values()
        if not files:
            raise UserError("Adicione ao menos um arquivo TS.")
        outs = [k for k, c in (("single", self.chk_single), ("dual", self.chk_dual)) if c.isChecked()]
        if not outs:
            raise UserError("Marque ao menos uma saída (single-track ou dual-track).")
        jobs = []
        for fpath in files:
            a = ["ts-tv3", fpath, "--outputs", ",".join(outs), "--lcevc-size", self.lcevc_size.text().strip() or "3840x2160"]
            if self.outdir.text():
                a += ["--outdir", self.outdir.text()]
            if self.name.text().strip() and len(files) == 1:
                a += ["--name", self.name.text().strip()]
            if self.program.value():
                a += ["--program", str(self.program.value())]
            if self.fps.value():
                a += ["--fps", str(self.fps.value())]
            if self.overwrite.isChecked():
                a.append("--overwrite")
            a += self._role_args() + self.extra("ts-tv3")
            jobs.append(Job(f"TS → MP4 · {os.path.basename(fpath)}", a, kind="ts-tv3", page=self))
        return jobs

    def handle_log(self, job, line):
        if job.kind == "ts-inspect":
            self._inspect_lines.append(line)

    def handle_result(self, job, res):
        if job.kind == "ts-inspect":
            self.table.setRowCount(0)
            guess = {0x33: "VVC", 0x36: "LCEVC", 0x2D: "MPEG-H", 0x2E: "MPEG-H"}
            for ln in self._inspect_lines:
                m = re.search(r"PID 0x([0-9A-Fa-f]+)\s+stream_type 0x([0-9A-Fa-f]+)", ln)
                if not m:
                    continue
                r = self.table.rowCount()
                self.table.insertRow(r)
                pid, st = int(m.group(1), 16), int(m.group(2), 16)
                for c, txt in enumerate((f"0x{pid:04X}", f"0x{st:02X}", guess.get(st, "—"))):
                    self.table.setItem(r, c, QTableWidgetItem(txt))
                self.table.item(r, 0).setText(f"0x{pid:04X}")
                cb = QComboBox()
                cb.addItems(["Automático", "VVC", "LCEVC", "MPEG-H", "Ignorar"])
                self.table.setCellWidget(r, 3, cb)
            return
        tracks = res.get("tracks")
        if tracks:
            ch = TracksChart()
            ch.set_tracks(tracks)
            self.win.panel.result.add_extra(ch, "Trilhas encontradas · " + os.path.basename(job.args[1]))


# ═════════════════════════════ catálogo de áudio MPEG-H ═════════════════════════════
class CatalogView(QWidget):
    """Árvore de presets / grupos / pares com seleção (caixas), formato e bitrate por linha."""
    def __init__(self):
        super().__init__()
        self._cb_sel = []
        self._cb_cur = []
        self.tree = QTreeWidget()
        self.tree.setColumnCount(4)
        self.tree.setHeaderLabels(["Item", "Layout", "Formato", "Bitrate"])
        self.tree.setUniformRowHeights(False)
        self.tree.setAlternatingRowColors(True)
        h = self.tree.header()
        h.setStretchLastSection(False)
        h.setMinimumSectionSize(80)
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c_, w_ in ((1, 135), (2, 120), (3, 78)):
            h.setSectionResizeMode(c_, QHeaderView.ResizeMode.Fixed)
            h.resizeSection(c_, w_)
        self.tree.setTextElideMode(Qt.TextElideMode.ElideRight)
        fit_view(self.tree, 80)
        self.b_presets = QPushButton("Todos os presets")
        self.b_all = QPushButton("Marcar tudo")
        self.b_none = QPushButton("Desmarcar tudo")
        self.count = muted_label("")
        self.count.setWordWrap(False)
        row = QHBoxLayout()
        for b in (self.b_presets, self.b_all, self.b_none):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(self.count)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.tree)
        lay.addLayout(row)
        self.b_presets.clicked.connect(lambda: self._mark(lambda o: o["group"] == "presets"))
        self.b_all.clicked.connect(lambda: self._mark(lambda o: True))
        self.b_none.clicked.connect(lambda: self._mark(lambda o: False))
        self.tree.itemChanged.connect(lambda *_: self._changed())
        self.tree.currentItemChanged.connect(self._current)
        self._rows: dict = {}
        self._updating = False
        self.scan: dict | None = None

    def on_selection(self, fn):
        self._cb_sel.append(fn)

    def on_current(self, fn):
        self._cb_cur.append(fn)

    def clear(self):
        self.tree.clear()
        self._rows = {}
        self.scan = None
        self.count.setText("")

    def set_scan(self, scan: dict):
        self._updating = True
        self.tree.clear()
        self._rows = {}
        self.scan = scan
        fmts, layouts = scan["formats"], scan["layouts"]
        names = {"presets": "Presets", "groups": "Grupos (Audio Elements)", "pairs": "Pares estéreo L/R"}
        tops = {}
        for o in scan["options"]:
            sec = "presets" if o["group"] == "presets" else ("pairs" if o["id"].startswith("pair:") else "groups")
            if sec not in tops:
                top = QTreeWidgetItem([names[sec]])
                top.setFlags(Qt.ItemFlag.ItemIsEnabled)
                f = top.font(0)
                f.setBold(True)
                top.setFont(0, f)
                self.tree.addTopLevelItem(top)
                top.setExpanded(True)
                tops[sec] = top
            lname = lambda c: layouts.get(str(c), {}).get("name", "?")
            orig = o.get("layout_orig", o["layout"])
            choices = o.get("layout_choices") or [o["layout"]]
            it = QTreeWidgetItem(tops[sec], [o["title"], f"{lname(o['layout'])} · original" if len(choices) < 2 else "", "", ""])
            it.setToolTip(1, f"{lname(o['layout'])} · {o['out_ch']} canais" + (f"\n{o['composition']}" if o.get("composition") else ""))
            it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
            it.setCheckState(0, Qt.CheckState.Checked if sec == "presets" else Qt.CheckState.Unchecked)
            it.setToolTip(0, o["desc"])
            if o.get("isolation") == "edit":
                it.setIcon(0, self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxInformation))
                it.setToolTip(0, re.sub(r'·\s(\S)', lambda m: "\n" + m.group(1).upper(), o["desc"]))
            fcb = QComboBox()
            for k in o["formats"]:
                fcb.addItem(fmts[k]["label"].split(" (")[0], k)
                fcb.setItemData(fcb.count() - 1, fmts[k]["label"], Qt.ItemDataRole.ToolTipRole)
            fcb.setCurrentIndex(max(0, fcb.findData(o["fmt"])))
            bcb = QComboBox()
            bcb.setEditable(True)
            bcb.addItems(["", "96k", "128k", "192k", "256k", "320k", "384k", "448k", "640k"])
            bcb.setMinimumContentsLength(4)
            bcb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            fcb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            fcb.setMinimumContentsLength(6)
            self.tree.setItemWidget(it, 2, fcb)
            self.tree.setItemWidget(it, 3, bcb)
            fcb.currentIndexChanged.connect(lambda *_, a=fcb, b=bcb, fm=fmts: self._fmt_changed(a, b, fm))
            self._fmt_changed(fcb, bcb, fmts)
            row = {"item": it, "opt": o, "fmt": fcb, "br": bcb, "lay": None, "orig": orig, "deffmt": o["fmt"]}
            if len(choices) > 1:
                # Layout de saída da trilha: 2.0 / 5.1 (…), sempre dizendo qual é o original da trilha
                lcb = QComboBox()
                for c in choices:
                    lcb.addItem(f"{lname(c)} · original" if c == orig else f"{lname(c)}", c)
                    lcb.setItemData(lcb.count() - 1, "Layout original da trilha" if c == orig else f"A trilha é {lname(orig)}; será renderizada em {lname(c)}",
                                    Qt.ItemDataRole.ToolTipRole)
                lcb.setCurrentIndex(max(0, lcb.findData(o["layout"])))
                lcb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
                lcb.setMinimumContentsLength(6)
                self.tree.setItemWidget(it, 1, lcb)
                lcb.currentIndexChanged.connect(lambda *_, oid=o["id"]: self._layout_changed(oid))
                row["lay"] = lcb
            self._rows[o["id"]] = row
        self._updating = False
        self._changed()

    def _layout_changed(self, oid):
        """Trocou o layout da trilha: os formatos aceitos e o padrão dependem do número de canais."""
        r = self._rows[oid]
        lay = r["lay"].currentData()
        n = len(self.scan["layouts"][str(lay)]["channels"])
        fmts = self.scan["formats"]
        fcb = r["fmt"]
        fcb.blockSignals(True)
        fcb.clear()
        for k, f in fmts.items():
            if n <= f.get("max", 64):
                fcb.addItem(f["label"].split(" (")[0], k)
                fcb.setItemData(fcb.count() - 1, f["label"], Qt.ItemDataRole.ToolTipRole)
        r["deffmt"] = "aac" if n <= 2 else ("eac3" if n <= 6 else "wav")
        fcb.setCurrentIndex(max(0, fcb.findData(r["deffmt"])))
        fcb.blockSignals(False)
        self._fmt_changed(fcb, r["br"], fmts)
        if self.tree.currentItem() is r["item"]:
            self._current(r["item"], None)

    def layout_of(self, oid) -> int:
        r = self._rows[oid]
        return r["lay"].currentData() if r["lay"] is not None else r["opt"]["layout"]

    @staticmethod
    def _fmt_changed(fcb, bcb, fmts):
        br = fmts[fcb.currentData()]["br"]
        bcb.setEnabled(bool(br))
        bcb.lineEdit().setPlaceholderText(br if br else "—")
        bcb.setToolTip(f"Bitrate (padrão {br})" if br else "Este formato não usa bitrate")
        if not br:
            bcb.setCurrentText("")

    def _mark(self, pred):
        self._updating = True
        for r in self._rows.values():
            if r["item"].flags() & Qt.ItemFlag.ItemIsUserCheckable:
                r["item"].setCheckState(0, Qt.CheckState.Checked if pred(r["opt"]) else Qt.CheckState.Unchecked)
        self._updating = False
        self._changed()

    def _changed(self):
        if self._updating:
            return
        n = len(self.selected_ids())
        self.count.setText(f"{n} de {len(self._rows)} selecionado(s)" if self._rows else "")
        for fn in self._cb_sel:
            fn()

    def _current(self, it, _prev):
        row = next((r for r in self._rows.values() if r["item"] is it), None)
        opt = None
        if row:
            opt = dict(row["opt"])
            lay = self.layout_of(opt["id"])
            if lay != opt["layout"] and self.scan:                  # mostra no diagrama de caixas o layout escolhido
                opt["layout"] = lay
                opt["highlight"] = [list(range(len(self.scan["layouts"][str(lay)]["channels"])))]
        for fn in self._cb_cur:
            fn(opt)

    def selected_ids(self) -> list:
        return [k for k, r in self._rows.items() if r["item"].checkState(0) == Qt.CheckState.Checked]

    def highlight_keys(self) -> set:
        keys = set()
        for k in self.selected_ids():
            o = self._rows[k]["opt"]
            if k.startswith("pair:"):
                keys |= {f"group:{e}" for e in o.get("elements", [])}
            else:
                keys.add(k)
        return keys

    def specs(self) -> list:
        out = []
        for k in self.selected_ids():
            r = self._rows[k]
            o = r["opt"]
            fmt, br = r["fmt"].currentData(), r["br"].currentText().strip() if r["br"].isEnabled() else ""
            if br and not re.fullmatch(r"\d{2,4}k", br):
                raise UserError(f"Bitrate inválido em “{o['title']}”: use algo como 192k.")
            spec = o["id"]
            if fmt != r["deffmt"] or br:
                spec += f"={fmt}" + (f":{br}" if br else "")
            lay = self.layout_of(k)
            if lay != r["orig"]:
                spec += "@" + self.scan["layouts"][str(lay)]["name"]
            out.append(spec)
        return out


class NormalizeRow(QWidget):
    """Normalização de volume dos áudios gerados (--normalize / --true-peak): desligado, uma das metas padrão ou um valor em LUFS."""
    changed = Signal()
    CHOICES = (("Desligado", "off"), ("EBU R128 (−23 LUFS)", "ebu"), ("ATSC A/85 (−24 LUFS)", "atsc"), ("Streaming (−16 LUFS)", "streaming"), ("Outro valor…", "custom"))

    def __init__(self):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.combo = QComboBox()
        for t, v in self.CHOICES:
            self.combo.addItem(t, v)
        self.target = QDoubleSpinBox()
        self.target.setDecimals(1)
        self.target.setRange(-40, -5)
        self.target.setValue(-23)
        self.target.setSuffix(" LUFS")
        self.peak_lb = QLabel("Pico máx.")
        self.peak = QDoubleSpinBox()
        self.peak.setDecimals(1)
        self.peak.setRange(-9, 0)
        self.peak.setValue(-1)
        self.peak.setSuffix(" dBTP")
        tip = ("Mede o volume de cada áudio gerado (EBU R128: volume integrado e pico verdadeiro) e aplica um único ganho para chegar à meta, sem mexer na "
               "dinâmica. O ganho nunca leva o pico acima do máximo indicado; se levaria, o arquivo fica um pouco abaixo da meta e isso aparece no registro. "
               "Não substitui o “Loudness alvo (-rl)” do decoder, que usa os metadados do MPEG-H.")
        for w in (self.combo, self.target, self.peak):
            w.setToolTip(tip)
        lay.addWidget(self.combo, 1)
        lay.addWidget(self.target)
        lay.addWidget(self.peak_lb)
        lay.addWidget(self.peak)
        self.combo.currentIndexChanged.connect(self._sync)
        for sig in (self.combo.currentIndexChanged, self.target.valueChanged, self.peak.valueChanged):
            sig.connect(lambda *_: self.changed.emit())
        self._sync()

    def _sync(self):
        mode = self.combo.currentData()
        self.target.setVisible(mode == "custom")
        self.peak_lb.setVisible(mode != "off")
        self.peak.setVisible(mode != "off")

    def value(self) -> str:
        mode = self.combo.currentData()
        return f"{self.target.value():g}" if mode == "custom" else mode

    def set_value(self, v: str, peak=None):
        i = self.combo.findData(v)
        if i >= 0:
            self.combo.setCurrentIndex(i)
        else:
            try:
                self.target.setValue(float(str(v).replace(",", ".")))
                self.combo.setCurrentIndex(self.combo.findData("custom"))
            except ValueError:
                self.combo.setCurrentIndex(0)
        if peak is not None:
            self.peak.setValue(peak)

    def args(self) -> list:
        return [] if self.combo.currentData() == "off" else ["--normalize", self.value(), "--true-peak", f"{self.peak.value():g}"]


def native_combo() -> QComboBox:
    cb = QComboBox()
    for t, v in NATIVE_LAYOUTS:
        cb.addItem(t, v)
    return cb


# ═════════════════════════════ Áudio MPEG-H ═════════════════════════════
class AudioPage(Page):
    title = "Extração de áudio MPEG-H"
    subtitle = "Analisa os presets e grupos do áudio MPEG-H, mostrando a disponibilidade em cada momento do vídeo e permite a extração em áudios separados"

    def build(self, lay):
        g, f = self.group("Arquivo")
        self.input = FileEdit("open", VIDEO_FILTER + ";;Transport stream (*.ts *.mts *.m2ts)", "MP4 com áudio MPEG-H (mhm1)", key="audio_in")
        self.layout_cb = native_combo()
        self.compat = QCheckBox("Modo de compatibilidade (tratar 5.1.4 como 5.1)")
        self.scan_btn = QPushButton("Analisar áudio")
        self.scan_btn.clicked.connect(self.scan)
        self.action_buttons.append(self.scan_btn)
        self.input.add_button(self.scan_btn)                          # "Analisar áudio" na própria linha do arquivo
        f.addRow("Entrada", self.input)
        f.addRow("Layout nativo", self.layout_cb)
        f.addRow("", self.compat)
        lay.addWidget(g)
        self.input.changed.connect(self._input_changed)

        self.result_box = QWidget()
        rb = QVBoxLayout(self.result_box)
        rb.setContentsMargins(0, 0, 0, 0)
        rb.setSpacing(10)
        self.warn = QLabel()
        self.warn.setWordWrap(True)
        self.warn.setVisible(False)
        rb.addWidget(self.warn)
        mid = QHBoxLayout()
        gsel = CardBox("O que gerar")
        gl = gsel.body
        self.catalog = CatalogView()
        gl.addWidget(self.catalog)
        mid.addWidget(gsel, 3)
        gsp = CardBox("Layout de caixas", expand=True)
        sl = gsp.body
        self.speakers = SpeakerDiagram()
        sl.addWidget(self.speakers, 1)
        self.speaker_note = muted_label("")
        self.speaker_note.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        sl.addWidget(self.speaker_note)
        mid.addWidget(gsp, 1)
        rb.addLayout(mid)
        gav = CardBox("Disponibilidade ao longo do vídeo")
        al = gav.body
        self.chart = AvailabilityChart()
        al.addWidget(self.chart)
        al.addWidget(muted_label("Selecione itens acima para destacá-los. Faixas vazias = o item não existe naquele trecho."))
        rb.addWidget(gav)
        g2, f2 = self.group("Saída")
        self.outdir = FileEdit("dir", placeholder="<nome do arquivo>_audios ao lado do original", key="audio_out")
        self.mux = QComboBox()
        for t, v in (("Somente arquivos de áudio", "none"), ("Áudios + cópia do MP4 com as faixas acrescentadas", "add"), ("Somente o MP4 com as faixas acrescentadas", "only")):
            self.mux.addItem(t, v)
        self.delay = self.spin(-60000, 60000, 0, 10, suffix=" ms")
        self.jobs = self.spin(0, 64, 0, special="Automático")
        self.overwrite = QCheckBox("Substituir arquivos existentes")
        f2.addRow("Pasta de saída", self.outdir)
        f2.addRow("Juntar ao vídeo", self.mux)
        f2.addRow("Atraso das faixas juntadas", self.delay)
        self.norm = NormalizeRow()
        f2.addRow("", self.overwrite)
        adv = Collapsible("Avançado: decoder", flat=True)
        f3 = QFormLayout()
        self.drc = QLineEdit("0")
        self.loud = QLineEdit()
        self.loud.setPlaceholderText("Padrão do decoder")
        f3.addRow("Efeito DRC (-dse)", self.drc)  
        f3.addRow("Normalizar volume", self.norm)
        f3.addRow("Loudness alvo (-rl)", self.loud)
        f3.addRow("Decodificações paralelas", self.jobs)
        adv.content.addLayout(f3)
        f2.addRow(adv)
        rb.addWidget(g2)
        self.result_box.setVisible(False)
        lay.addWidget(self.result_box)

        self.gen_btn = self.primary("Gerar áudios", lambda: self.run_built(self.build_jobs))
        self.catalog.on_selection(self._selection)
        self.catalog.on_current(self._current)
        self.scan_data = None

    def update_buttons(self):
        self.scan_btn.setEnabled(not self._busy)
        self.gen_btn.setEnabled(not self._busy and bool(self.catalog.selected_ids()))

    def _input_changed(self):
        self.scan_data = None
        self.catalog.clear()
        self.result_box.setVisible(False)
        self.update_buttons()

    def _scan_args(self):
        a = ["--native-layout", str(self.layout_cb.currentData())]
        if self.compat.isChecked():
            a.append("--compat-51")
        return a

    def scan(self):
        if not self.input.text() or not os.path.isfile(self.input.text()):
            self.show_error("Escolha o arquivo de entrada antes de analisar.")
            return
        self.run([Job("Analisando áudio MPEG-H", ["mpegh-scan", self.input.text()] + self._scan_args() + self.extra("mpegh-scan"),
                      kind="mpegh-scan", page=self, meta={"quiet": True})])

    def handle_result(self, job, res):
        if job.kind != "mpegh-scan":
            return
        scan = res["scan"]
        self.scan_data = scan
        self.catalog.set_scan(scan)
        self.chart.set_data(scan)
        self.result_box.setVisible(True)
        w = scan.get("warnings") or []
        self.warn.setVisible(bool(w))
        if w:
            c = Colors(self)
            pal = self.warn.palette()
            pal.setColor(QPalette.ColorRole.WindowText, c.warn)
            self.warn.setPalette(pal)
            self.warn.setText("⚠ " + "\n⚠ ".join(w))
        self._selection()
        first = next((r for r in self.catalog._rows.values()), None)
        if first:
            self.catalog.tree.setCurrentItem(first["item"])

    def _selection(self):
        self.chart.set_selected(self.catalog.highlight_keys())
        self.update_buttons()

    def _current(self, opt):
        if not opt or not self.scan_data:
            self.speakers.set_layout("", [])
            return
        lay = self.scan_data["layouts"].get(str(opt["layout"]))
        if lay:
            hi = set(opt["highlight"][0]) if opt.get("highlight") else None
            self.speakers.set_layout(f"{lay['name']} · {opt['title']}", lay["channels"], hi)
            self.speaker_note.setText(opt.get("composition") or "")

    def build_jobs(self):
        if not self.scan_data:
            raise UserError("Analise o áudio primeiro.")
        specs = self.catalog.specs()
        if not specs:
            raise UserError("Marque ao menos um item para gerar.")
        a = ["mpegh-audio", self.input.text()]
        for s in specs:
            a += ["--option", s]
        a += self._scan_args() + ["--mux", self.mux.currentData(), "--audio-delay", str(self.delay.value()), "--drc-effect", self.drc.text().strip() or "0"] + self.norm.args()
        if self.outdir.text():
            a += ["--outdir", self.outdir.text()]
        if self.jobs.value():
            a += ["--jobs", str(self.jobs.value())]
        if self.loud.text().strip():
            a += ["--target-loudness", self.loud.text().strip()]
        if self.overwrite.isChecked():
            a.append("--overwrite")
        a += self.extra("mpegh-audio")
        return [Job(f"Gerar áudios · {os.path.basename(self.input.text())}", a, kind="mpegh-audio", page=self)]


class _Sink:
    """Entrega resultado e erro de um Job em segundo plano a funções (o Runner espera uma 'página')."""

    def __init__(self, on_result, on_error):
        self._r, self._e = on_result, on_error

    def handle_result(self, job, res):
        self._r(res)

    def handle_error(self, job, msg):
        self._e(msg)

    def show_error(self, msg):
        pass


# ═════════════════════════════ Cortar MP4 ═════════════════════════════
class CutPage(Page):
    title = "Cortar MP4"
    subtitle = "Corte de arquivos MP4 sem recodificar e preservando as camadas VVC + LCEVC + MPEG-H"

    def build(self, lay):
        g, f = self.group("Arquivo")
        self.input = FileEdit("open", VIDEO_FILTER, "MP4 gerado pelo ts-tv3", key="cut_in")
        self.read_btn = QPushButton("Ler pontos de corte")
        self.read_btn.clicked.connect(self.read_points)
        self.action_buttons.append(self.read_btn)
        self.input.add_button(self.read_btn)
        f.addRow("Entrada", self.input)
        self.info = muted_label("")
        g.body.addWidget(self.info)
        lay.addWidget(g)
        self.input.changed.connect(self._input_changed)

        self.work = QWidget()
        wl = QVBoxLayout(self.work)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.setSpacing(10)
        gt = CardBox("Linha do tempo")
        gt.set_note("Arraste sobre a linha do tempo para preencher início e fim. As barras azuis são os pontos de corte válidos.")
        tl = gt.body
        self.timeline = CutTimeline()
        tl.addWidget(self.timeline)
        wl.addWidget(gt)
        gc = CardBox("Cortes")
        fc = gc.body
        row = QHBoxLayout()
        row.setSpacing(12)
        self.start = QLineEdit()
        self.start.setPlaceholderText("00:01:15.500")
        self.end = QLineEdit()
        self.end.setPlaceholderText("00:02:30")
        self.add_btn = QPushButton("Adicionar corte")
        self.add_btn.clicked.connect(self.add_cut)

        def lab(text):
            lb = QLabel(text)
            set_px(lb, 13)
            tone(lb, 0.77)
            return lb
        for w in (lab("Início"), self.start, lab("Fim"), self.end, self.add_btn):
            row.addWidget(w, 1 if isinstance(w, QLineEdit) else 0)
        fc.addLayout(row)
        self.snap = QComboBox()
        self.end_snap = QComboBox()
        for cb, items in ((self.snap, (("IDR mais próximo", "nearest"), ("IDR anterior", "prev"), ("IDR seguinte", "next"))),
                          (self.end_snap, (("IDR mais próximo", "nearest"), ("IDR anterior", "prev"), ("IDR seguinte", "next"), ("Fim do arquivo", "eof")))):
            for t, v in items:
                cb.addItem(t, v)
        row2 = QHBoxLayout()
        row2.setSpacing(12)
        for w in (lab("Ajustar o início para"), self.snap, lab("Ajustar o fim para"), self.end_snap):
            row2.addWidget(w, 1 if isinstance(w, QComboBox) else 0)
        fc.addLayout(row2)
        self.snap.currentIndexChanged.connect(self._resnap)
        self.end_snap.currentIndexChanged.connect(self._resnap)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["#", "Início pedido", "Fim pedido", "Início (IDR)", "Fim", "Duração"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        fit_view(self.table, 60)
        fc.addWidget(self.table)
        rr = QHBoxLayout()
        self.rm_btn = QPushButton("Remover selecionados")
        self.clear_btn = QPushButton("Limpar")
        self.rm_btn.clicked.connect(self.remove_cuts)
        self.clear_btn.clicked.connect(self.clear_cuts)
        rr.addWidget(self.rm_btn)
        rr.addWidget(self.clear_btn)
        rr.addStretch(1)
        fc.addLayout(rr)
        wl.addWidget(gc)
        gp = CardBox("Prévia")
        cols = QHBoxLayout()
        self.pv_imgs, self.pv_caps = [], []
        for cap in ("Primeiro quadro do corte", "Último quadro do corte"):
            col = QVBoxLayout()
            lb = muted_label(cap)
            img = ImagePreview()
            col.addWidget(lb)
            col.addWidget(img)
            cols.addLayout(col, 1)
            self.pv_imgs.append(img)
            self.pv_caps.append(lb)
        gp.body.addLayout(cols)
        pb = QHBoxLayout()
        self.play_btn = QPushButton("Reproduzir trecho")
        self.play_btn.setToolTip("Abre o trecho no ffplay (sem áudio), com o LCEVC aplicado e conversão HDR → SDR")
        self.play_btn.clicked.connect(self.play)
        self.pv_size = QComboBox()
        for t, v in (("Janela 960 px", 960), ("Janela 1280 px", 1280), ("Janela 1920 px", 1920)):
            self.pv_size.addItem(t, v)
        self.pv_size.setCurrentIndex(1)
        for w in (self.play_btn, self.pv_size):
            pb.addWidget(w)
        pb.addStretch(1)
        gp.body.addLayout(pb)
        self.pv_status = muted_label("Selecione um corte na tabela para ver o primeiro e o último quadro, ou use “Reproduzir trecho”. O vídeo é mostrado em SDR e sem áudio.")
        self.pv_status.setWordWrap(True)
        gp.body.addWidget(self.pv_status)
        wl.addWidget(gp)
        go = Collapsible("Saída")
        go.set_summary("<nome>_cut_<início>_<fim>.mp4 ao lado do original")
        fo = QFormLayout()
        go.content.addLayout(fo)
        self.output = FileEdit("save", VIDEO_FILTER, "<nome>_cut_<início>_<fim>.mp4 ao lado do original", key="cut_out")
        self.noav = QCheckBox("Só medir a sincronia A/V, sem corrigir")
        self.aoff = self.spin(-30000, 30000, 0, 10, suffix=" ms")
        self.aoff.setToolTip("Atraso do áudio em relação ao vídeo; o vídeo não muda. Positivo atrasa o áudio (corte de 30 s a 40 s com +5000 ms usa o áudio de 25 s a 35 s); negativo adianta (-5000 ms usa o de 35 s a 45 s). As margens ficam em volta do trecho deslocado; só falta áudio onde a própria origem acaba.")
        self.overwrite = QCheckBox("Substituir arquivos existentes")
        fo.addRow("Arquivo de saída", self.output)
        fo.addRow("Atraso do áudio", self.aoff)
        fo.addRow("", self.noav)
        fo.addRow("", self.overwrite)
        wl.addWidget(go)
        self.work.setVisible(False)
        lay.addWidget(self.work)
        self.cut_btn = self.primary("Cortar", lambda: self.run_built(self.build_jobs))
        self.timeline.rangeDragged.connect(self._dragged)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.cuts: list = []
        self.idr: list = []
        self.total = 0.0
        self.fd = 0.04                  # duração de um quadro (aprox.)
        self._pv_cache: dict = {}
        self._pv_dir_obj = None
        self._pv_pending = False
        self._playing = False
        self._pv_sink = _Sink(self._pv_result, self._pv_error)
        self._pl_sink = _Sink(lambda res: None, self._play_error)
        self._pv_timer = QTimer(self)
        self._pv_timer.setSingleShot(True)
        self._pv_timer.setInterval(350)
        self._pv_timer.timeout.connect(self.show_frames)

    # ── prévia ──
    def _pv_range(self):
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        if rows and rows[0] < len(self.cuts):
            c = self.cuts[rows[0]]
            return c["a"], c["b"]
        if self.start.text().strip() and self.end.text().strip():
            return self._resolve(self.start.text(), self.end.text())
        raise UserError("Selecione um corte na tabela ou preencha o início e o fim.")

    def _selection_changed(self):
        if self.table.selectedIndexes() and self.idr:
            self._pv_loading(True)          # retorno imediato; troca de linha em sequência: só a última gera os quadros
            self._pv_timer.start()

    def _pv_dir(self) -> str:
        if self._pv_dir_obj is None:
            import tempfile
            self._pv_dir_obj = tempfile.TemporaryDirectory(prefix="dtv_prev_")
        return self._pv_dir_obj.name

    def _pv_loading(self, on):
        for img in self.pv_imgs:
            img.set_loading(on, "Carregando quadro…")
        if on:
            self.pv_status.setText("Carregando os quadros do corte…")

    def _pv_clear(self, text=None):
        for img in self.pv_imgs:
            img.clear_image()
        if text is not None:
            self.pv_status.setText(text)

    def show_frames(self):
        try:
            a, b = self._pv_range()
        except UserError:
            self._pv_loading(False)
            return
        src = self.input.text()
        t1, t2 = a, max(a, b - self.fd)
        try:
            stamp = int(os.stat(src).st_mtime)
        except OSError:
            stamp = 0
        key = (src, stamp, round(t1, 3), round(t2, 3), 960)
        self._pv_key = key
        hit = self._pv_cache.get(key)
        if hit and all(os.path.isfile(x) for x in hit):
            self._pv_show(hit, t1, t2)
            return
        runner = self.win.pv_runner
        if runner.busy:
            self._pv_pending = True
            return
        self._pv_loading(True)
        args = ["preview", src, "--time", f"{t1:.3f}", "--time", f"{t2:.3f}", "--outdir", self._pv_dir(), "--width", "960"] + self.extra("preview")
        runner.start([Job("Prévia do corte", args, kind="preview", page=self._pv_sink, meta={"quiet": True})])
        self._pv_times = (t1, t2)

    def _pv_show(self, paths, t1, t2):
        for img, path in zip(self.pv_imgs, paths):
            img.set_image(path)
        self.pv_caps[0].setText(f"Primeiro quadro do corte · {fmt_clock(t1)}")
        self.pv_caps[1].setText(f"Último quadro do corte · {fmt_clock(t2)}")
        self.pv_status.setText("Quadros em SDR (conversão simples), com o LCEVC aplicado quando a build do ffmpeg tem o filtro.")

    def _pv_result(self, res):
        outs = sorted(res.get("previews") or [], key=lambda x: x.get("index", 0))
        if len(outs) < 2:
            self._pv_clear("Não foi possível extrair os dois quadros." + ((" " + res["notes"][-1]) if res.get("notes") else ""))
            return
        paths = [o["path"] for o in outs[:2]]
        self._pv_cache[self._pv_key] = paths
        self._pv_show(paths, *self._pv_times)
        if res.get("notes"):
            self.pv_status.setText(self.pv_status.text() + "  Aviso: " + "; ".join(res["notes"]))

    def _pv_error(self, msg):
        self._pv_clear("Falha ao extrair os quadros: " + (msg.strip().splitlines()[0] if msg.strip() else "erro desconhecido"))

    def pv_finished(self):
        if self._pv_pending:
            self._pv_pending = False
            QTimer.singleShot(0, self.show_frames)

    def play(self):
        if self._playing:
            self.win.pl_runner.stop(force=True)
            return
        try:
            a, b = self._pv_range()
        except UserError as e:
            self.show_error(str(e))
            return
        self.show_error("")
        args = ["play", self.input.text(), "--start", f"{a:.3f}", "--end", f"{b:.3f}", "--width", str(self.pv_size.currentData())] + self.extra("play")
        self._set_playing(True)
        if not self.win.pl_runner.start([Job("Reproduzindo o trecho", args, kind="play", page=self._pl_sink, meta={"quiet": True})]):
            self._set_playing(False)

    def _set_playing(self, on):
        self._playing = on
        self.play_btn.setText("Fechar o player" if on else "Reproduzir trecho")
        if on:
            self.pv_status.setText("Reproduzindo no ffplay… feche a janela do player ou use “Fechar o player”.")

    def _play_error(self, msg):
        low = msg.lower()
        if "ffplay" in low and ("not found" in low or "não encontrado" in low):
            msg = "ffplay não encontrado. Informe o caminho dele na tela Ferramentas."
        self.show_error("Prévia: " + (msg.strip().splitlines()[0] if msg.strip() else "falha ao reproduzir"))

    def pl_finished(self):
        self._set_playing(False)
        self.pv_status.setText("Selecione um corte na tabela para ver o primeiro e o último quadro, ou use “Reproduzir trecho”. O vídeo é mostrado em SDR e sem áudio.")

    def update_buttons(self):
        self.read_btn.setEnabled(not self._busy)
        self.cut_btn.setEnabled(not self._busy and bool(self.cuts))

    def _input_changed(self):
        self.idr, self.cuts, self.total = [], [], 0.0
        self._pv_cache.clear()
        self._pv_clear()
        self.work.setVisible(False)
        self._refresh()

    def read_points(self):
        if not self.input.text() or not os.path.isfile(self.input.text()):
            self.show_error("Escolha o arquivo MP4 antes de ler os pontos de corte.")
            return
        self.run([Job("Lendo pontos de corte", ["mp4-cut", self.input.text(), "--list-idr"] + self.extra("mp4-cut"),
                      kind="mp4-list", page=self, meta={"quiet": True})])

    def handle_result(self, job, res):
        if job.kind != "mp4-list":
            lines = res.get("sync") or []
            if lines:
                lb = QLabel("\n".join(lines))
                lb.setWordWrap(True)                                   # linhas longas quebram em vez de sair cortadas no painel
                lb.setMinimumWidth(0)
                lb.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
                lb.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                self.win.panel.result.add_extra(lb, "Sincronia A/V")
            return
        sc = res["scan"]
        self.total = float(sc["duration"])
        self.idr = [(x["time"], x["frame"], x["kind"]) for x in sc["idr"]]
        self.cuts = []
        self.timeline.set_data(self.total, self.idr)
        kinds = ", ".join(sorted({x[2] for x in self.idr}))
        step = self.total / max(1, len(self.idr))
        self.fd = self.total / max(1, int(sc["frames"]))
        self.info.setText(f"Duração {fmt_clock(self.total)}  ·  {sc['frames']} quadros  ·  {len(self.idr)} pontos de corte (1 a cada ~{step:.2f} s)  ·  tipos: {kinds}")
        self.work.setVisible(True)
        self._refresh()

    def _dragged(self, a, b):
        self.start.setText(fmt_clock(a))
        self.end.setText(fmt_clock(b))

    def _resolve(self, raw_s, raw_e):
        try:
            s, e = cutmath.parse_time(raw_s), cutmath.parse_time(raw_e)
        except ValueError as ex:
            raise UserError(str(ex))
        if s < 0 or s >= self.total:
            raise UserError(f"O início deve estar entre 0 e {fmt_clock(self.total)}.")
        if e <= s:
            raise UserError("O fim deve ser depois do início.")
        e = min(e, self.total)
        a = cutmath.idr_candidates(self.idr, s)[self.snap.currentData()][0]
        later = [i for i in self.idr if i[0] > a + 0.001]
        es = self.end_snap.currentData()
        b = self.total if (es == "eof" or not later) else cutmath.idr_candidates(later, e)[es][0]
        if b <= a:
            raise UserError("O ponto de fim escolhido não fica depois do início.")
        return a, b

    def add_cut(self):
        try:
            if not self.idr:
                raise UserError("Leia os pontos de corte primeiro.")
            a, b = self._resolve(self.start.text(), self.end.text())
        except UserError as e:
            self.show_error(str(e))
            return
        self.show_error("")
        self.cuts.append({"s": self.start.text().strip(), "e": self.end.text().strip(), "a": a, "b": b})
        self.start.clear()
        self.end.clear()
        self._refresh()

    def _resnap(self):
        if not self.idr:
            return
        keep = []
        for c in self.cuts:
            try:
                c["a"], c["b"] = self._resolve(c["s"], c["e"])
                keep.append(c)
            except UserError:
                pass
        self.cuts = keep
        self._refresh()

    def remove_cuts(self):
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for r in rows:
            del self.cuts[r]
        self._refresh()

    def clear_cuts(self):
        self.cuts = []
        self._refresh()

    def _refresh(self):
        self.table.setRowCount(len(self.cuts))
        for r, c in enumerate(self.cuts):
            vals = (str(r + 1), c["s"], c["e"], fmt_clock(c["a"]), fmt_clock(c["b"]), fmt_hms(c["b"] - c["a"]))
            for k, v in enumerate(vals):
                self.table.setItem(r, k, QTableWidgetItem(v))
        self.timeline.set_cuts([(c["a"], c["b"]) for c in self.cuts])
        self.rm_btn.setEnabled(bool(self.cuts))
        self.clear_btn.setEnabled(bool(self.cuts))
        self.update_buttons()

    def build_jobs(self):
        if not self.cuts:
            raise UserError("Adicione ao menos um corte.")
        a = ["mp4-cut", self.input.text()]
        for c in self.cuts:
            a += ["-s", c["s"], "-e", c["e"]]
        a += ["--snap", self.snap.currentData(), "--end-snap", self.end_snap.currentData()]
        if self.output.text():
            a += ["-o", self.output.text()]
        if self.noav.isChecked():
            a.append("--no-av-fix")
        if self.aoff.value():
            a += ["--audio-offset", str(self.aoff.value())]
        if self.overwrite.isChecked():
            a.append("--overwrite")
        a += self.extra("mp4-cut")
        return [Job(f"Cortar · {os.path.basename(self.input.text())} ({len(self.cuts)} corte(s))", a, kind="mp4-cut", page=self)]


# ═════════════════════════════ Recodificar ═════════════════════════════
class TranscodePage(Page):
    title = "Recodificar"
    subtitle = "Recodificação de MP4 single-track (VVC com LCEVC embutido + MPEG-H) com opção de seleção de faixas de áudio do MPEG-H"
    label_w = 150

    def build(self, lay):
        g = CardBox("Arquivos de entrada")
        gl = g.body
        self.files = ItemList("files", VIDEO_FILTER, key="tc_in")
        gl.addWidget(self.files)
        lay.addWidget(g)

        gp, fp = self.group("Predefinição")
        self.store = PresetStore(presets_path())
        self.preset_cb = QComboBox()
        self.preset_cb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.preset_cb.setMinimumContentsLength(24)
        self.preset_state = muted_label("")
        self.preset_state.setWordWrap(False)
        self.preset_save = QPushButton("Salvar como…")
        self.preset_del = QPushButton("Excluir")
        self.preset_more = QPushButton("Mais…")
        menu = QMenu(self.preset_more)
        menu.addAction("Exportar minhas predefinições…", self._export_presets)
        menu.addAction("Importar predefinições…", self._import_presets)
        self.preset_more.setMenu(menu)
        prow = QHBoxLayout()
        prow.setContentsMargins(0, 0, 0, 0)
        prow.addWidget(self.preset_cb, 1)
        prow.addSpacing(4)
        prow.addWidget(self.preset_state)
        prow.addSpacing(4)
        for b in (self.preset_save, self.preset_del, self.preset_more):
            prow.addWidget(b)
        fp.addRow("Usar", prow)
        fp.addRow("", muted_label("Guarda o codificador, a qualidade, o contêiner, o áudio e os demais ajustes desta tela (não os arquivos nem a seleção de faixas)."))
        lay.addWidget(gp)
        self.preset_cb.activated.connect(self._preset_chosen)
        self.preset_save.clicked.connect(self._save_preset)
        self.preset_del.clicked.connect(self._delete_preset)

        gv, fv = self.group("Vídeo", 132)
        self.encs = (self.win.core_info or {}).get("encoders") or FALLBACK_ENCODERS     # tabela do dtv_tools (describe)
        self.crf = self.spin(0, 63, 18, 0.5, 1)
        self.encoder = QComboBox()
        for k, e in self.encs.items():
            self.encoder.addItem(e["label"], k)
        self.preset = QComboBox()
        self.encoder.currentIndexChanged.connect(self._encoder_changed)
        self._encoder_changed()
        self.container = QComboBox()
        for t, v in (("Automático", "auto"), ("MP4", "mp4"), ("MKV", "mkv")):
            self.container.addItem(t, v)
        self.size = QLineEdit()
        self.size.setPlaceholderText("Automático  ex.: 3840x2160")
        self.nolcevc = QCheckBox("A fonte não tem LCEVC")
        self.limit = self.spin(0, 86400, 0, 5, special="Arquivo inteiro", suffix=" s")
        self.crf_lb = QLabel("Qualidade (CRF)")
        self.maxrate = self.spin(0, 500, 0, 1, 1, special="Sem limite", suffix=" Mbps")
        self._encoder_changed()                                      # agora que o campo existe: dica com a referência do codec
        self.nosubs = QCheckBox("Remover as legendas da origem")
        self.nosubs.setToolTip("O ffmpeg não grava legenda TTML (stpp) em MP4; a cópia é feita depois da codificação, com o MP4Box. Em MKV a legenda não é copiada.")
        fv.addRow("", self.nosubs)
        self.tc_sub_fmt = QComboBox()
        self.tc_sub_fmt.addItem("tx3g (compatível)", "tx3g")
        self.tc_sub_fmt.addItem("stpp (TTML original: só players DASH)", "stpp")
        self.tc_sub_fmt.addItem("Ambos", "both")
        self.tc_sub_fmt.setToolTip("O TTML (stpp) dentro do MP4 quase nenhum player lê. O tx3g (mov_text) é lido pelo ffmpeg, VLC, mpv, QuickTime, a maioria das TVs e Plex/Jellyfin/Emby; perde só posição e cor.")
        self.tc_sub_srt = QCheckBox("Salvar também um arquivo .srt")
        vgrid = QWidget()
        vf = QFormLayout(vgrid, label_w=132)
        vf.setContentsMargins(0, 0, 0, 0)
        vf.addRow(pair_grid([(("Codificador", self.encoder), (self.crf_lb, self.crf)),
                             (("Velocidade (preset)", self.preset), ("Limite de bitrate", self.maxrate)),
                             (("Contêiner", self.container), ("Tamanho de saída", self.size)),
                             (("Codificar apenas os primeiros", self.limit), ("Legenda TTML da origem", self.tc_sub_fmt)),
                             (self.nolcevc, self.nosubs),
                             (None, self.tc_sub_srt)]))
        fv.addRow(vgrid)
        self.nosubs.toggled.connect(lambda on: (self.tc_sub_fmt.setEnabled(not on), self.tc_sub_srt.setEnabled(not on)))
        self.remember("transcode", {"nosubs": self.nosubs, "tc_sub_fmt": self.tc_sub_fmt, "tc_sub_srt": self.tc_sub_srt})
        adv = Collapsible("Avançado: codificador", flat=True)
        f3 = QFormLayout()
        self.x265 = QLineEdit()
        self.f3 = f3
        f3.addRow("Parâmetros extras do codificador", self.x265)
        adv.content.addLayout(f3)
        fv.addRow(adv)
        lay.addWidget(gv)

        ga, fa = self.group("Áudio", 132)
        self.audio_mode = QComboBox()
        for t, v in (("Renderizar presets como faixas separadas", "render"), ("Manter só a faixa MPEG-H original (cópia)", "copy"), ("Sem áudio", "none")):
            self.audio_mode.addItem(t, v)
        self.keep_orig = QCheckBox("Manter também a faixa MPEG-H original")
        self.keep_orig.setChecked(True)
        self.afmt = QComboBox()
        for t, v in (("Automático (AAC p/ 2.0, E-AC-3 p/ 5.1, WAV p/ acima)", "auto"), ("AAC", "aac"), ("E-AC-3", "eac3"), ("FLAC", "flac"), ("WAV 24 bits", "wav")):
            self.afmt.addItem(t, v)
        self.adelay = QLineEdit("auto")
        self.adelay.setToolTip("auto = início da trilha original, ou um número em milissegundos")
        self.layout_cb = native_combo()
        self.compat = QCheckBox("Modo de compatibilidade (tratar 5.1.4 como 5.1)")
        fa.addRow("Modo", self.audio_mode)
        self.render_box = QWidget()
        rf = QFormLayout(self.render_box, label_w=132)
        rf.setContentsMargins(0, 0, 0, 0)
        self.norm = NormalizeRow()
        self.scan_btn = AccentButton("Analisar áudio (apenas 1º arquivo)")
        self.scan_btn.clicked.connect(self.scan)
        self.action_buttons.append(self.scan_btn)
        rf.addRow(pair_grid([(("Layout nativo", self.layout_cb), ("Formato", self.afmt)),
                             (self.compat, None),
                             (("Atraso (ms)", self.adelay), ("Normalizar volume", self.norm)),
                             (self.keep_orig, None),
                             ("<", self.scan_btn)]))
        self.catalog = CatalogView()
        self.catalog.setVisible(False)
        rf.addRow(self.catalog)
        rf.addRow("", muted_label("Sem análise, todos os presets disponíveis são renderizados. A seleção vale para todos os arquivos da fila."))
        fa.addRow(self.render_box)
        self.audio_mode.currentIndexChanged.connect(lambda: self.render_box.setVisible(self.audio_mode.currentData() == "render"))
        lay.addWidget(ga)

        go, fo = self.group("Saída")
        self.outdir = FileEdit("dir", placeholder="Mesma pasta do arquivo de entrada", key="tc_out")
        self.output = FileEdit("save", "MP4/MKV (*.mp4 *.mkv)", "<nome>_hevc_hdr10.mp4 (só com um arquivo)", key="tc_outf")
        self.overwrite = QCheckBox("Substituir arquivos existentes")
        fo.addRow("Pasta de saída", self.outdir)
        fo.addRow("Arquivo de saída", self.output)
        fo.addRow("", self.overwrite)
        lay.addWidget(go)
        self.files.changed.connect(lambda: self.output.setEnabled(len(self.files.values()) <= 1))
        self._preset_wire()
        self.primary("Recodificar", lambda: self.run_built(lambda: self.build_jobs(False)))
        dry = QPushButton("Mostrar comando")
        dry.clicked.connect(lambda: self.run_built(lambda: self.build_jobs(True)))
        self.secondary(dry)

    def scan(self):
        files = self.files.values()
        if not files:
            self.show_error("Adicione ao menos um arquivo antes de analisar o áudio.")
            return
        a = ["mpegh-scan", files[0], "--native-layout", str(self.layout_cb.currentData())] + (["--compat-51"] if self.compat.isChecked() else [])
        self.run([Job("Analisando áudio MPEG-H", a + self.extra("mpegh-scan"), kind="mpegh-scan", page=self, meta={"quiet": True})])

    def handle_result(self, job, res):
        if job.kind == "mpegh-scan":
            self.catalog.set_scan(res["scan"])
            self.catalog.setVisible(True)

    def _encoder_changed(self):
        """Cada codificador tem a sua escala de qualidade, lista de presets e sintaxe de parâmetros (tabela ENCODERS do dtv_tools)."""
        e = self.encs[self.encoder.currentData()]
        self.preset.clear()
        d = e["preset_default"]
        self.preset.addItem(f"Padrão ({d})" if d else "Padrão do codificador", "")
        for p in e["presets"]:
            self.preset.addItem(p, p)
        self.crf.setRange(*e["crf_range"])
        self.crf.setSingleStep(e["step"])
        self.crf.setValue(e["crf"])
        if hasattr(self, "maxrate"):
            ref = e.get("ref_mbps")
            self.maxrate.setToolTip("Mantém a qualidade escolhida, mas não deixa o bitrate passar deste valor (pico)."
                                    + (f" Referência para este codec: {ref} Mbps." if ref else ""))
        if hasattr(self, "x265"):
            self.x265.clear()
            self.x265.setPlaceholderText(e["params_hint"])
        self.crf_label_set()

    def crf_label_set(self):
        lb = getattr(self, "crf_lb", None)
        if lb is not None:
            lb.setText("Qualidade (CQ)" if "nvenc" in self.encoder.currentData() else "Qualidade (CRF)")

    def on_tools(self, res: dict):
        """Desabilita codificadores que o ffmpeg configurado não tem (resultado do doctor)."""
        have = next((t.get("caps", {}).get("encoders") for t in res.get("tools", []) if t["key"] == "ffmpeg" and t["ok"]), None)
        model = self.encoder.model()
        for i in range(self.encoder.count()):
            k = self.encoder.itemData(i)
            ok = have is None or bool(have.get(k, True))
            it = model.item(i)
            if it is not None:
                it.setEnabled(ok)
                it.setToolTip("" if ok else "O ffmpeg configurado não tem este codificador")
        if have is not None and not have.get(self.encoder.currentData(), True):
            self.encoder.setCurrentIndex(next((i for i in range(self.encoder.count()) if have.get(self.encoder.itemData(i), True)), 0))

    # ── predefinições ──────────────────────────────────────────────────────────
    def settings(self) -> dict:
        """Os ajustes da tela, no formato das predefinições (dtv_gui_presets.KEYS)."""
        return {"encoder": self.encoder.currentData(), "crf": float(self.crf.value()), "max_bitrate": float(self.maxrate.value()), "preset": self.preset.currentData() or "",
                "container": self.container.currentData(), "size": self.size.text().strip(), "limit": int(self.limit.value()),
                "no_lcevc": self.nolcevc.isChecked(), "params": self.x265.text().strip(),
                "audio_mode": self.audio_mode.currentData(), "keep_orig": self.keep_orig.isChecked(), "audio_format": self.afmt.currentData(),
                "audio_delay": self.adelay.text().strip() or "auto", "native_layout": int(self.layout_cb.currentData()),
                "compat_51": self.compat.isChecked(), "normalize": self.norm.value(), "true_peak": float(self.norm.peak.value())}

    def apply_settings(self, s: dict) -> list:
        """Aplica uma predefinição; o que não existe neste computador (codificador, por exemplo) é ignorado e devolvido na lista de avisos."""
        warn = []
        self._applying = True
        try:
            def pick(cb, val):
                i = cb.findData(val)
                if i >= 0:
                    cb.setCurrentIndex(i)
                return i >= 0
            if "encoder" in s and not pick(self.encoder, s["encoder"]):
                warn.append(f"codificador “{s['encoder']}”")
            elif "encoder" in s and not (self.encoder.model().item(self.encoder.currentIndex()).isEnabled()):
                warn.append(f"o ffmpeg configurado não tem o codificador “{s['encoder']}”")
            if "crf" in s:
                self.crf.setValue(s["crf"])
            if "max_bitrate" in s:
                self.maxrate.setValue(s["max_bitrate"])
            if "preset" in s and s["preset"] and not pick(self.preset, s["preset"]):
                warn.append(f"preset “{s['preset']}”")
            if "preset" in s and not s["preset"]:
                self.preset.setCurrentIndex(0)
            for key, cb in (("container", self.container), ("audio_mode", self.audio_mode), ("audio_format", self.afmt), ("native_layout", self.layout_cb)):
                if key in s:
                    pick(cb, s[key])
            if "size" in s:
                self.size.setText(s["size"])
            if "limit" in s:
                self.limit.setValue(s["limit"])
            if "no_lcevc" in s:
                self.nolcevc.setChecked(s["no_lcevc"])
            if "params" in s:
                self.x265.setText(s["params"])
            if "keep_orig" in s:
                self.keep_orig.setChecked(s["keep_orig"])
            if "audio_delay" in s:
                self.adelay.setText(s["audio_delay"])
            if "compat_51" in s:
                self.compat.setChecked(s["compat_51"])
            if "normalize" in s:
                self.norm.set_value(s["normalize"], s.get("true_peak"))
        finally:
            self._applying = False
        return warn

    def _preset_wire(self):
        self._applying = False
        for sig in (self.encoder.currentIndexChanged, self.crf.valueChanged, self.maxrate.valueChanged, self.preset.currentIndexChanged, self.container.currentIndexChanged,
                    self.size.textChanged, self.limit.valueChanged, self.nolcevc.toggled, self.x265.textChanged,
                    self.audio_mode.currentIndexChanged, self.keep_orig.toggled, self.afmt.currentIndexChanged, self.adelay.textChanged,
                    self.layout_cb.currentIndexChanged, self.compat.toggled, self.norm.changed):
            sig.connect(self._preset_dirty)
        self._fill_presets(QSettings().value("tc_preset_last", "", str))
        name = self.preset_cb.currentData()
        if name:
            self.apply_settings(self.store.get(name) or {})
        self._preset_dirty()
        if self.store.error:
            self.preset_state.setText("lista recomeçou vazia")
            self.preset_state.setToolTip(self.store.error)

    def _fill_presets(self, select: str = ""):
        cb = self.preset_cb
        cb.blockSignals(True)
        cb.clear()
        cb.addItem("Configuração atual (sem predefinição)", "")
        cb.insertSeparator(cb.count())
        for n in self.store.builtin_names():
            cb.addItem(n, n)
            cb.setItemData(cb.count() - 1, "Já vem no programa", Qt.ItemDataRole.ToolTipRole)
        if self.store.user_names():
            cb.insertSeparator(cb.count())
            for n in self.store.user_names():
                cb.addItem(n, n)
        i = cb.findData(select) if select else 0
        cb.setCurrentIndex(max(0, i))
        cb.blockSignals(False)
        self._preset_buttons()

    def _preset_buttons(self):
        name = self.preset_cb.currentData() or ""
        self.preset_del.setEnabled(bool(name) and not self.store.is_builtin(name))
        self.preset_del.setToolTip("" if self.preset_del.isEnabled() else "As predefinições que já vêm no programa não podem ser excluídas")

    def _preset_dirty(self, *_):
        """Diz se a tela ainda corresponde à predefinição escolhida."""
        if getattr(self, "_applying", False) or not hasattr(self, "store"):
            return
        name = self.preset_cb.currentData() or ""
        saved = self.store.get(name) if name else None
        if saved is None:
            self.preset_state.setText("")
            return
        cur = self.settings()
        self.preset_state.setText("modificada" if any(cur.get(k) != v for k, v in saved.items()) else "")

    def _preset_chosen(self, *_):
        name = self.preset_cb.currentData() or ""
        QSettings().setValue("tc_preset_last", name)
        self._preset_buttons()
        if not name:
            self._preset_dirty()
            return
        warn = self.apply_settings(self.store.get(name) or {})
        self._preset_dirty()
        if warn:
            self.show_error("Parte da predefinição não pôde ser aplicada neste computador: " + "; ".join(warn) + ".")

    def save_preset_as(self, name: str) -> str:
        """Guarda os ajustes atuais com este nome (sem perguntar nada) e a seleciona. ValueError se o nome não servir."""
        n = self.store.put(name, self.settings())
        QSettings().setValue("tc_preset_last", n)
        self._fill_presets(n)
        self._preset_dirty()
        return n

    def _save_preset(self):
        cur = self.preset_cb.currentData() or ""
        suggest = cur if cur and not self.store.is_builtin(cur) else ""
        name, ok = QInputDialog.getText(self, "Salvar predefinição", "Nome da predefinição:", text=suggest)
        if not ok:
            return
        try:
            from dtv_gui_presets import check_name
            n = check_name(name)
            if n in self.store.user and QMessageBox.question(self, "Substituir predefinição", f"Já existe a predefinição “{n}”. Substituir?") != QMessageBox.StandardButton.Yes:
                return
            self.save_preset_as(n)
        except ValueError as e:
            self.show_error(str(e))

    def delete_preset(self, name: str) -> bool:
        ok = self.store.delete(name)
        if ok:
            QSettings().setValue("tc_preset_last", "")
            self._fill_presets("")
            self._preset_dirty()
        return ok

    def _delete_preset(self):
        name = self.preset_cb.currentData() or ""
        if not name or self.store.is_builtin(name):
            return
        if QMessageBox.question(self, "Excluir predefinição", f"Excluir a predefinição “{name}”?") == QMessageBox.StandardButton.Yes:
            self.delete_preset(name)

    def _export_presets(self):
        if not self.store.user:
            self.show_error("Você ainda não salvou nenhuma predefinição.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Exportar predefinições", "predefinicoes_dtv_tools.json", "Predefinições (*.json)")
        if path:
            try:
                self.store.export_to(path)
            except OSError as e:
                self.show_error(f"Não consegui gravar o arquivo: {e}")

    def _import_presets(self):
        path, _ = QFileDialog.getOpenFileName(self, "Importar predefinições", "", "Predefinições (*.json)")
        if path:
            try:
                added = self.store.import_from(path)
            except ValueError as e:
                self.show_error(str(e))
                return
            self._fill_presets(self.preset_cb.currentData() or "")
            self.preset_state.setText(f"{len(added)} importada(s)")

    def build_jobs(self, dry: bool):
        files = self.files.values()
        if not files:
            raise UserError("Adicione ao menos um arquivo MP4.")
        mode = self.audio_mode.currentData()
        specs = self.catalog.specs() if (mode == "render" and self.catalog.scan) else []
        if mode == "render" and self.catalog.scan and not specs:
            raise UserError("Marque ao menos um item de áudio, ou escolha outro modo de áudio.")
        jobs = []
        for fpath in files:
            a = ["transcode", fpath, "--crf", str(self.crf.value()), "--container", self.container.currentData(), "--audio", mode]
            a += ["--encoder", self.encoder.currentData()]
            if self.preset.currentData():
                a += ["--preset", self.preset.currentData()]
            if self.size.text().strip():
                a += ["--size", self.size.text().strip()]
            if self.x265.text().strip():
                a += ["--encoder-params", self.x265.text().strip()]
            if self.maxrate.value():
                a += ["--max-bitrate", str(self.maxrate.value())]
            if self.limit.value():
                a += ["--limit", str(self.limit.value())]
            if self.nolcevc.isChecked():
                a.append("--no-lcevc")
            if self.nosubs.isChecked():
                a.append("--no-subtitles")
            else:
                if self.tc_sub_fmt.currentData() != "tx3g":
                    a += ["--subtitle-format", self.tc_sub_fmt.currentData()]
                if self.tc_sub_srt.isChecked():
                    a.append("--subtitle-sidecar")
            if mode == "render":
                for s in specs:
                    a += ["--option", s]
                a += self.norm.args()
                a += ["--audio-format", self.afmt.currentData(), "--audio-delay", self.adelay.text().strip() or "auto",
                      "--original-audio", "keep" if self.keep_orig.isChecked() else "drop", "--native-layout", str(self.layout_cb.currentData())]
                if self.compat.isChecked():
                    a.append("--compat-51")
            if self.outdir.text():
                a += ["--outdir", self.outdir.text()]
            if self.output.text() and len(files) == 1:
                a += ["-o", self.output.text()]
            if self.overwrite.isChecked():
                a.append("--overwrite")
            if dry:
                a.append("--dry-run")
            a += self.extra("transcode")
            jobs.append(Job(f"{'Comando' if dry else 'Recodificar'} · {os.path.basename(fpath)}", a, kind="transcode", page=self,
                            meta={"quiet": dry}))
        return jobs


# ═════════════════════════════ Quadro / imagem ═════════════════════════════
class RecoverPage(Page):
    title = "Recuperar gravação"
    subtitle = "Termina o MP4 de uma captura que foi interrompida, a partir da pasta temporária (capture_AAAAMMDD_HHMMSS_tmp). O formato da pasta é reconhecido sozinho."
    label_w = 150

    def build(self, lay):
        self._scan_ok = False
        self._scanned = ""
        g, f = self.group("Pasta da gravação")
        self.folder = FileEdit("dir", placeholder="Pasta capture_AAAAMMDD_HHMMSS_tmp", key="rc_in")
        self.scan_btn = QPushButton("Analisar a pasta")
        self.folder.add_button(self.scan_btn)
        f.addRow("Pasta temporária", self.folder)
        self.found = QLabel("")
        self.found.setWordWrap(True)
        self.found.setTextFormat(Qt.TextFormat.RichText)
        set_px(self.found, 13)
        f.addRow("", self.found)
        lay.addWidget(g)

        g2, f2 = self.group("Saída")
        self.out = FileEdit("save", "MP4 (*.mp4)", "Padrão: o nome que a captura usaria, ao lado da pasta", key="rc_out")
        self.overwrite = QCheckBox("Substituir arquivo existente")
        self.delete_tmp = QCheckBox("Apagar a pasta temporária depois de recuperar")
        f2.addRow("Arquivo final", self.out)
        f2.addRow("", self.overwrite)
        f2.addRow("", self.delete_tmp)
        lay.addWidget(g2)

        self.adv = Collapsible("Avançado: pastas antigas e início")
        f3 = QFormLayout(label_w=200)
        self.fps = self.spin(1, 240, 59.94, 0.01, 2, suffix=" fps")
        self.fps.setFixedWidth(140)
        self.keep_lead = QCheckBox("Manter o início sem casamento entre vídeo e áudio")
        f3.addRow("Taxa de quadros (sem diário)", self.fps)
        f3.addRow("", self.keep_lead)
        self.adv.content.addLayout(f3)
        self.adv.content.addWidget(muted_label("A taxa só vale para pastas de versões anteriores, que não guardaram os tempos dos quadros."))
        lay.addWidget(self.adv)
        self.fps.valueChanged.connect(lambda *_: self._adv_summary())
        self._adv_summary()

        self.start_btn = self.primary("Recuperar gravação", lambda: self.run_built(self.build_jobs))
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(450)
        self._timer.timeout.connect(self.scan)
        self.folder.changed.connect(self._folder_changed)
        self.scan_btn.clicked.connect(lambda: self.scan(force=True))
        self.remember("recover", {"overwrite": self.overwrite, "delete_tmp": self.delete_tmp, "fps": self.fps, "keep_lead": self.keep_lead})
        self.update_buttons()

    def _adv_summary(self):
        self.adv.set_summary(f"{self.fps.value():.2f} fps".replace(".", ","))

    def _folder_changed(self, *_):
        self._scan_ok = False
        self.found.setText("")
        self.update_buttons()
        if self.folder.text() and os.path.isdir(self.folder.text()):
            self._timer.start()

    def update_buttons(self):
        for b in self.action_buttons:
            b.setEnabled(not self._busy and (self._scan_ok or b is self.scan_btn))
        self.scan_btn.setEnabled(not self._busy and bool(self.folder.text()))
        if not self._busy:
            if self._scan_ok:
                self.set_hint("Pronto para recuperar: o MP4 é montado a partir dos arquivos da pasta.")
            else:
                self.set_hint("Escolha a pasta temporária da gravação para começar.", warn=True)

    def scan(self, force: bool = False):
        path = self.folder.text()
        if not path or (not force and path == self._scanned and self._scan_ok):
            return
        self._scanned = path
        self.found.setText("Analisando…")
        self.run([Job("Analisar a pasta", ["recover", path, "--scan", *self.extra("recover")], kind="recover", page=self, meta={"quiet": True, "scan": True})])

    def handle_result(self, job, res):
        if not job.meta.get("scan"):
            return
        info = (res.get("outputs") or [{}])[0]
        dur = info.get("duration") or 0
        lines = [f"<b>{info.get('layout_label') or 'Formato reconhecido'}</b>"] if info.get("layout_label") else []
        bits = [f"{info.get('frames', 0):,}".replace(",", ".") + " quadros" if info.get("frames") else "quadros não registrados",
                fmt_hms(dur) if dur else "duração desconhecida", "com áudio" if info.get("audio") else "sem áudio",
                "com legenda" if info.get("subtitles") else "sem legenda", f"estado: {info.get('state', '?')}"]
        lines.append(" · ".join(bits))
        if not info.get("has_timing"):
            lines.append("Pasta sem o diário de tempos (versão anterior): o MP4 sai com taxa de quadros constante, sem legenda e sem o atraso do áudio.")
        self.found.setText("<br>".join(lines))
        self.out.edit.setPlaceholderText(info.get("out") or "")
        self._scan_ok = True
        self.update_buttons()

    def handle_error(self, job, msg):
        if job.meta.get("scan"):
            self._scan_ok = False
            self.found.setText(msg)
            self.update_buttons()
        else:
            self.show_error(msg)

    def build_jobs(self):
        path = self.folder.text()
        if not path or not os.path.isdir(path):
            raise UserError("Escolha a pasta temporária da gravação.")
        a = ["recover", path, "--fps", f"{self.fps.value():.2f}", *self.extra("recover")]
        if self.out.text():
            a += ["-o", self.out.text()]
        for flag, box in (("--overwrite", self.overwrite), ("--delete-temp", self.delete_tmp), ("--keep-lead-in", self.keep_lead)):
            if box.isChecked():
                a.append(flag)
        return [Job("Recuperar gravação", a, kind="recover", page=self)]


class FramePage(Page):
    title = "Captura de frame"
    subtitle = "Salva frames do vídeo como imagem HDR nativa e/ou SDR com tone mapping"

    @staticmethod
    def _caption(text: str, w: QWidget) -> QWidget:
        """Rótulo de 13 px acima do campo (o mockup usa campos lado a lado com o rótulo em cima)."""
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        lb = QLabel(text)
        set_px(lb, 13)
        tone(lb, 0.77)
        v.addWidget(lb)
        v.addWidget(w)
        return box

    def build(self, lay):
        # ── Quadro ──
        g, f = self.group("Quadro")
        self.input = FileEdit("open", VIDEO_FILTER, "MP4 single-track", key="fr_in")
        self.by_time = QRadioButton("Tempo")
        self.by_frame = QRadioButton("Nº do quadro")
        self.by_time.setChecked(True)
        self.time = QLineEdit("00:00:10.000")
        self.frame_no = self.spin(1, 10_000_000, 1)
        mono = self.time.font()
        mono.setFamilies(["Cascadia Mono", "Consolas", "Menlo", "DejaVu Sans Mono", "monospace"])
        for w in (self.time, self.frame_no):
            w.setFont(mono)
        self.pos_stack = QStackedWidget()
        self.pos_stack.addWidget(self.time)
        self.pos_stack.addWidget(self.frame_no)
        self.pos_stack.setFixedWidth(200)
        self.pos_stack.setFixedHeight(32)
        self.by_frame.toggled.connect(lambda on: self.pos_stack.setCurrentIndex(1 if on else 0))
        self.nolcevc = QCheckBox("A fonte não tem LCEVC")
        self.slow = QCheckBox("Seek lento (decodifica do início; mais seguro)")
        f.addRow("Entrada", self.input)
        pos = QHBoxLayout()
        pos.setSpacing(16)
        pos.addWidget(self.by_time)
        pos.addWidget(self.by_frame)
        pos.addSpacing(8)
        pos.addWidget(self.pos_stack)
        pos.addStretch(1)
        f.addRow("Capturar por", pos)
        f.addRow("", left(self.nolcevc, self.slow))
        lay.addWidget(g)

        # ── Pré-visualização + Tone mapping ──
        gp = CardBox("Pré-visualização (SDR) · atualiza a cada ajuste")
        row = QHBoxLayout()
        row.setSpacing(24)
        pv = QVBoxLayout()
        self.preview = ImagePreview(max_h=540)             # 960x540: o quadro da prévia é gerado nesse tamanho
        self.preview.setMinimumHeight(320)
        pv.addWidget(self.preview)
        self.preview_info = muted_label("")
        pv.addWidget(self.preview_info)
        pv.addStretch(1)
        row.addLayout(pv, 1)
        tm = QWidget()
        tm.setFixedWidth(330)
        tl = QGridLayout(tm)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setHorizontalSpacing(12)
        tl.setVerticalSpacing(12)
        th = QLabel("Tone mapping SDR")
        set_px(th, 14, QFont.Weight.DemiBold)
        tl.addWidget(th, 0, 0, 1, 2)
        self.tm = QComboBox()
        for t in ("mobius", "hable", "reinhard", "clip"):
            self.tm.addItem(t, t)
        self.white = self.spin(50, 1000, 203, 1, 0, suffix=" nits")
        self.peak = self.spin(0, 10000, 0, 50, 0, special="Automático (MaxCLL)", suffix=" nits")
        self.exposure = self.spin(-5, 5, 0, 0.25, 2, suffix=" EV")
        self.desat = self.spin(0, 10, 0, 0.25, 2, special="Desligado")      # decisão: mantém o número (sem a lista Desligado/Suave/Forte)
        self.sat = self.spin(0, 3, 1, 0.05, 2)
        tl.addWidget(self._caption("Curva", self.tm), 1, 0, 1, 2)
        tl.addWidget(self._caption("Branco SDR", self.white), 2, 0)
        tl.addWidget(self._caption("Pico HDR", self.peak), 2, 1)
        tl.addWidget(self._caption("Exposição", self.exposure), 3, 0)
        tl.addWidget(self._caption("Saturação", self.sat), 3, 1)
        tl.addWidget(self._caption("Dessaturar realces", self.desat), 4, 0, 1, 2)
        tl.setRowStretch(5, 1)
        row.addWidget(tm, 0, Qt.AlignmentFlag.AlignTop)
        gp.body.addLayout(row)
        lay.addWidget(gp)

        # ── Arquivos ──
        g = CardBox("Arquivos")
        self.hdr_png = QCheckBox("PNG 16 bits (BT.2020 / PQ)")
        self.hdr_png.setChecked(True)
        self.hdr_avif = QCheckBox("AVIF 10 bits")
        self.sdr_png = QCheckBox("PNG")
        self.sdr_png.setChecked(True)
        self.sdr_jpg = QCheckBox("JPG")
        self.jpgq = self.spin(1, 95, 95)
        self.avif_crf = self.spin(0, 63, 18)
        self.avif_chroma = QComboBox()
        self.avif_chroma.addItem("4:4:4 (mais detalhe)", "444")
        self.avif_chroma.addItem("4:2:0 (mais compatível)", "420")
        self.outdir = FileEdit("dir", placeholder="Mesma pasta do arquivo de entrada", key="fr_out")
        self.overwrite = QCheckBox("Substituir arquivos existentes")
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(12)
        for c in range(4):
            grid.setColumnStretch(c, 1)
        for col, (title, items) in ((0, ("HDR nativo", (self.hdr_png, self.hdr_avif))), (2, ("SDR", (self.sdr_png, self.sdr_jpg))),):
            gb = QGroupBox(title)
            gl = QVBoxLayout(gb)
            gl.setSpacing(8)
            for w in items:
                gl.addWidget(w)
            grid.addWidget(gb, 0, col, 1, 2)
        for col, (cap, w) in enumerate((("AVIF · CRF", self.avif_crf), ("AVIF · croma", self.avif_chroma), ("Qualidade JPG", self.jpgq),)):
            w.setMaximumWidth(16777215)
            w.setSizePolicy(QSizePolicy.Ignored, w.sizePolicy().verticalPolicy())
            grid.addWidget(self._caption(cap, w), 1, col)
        g.body.addLayout(grid)
        fo = g.form()
        fo.addRow("Pasta de saída", self.outdir)
        fo.addRow("", self.overwrite)
        lay.addWidget(g)
        for w in (self.hdr_png, self.hdr_avif, self.sdr_png, self.sdr_jpg):
            w.toggled.connect(lambda *_: self._files_hint())
        self.primary("Extrair quadro", lambda: self.run_built(self.build_frame))
        self.redo = QPushButton("Refazer SDR com estes ajustes")
        self.redo.setEnabled(False)
        self.redo.clicked.connect(lambda: self.run_built(self.build_sdr))
        self.secondary(self.redo)
        self.last_hdr = ""
        self._pv_init()
        self.remember("frame", {"by_time": self.by_time, "nolcevc": self.nolcevc, "slow": self.slow, "hdr_png": self.hdr_png, "hdr_avif": self.hdr_avif,
                                "sdr_png": self.sdr_png, "sdr_jpg": self.sdr_jpg, "jpgq": self.jpgq, "avif_crf": self.avif_crf,
                                "avif_chroma": self.avif_chroma, "overwrite": self.overwrite, "tm": self.tm, "white": self.white,
                                "peak": self.peak, "exposure": self.exposure, "desat": self.desat, "sat": self.sat})
        self._files_hint()
        QTimer.singleShot(0, self._pv_schedule)            # entrada lembrada da última vez: já mostra a prévia

    def _files_hint(self):
        names = [n for n, w in (("HDR PNG 16 bits", self.hdr_png), ("HDR AVIF 10 bits", self.hdr_avif), ("SDR PNG", self.sdr_png), ("SDR JPG", self.sdr_jpg)) if w.isChecked()]
        if not names:
            self.set_hint("Marque ao menos um formato de saída.", warn=True)
        else:
            self.set_hint(f"Serão gerados {len(names)} arquivo{'s' if len(names) > 1 else ''}: " + " e ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names) + ".")

    # ── prévia SDR ao vivo: o quadro é decodificado uma vez (em cache) e cada ajuste só refaz o tone mapping ──
    PV_WIDTH = 960

    def _pv_init(self):
        import atexit
        import shutil
        import tempfile
        self._pv_dir = tempfile.mkdtemp(prefix="dtv_frame_preview_")
        atexit.register(shutil.rmtree, self._pv_dir, True)
        self._pv_seq, self._pv_dirty, self._pv_last = 0, False, ""
        self._pv_timer = QTimer(self)
        self._pv_timer.setSingleShot(True)
        self._pv_timer.setInterval(350)                    # junta as mudanças seguidas (digitar, girar o botão do campo) numa só
        self._pv_timer.timeout.connect(self._pv_start)
        self.fp_runner = Runner(self.win.runner.env_extra, self, name="frame")       # a prévia não usa o painel de tarefas
        self.fp_runner.resultReady.connect(lambda job, res: self._pv_result(res))
        self.fp_runner.errorReported.connect(lambda job, msg: self._pv_error(msg))
        self.fp_runner.jobFinished.connect(lambda *_: self._pv_finished())
        for sig in (self.input.changed, self.time.textChanged, self.frame_no.valueChanged, self.by_time.toggled, self.slow.toggled,
                    self.tm.currentIndexChanged, self.white.valueChanged, self.peak.valueChanged, self.exposure.valueChanged,
                    self.desat.valueChanged, self.sat.valueChanged):
            sig.connect(lambda *_: self._pv_schedule())

    def _pv_ready(self) -> bool:
        return bool(self.input.text()) and os.path.isfile(self.input.text())

    def _pv_schedule(self):
        if not self._pv_ready():
            self._pv_timer.stop()
            self._pv_dirty = False
            self.preview.clear_image()
            self.preview_info.setText("Escolha o arquivo de entrada para ver a prévia.")
            return
        self._pv_dirty = True
        self.preview.set_loading(True, "Atualizando a prévia…")
        self._pv_timer.start()

    def _pv_args(self, out: str) -> list:
        a = ["frame-preview", self.input.text()]
        a += ["--time", self.time.text().strip() or "0"] if self.by_time.isChecked() else ["--frame", str(self.frame_no.value())]
        a += ["-o", out, "--width", str(self.PV_WIDTH), "--cache-dir", self._pv_dir] + self._tone()
        if self.slow.isChecked():
            a.append("--slow-seek")
        return a + self.extra("frame-preview")

    def _pv_start(self, tries: int = 25):
        if not self._pv_dirty or not self._pv_ready():
            return
        if self.fp_runner.busy:
            return                                          # ao terminar, _pv_finished roda de novo com os ajustes mais recentes
        self._pv_seq += 1
        out = os.path.join(self._pv_dir, f"pv_{self._pv_seq}.png")
        job = Job("Prévia do quadro", self._pv_args(out), kind="frame-preview", page=self, meta={"quiet": True, "out": out})
        if self.fp_runner.start([job]):
            self._pv_dirty = False
            self.preview.set_loading(True, "Atualizando a prévia…")
        elif tries > 0:                                     # o processo anterior ainda está encerrando
            QTimer.singleShot(200, lambda: self._pv_start(tries - 1))

    def _pv_result(self, res: dict):
        out = next((o for o in (res.get("outputs") or []) if o.get("kind") == "frame-preview"), None)
        if not out or self._pv_dirty:                       # já há ajustes mais novos a caminho: não troca a imagem por uma velha
            return
        if self.preview.set_image(out["path"]):
            old, self._pv_last = self._pv_last, out["path"]
            if old and old != out["path"]:
                try:
                    os.remove(old)
                except OSError:
                    pass
            self.preview_info.setText(f"{out.get('width')}x{out.get('height')} · tone mapping {self.tm.currentText()}"
                                      + (" · quadro em cache" if out.get("cached") else ""))
        else:
            self.preview.set_loading(False)

    def _pv_error(self, msg: str):
        if not self._pv_dirty:
            self.preview.set_loading(False)
            self.preview_info.setText("Não foi possível gerar a prévia: " + (msg or "erro desconhecido").splitlines()[0][:200])

    def _pv_finished(self):
        if self._pv_dirty:
            QTimer.singleShot(0, self._pv_start)
        elif self.preview._loading:
            self.preview.set_loading(False)

    def update_buttons(self):
        for b in self.action_buttons:
            b.setEnabled(not self._busy)
        self.redo.setEnabled(not self._busy and bool(self.last_hdr) and os.path.isfile(self.last_hdr))

    def _tone(self):
        a = ["--tonemap", self.tm.currentData(), "--white-nits", str(self.white.value()), "--peak-nits", str(self.peak.value()),
             "--exposure", str(self.exposure.value()), "--desat", str(self.desat.value()), "--saturation", str(self.sat.value()),
             "--jpg-quality", str(self.jpgq.value())]
        return a

    def build_frame(self):
        if not self.input.text() or not os.path.isfile(self.input.text()):
            raise UserError("Escolha o arquivo de entrada.")
        hdr = [n for n, c in (("png", self.hdr_png), ("avif", self.hdr_avif)) if c.isChecked()]
        sdr = [n for n, c in (("png", self.sdr_png), ("jpg", self.sdr_jpg)) if c.isChecked()]
        if not hdr and not sdr:
            raise UserError("Marque ao menos um tipo de arquivo.")
        a = ["frame", self.input.text()]
        a += ["--time", self.time.text().strip() or "0"] if self.by_time.isChecked() else ["--frame", str(self.frame_no.value())]
        a += ["--hdr", ",".join(hdr) or "none", "--sdr", ",".join(sdr) or "none", "--avif-crf", str(self.avif_crf.value()),
              "--avif-chroma", self.avif_chroma.currentData()] + self._tone()
        if self.nolcevc.isChecked():
            a.append("--no-lcevc")
        if self.slow.isChecked():
            a.append("--slow-seek")
        if self.outdir.text():
            a += ["--outdir", self.outdir.text()]
        if self.overwrite.isChecked():
            a.append("--overwrite")
        a += self.extra("frame")
        return [Job("Extrair quadro · " + os.path.basename(self.input.text()), a, kind="frame", page=self)]

    def build_sdr(self):
        sdr = [n for n, c in (("png", self.sdr_png), ("jpg", self.sdr_jpg)) if c.isChecked()]
        if not sdr:
            raise UserError("Marque SDR · PNG e/ou JPG.")
        a = ["sdr", self.last_hdr, "--sdr", ",".join(sdr)] + self._tone() + ["--overwrite"] + self.extra("sdr")
        return [Job("Refazer SDR", a, kind="sdr", page=self)]

    def handle_result(self, job, res):
        outs = res.get("outputs") or []
        hdr_png = next((o["path"] for o in outs if o["kind"] == "frame-hdr" and o["path"].lower().endswith(".png")), "")
        if hdr_png:
            self.last_hdr = hdr_png
        self.update_buttons()


# ═════════════════════════════ Captura DASH ═════════════════════════════
class DashPage(Page):
    title = "Captura DASH DTV+"
    subtitle = "Gravação de stream DASH ao vivo ou estático da DTV+. Streams protegidos (DRM) não são suportados."

    def build(self, lay):
        g, f = self.group("Stream", 150)
        self.url = QLineEdit()
        self.url.setPlaceholderText("https://…/manifest.mpd")
        self.url.setClearButtonEnabled(True)
        out_card, fo = self.group("Saída", 120)
        sub_card, fs = self.group("Legenda", 120)
        self.save_dir = FileEdit("dir", placeholder="Pasta onde o MP4 será salvo", key="dash_out")
        movies = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.MoviesLocation)
        self.save_dir.setText(movies or str(Path.home()))
        self.save_name = QLineEdit()
        self.save_name.setPlaceholderText("capture_AAAAMMDD_HHMMSS")
        self.limit = QTimeEdit()
        self.limit.setDisplayFormat("HH:mm:ss")
        self.limit.setTime(QTime(0, 0, 0))
        self.limit.setSpecialValueText("Sem limite (até parar)")
        self.verify_btn = QPushButton("Verificar o stream")
        self.verify_btn.setToolTip("Lê o manifesto e mostra o que o stream traz, inclusive se há legenda. Não baixa nenhuma mídia.")
        f.addRow("URL do manifesto (MPD)", self.url_row(self.url, self.verify_btn))
        self.adb_btn = QPushButton("")
        self.adb_btn.setVisible(False)
        self.adb_btn.clicked.connect(self._use_adb)
        f.addRow("", left(self.adb_btn))
        fo.addRow("Pasta de saída", self.save_dir)
        fo.addRow("Nome do arquivo", self.save_name)
        fo.addRow("Duração máxima", self.limit)
        self.overwrite = QCheckBox("Substituir arquivo existente")
        fo.addRow("", self.overwrite)
        self.subs = QCheckBox("Gravar a legenda do stream (se houver)")
        self.subs.setToolTip("Grava a primeira faixa de legenda do manifesto (TTML/stpp), alinhada ao vídeo. A escolha fica salva para as próximas capturas.")
        fs.addRow("", self.subs)
        self.sub_fmt = QComboBox()
        self.sub_fmt.addItem("tx3g (mais compatível)", "tx3g")
        self.sub_fmt.addItem("stpp (compatível com players DASH)", "stpp")
        self.sub_fmt.addItem("Ambos", "both")
        self.sub_fmt.setToolTip("O TTML (stpp) dentro do MP4 quase nenhum player lê. O tx3g (mov_text) é lido pelo ffmpeg, VLC, mpv, QuickTime, a maioria das TVs e Plex/Jellyfin/Emby; perde só posição e cor.")
        self.sub_srt = QCheckBox("Salvar também um arquivo .srt")
        fs.addRow("Formato da legenda", self.sub_fmt)
        fs.addRow("", self.sub_srt)
        self.sub_status = muted_label("")
        self.sub_status.setWordWrap(True)
        fs.addRow("", self.sub_status)
        lay.addWidget(g)
        self.live = DashLiveCard()
        lay.addWidget(self.live)
        pair = QHBoxLayout()                                           # Saída e Legenda lado a lado, 50/50
        pair.setSpacing(16)
        pair.addWidget(out_card, 1)
        pair.addWidget(sub_card, 1)
        lay.addLayout(pair)
        self.stream_cards = (g, out_card, sub_card)

        adv = Collapsible("Avançado: rede, cabeçalhos e limpeza")
        self.adv_box = adv
        f2 = QFormLayout(label_w=200)
        self.threads = self.spin(1, 64, 8)
        self.take = self.spin(0, 100, 1, special="Desde o início da janela")
        self.wait = self.spin(0.05, 30, 0.4, 0.05, 2, suffix=" s")
        self.cleanup = self.spin(1, 3600, 30, suffix=" s")
        self.maxerr = self.spin(0, 100000, 150, special="Nunca parar")
        self.loglevel = QComboBox()
        self.loglevel.addItems(["INFO", "WARN", "ERROR", "DEBUG", "OFF"])
        self.ua = QLineEdit()
        self.ua.setPlaceholderText("dtv_tools/<versão>")
        self.proxy = QLineEdit()
        self.proxy.setPlaceholderText("http://host:porta")
        self.del_tmp = QCheckBox("Apagar arquivos temporários ao terminar")
        self.del_tmp.setChecked(True)
        f2.addRow("Downloads paralelos", self.threads)
        f2.addRow("Começar nos últimos N segmentos", self.take)
        f2.addRow("Atualizar manifesto a cada", self.wait)
        f2.addRow("Apagar segmento após", self.cleanup)
        f2.addRow("Parar após N falhas seguidas", self.maxerr)
        f2.addRow("Nível de registro", self.loglevel)
        f2.addRow("User-Agent", self.ua)
        f2.addRow("Proxy", self.proxy)
        f2.addRow("", self.del_tmp)
        adv.content.addLayout(f2)
        adv.content.addWidget(QLabel("Cabeçalhos HTTP extras"))
        self.headers = ItemList("text", placeholder="Nome: valor", rows=3)
        adv.content.addWidget(self.headers)
        lay.addWidget(adv)
        self.start_btn = self.primary("Iniciar captura", lambda: self.run_built(self.build_jobs))
        self.url.textChanged.connect(lambda *_: self.update_buttons())
        for w in (self.threads, self.wait, self.loglevel):
            (w.currentTextChanged if isinstance(w, QComboBox) else w.valueChanged).connect(lambda *_: self._adv_summary())
        self._adv_summary()
        self.update_buttons()
        self.remember("dash", {"subs": self.subs, "sub_fmt": self.sub_fmt, "sub_srt": self.sub_srt, "save_dir": self.save_dir.edit})                       # a escolha de gravar ou não a legenda é lembrada
        self.info_runner = Runner(self.win.runner.env_extra, self, name="dash")        # a verificação não usa o painel de tarefas
        self.info_runner.resultReady.connect(lambda job, res: self._info_result(res))
        self.info_runner.errorReported.connect(lambda job, msg: self._info_error(msg))
        self.info_runner.jobFinished.connect(lambda *_: self.verify_btn.setEnabled(not self._busy))
        self.verify_btn.clicked.connect(self.verify_stream)
        self.url.textChanged.connect(lambda *_: self.sub_status.setText(""))

    @staticmethod
    def url_row(edit, btn):
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(12)
        h.addWidget(edit, 1)
        h.addWidget(btn)
        return row

    def _adv_summary(self):
        self.adv_box.set_summary(f"{self.threads.value()} downloads · manifesto a cada {self.wait.value():.2f} s · log {self.loglevel.currentText()}".replace(".", ","))

    def update_buttons(self):
        ok = bool(self.url.text().strip())
        for b in self.action_buttons:
            b.setEnabled(not self._busy and ok)
        if not self._busy:
            self.set_hint("" if ok else "Cole a URL do manifesto (.mpd) para começar.", warn=not ok)

    def refresh_adb(self):
        """Atalho para o endereço descoberto na página ADB (só existe na versão a partir do código-fonte)."""
        ap = self.win.pages.get("adb")
        u = ap.state.get("local_url", "") if ap is not None else ""
        self.adb_btn.setVisible(bool(u))
        if u:
            self.adb_btn.setText(f"Usar o endereço do ADB · {u}")
            self.adb_btn.setToolTip(u)

    def _use_adb(self):
        u = self.win.pages["adb"].state.get("local_url", "")
        if u:
            self.url.setText(u)

    def showEvent(self, e):
        super().showEvent(e)
        self.refresh_adb()

    def _remote_args(self) -> list:
        a = []
        for h in self.headers.values():
            if ":" in h:
                a += ["--header", h]
        if self.ua.text().strip():
            a += ["--user-agent", self.ua.text().strip()]
        if self.proxy.text().strip():
            a += ["--proxy", self.proxy.text().strip()]
        return a

    def verify_stream(self):
        url = self.url.text().strip()
        if not re.match(r"^https?://", url, re.I):
            self.show_error("Informe a URL do manifesto (começando com http:// ou https://).")
            return
        self.show_error("")
        self.sub_status.setText("Verificando o stream…")
        self.verify_btn.setEnabled(False)
        job = Job("Verificar o stream", ["dash-info", url, *self._remote_args()], kind="dash-info", page=self, meta={"quiet": True})
        self._start_info(job, 25)

    def _start_info(self, job, tries: int):
        if self.info_runner.start([job]):
            return
        if tries > 0:                                                   # o processo anterior ainda está encerrando: tenta de novo daqui a pouco
            QTimer.singleShot(200, lambda: self._start_info(job, tries - 1))
        else:
            self.sub_status.setText("Não foi possível verificar: o processo anterior não terminou.")
            self.verify_btn.setEnabled(not self._busy)

    def _info_result(self, res: dict):
        st = res.get("stream") or {}
        subs = st.get("subtitles") or []
        if st.get("drm"):
            self.sub_status.setText("O stream é protegido (DRM): não pode ser capturado.")
        elif not subs:
            self.sub_status.setText("Este stream não traz legenda." + (" A opção acima não terá efeito." if self.subs.isChecked() else ""))
        else:
            desc = ", ".join(f"{x.get('lang') or 'idioma não informado'} ({x.get('codecs') or '?'})" + ("" if x.get("recordable") else " — não gravável") for x in subs)
            rec = any(x.get("recordable") for x in subs)
            self.sub_status.setText(f"Legenda encontrada: {desc}. " + ("Marque a opção acima para gravá-la; a escolha fica salva." if rec else "Nenhuma pode ser gravada."))

    def _info_error(self, msg: str):
        self.sub_status.setText("Não foi possível verificar: " + msg)

    def set_busy(self, busy: bool):
        # a página não se desabilita inteira: o cartão de captura (e o botão Parar) precisam continuar ativos
        self._busy = busy
        for c in self.stream_cards:
            c.setEnabled(not busy)
        self.adv_box.setEnabled(not busy)
        self.update_buttons()

    def set_running(self, on: bool, label: str = ""):
        # na barra só existe "Parar e empacotar" (a parada forçada fica no painel de atividades)
        self.bar.stop.setVisible(on)
        if on:
            self.bar.stop.setText("Parar e empacotar")
            self.bar.stop.setEnabled(True)

    def _stop_clicked(self):
        self.bar.stop.setText("Parando…")
        self.bar.stop.setEnabled(False)
        self.win.runner.stop(False)

    def handle_tracks(self, job, d):
        self.live.set_tracks(d)

    def handle_live(self, job, d):
        self.live.set_live(d)
        if d.get("phase") == "post":
            self.bar.stop.setVisible(False)
        self.win.panel.set_live_hint("Empacotando…" if d.get("phase") == "post" else "Gravando ao vivo" if self.live.dynamic else "Baixando")

    def handle_finished(self, job, code, ok):
        self.live.finish(ok, code == 130 or self.win.runner._stopped)

    def build_jobs(self):
        url = self.url.text().strip()
        if not re.match(r"^https?://", url, re.I):
            raise UserError("Informe a URL do manifesto (começando com http:// ou https://).")
        for h in self.headers.values():
            if ":" not in h:
                raise UserError(f"Cabeçalho inválido: “{h}”. Use o formato Nome: valor.")
        self.live.begin()
        lim = self.limit.time()
        secs = lim.hour() * 3600 + lim.minute() * 60 + lim.second()
        a = ["dash-capture", url, "--save-dir", self.save_dir.text() or ".", "--thread-count", str(self.threads.value()),
             "--live-take-count", str(self.take.value()), "--live-wait-time", str(self.wait.value()), "--cleanup-after", str(self.cleanup.value()),
             "--max-errors", str(self.maxerr.value()), "--log-level", self.loglevel.currentText(),
             "--del-after-done", "true" if self.del_tmp.isChecked() else "false"]
        if self.save_name.text().strip():
            a += ["--save-name", self.save_name.text().strip()]
        if secs:
            a += ["--live-record-limit", lim.toString("HH:mm:ss")]
        if self.ua.text().strip():
            a += ["--user-agent", self.ua.text().strip()]
        if self.proxy.text().strip():
            a += ["--proxy", self.proxy.text().strip()]
        for h in self.headers.values():
            a += ["--header", h]
        if self.overwrite.isChecked():
            a.append("--overwrite")
        if self.subs.isChecked():
            a.append("--subtitles")
            if self.sub_fmt.currentData() != "tx3g":
                a += ["--subtitle-format", self.sub_fmt.currentData()]
            if self.sub_srt.isChecked():
                a.append("--subtitle-sidecar")
        a += self.extra("dash-capture")
        return [Job("Captura DASH", a, kind="dash-capture", page=self, indeterminate=not secs, stop_label="Forçar parada", force_only=True)]


# ═════════════════════════════ Ferramentas ═════════════════════════════
class FetchToolDialog(QDialog):
    """Aviso de licença + endereço + SHA-256 antes de baixar um programa. Só habilita 'Baixar' com tudo confirmado."""

    def __init__(self, label: str, src: dict, parent=None):
        super().__init__(parent)
        self.src = src
        self.setWindowTitle(f"Baixar {label}")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        t = QLabel(f"<b>{src.get('title') or label}</b>")
        lay.addWidget(t)
        n = QLabel(src.get("notice") or "")
        n.setWordWrap(True)
        lay.addWidget(n)
        if src.get("license"):
            lic = QLabel("Licença: " + src["license"] + (f' — <a href="{src["license_url"]}">texto da licença</a>' if src.get("license_url") else ""))
            lic.setOpenExternalLinks(True)
            lic.setWordWrap(True)
            lay.addWidget(lic)
        form = QFormLayout()
        self.url = QLineEdit(src.get("url", ""))
        self.url.setPlaceholderText(f"automático: última release de {src['github']}" if src.get("github") else "https://…/programa.zip (ou .tar.xz)")
        self.sha = QLineEdit()
        self.sha.setPlaceholderText("automático (publicado pelo GitHub para a release)" if src.get("sha256_auto") else "automático (checksums publicados no site)" if src.get("sha256_url") else "64 dígitos hexadecimais, como publicado pelo autor (recomendado)")
        form.addRow("Endereço", self.url)
        form.addRow("SHA-256", self.sha)
        lay.addLayout(form)
        self.unverified = QCheckBox("Baixar sem conferir o SHA-256 (não recomendado)")
        lay.addWidget(self.unverified)
        self.accept_lic = QCheckBox("Li o aviso de licença acima e aceito os termos")
        lay.addWidget(self.accept_lic)
        self.msg = muted_label("")
        lay.addWidget(self.msg)
        self.box = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.go = self.box.addButton("Baixar", QDialogButtonBox.ButtonRole.AcceptRole)
        self.box.accepted.connect(self.accept)
        self.box.rejected.connect(self.reject)
        lay.addWidget(self.box)
        for w in (self.url, self.sha):
            w.textChanged.connect(self._validate)
        for w in (self.unverified, self.accept_lic):
            w.toggled.connect(self._validate)
        self._validate()

    def _has_hash_source(self) -> bool:
        u = self.url.text().strip()
        return bool(re.fullmatch(r"[0-9a-fA-F]{64}", self.sha.text().strip()) or (self.src.get("sha256_url") and u == self.src.get("url"))
                    or (self.src.get("sha256_auto") and not u))

    def _validate(self):
        u = self.url.text().strip()
        sha = self.sha.text().strip()
        problem = ""
        if not u and self.src.get("github"):
            pass
        elif not (u.startswith("https://") or u.startswith("http://127.0.0.1") or u.startswith("http://localhost")):
            problem = "Informe um endereço https://."
        elif sha and not re.fullmatch(r"[0-9a-fA-F]{64}", sha):
            problem = "O SHA-256 deve ter 64 dígitos hexadecimais."
        elif not self._has_hash_source() and not self.unverified.isChecked():
            problem = "Informe o SHA-256 do arquivo ou marque para baixar sem conferir."
        elif not self.accept_lic.isChecked():
            problem = "Confirme que leu o aviso de licença."
        self.msg.setText(problem)
        self.go.setEnabled(not problem)

    def values(self) -> dict:
        return {"url": self.url.text().strip(), "sha256": self.sha.text().strip().lower(),
                "unverified": self.unverified.isChecked() and not self._has_hash_source()}


class ToolsPage(Page):
    title = "Configurações"
    subtitle = "Definição dos programas externos usados pelo dtv_tools. Programas já instalados podem ser encontrados automaticamente se já estão definidos em PATH."

    NEEDED = {"mp4box": "ts-tv3, mp4-cut, dash-capture, áudio MPEG-H, recodificação",
              "ffmpeg": "áudio MPEG-H, recodificação, quadro/imagem; LCEVC exige o filtro lcevc",
              "mpegh_ui": "análise e renderização do áudio MPEG-H", "mpegh_decoder": "renderização do áudio MPEG-H",
              "ffplay": "reproduzir o trecho na prévia do Corte MP4 (build com VVC e LCEVC); sem ele só os quadros são mostrados"}

    def build(self, lay):
        self.rows: dict = {}
        for key, label in TOOL_ROWS:
            g = CardBox(label)
            gl = QGridLayout()
            g.body.addLayout(gl)
            icon = StatusIcon(20)
            st = QLabel("Verificando…")
            st.setWordWrap(True)
            st.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            fe = FileEdit("open", placeholder="Detectar automaticamente", key="tool_" + key)
            gl.addWidget(icon, 0, 0, Qt.AlignmentFlag.AlignTop)
            gl.addWidget(st, 0, 1)
            dl = QPushButton("Baixar…")
            dl.setToolTip("Baixa o programa, confere o SHA-256 e já define o caminho (os instaladores não vêm junto da release)")
            dl.clicked.connect(lambda _=False, k=key: self.fetch(k))
            fe.add_button(dl)                                         # "Baixar…" alinhado ao "Procurar…", na linha do caminho
            self.action_buttons.append(dl)
            gl.addWidget(fe, 1, 0, 1, 2)
            gl.addWidget(muted_label("Necessário para: " + self.NEEDED[key]), 2, 0, 1, 2)
            gl.setColumnStretch(1, 1)
            lay.addWidget(g)
            self.rows[key] = {"icon": icon, "status": st, "edit": fe}
        # BUILD-REMOVE-START
        gm = CardBox("Módulos Python")
        self.mods = QLabel("—")
        self.mods.setWordWrap(True)
        gm.body.addWidget(self.mods)
        lay.addWidget(gm)
        # BUILD-REMOVE-END
        g, f = self.group("Pastas")
        self.tmpdir = FileEdit("dir", placeholder="Padrão: dentro da pasta de saída", key="tmp")
        self.cache = FileEdit("dir", placeholder="Padrão: <temp do sistema>/dtv_audio_cache", key="cache")
        st = QSettings()
        self.tmpdir.setText(st.value("paths/tmpdir", "", str))
        self.cache.setText(st.value("paths/cache", "", str))
        self.tmpdir.changed.connect(lambda t: QSettings().setValue("paths/tmpdir", t))
        self.cache.changed.connect(lambda t: QSettings().setValue("paths/cache", t))
        f.addRow("Arquivos temporários", self.tmpdir)
        f.addRow("Cache do áudio MPEG-H", self.cache)
        # BUILD-REMOVE-START-3
        f.addRow("Programas embutidos", muted_label(str(bundled_tools_dir())))
        # BUILD-REMOVE-END-3
        lay.addWidget(g)
        self._load_overrides()
        for r in self.rows.values():       # o que está escrito na tela vale já, sem depender de "Salvar"
            r["edit"].changed.connect(lambda _t: self.write_config())
        self.save_btn = self.primary("Salvar e verificar", self.save_and_check)
        self.check_btn = QPushButton("Só verificar")
        self.check_btn.clicked.connect(self.check)
        self.secondary(self.check_btn)

    def _ask_fetch(self, key: str):
        src = ((self.win.core_info or {}).get("tools", {}).get(key) or {}).get("source") or {}
        label = dict(TOOL_ROWS).get(key, key)
        dlg = FetchToolDialog(label, src, self)
        return dlg.values() if dlg.exec() == QDialog.DialogCode.Accepted else None

    def fetch(self, key: str):
        if "fetch-tool" not in (self.win.core_info or {}).get("commands", {}):
            self.show_error("Esta versão do dtv_tools.py não tem o download assistido de programas.")
            return
        v = self._ask_fetch(key)
        if not v:
            return
        args = ["fetch-tool", key, "--accept-license", "--dest", str(config_path().parent / "tools")] + (["--url", v["url"]] if v["url"] else [])
        if v["sha256"]:
            args += ["--sha256", v["sha256"]]
        if v["unverified"]:
            args.append("--allow-unverified")
        self.run([Job(f"Baixando {dict(TOOL_ROWS).get(key, key)}", args, kind="fetch-tool", page=self, meta={"quiet": False})])

    def _fetched(self, res):
        ins = res.get("installed") or {}
        for k, path in (ins.get("found") or {}).items():
            r = self.rows.get(k)
            if r and (k == ins.get("tool") or not r["edit"].text().strip()):
                r["edit"].setText(path)
        self.write_config()
        self._tries = 0
        self._check_soon()

    def _check_soon(self):
        if self.win.runner.busy and self._tries < 30:
            self._tries += 1
            QTimer.singleShot(300, self._check_soon)
            return
        self.check()

    def _load_overrides(self):
        try:
            data = json.loads(config_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        for k, r in self.rows.items():
            r["edit"].setText(str(data.get(k, "")))

    def tool_paths(self) -> dict:
        return {k: r["edit"].text().strip() for k, r in self.rows.items() if r["edit"].text().strip()}

    def write_config(self) -> bool:
        try:
            config_path().write_text(json.dumps(self.tool_paths(), ensure_ascii=False, indent=2), encoding="utf-8")
            return True
        except OSError as e:
            self.show_error(f"Não foi possível salvar a configuração: {e}")
            return False

    def save_and_check(self):
        if self.write_config():
            self.check()

    def check(self):
        self.run([self.job(quiet=False)])

    def job(self, quiet: bool = True) -> Job:
        return Job("Verificando ferramentas", ["doctor"] + self.extra("doctor"), kind="doctor", page=self,
                   meta={"quiet": quiet})

    def handle_error(self, job, msg):
        """A verificação falhou por inteiro (script antigo, processo que não iniciou...): nunca ficar em 'Verificando…'."""
        if job.kind == "fetch-tool":
            self.show_error("Download: " + (msg.strip().splitlines()[0] if msg.strip() else "falhou"))
            return
        if job.kind != "doctor":
            return
        for r in self.rows.values():
            r["icon"].set_state(StatusIcon.ERROR)
            r["status"].setText("Não foi possível verificar: " + msg)

    def handle_result(self, job, res):
        if job.kind == "fetch-tool":
            self._fetched(res)
            return
        c = Colors(self)
        for t in res.get("tools", []):
            r = self.rows.get(t["key"])
            if not r:
                continue
            if t["ok"]:
                r["icon"].set_state(StatusIcon.DONE)
                extra = ""
                if t["key"] == "ffmpeg" and not t.get("caps", {}).get("lcevc_filter"):
                    extra = "\nSem o filtro 'lcevc': a decodificação LCEVC não funciona."
                if t["key"] == "mp4box" and t.get("caps", {}).get("vvc") is False:
                    extra = "\nMP4Box anterior ao GPAC 2.0: provavelmente sem suporte a VVC."
                r["status"].setText(f"{t['path']}  [{t['source']}]\n{t['version']}{extra}")
            else:
                r["icon"].set_state(StatusIcon.ERROR)
                r["status"].setText("Não encontrado" + (" (opcional)" if t.get("optional") else "") + ". Informe o caminho abaixo ou coloque o programa na pasta tools/.")
        mods = res.get("modules", {})
        use = {"requests": "captura DASH", "rich": "opcional: painel no terminal", "numpy": "quadro/imagem", "PIL": "imagens SDR"}
        # BUILD-REMOVE-START-2
        self.mods.setText("    ".join(f"{'✔' if mods.get(m) else '✖'} {m} ({use[m]})" for m in use if m in mods))
        # BUILD-REMOVE-END-2
        self.win.set_tools_status(res)


# ═════════════════════════════ janela principal ═════════════════════════════
# ═════════════════════════════ Acesso via ADB (fora das compilações) ═════════════════════════════
class StepRow(QWidget):
    def __init__(self, n: int, title: str, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 3, 0, 3)
        self.icon = StatusIcon(20)
        lay.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(1)
        head = QHBoxLayout()
        self.title = QLabel(title)
        set_px(self.title, 14)
        self.tag = QLabel("")
        head.addWidget(self.title)
        head.addWidget(self.tag)
        head.addStretch(1)
        col.addLayout(head)
        self.detail = muted_label("")
        self.detail.setWordWrap(True)
        self.detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        col.addWidget(self.detail)
        lay.addLayout(col, 1)
        self.state = StatusIcon.PENDING

    def set(self, state: int, detail: str = "", on_device: bool = False):
        self.state = state
        self.icon.set_state(state)
        self.detail.setText(detail)
        if on_device:
            self.tag.setText("  ← conclua no aparelho")
            pal = self.tag.palette()
            pal.setColor(QPalette.ColorRole.WindowText, Colors(self).warn)
            self.tag.setPalette(pal)
        else:
            self.tag.setText("")


class AdbPage(Page):
    title = "Acesso via ADB"
    subtitle = "Conecta ao aparelho, redireciona as portas e mostra o endereço do streaming para a Captura DASH"
    STEPS = ("ADB disponível", "Aparelho conectado e autorizado", "API do player acessível", "Endereço do streaming", "Porta da mídia redirecionada")

    def build(self, lay):
        self.runner = Runner(self.win.runner.env_extra, self, name="adb")          # processo próprio: não usa o painel de tarefas
        self.running = False
        self.state: dict = {}
        self.history: list = []
        self.runner.adbReported.connect(lambda job, d: self.on_adb(d))
        self.runner.errorReported.connect(lambda job, msg: self.handle_error(job, msg))
        self.runner.resultReady.connect(lambda job, res: None)
        self.runner.jobFinished.connect(lambda job, code, ok: self._finished(ok))
        QApplication.instance().aboutToQuit.connect(lambda: self.runner.stop(force=True))

        # linha de cima: Conexão | Estado da conexão (dois cartões do mesmo tamanho)
        g, f = self.group("Conexão")
        self.device = QLineEdit()
        self.device.setPlaceholderText("IP do aparelho (192.168.0.20 ou 192.168.0.20:5555) ou o serial de um aparelho USB")
        self.device.setClearButtonEnabled(True)
        f.addRow("Aparelho", self.device)
        self.api_port = self.spin(1, 65535, 44642)
        self.api_port.setFixedWidth(120)
        self.out_port = self.spin(0, 65535, 0, special="Igual")
        self.out_port.setFixedWidth(120)
        for label, spin, hint in (("Porta de conexão", self.api_port, "API do player, no aparelho"),
                                  ("Porta de saída", self.out_port, "neste computador (0 = mesma do aparelho)")):
            row = QHBoxLayout()
            row.setSpacing(12)
            row.addWidget(spin)
            hl = QLabel(hint)
            set_px(hl, 12)
            tone(hl, 0.63)
            row.addWidget(hl, 1)
            f.addRow(label, row)
        self.poll = QCheckBox("Acompanhar o endereço (troca de canal ou falha de sinal)")
        self.poll.setChecked(True)
        self.notify = QCheckBox("Avisar com uma notificação quando o endereço mudar")
        self.notify.setChecked(True)
        g.body.addWidget(self.poll)
        g.body.addWidget(self.notify)
        self.conn_card = g

        steps = CardBox("Estado da conexão")
        steps.body.setSpacing(4)
        self.rows = [StepRow(i + 1, t) for i, t in enumerate(self.STEPS)]
        for r in self.rows:
            steps.body.addWidget(r)
        top = QHBoxLayout()
        top.setSpacing(16)
        top.addWidget(g, 1)
        top.addWidget(steps, 1)
        lay.addLayout(top)

        # o endereço é o resultado da página: cartão com a borda e o fundo na cor de destaque
        ga = CardBox("Endereço do streaming")
        ga.set_accent(True)
        self.dev_url = QLineEdit()
        self.dev_url.setReadOnly(True)
        self.dev_url.setPlaceholderText("Ainda não descoberto")
        self.loc_url = QLineEdit()
        self.loc_url.setReadOnly(True)
        self.loc_url.setPlaceholderText("Disponível depois do redirecionamento")
        fa = ga.form()
        fa.addRow("No aparelho", self.dev_url)
        row = QHBoxLayout()
        row.setSpacing(12)
        row.addWidget(self.loc_url, 1)
        self.copy_inline = QPushButton("Copiar")
        row.addWidget(self.copy_inline)
        fa.addRow("Neste computador", row)
        self.player_info = muted_label("")
        self.player_info.setWordWrap(True)
        self.hist = muted_label("")
        self.hist.setWordWrap(True)
        ga.body.addWidget(self.player_info)
        ga.body.addWidget(self.hist)
        lay.addWidget(ga)

        self.ports_card = CardBox("Outras portas abertas no aparelho (varredura)")
        self.ports_lb = muted_label("")
        self.ports_lb.setWordWrap(True)
        self.ports_lb.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.ports_card.body.addWidget(self.ports_lb)
        self.ports_card.setVisible(False)
        lay.addWidget(self.ports_card)

        self.adv = Collapsible("Avançado: portas, intervalo e varredura")
        f2 = QFormLayout()
        self.player_id = QLineEdit("1")
        self.player_id.setFixedWidth(120)
        self.interval = self.spin(1, 300, 5, suffix=" s")
        self.interval.setFixedWidth(120)
        self.adb_path = FileEdit("open", placeholder="Detectar automaticamente (PATH, SDK Android ou ./platform-tools)", key="adb_bin")
        self.scan = QCheckBox("Listar e testar as outras portas abertas do aparelho (pode acionar serviços desconhecidos)")
        self.keep = QCheckBox("Manter os redirecionamentos ao parar")
        f2.addRow("Player", self.player_id)
        f2.addRow("Verificar a cada", self.interval)
        f2.addRow("Programa adb", self.adb_path)
        self.adv.content.addLayout(f2)
        self.adv.content.addWidget(self.scan)
        self.adv.content.addWidget(self.keep)
        lay.addWidget(self.adv)
        for w in (self.player_id, self.interval, self.adb_path.edit):
            (w.textChanged if isinstance(w, QLineEdit) else w.valueChanged).connect(lambda *_: self._adv_summary())
        self._adv_summary()
        self.remember("adb", {"device": self.device, "adb_path": self.adb_path.edit, "poll": self.poll, "notify": self.notify, "api_port": self.api_port,
                              "out_port": self.out_port, "player_id": self.player_id, "interval": self.interval, "scan": self.scan, "keep": self.keep})

        # barra de comandos: parado → "Iniciar"; acompanhando → Parar · Copiar endereço local · Capturar este DASH →
        self.capture_btn = AccentButton("Capturar este DASH →")
        self.capture_btn.setToolTip("Abre a Captura DASH com o endereço local já preenchido")
        self.copy_btn = QPushButton("Copiar endereço local")
        self.start_btn = self.primary("Iniciar", self.toggle)
        self.bar.set_primary(self.capture_btn)
        self.secondary(self.copy_btn)
        self.capture_btn.setVisible(False)
        self.copy_btn.setVisible(False)
        self.stop_btn.clicked.disconnect()
        self.stop_btn.clicked.connect(self.toggle)
        self.copy_btn.clicked.connect(self.copy_local)
        self.copy_inline.clicked.connect(self.copy_local)
        self.capture_btn.clicked.connect(self.to_capture)
        self._reset()

    def _adv_summary(self):
        adb = "adb automático" if not self.adb_path.text().strip() else "adb escolhido"
        self.adv.set_summary(f"Player {self.player_id.text().strip() or '1'} · a cada {self.interval.value()} s · {adb}")

    # a página tem processo próprio: o estado "ocupado" do painel principal não a bloqueia
    def set_busy(self, busy: bool):
        pass

    def set_running(self, on: bool, label: str = ""):
        pass                                  # o botão Parar desta página é só do acompanhamento do ADB

    def update_buttons(self):
        pass

    def _reset(self):
        for r in self.rows:
            r.set(StatusIcon.PENDING, "")
        self.rows[0].set(StatusIcon.PENDING, "Informe o aparelho e clique em Iniciar.")
        self.capture_btn.setEnabled(False)
        self.copy_btn.setEnabled(False)
        self.copy_inline.setEnabled(False)
        self.set_hint("Informe o aparelho e clique em Iniciar.")

    def toggle(self):
        if self.running:
            self._user_stop = True
            self.stop_btn.setEnabled(False)
            self.runner.stop(False)
            return
        dev = self.device.text().strip()
        if not dev:
            self.show_error("Informe o IP do aparelho (ou o serial, se for USB).")
            return
        if not re.fullmatch(r"[\w.:\-]+", dev):
            self.show_error("O aparelho deve ser um IP, IP:porta ou serial, sem espaços.")
            return
        self._user_stop = False
        self._clear()
        self.rows[0].set(StatusIcon.RUNNING, "Procurando o adb…")
        a = ["adb-access", dev, "--api-port", str(self.api_port.value()), "--player-id", self.player_id.text().strip() or "1",
             "--interval", str(self.interval.value())]
        if self.out_port.value():
            a += ["--local-port", str(self.out_port.value())]
        if self.poll.isChecked():
            a.append("--watch")
        if self.adb_path.text().strip():
            a += ["--adb", self.adb_path.text().strip()]
        if self.scan.isChecked():
            a.append("--scan-ports")
        if self.keep.isChecked():
            a.append("--keep-forwards")
        a += self.extra("adb-access")
        if self.runner.start([Job("Acesso via ADB", a, kind="adb-access", page=self, meta={"quiet": True})]):
            self._set_running(True)
        else:
            self.show_error("O acompanhamento anterior ainda está encerrando. Tente de novo em instantes.")

    def _set_running(self, on: bool):
        self.running = on
        self.start_btn.setVisible(not on)
        self.capture_btn.setVisible(on)
        self.copy_btn.setVisible(on)
        self.stop_btn.setVisible(on)
        self.stop_btn.setText("Parar")
        self.stop_btn.setEnabled(True)
        self.start_btn.setEnabled(True)
        self.conn_card.setEnabled(not on)
        if on:
            self._hint_running()

    def _hint_running(self):
        loc = self.state.get("local_url", "")
        if loc:
            self.set_hint(f"Acompanhando a cada {self.interval.value()} s · porta {self.state.get('local_port') or self.state.get('media_port')} redirecionada")
        else:
            self.set_hint("Aguardando o endereço: coloque um canal para tocar no aparelho.", warn=True)

    def _clear(self):
        """Volta o painel ao estado inicial: passos, endereços, histórico, varredura e mensagem."""
        self.show_error("")
        self.state, self.history = {}, []
        for w in (self.hist, self.player_info, self.ports_lb):
            w.setText("")
        self.dev_url.clear()
        self.loc_url.clear()
        self.ports_card.setVisible(False)
        self._reset()

    def _finished(self, ok: bool):
        self._set_running(False)
        if getattr(self, "_user_stop", False):
            self._user_stop = False
            self._clear()
            return
        for r in self.rows:
            if r.state == StatusIcon.RUNNING and not r.tag.text():
                r.set(StatusIcon.PENDING, r.detail.text())

    def handle_error(self, job, msg):
        self.show_error(msg)
        bad = next((r for r in self.rows if r.state != StatusIcon.DONE), self.rows[-1])
        bad.set(StatusIcon.ERROR, msg)

    # ── eventos do núcleo ──
    def on_adb(self, d: dict):
        self.state = d
        R, S = self.rows, StatusIcon
        R[0].set(S.DONE, "adb encontrado")
        st, act = d.get("device_state", ""), d.get("action", "")
        if st != "device":
            R[1].set(S.RUNNING, act or f"Aguardando o aparelho (estado: {st or 'desconhecido'})…", on_device=bool(act))
            for r in R[2:]:
                r.set(S.PENDING, "")
            return
        R[1].set(S.DONE, d.get("serial", ""))
        if not d.get("api_ok"):
            R[2].set(S.ERROR, d.get("error") or "A API do player não respondeu.")
            R[3].set(S.PENDING, "")
            R[4].set(S.PENDING, "")
            return
        p = d.get("player") or {}
        R[2].set(S.DONE, f"127.0.0.1:{self.api_port.value()} → player {self.player_id.text().strip() or '1'}")
        info = []
        for k, lb in (("state", "estado"), ("currTime", "tempo"), ("duration", "duração")):
            if p.get(k) not in (None, ""):
                info.append(f"{lb}: {p[k]}")
        self.player_info.setText("Player — " + "; ".join(info) if info else "")
        media = d.get("media", "")
        self.dev_url.setText(media)
        if not media:
            R[3].set(S.RUNNING, "O player está sem mídia. Coloque um canal para tocar.", on_device=True)
            R[4].set(S.PENDING, "")
            self.loc_url.clear()
        else:
            R[3].set(S.DONE, media)
            local = d.get("local_url", "")
            self.loc_url.setText(local)
            man = d.get("manifest", "")
            if not local:
                R[4].set(S.ERROR, d.get("error") or "Não foi possível redirecionar a porta.")
            elif man.startswith("falhou"):
                R[4].set(S.ERROR, f"{local} — o manifesto não respondeu ({man[8:]})")
            else:
                R[4].set(S.DONE, f"{local}" + (f" — manifesto {man}" if man else ""))
        self.capture_btn.setEnabled(bool(d.get("local_url")))
        self.copy_btn.setEnabled(bool(d.get("local_url")))
        self.copy_inline.setEnabled(bool(d.get("local_url")))
        if self.running:
            self._hint_running()
        local = d.get("local_url", "")
        if local and (not self.history or self.history[-1][1] != local):
            self.history.append((time.strftime("%H:%M:%S"), local))
            self.hist.setText("Endereços desta sessão:\n" + "\n".join(f"{t}  {u}" for t, u in self.history[-6:][::-1]))
            if d.get("changed"):
                self.show_error("")
                if self.notify.isChecked():
                    self.win.notifier.notify("Endereço do streaming mudou", f"Novo endereço local: {local}", "info")
                    QApplication.alert(self.win)
        if d.get("ports"):
            self.ports_card.setVisible(True)
            self.ports_lb.setText("\n".join(self._fmt_port(x) for x in d["ports"]))

    @staticmethod
    def _fmt_port(x: dict) -> str:
        pr = x.get("probe") or {}
        if pr.get("http"):
            what = f"HTTP {pr['http'].get('status')} {pr['http'].get('content_type', '')}".strip()
        elif pr.get("banner"):
            what = "TCP: " + pr["banner"].strip().replace("\n", " ")[:80]
        else:
            what = pr.get("error") or "sem resposta"
        return f"{x.get('port')}  —  {what}"

    def copy_local(self):
        u = self.state.get("local_url", "")
        if u:
            QGuiApplication.clipboard().setText(u)
            self.set_hint("Endereço copiado.")

    def to_capture(self):
        u = self.state.get("local_url", "")
        if not u:
            return
        self.win.pages["dash"].url.setText(u)
        self.win.nav.setCurrentRow(self.win.nav.row(self.win._nav_icons["dash"]))


class NavDelegate(QStyledItemDelegate):
    """Item de navegação nativo (o destaque do item atual é do estilo); altura de 40 px (seções: 32 px), texto de 14 px e, no item atual,
    a barrinha de 3 × 16 px na cor de destaque, como no mockup. O ponto de estado (Configurações) vem do papel DOT_ROLE."""
    DOT_ROLE = Qt.ItemDataRole.UserRole + 7

    def sizeHint(self, opt, idx):
        sh = super().sizeHint(opt, idx)
        sh.setHeight(max(sh.height(), 40 if idx.flags() & Qt.ItemFlag.ItemIsSelectable else 32))
        return sh

    def paint(self, p, opt, idx):
        super().paint(p, opt, idx)
        if not (idx.flags() & Qt.ItemFlag.ItemIsSelectable):
            return
        if opt.state & QStyle.StateFlag.State_Selected:
            p.save()
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(accent_of(QApplication.palette()))
            r = opt.rect
            p.drawRoundedRect(QRectF(r.left() + 2, r.center().y() - 8 + 0.5, 3, 16), 1.5, 1.5)
            p.restore()
        dot = idx.data(self.DOT_ROLE)
        if dot:
            p.save()
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(dot))
            r = opt.rect
            p.drawEllipse(QRectF(r.right() - 22, r.center().y() - 4, 8, 8))
            p.restore()


class _UpdateSink:
    """O Runner entrega resultado e erro à 'página' do Job: aqui, a janela principal."""

    def __init__(self, win):
        self.win = win

    def handle_result(self, job, res):
        if res.get("update"):
            self.win.update_result(res["update"])

    def handle_error(self, job, msg):
        self.win.update_error(msg)

    def show_error(self, msg):
        pass


def _udp_local_ip() -> str:
    """Endereço da interface que sairia para a rede (nada é enviado)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
        sk.connect(("192.0.2.1", 9))
        return sk.getsockname()[0]


class RecPage(Page):
    title = "DTV+ Recording Server"
    nav_title = "DTV+ Recording Server"                       # nome curto no menu lateral
    subtitle = "Agenda e grava o DTV+ numa página web local (só neste computador); garante o adb e o redirecionamento da porta do player"
    STEPS = ("ADB disponível", "Aparelho conectado e autorizado", "Porta do player redirecionada", "API do player acessível", "Servidor", "Serviço do Windows")
    IS_WIN = os.name == "nt"

    def build(self, lay):
        self.ctl = RecController(self)
        self.ctl.reported.connect(self.on_status)
        self.ctl.exited.connect(self.on_exit)
        QApplication.instance().aboutToQuit.connect(lambda: self.ctl.shutdown_blocking(30))
        self.server_up = False
        self.cfg: dict = {}
        self._t_check = 0.0
        self._t_svc = 0.0
        self._starting = False

        g, f = self.group("Configuração")
        self.device = QLineEdit()
        self.device.setPlaceholderText("IP do aparelho (192.168.0.20 ou 192.168.0.20:5555) ou o serial de um aparelho USB")
        self.device.setClearButtonEnabled(True)
        f.addRow("Aparelho", self.device)
        self.adb_path = FileEdit("open", placeholder="Selecione caso não seja detectado automaticamente", key="adb_bin")
        f.addRow("Programa adb", self.adb_path)
        self.save_dir = FileEdit("dir", placeholder="Vídeos\\DTV", key="rec_out")
        f.addRow("Pasta das gravações", self.save_dir)
        self.port = self.spin(1, 65535, 8999)
        self.port.setFixedWidth(120)
        row = QHBoxLayout()
        row.setSpacing(12)
        row.addWidget(self.port)
        hl = QLabel("a página abre em 127.0.0.1 (só nesta máquina)")
        set_px(hl, 12)
        tone(hl, 0.63)
        row.addWidget(hl, 1)
        f.addRow("Porta da página", row)
        self.media_port = self.spin(0, 65535, 9000, special="Igual")
        self.media_port.setFixedWidth(120)
        row = QHBoxLayout()
        row.setSpacing(12)
        row.addWidget(self.media_port)
        ml = QLabel("porta fixa p/ MPD (0 = mesma do aparelho)")
        set_px(ml, 12)
        tone(ml, 0.63)
        ml.setWordWrap(True)
        row.addWidget(ml, 1)
        f.addRow("Porta do MPD", row)
        self.lan = QCheckBox("Permitir acesso pela rede local (com uso de usuário e senha)")
        f.addRow("Rede local", self.lan)
        self.lan_user = QLineEdit()
        self.lan_user.setPlaceholderText("Usuário")
        self.lan_pass = QLineEdit()
        self.lan_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.lan_pass.setPlaceholderText("Senha (mínimo 6 caracteres)")
        lrow = QHBoxLayout()
        lrow.setSpacing(12)
        lrow.addWidget(self.lan_user, 1)
        lrow.addWidget(self.lan_pass, 1)
        f.addRow("Acesso na rede", lrow)
        self.lan_hint = QLabel("")
        self.lan_hint.setWordWrap(True)
        set_px(self.lan_hint, 12)
        tone(self.lan_hint, 0.63)
        f.addRow("", self.lan_hint)
        for w in (self.lan_user, self.lan_pass):
            self.lan.toggled.connect(w.setEnabled)
        self.lan.toggled.connect(lambda _on: self.refresh_lan_hint())
        self.port.valueChanged.connect(lambda _v: self.refresh_lan_hint())
        self.lan_user.setEnabled(False)
        self.lan_pass.setEnabled(False)
        self.winsw = FileEdit("open", filters="WinSW (*.exe)", placeholder="Opcional: já é baixado sozinho ao instalar o serviço", key="winsw_bin")
        f.addRow("WinSW", self.winsw)
        save = QPushButton("Salvar configuração")
        save.clicked.connect(lambda: self.save_cfg())
        g.body.addWidget(save, 0, Qt.AlignmentFlag.AlignLeft)

        steps = CardBox("Estado")
        steps.body.setSpacing(4)
        self.rows = [StepRow(i + 1, t) for i, t in enumerate(self.STEPS)]
        for r in self.rows:
            steps.body.addWidget(r)
        top = QHBoxLayout()
        top.setSpacing(16)
        top.addWidget(g, 1)
        top.addWidget(steps, 1)
        lay.addLayout(top)

        dev = CardBox("Aparelho")
        self.open_on_start = QCheckBox("Abrir o app DTV+ na TV quando o servidor iniciar")
        self.open_on_start.setChecked(True)
        self.open_on_start.toggled.connect(lambda on: self.ctl.run_cli(["config", "set", f"open_app_on_start={'true' if on else 'false'}"], lambda c, o, e: None))
        dev.body.addWidget(self.open_on_start)
        drow = QHBoxLayout()
        self.btn_open_app = QPushButton("Abrir app DTV+ agora")
        self.btn_open_app.setToolTip("Acorda a TV e traz o app DTV+ para a frente (adb shell am start)")
        self.btn_open_app.clicked.connect(lambda: self.tv_action("open-app", "Abrindo o app DTV+ na TV…", "App DTV+ aberto."))
        self.btn_reboot = QPushButton("Reiniciar aparelho…")
        self.btn_reboot.setToolTip("adb reboot. Não é feito durante uma gravação.")
        self.btn_reboot.clicked.connect(self.reboot_tv)
        drow.addWidget(self.btn_open_app)
        drow.addWidget(self.btn_reboot)
        drow.addStretch(1)
        dev.body.addLayout(drow)
        lay.addWidget(dev)

        svc = CardBox("Serviço do Windows (WinSW)")
        lb = muted_label("Roda o servidor sempre que o Windows inicia, na conta local do sistema. "
                         "Ao instalar, o Windows pede a permissão de administrador. O WinSW é necessário e é baixado automaticamente." if self.IS_WIN else "O serviço do Windows só existe no Windows. No Linux, rode `python -m dtv_rec serve` pelo systemd.")
        lb.setWordWrap(True)
        svc.body.addWidget(lb)
        brow = QHBoxLayout()
        self.svc_btns = {}
        for key, text in (("fetch", "Baixar WinSW"), ("install", "Instalar serviço"), ("start", "Iniciar"), ("stop", "Parar"), ("update", "Atualizar serviço"), ("uninstall", "Remover")):
            b = QPushButton(text)
            b.setEnabled(self.IS_WIN)
            b.clicked.connect(lambda _=False, k=key: self.service(k))
            brow.addWidget(b)
            self.svc_btns[key] = b
        brow.addStretch(1)
        svc.body.addLayout(brow)
        self.svc_hint = muted_label("")
        self.svc_hint.setWordWrap(True)
        self.svc_hint.hide()
        svc.body.addWidget(self.svc_hint)
        lay.addWidget(svc)

        self.srv_btn = self.primary("Iniciar servidor", self.toggle_server, default=False)
        self.open_btn = QPushButton("Abrir a página")
        self.open_btn.clicked.connect(self.open_page)
        self.secondary(self.open_btn)
        self.timer = QTimer(self, interval=2000)
        self.timer.timeout.connect(self.tick)
        self.load_cfg()

    # ── configuração (o arquivo é do dtv_rec; a GUI só lê e grava por `config show/set`) ──
    def load_cfg(self):
        def done(code, out, err):
            try:
                self.cfg = json.loads(out)
            except ValueError:
                self.msg.setText("Não consegui ler a configuração do servidor: " + (err.strip()[:160] or f"código {code}"))
                return
            c = self.cfg
            self.device.setText(c.get("device") or QSettings().value("adb/device", "", str))        # sugere o aparelho da página Acesso via ADB
            self.adb_path.setText(c.get("adb") or "")
            self.save_dir.setText(c.get("save_dir") or "")
            self.port.setValue(int(c.get("port", 8999)))
            self.media_port.setValue(int(c.get("media_port", 9000)))
            self.open_on_start.blockSignals(True)
            self.open_on_start.setChecked(bool(c.get("open_app_on_start", True)))
            self.open_on_start.blockSignals(False)
            self.winsw.setText(c.get("winsw") or "")
            self.lan.setChecked(bool(c.get("lan", False)))
            self.lan_user.setText(c.get("lan_user") or "")
            self.lan_pass.clear()
            self.lan_pass.setPlaceholderText("Senha já definida (deixe em branco para manter)" if c.get("lan_password_set") else "Senha (mínimo 6 caracteres)")
            self.refresh_lan_hint()
            self.ctl.port = self.port.value()
        self.ctl.run_cli(["config", "show"], done)

    def refresh_lan_hint(self):
        if not self.lan.isChecked():
            self.lan_hint.setText("Desligado: só esta máquina acessa a página.")
            return
        ip = "<ip desta máquina>"
        for probe in (_udp_local_ip, lambda: socket.gethostbyname(socket.gethostname())):
            try:
                cand = probe()
            except OSError:
                continue
            if cand and not cand.startswith("127."):
                ip = cand
                break
        self.lan_hint.setText(f"Acesse pelo endereço http://{ip}:{self.port.value()} (reinicie o servidor/serviço após configuração)")

    def save_cfg(self, then=None):
        pairs = [f"device={self.device.text().strip()}", f"adb={self.adb_path.text()}", f"save_dir={self.save_dir.text()}", f"port={self.port.value()}", f"media_port={self.media_port.value()}",
                 f"winsw={self.winsw.text()}", f"lan_user={self.lan_user.text().strip()}"]
        new_pw = self.lan_pass.text()
        if self.lan.isChecked():
            if not self.lan_user.text().strip():
                self.msg.setText("Rede local: informe o usuário.")
                return
            if not new_pw and not self.cfg.get("lan_password_set"):
                self.msg.setText("Rede local: informe a senha.")
                return
            if new_pw and len(new_pw) < 6:
                self.msg.setText("Rede local: a senha precisa de pelo menos 6 caracteres.")
                return
        pairs.append(f"lan={'true' if self.lan.isChecked() else 'false'}")
        lan_changed = bool(self.lan.isChecked() != bool(self.cfg.get("lan", False)) or (self.lan.isChecked() and (new_pw or self.lan_user.text().strip() != (self.cfg.get("lan_user") or ""))))

        def done(code, out, err):
            if code != 0:
                self.msg.setText("Configuração não salva: " + (err.strip()[:200] or f"código {code}"))
                return
            if new_pw:
                def pw_done(c2, o2, e2):
                    if c2 != 0:
                        self.msg.setText("Senha da rede local não salva: " + (e2.strip()[:200] or f"código {c2}"))
                        return
                    self.lan_pass.clear()
                    self.cfg["lan_password_set"] = True
                    finish()
                return self.ctl.run_cli(["config", "set", "lan_password=-"], pw_done, stdin_text=new_pw)
            finish()

        def finish():
            self.cfg["lan"] = self.lan.isChecked()
            self.cfg["lan_user"] = self.lan_user.text().strip()
            self.ctl.port = self.port.value()
            restart = self.server_up and (self.cfg.get("port") != self.port.value() or lan_changed)
            self.msg.setText("Configuração salva." + (" Reinicie o servidor (ou o serviço) para aplicar." if restart else ""))
            self.cfg["port"] = self.port.value()
            self._t_check = 0.0
            if then:
                then()
        self.ctl.run_cli(["config", "set"] + pairs, done)

    # ── servidor ──
    def toggle_server(self):
        if self.ctl.running():
            self.msg.setText("Parando e empacotando as gravações em andamento…")
            self.ctl.stop()
        elif self.server_up:
            self.msg.setText("Já há um servidor rodando nessa porta (serviço ou outra janela).")
        else:
            self._starting = True
            self.save_cfg(then=self._start_now)

    def _start_now(self):
        self.ctl.start()
        self.msg.setText(f"Servidor iniciado em http://127.0.0.1:{self.ctl.port}")
        self.tick()

    def on_exit(self, code):
        self._starting = False
        self.msg.setText("Servidor parado." if code == 0 else f"O servidor terminou com erro (código {code}). Veja a porta e a configuração.")
        self.tick()

    def open_page(self):
        QDesktopServices.openUrl(QUrl(f"http://127.0.0.1:{self.ctl.port}/"))

    # ── estado ──
    def showEvent(self, e):
        super().showEvent(e)
        self.timer.start()
        self.tick()

    def hideEvent(self, e):
        super().hideEvent(e)
        self.timer.stop()

    def tick(self):
        self.ctl.poll()
        now = time.time()
        if self.IS_WIN and now - self._t_svc > 10:
            self._t_svc = now
            self.ctl.run_cli(["service", "info"], self.on_service_status)

    def on_status(self, st):
        self.server_up = st is not None
        mine = self.ctl.running()
        self.srv_btn.setText("Parar servidor" if mine else "Iniciar servidor")
        self.srv_btn.setEnabled(mine or not self.server_up)
        self.open_btn.setEnabled(self.server_up)
        if st is not None:
            n = len(st.get("runs", []))
            who = "iniciado por esta janela" if mine else "rodando fora desta janela (serviço ou outro processo)"
            self.rows[4].set(StatusIcon.DONE, f"Rodando em http://127.0.0.1:{st.get('port', self.ctl.port)} · {who}" + (f" · {n} gravação(ões) ativa(s)" if n else ""))
            self.apply_link(st.get("link") or {})
        else:
            self.rows[4].set(StatusIcon.PENDING, "Parado")
            now = time.time()
            if now - self._t_check > 15:                  # sem servidor, a GUI mesma garante o adb e o forward (com servidor, é o vigia dele)
                self._t_check = now
                self.ctl.run_cli(["check", "--json"], self.on_check)

    def on_check(self, code, out, err):
        try:
            self.apply_link(json.loads(out))
        except ValueError:
            self.rows[0].set(StatusIcon.ERROR, err.strip()[:160] or "Não consegui verificar o adb.")

    def apply_link(self, l: dict):
        R, D, E, P = self.rows, StatusIcon.DONE, StatusIcon.ERROR, StatusIcon.PENDING
        R[0].set(D if l.get("adb") else E, "" if l.get("adb") else "adb não encontrado: instale o platform-tools ou informe o programa")
        dev = l.get("device") or ""
        if not dev:
            R[1].set(E, "Informe o aparelho na configuração")
        else:
            R[1].set(D if l.get("connected") else E, dev if l.get("connected") else (l.get("message") or "Não conectado"))
        port = l.get("api_port", 44642)
        R[2].set(D if l.get("forward") else (E if l.get("connected") else P), f"tcp:{port}" if l.get("forward") else "")
        R[3].set(D if l.get("api") else (E if l.get("forward") else P), "" if l.get("api") else (l.get("message") or "Abra o app DTV+ na TV (o servidor abre sozinho ao gravar)"))

    def on_service_status(self, code, out, err):
        try:
            info = json.loads(out)
            s = info.get("state", "")
        except ValueError:                                  # saída antiga (só o nome do estado)
            info, s = {}, (out or "").strip()
        txt = {"absent": ("Não instalado", StatusIcon.PENDING), "running": ("Em execução", StatusIcon.DONE), "stopped": ("Instalado, parado", StatusIcon.SKIPPED),
               "starting": ("Iniciando…", StatusIcon.RUNNING), "stopping": ("Parando…", StatusIcon.RUNNING)}.get(s, (s or "Desconhecido", StatusIcon.PENDING))
        self.rows[5].set(txt[1], txt[0])
        for k, b in self.svc_btns.items():
            b.setEnabled(self.IS_WIN and {"fetch": True, "install": s == "absent", "uninstall": s != "absent" and s != "", "start": s in ("stopped", "other"),
                                          "stop": s in ("running", "starting", "other"), "update": s not in ("absent", "")}[k])
        reasons = info.get("reasons") or []
        self.svc_hint.setVisible(bool(reasons))
        if reasons:
            self.svc_hint.setText("O serviço está desatualizado em relação a este programa. Clique em “Atualizar serviço” para que seja atualizado (não executar durante agendamentos em execução).")

    def tv_action(self, action, doing, done_msg):
        self.msg.setText(doing)

        def done(code, out, err):
            self.msg.setText(done_msg if code == 0 else f"Não deu certo: {(err or out).strip()[:240]}")
        self.ctl.tv_action(action, done)

    def reboot_tv(self):
        if QMessageBox.question(self, "Reiniciar aparelho", "Enviar adb reboot para a TV agora? Ela fica indisponível por alguns minutos.") != QMessageBox.StandardButton.Yes:
            return
        self.tv_action("reboot", "Enviando adb reboot…", "Comando enviado. A TV reinicia e o servidor reconecta sozinho.")

    def ask_credentials(self):
        """Conta e senha do Windows com que o serviço vai rodar. O WinSW não tem janela própria para isso."""
        d = QDialog(self)
        d.setWindowTitle("Conta do serviço")
        form = QFormLayout(d)
        note = QLabel("O serviço roda com a sua conta local do Windows (a chave do adb e as pastas de gravação são suas).\n"
                      "A senha vai direto ao instalador e não é gravada em arquivo.")
        note.setWordWrap(True)
        form.addRow(note)
        user = QLineEdit(f".\\{os.environ.get('USERNAME', '')}")          # só conta local: não se edita
        user.setReadOnly(True)
        pwd = QLineEdit()
        pwd.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("Conta", user)
        form.addRow("Senha", pwd)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(d.accept)
        bb.rejected.connect(d.reject)
        form.addRow(bb)
        pwd.setFocus()
        if d.exec() != QDialog.DialogCode.Accepted:
            return None
        if not pwd.text():
            QMessageBox.warning(self, "Conta do serviço", "Informe a senha da conta.")
            return None
        return user.text().strip(), pwd.text()

    def service(self, action):
        def done(code, out, err):
            text = (out + "\n" + err).strip()
            self.msg.setText(f"Serviço: {action} concluído." if code == 0 else f"Serviço: {action} falhou. {text[-240:]}")
            self._t_svc = 0.0
            self.tick()
        if action == "fetch":
            self.msg.setText("Baixando o WinSW…")
            return self.ctl.run_cli(["service", "fetch"], done)
        if action == "install":
            self.msg.setText("Instalando o serviço… confirme a janela de permissão do Windows.")
            return self.save_cfg(then=lambda: self.ctl.run_cli(["service", "install"], done))
        if action == "update":
            self.msg.setText("Atualizando o serviço… (para, aplica a versão nova e inicia; o que está gravando é empacotado) confirme a janela de permissão, se aparecer.")
            return self.ctl.run_cli(["service", "update"], done)
        self.msg.setText(f"Serviço: {action}… confirme a janela de permissão do Windows, se aparecer.")
        self.ctl.run_cli(["service", action], done)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME}")
        self.settings = QSettings()
        env = {"DTV_TOOLS_DIR": str(bundled_tools_dir()), "DTV_TOOLS_CONFIG": str(config_path())}
        self.runner = Runner(env, self)
        self.bg_runner = Runner(env, self, name="bg")
        self.up_runner = Runner(env, self, name="upd")
        self.pv_runner = Runner(env, self, name="prev")          # quadros da prévia do corte
        self.pl_runner = Runner(env, self, name="play")          # ffplay (bloqueia até a janela do player fechar)
        self._q_jobs = []
        self.notifier = Notifier(self)
        self.notifier.clicked.connect(self._bring_to_front)
        self.panel = TaskPanel()
        self._last_err = ""
        self._tools_res: dict | None = None
        self.core_version = ""
        self.core_protocol = 0
        self.core_info = self._describe_core()

        self.stack = QStackedWidget()
        self.pages: dict = {}
        self.nav = QListWidget()
        self.nav.setFrameShape(QFrame.Shape.NoFrame)
        self.nav.viewport().setAutoFillBackground(False)     # o menu usa o mesmo fundo da janela (e, com Mica, o do sistema)
        self.nav.setSpacing(1)
        self.nav.setItemDelegate(NavDelegate(self.nav))
        set_px(self.nav, 14)
        self.nav_bottom = QListWidget()                 # “Configurações” fica fixa no pé do menu
        self.nav_bottom.setFrameShape(QFrame.Shape.NoFrame)
        self.nav_bottom.viewport().setAutoFillBackground(False)
        self.nav_bottom.setSpacing(1)
        self.nav_bottom.setItemDelegate(NavDelegate(self.nav_bottom))
        set_px(self.nav_bottom, 14)
        self.nav_bottom.setFixedHeight(52)
        self._nav_page: dict = {}
        self._nav_bottom_page: dict = {}

        def section(text):
            it = QListWidgetItem(text)
            it.setFlags(Qt.ItemFlag.NoItemFlags)
            ff = it.font()
            ff.setPixelSize(12)                        # cabeçalho de seção: 12 px seminegrito, cinza
            ff.setWeight(QFont.Weight.DemiBold)
            it.setFont(ff)
            it.setForeground(mix(self.palette().color(QPalette.ColorRole.WindowText), self.palette().color(QPalette.ColorRole.Window), 0.55))
            self.nav.addItem(it)

        self.nav.setIconSize(QSize(18, 18))
        self._nav_icons: dict = {}

        def add(key, cls):
            page = cls(self)
            self.pages[key] = page
            idx = self.stack.addWidget(page)
            it = QListWidgetItem(getattr(cls, "nav_title", cls.title))
            lst, table = (self.nav_bottom, self._nav_bottom_page) if key == "tools" else (self.nav, self._nav_page)
            lst.addItem(it)
            self._nav_icons[key] = it
            table[lst.row(it)] = idx

        section("Origem")
        add("adb", AdbPage)
        add("dash", DashPage)
        add("recover", RecoverPage)
        section("Servidor")
        add("rec", RecPage)
        section("Edição")
        add("frame", FramePage)
        add("cut", CutPage)
        add("ts", TsPage)
        add("transcode", TranscodePage)
        section("Áudio")
        add("audio", AudioPage)
        add("tools", ToolsPage)
        self._paint_nav_icons()
        QGuiApplication.styleHints().colorSchemeChanged.connect(lambda *_: QTimer.singleShot(0, self._theme_changed))
        self.stack.currentChanged.connect(lambda *_: QTimer.singleShot(0, self._place_drawer))
        self.nav.currentRowChanged.connect(self._nav_main_changed)
        self.nav_bottom.currentRowChanged.connect(self._nav_bottom_changed)

        self.banner = QFrame()
        self.banner.setFrameShape(QFrame.Shape.StyledPanel)
        bl = QHBoxLayout(self.banner)
        bl.setContentsMargins(12, 6, 12, 6)
        self.banner_lb = QLabel()
        self.banner_lb.setWordWrap(True)
        bl.addWidget(self.banner_lb, 1)
        bb = QPushButton("Configurar…")
        bb.clicked.connect(lambda: self.nav_to("tools"))
        bl.addWidget(bb)
        self.banner.setVisible(False)

        center = ContentFrame()
        rl = QVBoxLayout(center)
        rl.setContentsMargins(1, 1, 0, 0)
        rl.setSpacing(0)
        rl.addWidget(self.banner)
        rl.addWidget(self.stack, 1)
        self.center = center
        side = QWidget()                              # menu lateral de 240 px
        side.setFixedWidth(240)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(4, 8, 4, 8)
        sl.setSpacing(0)
        sl.addWidget(self.nav, 1)
        sl.addWidget(self.nav_bottom)
        central = QWidget()
        cl = QHBoxLayout(central)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        cl.addWidget(side)
        cl.addWidget(center, 1)
        # Atividade: gaveta à direita, recolhida; abre sobre o conteúdo quando um processo roda
        self.panel.setParent(center)
        self.panel.hide()
        self._drawer_open = False
        self._drawer_anim = QPropertyAnimation(self.panel, b"pos", self)
        self._drawer_anim.setDuration(160)
        self._drawer_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._drawer_anim.finished.connect(self._drawer_done)
        self.panel.closeRequested.connect(lambda: self.set_activity(False))
        center.installEventFilter(self)
        self.central = central
        self.setCentralWidget(central)
        self._mica = mica_supported() and self.settings.value("ui/mica", True, bool)
        if self._mica:
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.central.setAutoFillBackground(not self._mica)
        self.setMinimumSize(1240, 640)
        self._menus()
        self._connect()
        self.resize(1360, 860)
        st = self.settings
        if st.value("ui/geometry"):
            self.restoreGeometry(st.value("ui/geometry"))
        self.nav.setCurrentRow(next(r for r in self._nav_page))
        QTimer.singleShot(0, self.startup_check)

    # ── menu lateral ──
    def _nav_main_changed(self, r):
        if r in self._nav_page:
            self.stack.setCurrentIndex(self._nav_page[r])
            self.nav_bottom.blockSignals(True)
            self.nav_bottom.clearSelection()
            self.nav_bottom.setCurrentRow(-1)
            self.nav_bottom.blockSignals(False)

    def _nav_bottom_changed(self, r):
        if r in self._nav_bottom_page:
            self.stack.setCurrentIndex(self._nav_bottom_page[r])
            self.nav.blockSignals(True)
            self.nav.clearSelection()
            self.nav.setCurrentRow(-1)
            self.nav.blockSignals(False)

    # ── gaveta de Atividade ──
    def eventFilter(self, o, e):
        if o is getattr(self, "center", None) and e.type() == e.Type.Resize:
            self._place_drawer()
        return super().eventFilter(o, e)

    def _drawer_rect(self):
        pg = self.stack.currentWidget()
        bar = pg.bar.height() if pg is not None and hasattr(pg, "bar") else 0
        return self.center.width() - self.panel.width(), max(self.center.height() - bar, 200)      # a gaveta termina acima da barra de comandos (Parar/principal ficam à vista)

    def _place_drawer(self):
        if self._drawer_anim.state() == QPropertyAnimation.State.Running:
            return
        x, h = self._drawer_rect()
        self.panel.setFixedHeight(h)
        self.panel.move(x if self._drawer_open else self.center.width(), 0)

    def set_activity(self, on: bool, animate: bool = True):
        if on == self._drawer_open and (self.panel.isVisible() == on):
            return
        self._drawer_open = on
        x, h = self._drawer_rect()
        self.panel.setFixedHeight(h)
        self._drawer_anim.stop()
        if on:
            self.panel.move(self.center.width(), 0)
            self.panel.show()
            self.panel.raise_()
        a, b = self.panel.pos().x(), (x if on else self.center.width())
        if animate and self.isVisible():
            self._drawer_anim.setStartValue(self.panel.pos())
            self._drawer_anim.setEndValue(type(self.panel.pos())(b, 0))
            self._drawer_anim.start()
        else:
            self.panel.move(b, 0)
            self._drawer_done()

    def _drawer_done(self):
        if not self._drawer_open:
            self.panel.hide()
        for pg in self.pages.values():
            pg.bar.activity.setText("Ocultar atividade" if self._drawer_open else "Atividade")

    def toggle_activity(self):
        self.set_activity(not self._drawer_open)

    def _show_activity_buttons(self, on: bool = True):
        for pg in self.pages.values():
            pg.bar.activity.setVisible(on)

    # ── menus / tema ──
    def _menus(self):
        mb = self.menuBar()
        m = mb.addMenu("&Arquivo")
        q = QAction("Sair", self)
        q.setMenuRole(QAction.MenuRole.QuitRole)
        q.setShortcut("Ctrl+Q")
        q.triggered.connect(self.close)
        m.addAction(q)
        v = mb.addMenu("E&xibir")
        nt = v.addMenu("Notificações")
        self.notify_act = QAction("Notificar quando as tarefas terminarem", self, checkable=True)
        self.notify_act.setChecked(self.settings.value("notify/enabled", True, bool))
        self.notify_act.toggled.connect(lambda on: self.settings.setValue("notify/enabled", on))
        self.notify_bg_act = QAction("Somente quando a janela não estiver em foco", self, checkable=True)
        self.notify_bg_act.setChecked(self.settings.value("notify/only_background", True, bool))
        self.notify_bg_act.toggled.connect(lambda on: self.settings.setValue("notify/only_background", on))
        test = QAction("Realizar teste de notificação", self)
        test.triggered.connect(self.notify_test)
        for a in (self.notify_act, self.notify_bg_act):
            nt.addAction(a)
        nt.addSeparator()
        sub = v.addMenu("Tema")
        grp = QActionGroup(self)
        cur = self.settings.value("ui/theme", "system", str)
        for text, key in (("Seguir o sistema", "system"), ("Claro", "light"), ("Escuro", "dark")):
            a = QAction(text, self, checkable=True)
            a.setChecked(key == cur)
            a.triggered.connect(lambda _=False, k=key: self.set_theme(k))
            grp.addAction(a)
            sub.addAction(a)
        self.set_theme(cur, save=False)
        v.addSeparator()
        nt.addAction(test)
        if mica_supported():
            v.addSeparator()
            self.mica_act = QAction("Fundo translúcido (nativo Windows)", self, checkable=True)
            self.mica_act.setChecked(self._mica)
            self.mica_act.triggered.connect(self.set_mica)
            v.addAction(self.mica_act)
        h = mb.addMenu("&Ajuda")
        updates = h.addMenu("&Atualizações")
        u = QAction("Verificar atualizações…", self)
        u.triggered.connect(lambda: self.check_update(manual=True))
        updates.addAction(u)
        self.update_auto_act = QAction("Verificar atualizações ao iniciar", self, checkable=True)
        self.update_auto_act.setChecked(self.settings.value("update/auto", True, bool))
        self.update_auto_act.toggled.connect(lambda on: self.settings.setValue("update/auto", on))
        updates.addAction(self.update_auto_act)
        lg = h.addMenu("&Registro de logs")
        a = QAction("Salvar relatório de diagnóstico…", self)
        a.triggered.connect(self.save_diagnostics)
        lg.addAction(a)
        a = QAction("Abrir a pasta de registros", self)
        a.triggered.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(logs.logs_dir()))))
        lg.addAction(a)
        h.addSeparator()
        c = QAction("Verificar ferramentas", self)
        c.triggered.connect(lambda: (self.nav_to("tools"), self.pages["tools"].check()))
        h.addAction(c)
        h.addSeparator()
        a = QAction("Sobre o " + APP_NAME, self)
        a.setMenuRole(QAction.MenuRole.AboutRole)
        a.triggered.connect(self.about)
        h.addAction(a)

    def save_diagnostics(self):
        """Zip com o registro desta sessão e das anteriores + ambiente, com os caminhos do usuário ocultados, para anexar a um relato de erro."""
        start = str(Path(self.settings.value("dirs/diag", str(Path.home()), str)) / f"dtv_diagnostico_{datetime.now():%Y%m%d_%H%M%S}.zip")
        dest, _ = QFileDialog.getSaveFileName(self, "Salvar relatório de diagnóstico", start, "Zip (*.zip)")
        if not dest:
            return
        self.settings.setValue("dirs/diag", str(Path(dest).parent))
        extra = {"Ferramentas (dtv_tools.json)": self._tools_summary()}
        try:
            logs.diagnostic_zip(Path(dest), APP_NAME, APP_VERSION, extra)
        except OSError as e:
            QMessageBox.warning(self, "Relatório de diagnóstico", f"Não consegui salvar: {e}")
            return
        QMessageBox.information(self, "Relatório de diagnóstico", f"Relatório salvo em:\n{dest}\n\nOs caminhos da sua pasta de usuário foram ocultados. Anexe o arquivo ao relatar o problema.")

    def _tools_summary(self) -> str:
        try:
            tp = self.pages["tools"]
            return "\n".join(f"{k}: {tp.rows[k]['edit'].text() or '(automático)'} · {tp.rows[k]['status'].text()}" for k in tp.rows)
        except Exception:
            return "indisponível"

    def set_theme(self, key: str, save: bool = True):
        hints = QGuiApplication.styleHints()
        if hasattr(hints, "setColorScheme"):
            hints.setColorScheme({"system": Qt.ColorScheme.Unknown, "light": Qt.ColorScheme.Light, "dark": Qt.ColorScheme.Dark}[key])
        if save:
            self.settings.setValue("ui/theme", key)

    def _theme_changed(self, again: bool = True):
        self._paint_nav_icons()
        if self.isVisible():
            self._apply_backdrop()
            for w in self.findChildren(QWidget):      # com widgets transparentes o cache de pintura não se invalida sozinho
                w.update()
            self.update()
        if again:
            QTimer.singleShot(250, lambda: self._theme_changed(False))     # o DWM aplica o novo backdrop um instante depois

    def _paint_nav_icons(self):
        pal = QApplication.palette()          # a paleta do app já é a do tema novo; a do menu pode ainda não ser
        R = QPalette.ColorRole
        st = QApplication.style()
        base = st.baseStyle() if hasattr(st, "baseStyle") and st.baseStyle() is not None else st
        # No estilo windows11 a seleção é um fundo neutro: o ícone selecionado usa a cor de destaque do sistema.
        # Nos outros estilos a seleção é preenchida com essa cor, então o ícone usa a cor do texto selecionado.
        sel = accent_of(pal) if base.name().lower().startswith("windows11") else pal.color(R.HighlightedText)
        for key, it in self._nav_icons.items():
            it.setIcon(svg_icon(Path(__file__).resolve().parent / "icons" / f"{key}.svg", pal.color(R.Text), sel))

    def _is_dark(self) -> bool:
        return QApplication.palette().color(QPalette.ColorRole.Window).lightness() < 128

    def _apply_backdrop(self):
        if mica_supported():
            apply_backdrop(self, self._mica, self._is_dark())

    def set_mica(self, on: bool):
        self.settings.setValue("ui/mica", bool(on))
        self._mica = bool(on)
        self.hide()                                   # o atributo de janela translúcida só vale com a janela recriada
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, self._mica)
        self.central.setAutoFillBackground(not self._mica)
        self.show()
        self._apply_backdrop()

    def showEvent(self, e):
        super().showEvent(e)
        self._apply_backdrop()

    def changeEvent(self, e):
        if e.type() == e.Type.PaletteChange and hasattr(self, "_nav_icons"):
            QTimer.singleShot(0, self._theme_changed)     # tema claro/escuro: ícones e título seguem o tema (depois que a paleta assentou)
        super().changeEvent(e)

    def about(self):
        QMessageBox.about(self, "Sobre", f"<b>{APP_NAME}</b> {self.core_version or '?'}<br>Conjunto de ferramentas direcionadas ao novo padrão de TV digital do Brasil, o DTV+ ou TV 3.0.<br><br>Criado por @limaalef • <a href='https://bsky.app/profile/limaalef.com'>Bluesky</a> • <a href='https://github.com/limaalef'>Github</a><br><br>"
                                         f"Qt {__import__('PySide6').__version__} · Python {sys.version.split()[0]}")

    def nav_to(self, key: str):
        idx = self.stack.indexOf(self.pages[key])
        row = next((r for r, i in self._nav_page.items() if i == idx), None)
        if row is not None:
            self.nav.setCurrentRow(row)
        else:
            self.nav_bottom.setCurrentRow(next(r for r, i in self._nav_bottom_page.items() if i == idx))

    # ── execução ──
    def _describe_core(self) -> dict | None:
        """`describe` do script (comandos, opções, ferramentas): lido uma vez, em modo síncrono (~0,2 s)."""
        # O resultado só muda com o arquivo do script: fica em cache e a abertura não paga um processo (no executável único,
        # cada processo extrai o pacote de novo).
        fp = core_fingerprint()
        cache = config_path().with_name("describe_cache.json")
        if fp:
            try:
                c = json.loads(cache.read_text(encoding="utf-8"))
                if c.get("fp") == fp and isinstance(c.get("describe"), dict):
                    return c["describe"]
            except (OSError, ValueError):
                pass
        from PySide6.QtCore import QProcess as _QP
        prog, prefix = program_and_prefix()
        p = _QP()
        p.setProcessEnvironment(self.runner.process_env())
        hide_console(p)
        p.start(prog, prefix + ["describe"])
        if not p.waitForFinished(8000):
            p.kill()
            return None
        try:
            data = json.loads(bytes(p.readAllStandardOutput()).decode("utf-8", "replace"))
        except ValueError:
            return None
        if fp and isinstance(data, dict):
            try:
                tmp = cache.with_suffix(".tmp")
                tmp.write_text(json.dumps({"fp": fp, "describe": data}, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, cache)
            except OSError:
                pass
        return data

    def extra_args(self, cmd: str) -> list:
        a = []
        # Programas escolhidos na tela Ferramentas vão como opção explícita (a de maior prioridade no script) para os comandos
        # que a aceitam; o `describe` do script diz quais são a opção de cada programa e quais comandos a têm.
        spec = (self.core_info or {})
        flags = {f for c in [spec.get("commands", {}).get(cmd, {})] for o in c.get("options", []) for f in o["flags"]}
        for key, path in self.pages["tools"].tool_paths().items():
            flag = (spec.get("tools", {}).get(key) or {}).get("flag")
            if flag and flag in flags:
                a += [flag, path]
        tmp, cache = self.pages["tools"].tmpdir.text(), self.pages["tools"].cache.text()
        if cmd in TMPDIR_CMDS and tmp:
            a += ["--tmpdir", tmp]
        if cmd in CACHE_CMDS and cache:
            a += ["--cache-dir", cache]
        return a

    def run(self, jobs: list):
        if self.runner.busy:
            return
        self.runner.start(jobs)

    def _connect(self):
        r, p = self.runner, self.panel
        r.queueStarted.connect(self._queue_started)
        r.jobStarted.connect(p.begin_job)
        r.jobStarted.connect(self._job_started)
        r.stepChanged.connect(lambda job, i, s, d: p.set_step(i, s, d))
        r.began.connect(lambda job, steps: p.set_plan(steps))
        r.progressChanged.connect(lambda job, pct, d, stage, frac: p.set_progress(pct, d, stage, frac))
        r.resultReady.connect(self._result)
        r.errorReported.connect(self._error)
        r.logLine.connect(self._log)
        r.tracksReported.connect(lambda job, d: getattr(job.page, "handle_tracks", lambda *_: None)(job, d))
        r.liveReported.connect(lambda job, d: getattr(job.page, "handle_live", lambda *_: None)(job, d))
        r.jobFinished.connect(self._job_finished)
        r.queueFinished.connect(self._queue_finished)
        p.stopRequested.connect(r.stop)
        self.bg_runner.resultReady.connect(lambda job, res: job.page.handle_result(job, res))
        self.bg_runner.errorReported.connect(lambda job, msg: job.page.handle_error(job, msg))
        self.up_runner.resultReady.connect(lambda job, res: job.page.handle_result(job, res))
        self.up_runner.errorReported.connect(lambda job, msg: job.page.handle_error(job, msg))
        for rn in (self.pv_runner, self.pl_runner):
            rn.resultReady.connect(lambda job, res: job.page.handle_result(job, res))
            rn.errorReported.connect(lambda job, msg: job.page.handle_error(job, msg))
        self.pv_runner.jobFinished.connect(lambda *_: self.pages["cut"].pv_finished())
        self.pl_runner.jobFinished.connect(lambda *_: self.pages["cut"].pl_finished())

    def _job_started(self, index, total, job):
        if self._quiet(job):
            return
        self._show_activity_buttons(True)
        self.set_activity(True)
        for pg in self.pages.values():
            pg.set_running(pg is job.page, job.stop_label)

    def _quiet(self, job) -> bool:
        return bool(job.meta.get("quiet"))

    def _queue_started(self, n):
        self._last_err = ""
        self._q_jobs = []
        self.panel.begin_queue(n)
        for pg in self.pages.values():
            pg.set_busy(True)

    def _result(self, job, res):
        if not self._quiet(job):
            self.panel.result.add_result(res)
        if job.page is not None:
            job.page.handle_result(job, res)

    def _error(self, job, msg):
        self._last_err = msg
        if not self.runner._stopped and logs.current_path():
            self.panel.append_log(f"Registro desta sessão: {logs.current_path()} (Ajuda ▸ Registros ▸ Salvar relatório de diagnóstico)")
        self.panel.append_log(("" if self.runner._stopped else "ERRO: ") + msg)
        if job.page is not None and not self.runner._stopped:
            job.page.handle_error(job, msg)
            job.page.show_error(msg)

    def _log(self, job, line):
        self.panel.append_log(line)
        if job.page is not None:
            job.page.handle_log(job, line)

    def _job_finished(self, job, code, ok):
        if job.page is not None and hasattr(job.page, "handle_finished"):
            job.page.handle_finished(job, code, ok)
        self._q_jobs.append({"title": job.title, "ok": ok, "quiet": self._quiet(job), "err": "" if ok or code == 130 else self._last_err})
        self.panel.end_job(job, code, ok)
        if not ok and code == 130:
            self.panel.result.set_banner(StatusIcon.SKIPPED, "Interrompido pelo usuário.")
        elif not ok:
            self.panel.result.set_banner(StatusIcon.ERROR, "Falhou: " + (self._last_err or f"código de saída {code}"))
        elif not self._quiet(job):
            self.panel.result.set_banner(StatusIcon.DONE, "Concluído com sucesso.")

    def _queue_finished(self, all_ok, stopped):
        self.panel.end_queue(all_ok, stopped)
        for pg in self.pages.values():
            pg.set_busy(False)
            pg.set_running(False)
        job = self.runner.current_job()
        quiet = job is not None and self._quiet(job)
        if (not quiet) or not all_ok:
            self.panel.tabs.setCurrentIndex(1)

        if not self.isActiveWindow():
            QApplication.alert(self)
        self._notify_done(all_ok, stopped)

    # ── aviso nativo do sistema ──
    def _notify_done(self, all_ok: bool, stopped: bool):
        if not self.settings.value("notify/enabled", True, bool):
            return
        if self.settings.value("notify/only_background", True, bool) and self.isActiveWindow():
            return
        msg = summarize(getattr(self, "_q_jobs", []), all_ok, stopped)
        if msg:
            self.notifier.notify(*msg)

    def _bring_to_front(self):
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def notify_test(self):
        if not self.notifier.notify("Aviso de teste", "É assim que você será avisado quando as tarefas terminarem.", "info"):
            QMessageBox.information(self, "Aviso ao terminar", "Este sistema não oferece notificações para o programa "
                                    "(sem área de notificação ou sem o serviço de notificações do desktop).")

    # ── ferramentas ──
    def startup_check(self):
        tp = self.pages["tools"]
        self.bg_runner.start([tp.job(quiet=True)])
        if self.settings.value("update/auto", True, bool) and update_due(self.settings.value("update/last", 0.0, float)):
            self.check_update(manual=False)

    # ── atualizações ──
    def check_update(self, manual: bool):
        """Pergunta ao script se há versão nova. Automática: silenciosa (sem internet, erro, já atualizado)."""
        if self.up_runner.busy:
            return
        self._update_manual = manual
        self.up_runner.start([Job("Verificando atualizações", ["check-update"], kind="check-update", page=_UpdateSink(self), meta={"quiet": True})])

    def update_result(self, info: dict):
        manual = getattr(self, "_update_manual", False)
        self.settings.setValue("update/last", time.time())
        if not update_worth(info, self.settings.value("update/skip", "", str), manual):
            return
        self._update_box = build_update_dialog(self, info, lambda v: self.settings.setValue("update/skip", v))
        self._update_box.open()

    def update_error(self, msg: str):
        if getattr(self, "_update_manual", False):
            QMessageBox.warning(self, "Atualizações", msg)

    def set_tools_status(self, res: dict):
        self._tools_res = res
        for pg in self.pages.values():
            if hasattr(pg, "on_tools"):
                pg.on_tools(res)
        self.core_version, self.core_protocol = res.get("version", ""), int(res.get("protocol", 0) or 0)
        missing = [t["name"] for t in res.get("tools", []) if not t["ok"] and not t.get("optional")]
        if self.core_protocol != PROTOCOL:
            c = Colors(self)
            pal = self.banner.palette()
            pal.setColor(QPalette.ColorRole.Window, mix(c.err, c.window, 0.22))
            self.banner.setPalette(pal)
            self.banner.setAutoFillBackground(True)
            self.banner_lb.setText(f"O dtv_tools.py tem o protocolo {self.core_protocol or '?'}, mas esta interface fala o protocolo {PROTOCOL}. "
                                   "Atualize os dois para a mesma versão.")
            self.banner.setVisible(True)
            return
        if missing:
            c = Colors(self)
            pal = self.banner.palette()
            pal.setColor(QPalette.ColorRole.Window, mix(c.warn, c.window, 0.22))
            self.banner.setPalette(pal)
            self.banner.setAutoFillBackground(True)
            self.banner_lb.setText("Programas não encontrados: " + ", ".join(missing) + ". Algumas funções ficam indisponíveis até você configurá-los.")
        self.banner.setVisible(bool(missing))

    def closeEvent(self, e):
        if self.runner.busy:
            ans = QMessageBox.question(self, "Processo em andamento", "Há um processo em andamento. Parar e sair?")
            if ans != QMessageBox.StandardButton.Yes:
                e.ignore()
                return
            self.runner.stop(force=True)
        self.bg_runner.stop(force=True)
        self.pv_runner.stop(force=True)
        self.pl_runner.stop(force=True)
        self.pages["frame"].fp_runner.stop(force=True)
        self.settings.setValue("ui/geometry", self.saveGeometry())
        super().closeEvent(e)


def make_app(argv) -> QApplication:
    QApplication.setOrganizationName("DTV")
    QApplication.setApplicationName(APP_NAME)
    QApplication.setApplicationVersion(APP_VERSION)
    app = QApplication(argv)
    apply_fluent(app)
    try:  # textos padrão do Qt (botões de diálogos, menus de edição) no idioma do sistema
        from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
        tr = QTranslator(app)
        if tr.load(QLocale.system(), "qtbase", "_", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
            app.installTranslator(tr)
            app._qt_translator = tr
    except Exception:
        pass
    app._wheel_guard = WheelGuard(app)
    app.installEventFilter(app._wheel_guard)
    icon = Path(__file__).resolve().parent / "packaging" / "icon.png"
    if icon.is_file():
        app.setWindowIcon(QIcon(str(icon)))
    return app


def main() -> int:
    app = make_app(sys.argv)
    logs.start(APP_NAME, APP_VERSION)
    app.aboutToQuit.connect(logs.stop)
    win = MainWindow()
    win.show()
    if "--selftest" in sys.argv:
        QTimer.singleShot(1500, win.close)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
