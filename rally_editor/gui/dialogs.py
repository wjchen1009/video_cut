"""新專案流程的視窗：標定（在畫面上點球桌四角）、新專案選項、分析進度。"""

import os

from PIL import Image
from PySide6.QtCore import QPointF, QRectF, QSettings, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (QButtonGroup, QDialog, QDoubleSpinBox, QFileDialog, QHBoxLayout, QLabel, QMessageBox,
                               QPlainTextEdit, QProgressBar, QPushButton, QRadioButton, QSlider, QTextEdit,
                               QVBoxLayout, QWidget)

from rally_editor.calibration import Box, create_calibration, extract_frame, order_corners
from rally_editor.gui.timeline import fmt

STEPS = [("table", "① 球桌四個角（必填）：在桌面四個角各點一下，順序不拘"),
         ("umpire", "② 裁判（選填）：拖曳框出主桌裁判的上半身"),
         ("scoreboard", "③ 計分板（選填）：拖曳框出主桌計分板"),
         ("zone1", "④ 選手區域 1（選填，鏡頭很低時用）：沿著一端選手活動範圍點出多邊形"),
         ("zone2", "⑤ 選手區域 2（選填）：另一端選手活動範圍")]
STEP_COLORS = {"table": QColor(0, 220, 0), "umpire": QColor(0, 200, 255), "scoreboard": QColor(255, 0, 255),
               "zone1": QColor(255, 150, 0), "zone2": QColor(255, 210, 0)}


def pil_to_qimage(img: Image.Image) -> QImage:
    img = img.convert("RGB")
    return QImage(img.tobytes(), img.width, img.height, img.width * 3, QImage.Format_RGB888).copy()


class CalibCanvas(QWidget):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(960, 540)
        self.image = QImage()
        self.step = "table"
        self.data = {"table": [], "umpire": None, "scoreboard": None, "zone1": [], "zone2": []}
        self._drag_start = None

    def _rect(self):
        if self.image.isNull():
            return QRectF(0, 0, 1, 1)
        s = self.image.size().scaled(self.size(), Qt.KeepAspectRatio)
        return QRectF((self.width() - s.width()) / 2, (self.height() - s.height()) / 2, s.width(), s.height())

    def to_image(self, pos):
        r = self._rect()
        return ((pos.x() - r.x()) / r.width() * self.image.width(), (pos.y() - r.y()) / r.height() * self.image.height())

    def to_widget(self, x, y):
        r = self._rect()
        return QPointF(r.x() + x / self.image.width() * r.width(), r.y() + y / self.image.height() * r.height())

    def mousePressEvent(self, e):
        if self.image.isNull():
            return
        x, y = self.to_image(e.position())
        if e.button() == Qt.RightButton:          # 右鍵：刪掉最後一點／這個框
            if self.step in ("table", "zone1", "zone2") and self.data[self.step]:
                self.data[self.step].pop()
            elif self.step in ("umpire", "scoreboard"):
                self.data[self.step] = None
        elif self.step in ("table", "zone1", "zone2"):
            if self.step != "table" or len(self.data["table"]) < 4:
                self.data[self.step].append((x, y))
        else:
            self._drag_start = (x, y)
        self.changed.emit()
        self.update()

    def mouseMoveEvent(self, e):
        if self._drag_start and self.step in ("umpire", "scoreboard"):
            x0, y0 = self._drag_start
            x1, y1 = self.to_image(e.position())
            self.data[self.step] = (min(x0, x1), min(y0, y1), abs(x1 - x0), abs(y1 - y0))
            self.update()

    def mouseReleaseEvent(self, _):
        if self._drag_start:
            self._drag_start = None
            b = self.data.get(self.step)
            if b and (b[2] < 5 or b[3] < 5):
                self.data[self.step] = None
            self.changed.emit()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), Qt.black)
        if self.image.isNull():
            return
        p.drawImage(self._rect(), self.image)
        p.setFont(QFont("", 10, QFont.Bold))
        table = self.data["table"]
        pts = order_corners(table) if len(table) == 4 else table
        if pts:
            poly = QPolygonF([self.to_widget(*q) for q in pts])
            c = QColor(STEP_COLORS["table"])
            if len(pts) == 4:
                fill = QColor(c)
                fill.setAlpha(50)
                p.setBrush(fill)
                p.setPen(QPen(c, 2))
                p.drawPolygon(poly)
            p.setBrush(c)
            for q in pts:
                p.drawEllipse(self.to_widget(*q), 5, 5)
        p.setBrush(Qt.NoBrush)
        for key in ("umpire", "scoreboard"):
            b = self.data[key]
            if b:
                p.setPen(QPen(STEP_COLORS[key], 2))
                tl = self.to_widget(b[0], b[1])
                br = self.to_widget(b[0] + b[2], b[1] + b[3])
                p.drawRect(QRectF(tl, br))
                p.drawText(tl + QPointF(2, -4), "裁判" if key == "umpire" else "計分板")
        for key in ("zone1", "zone2"):
            z = self.data[key]
            if z:
                p.setPen(QPen(STEP_COLORS[key], 2, Qt.DashLine))
                poly = QPolygonF([self.to_widget(*q) for q in z])
                p.drawPolygon(poly) if len(z) >= 3 else p.drawPolyline(poly)
                p.drawText(self.to_widget(*z[0]) + QPointF(4, -4), "選手區域 " + key[-1])


