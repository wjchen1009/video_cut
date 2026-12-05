"""主視窗：大預覽畫面、段落清單、時間軸；逐段確認／剪除、微調起訖點，最後合併輸出。

鍵盤：空白 播放／暫停｜Enter 保留並跳下一段｜Delete 剪除並跳下一段｜← → 移動起點或終點 0.25 秒
（Shift 1 秒）｜Tab 切換起點／終點｜I／O 把起點／終點設在目前位置｜N 在目前位置新增一段｜
PageUp／PageDown 上／下一段｜Q 快速檢查（開頭、結尾各 2 秒）｜Ctrl+Z 復原｜Ctrl+S 儲存｜Ctrl+E 輸出｜
J／L（或 Ctrl+← →）往回／往前跳「跳轉秒數」｜1、3、5、0 鍵把跳轉秒數設成 1、3、5、10 秒
"""

import copy
import os
import sys
import time
import threading

from PySide6.QtCore import QObject, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QColor, QFont, QImage, QKeySequence, QPainter, QShortcut
from PySide6.QtMultimedia import QAudioOutput, QMediaDevices, QMediaPlayer, QVideoSink
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QFileDialog, QHBoxLayout,
                               QHeaderView,
                               QLabel, QMainWindow, QMessageBox, QProgressBar, QProgressDialog, QPushButton, QSplitter,
                               QTableWidget, QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget)

from rally_editor import __version__
from rally_editor.gui.media import make_proxy, proxy_ok, proxy_path, waveform
from rally_editor.gui.timeline import COLORS, DetailTimeline, OverviewTimeline, fmt
from rally_editor.project import ProjectPoint, export_project, load_project, save_project

STEP, BIG_STEP = 0.25, 1.0
JUMP_CHOICES = [1, 3, 5, 10]   # 播放位置一次跳幾秒


def _looks_broken(img: QImage) -> bool:
    """解碼失敗的畫面常是整片綠色（YUV 全是 0）。抽 9 個點，全部是「紅藍 ≈ 0、綠 > 0」就當壞掉。"""
    w, h = img.width(), img.height()
    if w < 3 or h < 3:
        return True
    for fx in (0.2, 0.5, 0.8):
        for fy in (0.2, 0.5, 0.8):
            c = img.pixelColor(int(w * fx), int(h * fy))
            if not (c.red() < 8 and c.blue() < 8 and c.green() > 40):
                return False
    return True


