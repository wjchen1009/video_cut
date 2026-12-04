"""時間軸：整場總覽（每段用顏色標信心）＋目前段落放大（可拖曳起點、終點）。"""

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QWidget

COLORS = {"🟢": QColor(46, 160, 67), "🟡": QColor(230, 160, 20), "🔴": QColor(215, 58, 73)}
DROPPED = QColor(120, 120, 120)
BG = QColor(32, 34, 38)


def fmt(t: float) -> str:
    m, s = divmod(max(0.0, t), 60)
    return f"{int(m)}:{s:04.1f}"


class OverviewTimeline(QWidget):
    """整場總覽。點一下 = 跳到那個時間（並選取最近的段）。"""
    seek = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(46)
        self.duration = 1.0
        self.points = []
        self.selected = -1
        self.position = 0.0

    def set_data(self, duration, points):
        self.duration, self.points = max(duration, 1e-3), points
        self.update()

    def _x(self, t):
        return 8 + (self.width() - 16) * t / self.duration

    def mousePressEvent(self, e):
        t = (e.position().x() - 8) / max(1, self.width() - 16) * self.duration
        self.seek.emit(min(max(t, 0.0), self.duration))

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), BG)
        h = self.height()
        p.fillRect(QRectF(8, h * 0.35, self.width() - 16, h * 0.3), QColor(60, 63, 70))
        for i, pt in enumerate(self.points):
            color = COLORS.get(pt.confidence, QColor(90, 140, 220)) if pt.keep else DROPPED
            r = QRectF(self._x(pt.clip_start), h * 0.2, max(2.0, self._x(pt.clip_end) - self._x(pt.clip_start)), h * 0.6)
            p.fillRect(r, color)
            if i == self.selected:
                p.setPen(QPen(Qt.white, 2))
                p.drawRect(r.adjusted(-1, -1, 1, 1))
        p.setPen(QPen(QColor(255, 255, 255), 2))
        x = self._x(self.position)
        p.drawLine(QPointF(x, 0), QPointF(x, h))
        p.setFont(QFont("", 8))
        p.setPen(QColor(200, 200, 200))
        for k in range(0, int(self.duration) + 1, 60 if self.duration > 300 else 10):
            p.drawText(QPointF(self._x(k) + 2, h - 2), fmt(k))


class DetailTimeline(QWidget):
    """目前段落放大：前後多顯示幾秒，畫聲音波形與擊球點；起點、終點可拖曳。"""
    edge_moved = Signal(str, float)   # ("start"|"end", 新時間)
    seek = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(110)
        self.setMouseTracking(True)
        self.start = self.end = 0.0
        self.view = (0.0, 10.0)
        self.position = 0.0
        self.active_edge = "start"
        self.confidence = ""
        self.keep = True
        self.wave = np.zeros(0)
        self.wave_rate = 50
        self.hits = []
        self._drag = None

    def set_segment(self, start, end, confidence, keep, margin=4.0):
        self.start, self.end, self.confidence, self.keep = start, end, confidence, keep
        self.view = (max(0.0, start - margin), end + margin)
        self.update()

    def _x(self, t):
        a, b = self.view
        return 10 + (self.width() - 20) * (t - a) / max(1e-3, b - a)

    def _t(self, x):
        a, b = self.view
        return a + (x - 10) / max(1, self.width() - 20) * (b - a)

    def mousePressEvent(self, e):
        x = e.position().x()
        for edge, t in (("start", self.start), ("end", self.end)):
            if abs(x - self._x(t)) < 8:
                self._drag = edge
                self.active_edge = edge
                self.update()
                return
        self.seek.emit(self._t(x))

    def mouseMoveEvent(self, e):
        x = e.position().x()
        if self._drag:
            self.edge_moved.emit(self._drag, round(self._t(x), 2))
        near = any(abs(x - self._x(t)) < 8 for t in (self.start, self.end))
        self.setCursor(Qt.SizeHorCursor if near or self._drag else Qt.ArrowCursor)

    def mouseReleaseEvent(self, _):
        self._drag = None

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), BG)
        h, w = self.height(), self.width()
        a, b = self.view
        # 保留範圍
        color = COLORS.get(self.confidence, QColor(90, 140, 220)) if self.keep else DROPPED
        fill = QColor(color)
        fill.setAlpha(70)
        p.fillRect(QRectF(self._x(self.start), 18, self._x(self.end) - self._x(self.start), h - 36), fill)
        # 波形
        if len(self.wave):
            i0, i1 = int(a * self.wave_rate), int(b * self.wave_rate)
            seg = self.wave[max(0, i0):max(0, i1)]
            p.setPen(QPen(QColor(150, 190, 230), 1))
            mid = h / 2
            for k, v in enumerate(seg):
                x = self._x((max(0, i0) + k) / self.wave_rate)
                p.drawLine(QPointF(x, mid - v * (h / 2 - 22)), QPointF(x, mid + v * (h / 2 - 22)))
        # 擊球點
        p.setPen(QPen(QColor(255, 230, 120), 1))
        for t in self.hits:
            if a <= t <= b:
                p.drawLine(QPointF(self._x(t), h - 18), QPointF(self._x(t), h - 8))
        # 刻度
        p.setFont(QFont("", 8))
        p.setPen(QColor(190, 190, 190))
        for k in range(int(a), int(b) + 1):
            x = self._x(k)
            p.drawLine(QPointF(x, 0), QPointF(x, 5))
            if k % 2 == 0:
                p.drawText(QPointF(x + 2, 14), fmt(k))
        # 起點、終點把手
        for edge, t in (("start", self.start), ("end", self.end)):
            active = edge == self.active_edge
            p.setPen(QPen(QColor(255, 255, 255) if active else QColor(200, 200, 200), 3 if active else 2))
            x = self._x(t)
            p.drawLine(QPointF(x, 16), QPointF(x, h - 16))
            p.drawText(QPointF(x + 4 if edge == "start" else x - 52, h - 4),
                       ("起點 " if edge == "start" else "終點 ") + fmt(t))
        # 播放位置
        p.setPen(QPen(QColor(255, 80, 80), 2))
        p.drawLine(QPointF(self._x(self.position), 0), QPointF(self._x(self.position), h))