class CalibrationDialog(QDialog):
    """在影片畫面上標定。存檔後 self.saved_path 是標定檔路徑。"""

    def __init__(self, video: str, duration: float, parent=None):
        super().__init__(parent)
        self.setWindowTitle("標定球桌")
        self.resize(1280, 860)
        self.video, self.duration = video, duration
        self.saved_path = None
        self.frame_time = min(5.0, duration / 2)
        self.pil_image = None

        self.canvas = CalibCanvas()
        self.canvas.changed.connect(self._update_state)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, int(duration * 10))
        self.slider.setValue(int(self.frame_time * 10))
        self.slider.sliderReleased.connect(lambda: self._load_frame(self.slider.value() / 10))
        self.time_label = QLabel()
        self.hint = QLabel()
        self.hint.setStyleSheet("font-size: 15px; font-weight: bold;")
        self.state = QLabel()

        steps = QHBoxLayout()
        self.step_group = QButtonGroup(self)
        for i, (key, text) in enumerate(STEPS):
            b = QRadioButton(text.split("：")[0])
            b.setChecked(i == 0)
            b.toggled.connect(lambda on, k=key: on and self._set_step(k))
            self.step_group.addButton(b)
            steps.addWidget(b)

        clear = QPushButton("清除這一步")
        clear.clicked.connect(self._clear_step)
        self.save_button = QPushButton("存檔")
        self.save_button.clicked.connect(self._save)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)

        time_row = QHBoxLayout()
        time_row.addWidget(QLabel("換一個畫面（選球桌沒被擋住的時間）："))
        time_row.addWidget(self.slider, 1)
        time_row.addWidget(self.time_label)
        buttons = QHBoxLayout()
        buttons.addWidget(self.state, 1)
        for b in (clear, self.save_button, cancel):
            buttons.addWidget(b)
        layout = QVBoxLayout(self)
        layout.addLayout(steps)
        layout.addWidget(self.hint)
        layout.addWidget(self.canvas, 1)
        layout.addLayout(time_row)
        layout.addLayout(buttons)
        self._set_step("table")
        self._load_frame(self.frame_time)

    def _load_frame(self, t):
        self.frame_time = t
        self.pil_image = extract_frame(self.video, t)
        self.canvas.image = pil_to_qimage(self.pil_image)
        self.time_label.setText(fmt(t))
        self.canvas.update()

    def _set_step(self, key):
        self.canvas.step = key
        self.hint.setText(dict(STEPS)[key] + "　（右鍵：刪掉最後一點）")

    def _clear_step(self):
        k = self.canvas.step
        self.canvas.data[k] = [] if k in ("table", "zone1", "zone2") else None
        self.canvas.update()
        self._update_state()

    def _update_state(self):
        d = self.canvas.data
        n = len(d["table"])
        zones_ok = (not d["zone1"] and not d["zone2"]) or (len(d["zone1"]) >= 3 and len(d["zone2"]) >= 3)
        self.state.setText(f"球桌 {n}/4 角　裁判 {'✔' if d['umpire'] else '—'}　計分板 {'✔' if d['scoreboard'] else '—'}　"
                           f"選手區域 {'✔' if d['zone1'] and d['zone2'] else '—'}"
                           + ("" if zones_ok else "　（選手區域要兩個都畫，每個至少 3 點）"))
        self.save_button.setEnabled(n == 4 and zones_ok)

    def _save(self):
        default = os.path.splitext(self.video)[0] + "_標定.json"
        path, _ = QFileDialog.getSaveFileName(self, "儲存標定檔（同一個場地角度可以重複使用）", default, "標定檔 (*.json)")
        if not path:
            return
        d = self.canvas.data
        try:
            create_calibration(self.video, path, self.frame_time, d["table"],
                               Box(*d["umpire"]) if d["umpire"] else None,
                               Box(*d["scoreboard"]) if d["scoreboard"] else None,
                               [d["zone1"], d["zone2"]] if d["zone1"] and d["zone2"] else None,
                               image=self.pil_image)
        except ValueError as e:
            QMessageBox.warning(self, "標定有問題", str(e))
            return
        self.saved_path = path
        self.accept()