class VideoView(QWidget):
    """預覽畫面：自己畫影像（方便疊上文字），比例不變、置中。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.sink = QVideoSink(self)
        self.sink.videoFrameChanged.connect(self._frame)
        self.image = QImage()
        self.frame_time = 0.0       # 最後一次收到「正常」畫面的時間
        self.overlay = ""
        self.overlay_color = QColor(60, 60, 60)
        self.setMinimumSize(640, 360)

    def _frame(self, frame):
        img = frame.toImage()
        if img.isNull() or _looks_broken(img):
            return   # 轉不出來或整片綠色：不畫，交給截圖補畫面
        self.image = img
        self.frame_time = time.monotonic()
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), Qt.black)
        if not self.image.isNull():
            s = self.image.size().scaled(self.size(), Qt.KeepAspectRatio)
            r = QRectF((self.width() - s.width()) / 2, (self.height() - s.height()) / 2, s.width(), s.height())
            p.drawImage(r, self.image)
        if self.overlay:
            p.setFont(QFont("", 15, QFont.Bold))
            m = p.fontMetrics()
            w = m.horizontalAdvance(self.overlay) + 24
            c = QColor(self.overlay_color)
            c.setAlpha(200)
            p.fillRect(QRectF(12, 12, w, m.height() + 12), c)
            p.setPen(Qt.white)
            p.drawText(QRectF(12, 12, w, m.height() + 12), Qt.AlignCenter, self.overlay)


class Worker(QObject):
    """在背景執行緒跑 fn，完成後用 Qt 訊號通知（訊號會回到介面執行緒）。關閉視窗時不會卡住。"""
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn):
        super().__init__()
        self.fn = fn

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            self.done.emit(self.fn())
        except Exception as e:  # 顯示給使用者
            self.failed.emit(str(e))


class _ProgressBridge(QObject):
    progress = Signal(str, float)
    log = Signal(str)


class MainWindow(QMainWindow):
    def __init__(self, project_path: str | None = None):
        super().__init__()
        self.setWindowTitle("桌球對打剪輯")
        self.resize(1600, 960)
        self.project = None
        self.project_path = None
        self.points: list[ProjectPoint] = []
        self.current = -1
        self.undo_stack = []
        self.redo_stack = []
        self.stop_at = None          # 播放到此時間自動暫停（播放這一段）
        self._stop_from, self._stop_armed, self._stop_started = 0.0, False, 0.0
        self.proxy_pct = None
        self.ready = False
        self.quick_end_jump = None   # 快速檢查：開頭播完跳到結尾
        self._threads = []

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.view = VideoView()
        self.player.setVideoSink(self.view.sink)
        self.player.positionChanged.connect(self._on_position)
        self._pending_resume = None
        self.player.mediaStatusChanged.connect(self._media_status)
        self.diag = []                # 播放診斷紀錄（說明 → 播放診斷）
        self._stall = {"pos": -1, "since": 0.0, "stage": 0}
        self.player.errorOccurred.connect(self._player_error)
        self.player.mediaStatusChanged.connect(lambda st: self._log(f"媒體狀態 {st.name}"))
        self.player.playbackStateChanged.connect(lambda st: self._log(f"播放狀態 {st.name} 位置 {self.player.position()}"))
        self._poster_busy = False
        self._watchdog = QTimer(self)
        self._watchdog.timeout.connect(self._frame_watchdog)
        self._watchdog.start(700)

        self.overview = OverviewTimeline()
        self.overview.seek.connect(self._seek_select)
        self.detail = DetailTimeline()
        self.detail.edge_moved.connect(self._drag_edge)
        self.detail.seek.connect(lambda t: self.seek(t))

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["#", "開始", "結束", "長度", "信心", "決定"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        for col, width in enumerate([40, 70, 70, 58, 46, 60]):
            self.table.setColumnWidth(col, width)
        header.setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self._table_selected)
        self.table.setFocusPolicy(Qt.NoFocus)
        self.reasons = QTextEdit()
        self.reasons.setReadOnly(True)
        self.reasons.setMaximumHeight(140)
        self.reasons.setFocusPolicy(Qt.NoFocus)
        self.summary = QLabel()
        self.only_problems = QCheckBox("只看有問題的（🟡🔴 與被刪除的重發球）")
        self.only_problems.setFocusPolicy(Qt.NoFocus)

        def button(text, fn, tip=""):
            b = QPushButton(text)
            b.clicked.connect(fn)
            b.setToolTip(tip)
            b.setFocusPolicy(Qt.NoFocus)
            return b

        self.jump_box = QComboBox()
        self.jump_box.addItems([f"跳 {n} 秒" for n in JUMP_CHOICES])
        self.jump_box.setCurrentIndex(2)
        self.jump_box.setToolTip("播放位置一次往前／往後跳幾秒（快速鍵 1、3、5、0）")
        self.jump_box.setFocusPolicy(Qt.NoFocus)

        nav = QHBoxLayout()     # 播放與跳轉
        for w in [button("⏪ 往回 (J)", lambda: self.jump(-1), "J 或 Ctrl+←：往回跳"),
                  self.jump_box,
                  button("往前 ⏩ (L)", lambda: self.jump(1), "L 或 Ctrl+→：往前跳"),
                  button("◀ 上一段 (PgUp)", lambda: self.step_segment(-1), "PageUp"),
                  button("▶ 播放這段 (空白鍵)", self.play_segment, "空白鍵：播放／暫停"),
                  button("快速檢查 (Q)", self.quick_check, "Q：只看開頭、結尾各 2 秒"),
                  button("下一段 ▶ (PgDn)", lambda: self.step_segment(1), "PageDown")]:
            nav.addWidget(w)
        edit = QHBoxLayout()    # 編輯
        for w in [button("起點 −", lambda: self.nudge("start", -STEP), "起點提早 0.25 秒（鍵盤：Tab 選起點，再按 ←）"),
                  button("起點 +", lambda: self.nudge("start", STEP), "起點延後 0.25 秒（鍵盤：Tab 選起點，再按 →）"),
                  button("終點 −", lambda: self.nudge("end", -STEP), "終點提早 0.25 秒（鍵盤：Tab 選終點，再按 ←）"),
                  button("終點 +", lambda: self.nudge("end", STEP), "終點延後 0.25 秒（鍵盤：Tab 選終點，再按 →）"),
                  button("✔ 保留 (Enter)", lambda: self.decide(True), "Enter：保留這段，跳下一段"),
                  button("✘ 剪除 (Delete)", lambda: self.decide(False), "Delete：剪除這段，跳下一段"),
                  button("＋ 新增一段 (N)", self.add_segment, "N：在目前播放位置新增一段")]:
            edit.addWidget(w)
        fix = QHBoxLayout()     # 改錯
        for w in [button("↶ 復原上一步 (Ctrl+Z)", self.undo, "Ctrl+Z：取消上一個動作（可以一直按）"),
                  button("↷ 重做 (Ctrl+Y)", self.redo, "Ctrl+Y：把剛剛復原的動作做回來"),
                  button("↺ 還原這一分 (R)", self.reset_point,
                         "R：這一分的起點、終點、保留／剪除，全部回到剛匯入時 AI 給的樣子")]:
            fix.addWidget(w)
        hint = QLabel("快速鍵：Tab 切換起點／終點　←→ 移 0.25 秒（Shift+←→ 1 秒）　"
                      "I／O 把起點／終點設在目前畫面　1／3／5／0 跳幾秒　F1 完整說明")
        hint.setStyleSheet("color: #888;")
        hint.setWordWrap(True)
        fix.addWidget(hint, 1)
        self.status = QLabel()

        left = QVBoxLayout()
        left.addWidget(self.view, 1)
        left.addLayout(nav)
        left.addLayout(edit)
        left.addLayout(fix)
        left.addWidget(self.detail)
        left.addWidget(self.status)
        right = QVBoxLayout()
        right.addWidget(self.summary)
        right.addWidget(self.only_problems)
        right.addWidget(self.table, 1)
        right.addWidget(QLabel("判斷理由："))
        right.addWidget(self.reasons)
        lw, rw = QWidget(), QWidget()
        lw.setLayout(left)
        rw.setLayout(right)
        split = QSplitter()
        split.addWidget(lw)
        split.addWidget(rw)
        split.setStretchFactor(0, 4)
        split.setStretchFactor(1, 1)
        split.setSizes([1150, 430])
        root = QVBoxLayout()
        root.addWidget(split, 1)
        root.addWidget(self.overview)
        central = QWidget()
        central.setLayout(root)
        self.setCentralWidget(central)

        self._build_menus()

        keys = {Qt.Key_Space: self.toggle_play, Qt.Key_Return: lambda: self.decide(True),
                Qt.Key_Enter: lambda: self.decide(True), Qt.Key_Delete: lambda: self.decide(False),
                Qt.Key_Tab: self.toggle_edge, Qt.Key_I: lambda: self.set_edge_here("start"),
                Qt.Key_O: lambda: self.set_edge_here("end"), Qt.Key_N: self.add_segment,
                Qt.Key_Q: self.quick_check, Qt.Key_R: self.reset_point, Qt.Key_PageUp: lambda: self.step_segment(-1),
                Qt.Key_PageDown: lambda: self.step_segment(1),
                Qt.Key_Left: lambda: self.nudge(self.detail.active_edge, -STEP),
                Qt.Key_Right: lambda: self.nudge(self.detail.active_edge, STEP)}
        for key, fn in keys.items():
            QShortcut(QKeySequence(key), self, activated=fn)
        QShortcut(QKeySequence("Ctrl+Z"), self, activated=self.undo)
        QShortcut(QKeySequence("Ctrl+Y"), self, activated=self.redo)
        QShortcut(QKeySequence("Ctrl+Shift+Z"), self, activated=self.redo)
        QShortcut(QKeySequence(Qt.Key_J), self, activated=lambda: self.jump(-1))
        QShortcut(QKeySequence(Qt.Key_L), self, activated=lambda: self.jump(1))
        QShortcut(QKeySequence(Qt.CTRL | Qt.Key_Left), self, activated=lambda: self.jump(-1))
        QShortcut(QKeySequence(Qt.CTRL | Qt.Key_Right), self, activated=lambda: self.jump(1))
        for key, idx in ((Qt.Key_1, 0), (Qt.Key_3, 1), (Qt.Key_5, 2), (Qt.Key_0, 3)):
            QShortcut(QKeySequence(key), self, activated=lambda i=idx: self.jump_box.setCurrentIndex(i))
        QShortcut(QKeySequence(Qt.SHIFT | Qt.Key_Left), self, activated=lambda: self.nudge(self.detail.active_edge, -BIG_STEP))
        QShortcut(QKeySequence(Qt.SHIFT | Qt.Key_Right), self, activated=lambda: self.nudge(self.detail.active_edge, BIG_STEP))

        if project_path:
            self.load(project_path)

    def _build_menus(self):
        """選單列。檔案類用真的快速鍵；其他快速鍵由 QShortcut 處理，選單只顯示（\t 後面的字），避免重複綁定。"""
        bar = self.menuBar()

        def add(menu, text, fn, key=None, label=None):
            a = QAction(text + (f"\t{label}" if label else ""), self)
            if key:
                a.setShortcut(QKeySequence(key))
            a.triggered.connect(fn)
            menu.addAction(a)
            return a

        m = bar.addMenu("檔案(&F)")
        add(m, "開啟影片（匯入 AI 時間清單）…", self.open_video_dialog, "Ctrl+I")
        add(m, "開啟專案…", self.open_project_dialog, "Ctrl+O")
        add(m, "儲存", self.save, "Ctrl+S")
        m.addSeparator()
        add(m, "片頭設定…（比賽名稱、選手）", self.title_card_dialog, "Ctrl+T")
        add(m, "合併輸出…", self.export, "Ctrl+E")
        m.addSeparator()
        add(m, "重新製作預覽影片（播放怪怪的時候用）", self.rebuild_proxy)
        m.addSeparator()
        add(m, "結束", self.close, "Alt+F4")

        m = bar.addMenu("編輯(&E)")
        add(m, "復原上一步", self.undo, label="Ctrl+Z")
        add(m, "重做", self.redo, label="Ctrl+Y")
        add(m, "還原這一分（回到 AI 原本的時間）", self.reset_point, label="R")
        m.addSeparator()
        add(m, "保留這段，跳下一段", lambda: self.decide(True), label="Enter")
        add(m, "剪除這段，跳下一段", lambda: self.decide(False), label="Delete")
        add(m, "在目前位置新增一段", self.add_segment, label="N")
        m.addSeparator()
        add(m, "切換調整起點／終點", self.toggle_edge, label="Tab")
        add(m, "起點設在目前畫面", lambda: self.set_edge_here("start"), label="I")
        add(m, "終點設在目前畫面", lambda: self.set_edge_here("end"), label="O")
        add(m, "起點／終點提早 0.25 秒", lambda: self.nudge(self.detail.active_edge, -STEP), label="←")
        add(m, "起點／終點延後 0.25 秒", lambda: self.nudge(self.detail.active_edge, STEP), label="→")
        add(m, "起點／終點提早 1 秒", lambda: self.nudge(self.detail.active_edge, -BIG_STEP), label="Shift+←")
        add(m, "起點／終點延後 1 秒", lambda: self.nudge(self.detail.active_edge, BIG_STEP), label="Shift+→")

        m = bar.addMenu("播放(&P)")
        add(m, "播放／暫停", self.toggle_play, label="空白鍵")
        add(m, "播放這段", self.play_segment)
        add(m, "快速檢查（開頭、結尾各 2 秒）", self.quick_check, label="Q")
        m.addSeparator()
        add(m, "上一段", lambda: self.step_segment(-1), label="PageUp")
        add(m, "下一段", lambda: self.step_segment(1), label="PageDown")
        m.addSeparator()
        add(m, "往回跳", lambda: self.jump(-1), label="J")
        add(m, "往前跳", lambda: self.jump(1), label="L")
        for n, idx, k in ((1, 0, "1"), (3, 1, "3"), (5, 2, "5"), (10, 3, "0")):
            add(m, f"一次跳 {n} 秒", lambda i=idx: self.jump_box.setCurrentIndex(i), label=k)

        m = bar.addMenu("說明(&H)")
        add(m, "說明與快速鍵", self.show_help, "F1")
        add(m, "播放診斷…（播放有問題時用）", self.show_diag)
        add(m, "關於", lambda: QMessageBox.information(
            self, "關於", f"桌球對打剪輯 v{__version__}\nhttps://github.com/wjchen1009/video_cut"))

    # ---- 載入／存檔 ----
    def open_project_dialog(self):
        path, _ = QFileDialog.getOpenFileName(self, "開啟專案檔", "", "專案檔 (*.json)")
        if path:
            self.load(path)

    def open_video_dialog(self):
        """開啟影片 → 已有專案就開；沒有就貼上 AI 時間清單（或自己標）。

        固定規則的自動分析不準，已不放在介面上（程式碼保留，命令列仍可用）。"""
        self.import_list_dialog()

    def import_list_dialog(self, video=None):
        """選影片 → 貼上 AI 時間清單 → 建立專案 → 微調。"""
        from rally_editor.gui.dialogs import ImportListDialog
        from rally_editor.project import Project
        from rally_editor.video_info import probe
        if not video:
            video, _ = QFileDialog.getOpenFileName(self, "開啟比賽影片", "",
                                                   "影片 (*.mp4 *.mov *.MOV *.MP4 *.m4v *.mkv *.avi)")
        if not video:
            return
        path = os.path.splitext(video)[0] + "_專案.json"
        if os.path.isfile(path):
            box = QMessageBox(QMessageBox.Question, "已有專案", "這支影片已經有專案檔（之前的微調都在裡面）。",
                              parent=self)
            open_btn = box.addButton("開啟原本的專案", QMessageBox.AcceptRole)
            new_btn = box.addButton("重新匯入（舊的另存成 _專案_舊.json）", QMessageBox.DestructiveRole)
            box.addButton("取消", QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() == open_btn:
                self.load(path)
                return
            if box.clickedButton() != new_btn:
                return
        duration = probe(video, check_silence=False).duration
        dlg = ImportListDialog(video, duration, self)
        if not dlg.exec():
            return
        if dlg.mode == "manual":
            project = Project(os.path.abspath(video), duration, [])
        elif dlg.project:
            project = dlg.project
        else:
            return
        if os.path.isfile(path):
            os.replace(path, os.path.splitext(path)[0] + "_舊.json")
        save_project(project, path)
        self.load(path)
        if dlg.mode == "manual":
            self.status.setText("手動模式：播放到一分開始時按 N 新增一段，用 I／O 設起點、終點。")
        else:
            self.status.setText(f"已匯入 {len(project.points)} 分。逐段確認：Enter 保留、Delete 剪除、← → 微調。")

    def show_help(self):
        QMessageBox.information(self, "說明與快速鍵", (
            "【畫面】右邊清單每一列是一分；🟢 有把握　🟡 不太確定　🔴 優先檢查（重發球一律 🔴）。\n"
            "下方波形：咖啡色＝要保留的範圍，兩條白線＝起點／終點（可用滑鼠拖曳），紅線＝播放位置。\n"
            "最底下整條：整場總覽，灰色＝已剪除，點一下跳過去。\n\n"
            "【播放】\n"
            "  空白鍵　播放／暫停\n"
            "  J／L（或 Ctrl+←／→）　往回／往前跳；1、3、5、0 切換跳 1／3／5／10 秒\n"
            "  PageUp／PageDown　上一段／下一段（勾「只看有問題的」會跳過 🟢）\n"
            "  Q　快速檢查（只看開頭、結尾各 2 秒）\n\n"
            "【決定】\n"
            "  Enter　保留，跳下一段　　Delete　剪除，跳下一段\n"
            "  N　在目前位置新增一段（補漏掉的球）\n\n"
            "【調整起點／終點】\n"
            "  Tab　切換要調整的是起點還是終點（波形上會標示）\n"
            "  ←／→　移 0.25 秒；Shift+←／→　移 1 秒\n"
            "  I／O　把起點／終點直接設在目前畫面的位置\n\n"
            "【改錯了】\n"
            "  Ctrl+Z　復原上一步（可以一直按）　　Ctrl+Y　重做\n"
            "  R　這一分全部還原成剛匯入時 AI 給的時間\n\n"
            "【檔案】Ctrl+I 開啟影片（匯入 AI 時間清單）　Ctrl+O 開啟專案　Ctrl+S 儲存　Ctrl+E 合併輸出\n"
            "每次修改都會自動存檔，可以隨時關掉下次繼續。"))

    def run_analysis(self, video, calibration, max_players, project_path):
        from rally_editor.gui.dialogs import AnalysisDialog
        from rally_editor.pipeline import AnalyzeOptions, analyze
        dlg = AnalysisDialog(self)
        progress_signal = self._progress_signal = _ProgressBridge()   # 把背景執行緒的進度送回介面
        progress_signal.progress.connect(dlg.set_progress)
        progress_signal.log.connect(dlg.add_log)

        def work():
            result = analyze(video, calibration, AnalyzeOptions(max_players=max_players),
                             log=progress_signal.log.emit, progress=progress_signal.progress.emit)
            save_project(result.project, project_path)
            return result

        def done(result):
            dlg.accept()
            self.load(project_path)
            QMessageBox.information(self, "分析完成", f"找到 {len(result.points)} 分。\n"
                                    "請逐段確認：Enter 保留、Delete 剪除，勾選「只看有問題的」可以跳過 🟢。")

        def failed(msg):
            dlg.reject()
            QMessageBox.warning(self, "分析失敗", msg)

        self._background(work, done, failed)
        dlg.show()

    def load(self, path):
        self.ready = False
        self.player.stop()
        self.project = load_project(path)
        self.project_path = path
        if not os.path.isfile(self.project.video):
            QMessageBox.information(self, "找不到影片", f"找不到專案記錄的影片：\n{self.project.video}\n請指定影片的位置。")
            video, _ = QFileDialog.getOpenFileName(self, "指定影片位置", os.path.dirname(path),
                                                   "影片 (*.mp4 *.mov *.MOV *.MP4 *.m4v *.mkv *.avi)")
            if not video:
                return
            self.project.video = os.path.abspath(video)
            save_project(self.project, path)
        self.points, self.current = [], -1
        self.refresh_table()
        proxy = proxy_path(path)
        if os.path.isfile(proxy):
            ok, why = proxy_ok(proxy, self.project.duration)
            if not ok:   # 以前中途關掉程式等原因留下的壞檔：刪掉重做
                self._log(f"預覽影片不完整（{why}），重新製作")
                try:
                    os.remove(proxy)
                except OSError:
                    pass
        if os.path.isfile(proxy):
            self._open_editor(path, proxy)
        else:
            self._make_proxy_then_open(path, proxy)

    def rebuild_proxy(self):
        """選單：重新製作預覽影片（播放怪怪的時候用）。"""
        if not self.project_path:
            return
        path = self.project_path
        self.player.stop()
        self.player.setSource(QUrl())
        try:
            os.remove(proxy_path(path))
        except OSError:
            pass
        self.load(path)

    def _make_proxy_then_open(self, path, proxy):
        """第一次開啟：先做好預覽影片（顯示進度、可取消），做好才進入剪輯畫面。
        剪輯中絕不直接播 4K HDR 原影片（Windows 上可能沒畫面或整片綠色）。"""
        dlg = QProgressDialog("", "取消", 0, 100, self)
        dlg.setWindowTitle("準備預覽影片")
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        dlg.setMinimumWidth(620)
        dlg.setStyleSheet("QLabel { font-size: 15px; } QProgressBar { min-height: 28px; font-size: 15px; }")
        bar = QProgressBar(dlg)
        bar.setRange(0, 100)
        bar.setFormat("%p%")
        bar.setAlignment(Qt.AlignCenter)
        dlg.setBar(bar)
        base_text = (f"正在準備 {os.path.basename(self.project.video)} 的預覽影片…\n"
                     "（每支影片只有第一次開啟需要；做好後才開始剪輯，播放、跳轉才會順。\n"
                     "最後輸出一律用原影片，畫質不變。）")
        dlg.setLabelText(base_text)
        dlg.setValue(0)
        dlg.show()
        started = time.monotonic()
        cancel = self._proxy_cancel = threading.Event()
        bridge = self._proxy_bridge = _ProgressBridge()

        def on_progress(_label, pct):
            dlg.setValue(int(pct))
            text = base_text
            elapsed = time.monotonic() - started
            if 2 < pct < 100 and elapsed > 5:
                left = elapsed * (100 - pct) / pct
                text += f"\n預估還要 {int(left // 60)} 分 {int(left % 60):02d} 秒"
            dlg.setLabelText(text)
        bridge.progress.connect(on_progress)
        dlg.canceled.connect(cancel.set)
        video, duration = self.project.video, self.project.duration
        self.project = None   # 做好之前不算開啟（避免在剪輯畫面上操作）

        def done(_):
            was_canceled = cancel.is_set()
            dlg.canceled.disconnect()   # 關閉視窗本身也會送出「取消」，先斷開
            dlg.close()
            if was_canceled:
                self.status.setText("已取消。重新開啟影片或專案時會再準備預覽影片。")
                return
            self.project = load_project(path)
            self._open_editor(path, proxy)

        def failed(msg):
            was_canceled = cancel.is_set()
            dlg.canceled.disconnect()
            dlg.close()
            if not was_canceled:
                QMessageBox.warning(self, "預覽影片做不出來", "預覽影片產生失敗，無法開始剪輯：\n" + msg[-800:])
        self._background(lambda: make_proxy(video, proxy, progress=lambda p: bridge.progress.emit("", p),
                                            duration=duration, cancel=cancel), done, failed)

    def closeEvent(self, event):
        """關閉程式時停止還在做的預覽影片（不留下背景的 ffmpeg）。"""
        cancel = getattr(self, "_proxy_cancel", None)
        if cancel is not None:
            cancel.set()
        super().closeEvent(event)

    def _open_editor(self, path, proxy):
        self._log(f"開啟 {path}　預覽影片 {proxy}（{os.path.getsize(proxy) // 1024 // 1024} MB）")
        self.points = sorted(self.project.points, key=lambda p: p.clip_start)
        self.project.points = self.points
        self.undo_stack, self.redo_stack = [], []
        for p in self.points:   # 舊版專案：沒改過的分，用目前的時間當原始時間
            if p.orig_start is None and not p.edited:
                p.orig_start, p.orig_end, p.orig_keep = p.clip_start, p.clip_end, p.keep
        self.player.setSource(QUrl.fromLocalFile(os.path.abspath(proxy)))
        self.overview.set_data(self.project.duration, self.points)
        self.refresh_table()
        self.select(0)
        self.setWindowTitle(f"桌球對打剪輯 — {os.path.basename(self.project.video)}")
        self._background(lambda: waveform(self.project.video), self._set_wave)
        self.ready = True

    def _media_status(self, status):
        """換上預覽影片後，等載入完成再回到原本的位置（載入前設定位置會被忽略）。"""
        if status in (QMediaPlayer.LoadedMedia, QMediaPlayer.BufferedMedia) and self._pending_resume:
            pos, playing, stop_at = self._pending_resume
            self._pending_resume = None
            self.player.setPosition(pos)
            if playing:
                self.stop_at = stop_at
                self.player.play()
            else:
                self._show_poster(pos / 1000)

    def _background(self, fn, on_done, on_fail=None):
        worker = Worker(fn)
        worker.done.connect(on_done)
        worker.failed.connect(on_fail or (lambda msg: self.status.setText("背景工作失敗：" + msg)))
        self._threads.append(worker)
        worker.start()

    def _log(self, msg):
        line = time.strftime("%H:%M:%S ") + msg
        self.diag.append(line)
        del self.diag[:-400]
        try:
            folder = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "rally_editor")
            os.makedirs(folder, exist_ok=True)
            with open(os.path.join(folder, "播放紀錄.txt"), "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass

    def _player_error(self, error, text):
        self._log(f"播放器錯誤 {error.name}: {text}")
        self.status.setText(f"播放器錯誤：{text}（說明 → 播放診斷 可看詳細紀錄）")

    def show_diag(self):
        from PySide6.QtWidgets import QDialog, QPlainTextEdit, QVBoxLayout
        import PySide6
        dev = QMediaDevices.defaultAudioOutput()
        head = [f"程式 v{__version__}　Qt {PySide6.__version__}",
                f"影片來源：{self.player.source().toLocalFile()}",
                f"媒體狀態：{self.player.mediaStatus().name}　播放狀態：{self.player.playbackState().name}"
                f"　位置：{self.player.position()} ms　長度：{self.player.duration()} ms",
                f"聲音裝置：{dev.description() if not dev.isNull() else '（沒有）'}"
                f"　聲音輸出：{'有' if self.player.audioOutput() else '已關閉'}",
                f"錯誤：{self.player.errorString() or '（無）'}",
                f"環境：HW={os.environ.get('QT_FFMPEG_DECODING_HW_DEVICE_TYPES')} "
                f"TEX={os.environ.get('QT_DISABLE_HW_TEXTURES_CONVERSION')}",
                "─" * 40]
        d = QDialog(self)
        d.setWindowTitle("播放診斷（全選複製貼給 Claude）")
        d.resize(900, 600)
        t = QPlainTextEdit("\n".join(head + self.diag[-200:]))
        t.setReadOnly(True)
        lay = QVBoxLayout(d)
        lay.addWidget(t)
        d.exec()

    def _frame_watchdog(self):
        """播放中卻收不到畫面：用截圖補畫面；播放中位置完全不動：自動重試（重新載入 → 關掉聲音）。"""
        if not self.project:
            return
        playing = self.player.playbackState() == QMediaPlayer.PlayingState
        if (playing and time.monotonic() - self.view.frame_time > 1.0 and not self._poster_busy):
            self._show_poster(self.player.position() / 1000, force=True)
        pos = self.player.position()
        st = self._stall
        if not playing or pos != st["pos"]:
            if playing and st["pos"] >= 0 and pos != st["pos"] and int(time.monotonic()) % 3 == 0:
                self._log(f"播放中 位置 {pos}")
            st["pos"], st["since"] = pos, time.monotonic()
            return
        if time.monotonic() - st["since"] < 2.0 or self._pending_resume:
            return
        st["stage"] += 1
        st["since"] = time.monotonic()
        self._log(f"播放卡住（位置 {pos} 超過 2 秒沒動），自動處理第 {st['stage']} 次")
        source = self.player.source()
        if st["stage"] == 1:
            self.status.setText("播放卡住了，正在重新載入影片…")
        elif st["stage"] == 2:
            self.player.setAudioOutput(None)
            self.status.setText("播放還是卡住：已改成「不出聲」播放（聲音裝置可能有問題）。")
            self._log("已關閉聲音輸出")
        else:
            self.player.pause()
            self.status.setText("播放一直卡住。請試「檔案 → 重新製作預覽影片」；還是不行請按「說明 → 播放診斷」複製給 Claude。")
            st["stage"] = 0
            return
        self._pending_resume = (pos, True, self.stop_at)
        self.player.setSource(QUrl())
        self.player.setSource(source)

    def _show_poster(self, t, force=False):
        """切換段落時先顯示該時間的畫面（播放器還沒畫出來之前不會是黑的）。"""
        from rally_editor.calibration import extract_frame
        video = self.project.video

        def grab():
            img = extract_frame(video, t)
            img.thumbnail((1280, 720))
            return img.convert("RGB")

        def show(img):
            self._poster_busy = False
            data = img.tobytes()
            q = QImage(data, img.width, img.height, img.width * 3, QImage.Format_RGB888).copy()
            if force or self.player.playbackState() != QMediaPlayer.PlayingState:
                self.view.image = q
                self.view.update()

        def fail(_msg):
            self._poster_busy = False
        if force:
            self._poster_busy = True
        self._background(grab, show, fail)

    def _set_wave(self, wave):
        self.detail.wave = wave
        self.detail.update()

    def save(self):
        if self.project:
            save_project(self.project, self.project_path)
            self.status.setText("已儲存 " + os.path.basename(self.project_path))

    def _changed(self):
        if self.stop_at is not None and 0 <= self.current < len(self.points):
            self.stop_at = self.points[self.current].clip_end   # 播放中改了終點：照新的終點停
        self.save()   # 自動存檔
        self.refresh_table()
        self.select(self.current, seek=False)

    def _snapshot(self):
        self.undo_stack.append((copy.deepcopy(self.points), self.current))
        self.undo_stack = self.undo_stack[-200:]
        self.redo_stack.clear()

    def undo(self):
        if not self.undo_stack:
            self.status.setText("沒有可以復原的步驟了。")
            return
        self.redo_stack.append((copy.deepcopy(self.points), self.current))
        self.points[:], self.current = self.undo_stack.pop()
        self._changed()
        self.status.setText(f"已復原上一步（還可以再復原 {len(self.undo_stack)} 步；Ctrl+Y 重做）。")

    def redo(self):
        if not self.redo_stack:
            self.status.setText("沒有可以重做的步驟。")
            return
        self.undo_stack.append((copy.deepcopy(self.points), self.current))
        self.points[:], self.current = self.redo_stack.pop()
        self._changed()
        self.status.setText("已重做。")

    def reset_point(self):
        """這一分回到剛匯入時 AI 給的起點、終點與保留／剪除。"""
        if self.current < 0:
            return
        p = self.points[self.current]
        if p.orig_start is None or p.orig_end is None:
            self.status.setText("這一分沒有原始時間可以還原（手動新增的，或舊版專案）。改錯請按 Ctrl+Z 復原。")
            return
        self._snapshot()
        p.clip_start, p.clip_end = p.orig_start, p.orig_end
        if p.orig_keep is not None:
            p.keep = p.orig_keep
        p.edited = False
        self._changed()
        self.seek(p.clip_start)
        self.status.setText(f"這一分已還原成 AI 原本的時間：{fmt(p.clip_start)} ～ {fmt(p.clip_end)}（Ctrl+Z 可以取消還原）。")

    # ---- 清單 ----
    def refresh_table(self):
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.points))
        for i, p in enumerate(self.points):
            values = [str(i + 1), fmt(p.clip_start), fmt(p.clip_end), f"{p.clip_end - p.clip_start:.1f}s",
                      p.confidence or "手動", "保留" if p.keep else "剪除"]
            for c, v in enumerate(values):
                item = QTableWidgetItem(v)
                item.setTextAlignment(Qt.AlignCenter)
                if not p.keep:
                    item.setForeground(QColor(140, 140, 140))
                self.table.setItem(i, c, item)
        self.table.blockSignals(False)
        kept = [p for p in self.points if p.keep]
        total = sum(p.clip_end - p.clip_start for p in kept)
        counts = {k: sum(p.confidence == k for p in self.points) for k in ("🟢", "🟡", "🔴")}
        self.summary.setText(f"共 {len(self.points)} 段，保留 {len(kept)} 段（{fmt(total)}）\n"
                             f"🟢 {counts['🟢']}　🟡 {counts['🟡']}　🔴 {counts['🔴']}")
        self.overview.update()

    def _table_selected(self):
        rows = self.table.selectionModel().selectedRows()
        if rows and rows[0].row() != self.current:
            self.select(rows[0].row())

    def select(self, i, seek=True):
        if not self.points:
            self.current = -1
            self.view.overlay = "還沒有任何段落：播放到一分開始時按 N 新增"
            self.view.update()
            return
        i = max(0, min(i, len(self.points) - 1))
        self.current = i
        p = self.points[i]
        self.overview.selected = i
        self.detail.set_segment(p.clip_start, p.clip_end, p.confidence, p.keep)
        self.detail.hits = []
        self.reasons.setText("\n".join(f"• {r}" for r in p.reasons) or "（沒有特別的問題）")
        self.view.overlay = (f"第 {i + 1} 段　{fmt(p.clip_start)} – {fmt(p.clip_end)}　"
                             f"{p.confidence or '手動'}　{'保留' if p.keep else '剪除'}")
        self.view.overlay_color = COLORS.get(p.confidence, QColor(70, 110, 190)) if p.keep else QColor(90, 90, 90)
        self.view.update()
        self.table.blockSignals(True)
        self.table.selectRow(i)
        self.table.blockSignals(False)
        if seek:
            self.stop_at = None
            self.seek(p.clip_start)
            self._show_poster(p.clip_start)

    def step_segment(self, d):
        i = self.current + d
        # 「只看有問題的」：跳過 🟢，但被刪掉的重發球一定要看一眼（AI 判斷重發不穩定）
        while (0 <= i < len(self.points) and self.only_problems.isChecked()
               and self.points[i].confidence == "🟢" and not self.points[i].is_let):
            i += d
        if 0 <= i < len(self.points):
            self.select(i)

    # ---- 播放 ----
    def seek(self, t):
        self.player.setPosition(int(max(0.0, t) * 1000))

    def _seek_select(self, t):
        if self.points:
            i = min(range(len(self.points)),
                    key=lambda k: 0 if self.points[k].clip_start <= t <= self.points[k].clip_end
                    else min(abs(self.points[k].clip_start - t), abs(self.points[k].clip_end - t)))
            self.select(i, seek=False)
        self.seek(t)

    def _on_position(self, ms):
        t = ms / 1000
        self.overview.position = self.detail.position = t
        self.overview.update()
        self.detail.update()
        if self.quick_end_jump is not None and t >= self.quick_end_jump[0]:
            jump_to, self.quick_end_jump = self.quick_end_jump[1], None
            self.seek(jump_to)
        elif self.stop_at is not None:
            # 剛跳轉時播放器可能先回報「跳轉前」的舊位置；要先看到段落內的位置才開始檢查，否則會一按播放就停
            if not self._stop_armed:
                # 看到段落內的位置，或開始播放已超過 0.6 秒（舊位置早就更新了）就開始檢查
                if (self._stop_from - 1.5 <= t < self.stop_at - 0.05
                        or time.monotonic() - self._stop_started > 0.6):
                    self._stop_armed = True
                    if t >= self.stop_at:
                        self.player.pause()
                        self.stop_at = None
            elif t >= self.stop_at:
                self.player.pause()
                self.stop_at = None

    def jump(self, direction):
        """播放位置往前（1）或往後（−1）跳「跳轉秒數」；不改變起訖點。"""
        if not self.project:
            return
        seconds = JUMP_CHOICES[self.jump_box.currentIndex()]
        t = min(max(0.0, self.player.position() / 1000 + direction * seconds), self.project.duration)
        self.stop_at = None
        self.seek(t)
        if self.player.playbackState() != QMediaPlayer.PlayingState:
            self._show_poster(t)

    def toggle_play(self):
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
            return
        if self.current >= 0:   # 停在這一段結尾（或之後）時，空白鍵從這一段開頭重播
            p = self.points[self.current]
            t = self.player.position() / 1000
            if t >= p.clip_end - 0.1 and t <= p.clip_end + 0.5:
                self._play_range(p.clip_start, p.clip_end)
                return
        if self.current >= 0:   # 暫停後繼續播：還在這一段裡面，就照樣播到這段結尾停
            p = self.points[self.current]
            t = self.player.position() / 1000
            if p.clip_start - 0.5 <= t < p.clip_end - 0.1:
                self.stop_at, self._stop_from, self._stop_armed = p.clip_end, t, True
                self.player.play()
                return
        self.stop_at = None
        self.player.play()

    def _play_range(self, start, end):
        self.stop_at = end
        self._stop_from = start
        self._stop_armed = False
        self._stop_started = time.monotonic()
        self.seek(start)
        self.player.play()
        self.status.setText(f"播放 {fmt(start)} ～ {fmt(end)}（空白鍵暫停）")

    def play_segment(self):
        if self.current >= 0:
            p = self.points[self.current]
            self._play_range(p.clip_start, p.clip_end)

    def quick_check(self):
        """開頭 2 秒 → 跳到結尾前 2 秒 → 播到結尾停（規格第 6 節）。"""
        if self.current >= 0:
            p = self.points[self.current]
            if p.clip_end - p.clip_start > 5:
                self.quick_end_jump = (p.clip_start + 2, p.clip_end - 2)
            self._play_range(p.clip_start, p.clip_end)

    # ---- 編輯 ----
    def nudge(self, edge, delta):
        if self.current < 0:
            return
        p = self.points[self.current]
        self._snapshot()
        self._set_edge(p, edge, (p.clip_start if edge == "start" else p.clip_end) + delta)
        self.detail.active_edge = edge
        self._changed()
        self.seek(p.clip_start if edge == "start" else max(p.clip_start, p.clip_end - 1.5))
        self._edit_hint(p, edge)

    def _set_edge(self, p, edge, t):
        t = min(max(0.0, t), self.project.duration)
        if edge == "start":
            p.clip_start = round(min(t, p.clip_end - 0.2), 3)
        else:
            p.clip_end = round(max(t, p.clip_start + 0.2), 3)
        p.edited = True

    def _drag_edge(self, edge, t):
        if self.current >= 0:
            if not getattr(self, "_dragging", False):
                self._snapshot()
                self._dragging = True
                QTimer.singleShot(400, lambda: setattr(self, "_dragging", False))
            self._set_edge(self.points[self.current], edge, t)
            self._changed()
            self.seek(t)

    def toggle_edge(self):
        self.detail.active_edge = "end" if self.detail.active_edge == "start" else "start"
        self.detail.update()

    def set_edge_here(self, edge):
        if self.current >= 0:
            self._snapshot()
            self._set_edge(self.points[self.current], edge, self.player.position() / 1000)
            self.detail.active_edge = edge
            self._changed()
            self._edit_hint(self.points[self.current], edge)

    def _edit_hint(self, p, edge):
        t = p.clip_start if edge == "start" else p.clip_end
        self.status.setText(f"{'起點' if edge == 'start' else '終點'}改成 {fmt(t)}。"
                            "改錯了：Ctrl+Z 復原上一步，或 R 還原成 AI 原本的時間。")

    def decide(self, keep):
        if self.current >= 0:
            self._snapshot()
            p = self.points[self.current]
            p.keep = keep
            p.edited = True
            self._changed()
            self.step_segment(1)

    def add_segment(self):
        if not self.project:
            return
        self._snapshot()
        t = self.player.position() / 1000
        p = ProjectPoint(clip_start=round(t, 3), clip_end=round(min(self.project.duration, t + 6), 3),
                         toss=t + 1, last_hit=t + 5, confidence="", reasons=["手動新增"], edited=True)
        self.points.append(p)
        self.points.sort(key=lambda q: q.clip_start)
        self.current = self.points.index(p)
        self._changed()
        self.select(self.current)

    def title_card_dialog(self):
        if not self.project:
            QMessageBox.information(self, "片頭設定", "請先開啟影片或專案。")
            return
        from rally_editor.gui.dialogs import TitleCardDialog
        dlg = TitleCardDialog(self.project, self.player.position() / 1000, self)
        if dlg.exec():
            card = dlg.result_card()
            self.project.settings["title_card"] = card.to_dict()
            self.save()
            self.status.setText("片頭已設定，輸出時會加在最前面。" if card.enabled and card.has_content
                                else "片頭已儲存（目前不會加到輸出影片）。")

    # ---- 輸出 ----
    def export(self):
        if not self.project:
            return
        default = os.path.splitext(self.project.video)[0] + "_剪輯版.mp4"
        out, _ = QFileDialog.getSaveFileName(self, "合併輸出", default, "影片 (*.mp4)")
        if not out:
            return
        self.save()
        dlg = QProgressDialog("準備中…", None, 0, 1000, self)
        dlg.setWindowTitle("合併輸出")
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        dlg.setMinimumWidth(620)
        dlg.setStyleSheet("QLabel { font-size: 16px; } QProgressBar { min-height: 30px; font-size: 15px; }")
        bar = QProgressBar(dlg)
        bar.setRange(0, 1000)
        bar.setFormat("%p%")
        bar.setTextVisible(True)
        bar.setAlignment(Qt.AlignCenter)
        dlg.setBar(bar)
        dlg.setValue(0)
        dlg.show()
        started = time.monotonic()
        state = {"seg": "", "pct": 0.0}

        def refresh():
            pct = state["pct"]
            dlg.setValue(int(pct * 10))
            text = f"合併輸出中…（用原影片，畫質不變）\n{state['seg']}　{pct:.0f}%"
            elapsed = time.monotonic() - started
            if 3 < pct < 100 and elapsed > 5:
                left = elapsed * (100 - pct) / pct
                text += f"　預估還要 {int(left // 60)} 分 {int(left % 60):02d} 秒"
            dlg.setLabelText(text)

        bridge = self._export_bridge = _ProgressBridge()

        def on_progress(label, pct):
            if label:
                state["seg"] = label
            if pct >= 0:
                state["pct"] = pct
            refresh()
        bridge.progress.connect(on_progress)

        def finished(records):
            dlg.close()
            card = self.project.settings.get("title_card") or {}
            extra = f"\n片頭 {card.get('seconds', 3):g} 秒（片頭圖另存為 _片頭.png）" if card.get("enabled") and any(
                card.get(k) for k in ("title", "subtitle", "badge", "left_name", "right_name")) else ""
            QMessageBox.information(self, "完成", f"已輸出 {len(records)} 段：\n{out}{extra}\n時間碼清單在同一個資料夾。")

        def failed(msg):
            dlg.close()
            QMessageBox.warning(self, "輸出失敗", msg)

        self._background(lambda: export_project(
            self.project, out,
            progress=lambda i, n, seg: bridge.progress.emit(f"第 {i}/{n} 段", -1.0),
            percent=lambda p: bridge.progress.emit("", p)), finished, failed)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    # 影片畫面一律轉成一般記憶體中的影像（硬體解碼的畫面在某些 Windows 顯示卡上轉不出來，畫面會不動）
    os.environ.setdefault("QT_DISABLE_HW_TEXTURES_CONVERSION", "1")
    # 不用顯示卡解碼：使用者的 Windows 顯示卡解出來的畫面是綠色／不動（聲音正常）。
    # 播放的是 720p 預覽影片，用 CPU 解碼很輕鬆。"none" 不是有效的裝置名稱 → 硬體解碼清單為空。
    os.environ.setdefault("QT_FFMPEG_DECODING_HW_DEVICE_TYPES", "none")
    app = QApplication(sys.argv[:1])
    win = MainWindow(argv[0] if argv else None)
    win.show()
    playtest = os.environ.get("RALLY_GUI_PLAYTEST")
    if playtest:   # 自動測試：按「播放這段」，檢查畫面真的有在動，結果寫到檔案
        frames = []
        win.view.sink.videoFrameChanged.connect(
            lambda f: frames.append(not f.toImage().isNull() and not _looks_broken(f.toImage())))

        def start():
            frames.clear()
            win._start_pos = win.player.position()
            win.play_segment()

        def finish():
            images = [win.view.image.copy()]
            ok = sum(frames)
            with open(playtest, "w", encoding="utf-8") as f:
                f.write(f"frames={len(frames)} images={ok} pos_start={win._start_pos} "
                        f"pos_end={win.player.position()} state={win.player.playbackState().name}\n")
            images.clear()
            app.quit()
        waited = [0]

        def wait_ready():
            waited[0] += 1
            if getattr(win, "ready", False) or waited[0] > 240:
                QTimer.singleShot(2000, start)
                QTimer.singleShot(6000, finish)
            else:
                QTimer.singleShot(500, wait_ready)
        QTimer.singleShot(500, wait_ready)
    shot = os.environ.get("RALLY_GUI_SCREENSHOT")
    if shot:   # 開發用：自動截圖後結束
        def grab():
            win.grab().save(shot)
            app.quit()
        QTimer.singleShot(int(os.environ.get("RALLY_GUI_SCREENSHOT_DELAY", "5000")), grab)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