class NewProjectDialog(QDialog):
    """開啟影片後：選標定、單打／雙打、自動分析或自己標。"""

    def __init__(self, video: str, info, parent=None):
        super().__init__(parent)
        self.setWindowTitle("新專案")
        self.video, self.info = video, info
        self.calibration = None
        self.mode = None   # "analyze" / "manual"

        title = QLabel(f"<b>{os.path.basename(video)}</b>　{fmt(info.duration)}　"
                       f"{info.display_size[0]}×{info.display_size[1]}　{'有聲音' if info.has_audio else '無聲音'}")
        self.singles = QRadioButton("單打（2 人）")
        self.doubles = QRadioButton("雙打（4 人）")
        self.singles.setChecked(True)
        self.cal_label = QLabel("尚未選擇標定（自動分析需要）")
        new_cal = QPushButton("新建標定（在畫面上點球桌）…")
        new_cal.clicked.connect(self._new_calibration)
        old_cal = QPushButton("使用既有標定檔…")
        old_cal.clicked.connect(self._pick_calibration)
        self.analyze_button = QPushButton("開始自動分析")
        self.analyze_button.setEnabled(False)
        self.analyze_button.clicked.connect(lambda: self._finish("analyze"))
        manual = QPushButton("不分析，自己標")
        manual.clicked.connect(lambda: self._finish("manual"))
        import_ai = QPushButton("匯入 AI 時間清單…（建議）")
        import_ai.setToolTip("把 Gemini 等 AI 判斷的時間清單貼上，直接開始微調（不需要標定）")
        import_ai.clicked.connect(lambda: self._finish("import"))

        layout = QVBoxLayout(self)
        layout.addWidget(title)
        row = QHBoxLayout()
        row.addWidget(QLabel("比賽："))
        row.addWidget(self.singles)
        row.addWidget(self.doubles)
        row.addStretch(1)
        layout.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(new_cal)
        row.addWidget(old_cal)
        layout.addLayout(row)
        layout.addWidget(self.cal_label)
        note = QLabel("已經有 AI 判斷的時間清單 → 按左下「匯入 AI 時間清單」。\n"
                      "要讓程式自己分析 → 選單打／雙打、建立標定，再按「開始自動分析」"
                      "（大約需要影片長度的 1～2 倍時間；中途關掉，下次會從中斷處繼續）。")
        note.setWordWrap(True)
        layout.addWidget(note)
        row = QHBoxLayout()
        row.addWidget(import_ai)
        row.addWidget(manual)
        row.addStretch(1)
        row.addWidget(self.analyze_button)
        layout.addLayout(row)

    @property
    def max_players(self):
        return 2 if self.singles.isChecked() else 4

    def _set_calibration(self, path):
        self.calibration = path
        self.cal_label.setText("標定檔：" + os.path.basename(path))
        self.analyze_button.setEnabled(True)

    def _new_calibration(self):
        dlg = CalibrationDialog(self.video, self.info.duration, self)
        if dlg.exec() and dlg.saved_path:
            self._set_calibration(dlg.saved_path)

    def _pick_calibration(self):
        path, _ = QFileDialog.getOpenFileName(self, "選擇標定檔", os.path.dirname(self.video), "標定檔 (*.json)")
        if path:
            self._set_calibration(path)

    def _finish(self, mode):
        self.mode = mode
        self.accept()


class AnalysisDialog(QDialog):
    """分析進度（分析在背景執行，由主視窗啟動）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("自動分析中")
        self.resize(560, 300)
        self.stage = QLabel("準備中…")
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.log = QTextEdit()
        self.log.setReadOnly(True)
        note = QLabel("可以關閉程式，下次再分析同一支影片會從中斷處繼續（姿勢分析結果有快取）。")
        note.setWordWrap(True)
        layout = QVBoxLayout(self)
        for w in (self.stage, self.bar, self.log, note):
            layout.addWidget(w)

    def set_progress(self, stage, fraction):
        self.stage.setText(stage)
        self.bar.setValue(int(fraction * 1000))

    def add_log(self, text):
        self.log.append(text)


class ImportListDialog(QDialog):
    """貼上其他 AI 判斷的時間清單（CSV），檢查後建立專案。"""

    def __init__(self, video: str, duration: float, parent=None):
        super().__init__(parent)
        from rally_editor.importer import FIELDS
        self.setWindowTitle("匯入 AI 時間清單")
        self.resize(820, 620)
        self.video, self.duration = video, duration
        self.project = None
        self.mode = "import"
        info = QLabel(f"影片：<b>{os.path.basename(video)}</b>（{fmt(duration)}）<br>"
                      "把 AI 的回覆整段貼在下面（多餘的說明文字會自動忽略），按「檢查」。<br>"
                      f"格式：<code>{','.join(FIELDS)}</code>")
        info.setWordWrap(True)
        self.text = QPlainTextEdit()
        self.text.setPlaceholderText(",".join(FIELDS) + "\n"
                                     "1,rally,0:04.8,0:08.3,0:09.8,1,1-0,near,high,\n"
                                     "2,let,0:14.0,0:16.0,,1,1-0,unknown,medium,")
        settings = QSettings("rally_editor", "TableTennisEditor")
        try:
            lead = float(settings.value("import/lead", 1.0))
        except (TypeError, ValueError):
            lead = 1.0
        self.lead = QDoubleSpinBox()
        self.lead.setRange(0.0, 5.0)
        self.lead.setSingleStep(0.5)
        self.lead.setDecimals(1)
        self.lead.setSuffix(" 秒")
        self.lead.setValue(lead)
        self.lead.setToolTip("每一分從「拋球前幾秒」開始。AI 的時間大約有 ±1 秒誤差，"
                             "常常沒拍到拋球就調大一點（例如 1.5 或 2）。會記住你上次的設定。")
        self.lead.valueChanged.connect(self._lead_changed)
        self.result = QLabel()
        self.result.setWordWrap(True)
        load = QPushButton("從檔案讀取…")
        load.clicked.connect(self._load_file)
        check = QPushButton("檢查")
        check.clicked.connect(self._check)
        self.ok = QPushButton("建立專案並開始微調")
        self.ok.setEnabled(False)
        self.ok.clicked.connect(self.accept)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        manual = QPushButton("不匯入，自己標")
        manual.setToolTip("沒有 AI 時間清單：開一個空專案，自己按 N 新增每一分")
        manual.clicked.connect(self._manual)
        self.text.textChanged.connect(lambda: self.ok.setEnabled(False))
        lead_row = QHBoxLayout()
        lead_row.addWidget(QLabel("每一分從拋球前"))
        lead_row.addWidget(self.lead)
        lead_row.addWidget(QLabel("開始（常常沒拍到拋球就調大）"))
        lead_row.addStretch(1)
        row = QHBoxLayout()
        row.addWidget(load)
        row.addWidget(manual)
        row.addStretch(1)
        for b in (check, self.ok, cancel):
            row.addWidget(b)
        layout = QVBoxLayout(self)
        layout.addWidget(info)
        layout.addWidget(self.text, 1)
        layout.addLayout(lead_row)
        layout.addWidget(self.result)
        layout.addLayout(row)

    def _manual(self):
        self.mode = "manual"
        self.accept()

    def _lead_changed(self, value):
        QSettings("rally_editor", "TableTennisEditor").setValue("import/lead", float(value))
        if self.text.toPlainText().strip():
            self._check()

    def _load_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "選擇時間清單", os.path.dirname(self.video),
                                              "文字檔 (*.csv *.txt);;所有檔案 (*)")
        if path:
            with open(path, encoding="utf-8-sig", errors="replace") as f:
                self.text.setPlainText(f.read())
            self._check()

    def _check(self):
        from rally_editor.importer import build_project_from_list, parse_list
        rows, warnings = parse_list(self.text.toPlainText())
        project, more = build_project_from_list(self.video, self.duration, rows, lead=self.lead.value())
        warnings += more
        n = len(project.points)
        lets = sum(p.is_let for p in project.points)
        msg = f"<b>讀到 {n} 分</b>" + (f"（其中重發 {lets} 分，依規則刪除；重發和它前後一分都標成要確認）"
                                      if lets else "")
        if n:
            msg += f"（{fmt(project.points[0].clip_start)} ～ {fmt(project.points[-1].clip_end)}）"
        if warnings:
            msg += "<br>⚠ " + "<br>⚠ ".join(warnings[:12]) + ("<br>…" if len(warnings) > 12 else "")
        self.result.setText(msg)
        self.project = project if n else None
        self.ok.setEnabled(n > 0)


class TitleCardDialog(QDialog):
    """片頭設定：填比賽名稱、組別、標籤、雙方選手與單位，右邊即時預覽。"""

    def __init__(self, project, current_time: float, parent=None):
        super().__init__(parent)
        from PySide6.QtWidgets import QCheckBox, QFormLayout, QLineEdit
        from rally_editor.titlecard import TitleCard
        self.setWindowTitle("片頭設定")
        self.resize(1200, 640)
        self.project = project
        self.card = TitleCard.from_dict(project.settings.get("title_card"))
        if not self.card.has_content and not project.settings.get("title_card"):
            self.card.enabled = True
        kept = sorted((p for p in project.points if p.keep), key=lambda p: p.clip_start)
        self.default_bg = kept[0].clip_start + 1.0 if kept else 1.0
        self.current_time = current_time
        self._bg_cache = {}

        self.enabled = QCheckBox("輸出時在最前面加上片頭")
        self.enabled.setChecked(self.card.enabled)
        self.edits = {}
        form = QFormLayout()
        form.addRow(self.enabled)
        for key, label, hint in (("title", "比賽名稱", "例如：2026全國菁英賽(北區)"),
                                 ("subtitle", "組別／場次", "例如：13歲女生組第一次賽"),
                                 ("badge", "右上角標籤", "例如：冠軍戰（不需要就留空）"),
                                 ("left_name", "左邊選手", "雙打可寫：王小明／李大華"),
                                 ("left_team", "左邊單位", "例如：東興國中（不用打括號）"),
                                 ("right_name", "右邊選手", ""),
                                 ("right_team", "右邊單位", "例如：海山高中")):
            e = QLineEdit(getattr(self.card, key))
            e.setPlaceholderText(hint)
            e.textChanged.connect(self._schedule)
            self.edits[key] = e
            form.addRow(label, e)
        self.seconds = QDoubleSpinBox()
        self.seconds.setRange(1.0, 10.0)
        self.seconds.setSingleStep(0.5)
        self.seconds.setDecimals(1)
        self.seconds.setSuffix(" 秒")
        self.seconds.setValue(self.card.seconds)
        form.addRow("片頭長度", self.seconds)
        self.bg_label = QLabel()
        bg_now = QPushButton("用目前畫面當背景")
        bg_now.clicked.connect(self._bg_current)
        bg_reset = QPushButton("預設（第一分）")
        bg_reset.clicked.connect(self._bg_default)
        row_bg = QHBoxLayout()
        row_bg.addWidget(self.bg_label, 1)
        row_bg.addWidget(bg_now)
        row_bg.addWidget(bg_reset)
        form.addRow("背景畫面", row_bg)
        tip = QLabel("片頭圖輸出時也會另存一份「_片頭.png」，可以拿去當 YouTube 縮圖。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #888;")
        form.addRow(tip)

        self.preview = QLabel("預覽產生中…")
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setMinimumSize(720, 405)
        self.preview.setStyleSheet("background: #111; color: #aaa;")
        ok = QPushButton("儲存")
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(ok)
        buttons.addWidget(cancel)
        left = QVBoxLayout()
        left.addLayout(form)
        left.addStretch(1)
        left.addLayout(buttons)
        main = QHBoxLayout(self)
        main.addLayout(left, 2)
        main.addWidget(self.preview, 3)
        from PySide6.QtCore import QTimer
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._render)
        self.bg_time = self.card.bg_time
        self._update_bg_label()
        self._schedule()

    def _update_bg_label(self):
        t = self.default_bg if self.bg_time is None else self.bg_time
        self.bg_label.setText(("預設：" if self.bg_time is None else "") + fmt(t))

    def _bg_current(self):
        self.bg_time = round(self.current_time, 2)
        self._update_bg_label()
        self._schedule()

    def _bg_default(self):
        self.bg_time = None
        self._update_bg_label()
        self._schedule()

    def _schedule(self, *_):
        self._timer.start(250)

    def result_card(self):
        from rally_editor.titlecard import TitleCard
        return TitleCard(enabled=self.enabled.isChecked(),
                         **{k: e.text().strip() for k, e in self.edits.items()},
                         seconds=float(self.seconds.value()), bg_time=self.bg_time)

    def _render(self):
        from rally_editor.titlecard import render_card
        t = self.default_bg if self.bg_time is None else self.bg_time
        try:
            if t not in self._bg_cache:
                self._bg_cache[t] = extract_frame(self.project.video, t)
            bg = self._bg_cache[t]
            img = render_card(bg, self.result_card(), (1280, int(1280 * bg.height / bg.width)))
        except Exception as e:   # 顯示給使用者
            self.preview.setText(f"預覽失敗：{e}")
            return
        q = QImage(img.tobytes(), img.width, img.height, img.width * 3, QImage.Format_RGB888).copy()
        from PySide6.QtGui import QPixmap
        pm = QPixmap.fromImage(q).scaled(self.preview.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.preview.setPixmap(pm)
