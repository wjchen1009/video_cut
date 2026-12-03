"""選手篩選：依球桌標定，只保留主球桌附近的人。

用球桌四個角算透視換算（homography），把每個人腳下的點換算成「球桌座標」（公尺）：
  L：沿球桌長邊，0 ～ 2.74；W：沿短邊，0 ～ 1.525。
選手在球桌兩端（L 方向）可能退得很遠，側邊（W 方向）不會離太遠，所以兩個方向用不同的範圍。
注意：換算用的是桌面高度的平面，腳在地面上，換算結果會有偏差，範圍要留寬一點。
"""

import hashlib
import json
from dataclasses import asdict, dataclass

import numpy as np

from rally_editor.calibration import Calibration

TABLE_LENGTH = 2.74
TABLE_WIDTH = 1.525


def _homography(src: list[tuple[float, float]], dst: list[tuple[float, float]]) -> np.ndarray:
    rows = []
    for (x, y), (u, v) in zip(src, dst):
        rows.append([x, y, 1, 0, 0, 0, -u * x, -u * y, -u])
        rows.append([0, 0, 0, x, y, 1, -v * x, -v * y, -v])
    _, _, vt = np.linalg.svd(np.array(rows, dtype=np.float64))
    return vt[-1].reshape(3, 3) / vt[-1][-1]


def long_side(cal: Calibration) -> str:
    """球桌長邊是哪一邊："top"（左上→右上）或 "left"（左上→左下）。標定檔沒寫就依畫面上的長度猜。"""
    value = cal.extra.get("long_side", "auto")
    if value in ("top", "left"):
        return value
    (x0, y0), (x1, y1), (x2, y2), (x3, y3) = cal.table
    top = np.hypot(x1 - x0, y1 - y0) + np.hypot(x2 - x3, y2 - y3)
    left = np.hypot(x3 - x0, y3 - y0) + np.hypot(x2 - x1, y2 - y1)
    return "top" if top >= left else "left"


class TableGeometry:
    def __init__(self, cal: Calibration):
        self.cal = cal
        self.long_side = long_side(cal)
        # 左上→(0,0)、右上→(1,0)、右下→(1,1)、左下→(0,1)
        self._h = _homography(cal.table, [(0, 0), (1, 0), (1, 1), (0, 1)])

    def to_table(self, x: float, y: float) -> tuple[float, float]:
        """畫面座標 → 球桌座標（L, W 公尺）。"""
        u, v, w = self._h @ np.array([x, y, 1.0])
        a, b = u / w, v / w
        if self.long_side == "top":
            return a * TABLE_LENGTH, b * TABLE_WIDTH
        return b * TABLE_LENGTH, a * TABLE_WIDTH


@dataclass
class PlayerFilterSettings:
    end_margin: float = 4.0    # 球桌兩端外多遠以內（公尺）
    side_margin: float = 1.2   # 球桌側邊外多遠以內（公尺）
    max_players: int = 4       # 最多保留幾人（雙打 4 人），多的依離球桌中心遠近淘汰


def _in_polygon(x: float, y: float, poly) -> bool:
    inside = False
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def player_zones(cal: Calibration) -> list[list[tuple[float, float]]] | None:
    """標定檔選填的「兩端選手活動區域」（畫面座標多邊形）。
    鏡頭角度很低時（桌面在畫面上很扁），球桌座標換算誤差很大，改用這兩個區域判斷選手與端別。"""
    zones = cal.extra.get("player_zones")
    if not zones or len(zones) != 2:
        return None
    return [[(float(x), float(y)) for x, y in z] for z in zones]


def zone_of(cal: Calibration, box) -> int | None:
    """人在第幾個選手區域（0／1），用人框的腰部（框高一半）判斷；不在任何區域 → None。"""
    zones = player_zones(cal)
    if zones is None:
        return None
    x, y, w, h = box
    px, py = x + w / 2, y + h * 0.5
    for i, z in enumerate(zones):
        if _in_polygon(px, py, z):
            return i
    return None


class PlayerFilter:
    def __init__(self, cal: Calibration, settings: PlayerFilterSettings | None = None, tracker=None):
        """tracker（tracking.CameraTracker）：鏡頭會動時，每格先追蹤再篩選。"""
        self.cal = cal
        self.settings = settings or PlayerFilterSettings()
        self.geometry = TableGeometry(cal)
        self.tracker = tracker

    def at_frame(self, frame) -> tuple["PlayerFilter", np.ndarray | None]:
        """回傳適用於這一格的篩選器（標定已依鏡頭移動換算）與換算矩陣。"""
        if self.tracker is None:
            return self, None
        from rally_editor.tracking import transform_calibration
        h = self.tracker.track(frame)
        return PlayerFilter(transform_calibration(self.cal, h), self.settings), h

    def key(self) -> str:
        text = json.dumps({"cal": self.cal.to_dict(), "filter": asdict(self.settings),
                           "long_side": self.geometry.long_side, "tracking": self.tracker is not None},
                          sort_keys=True)
        return hashlib.sha1(text.encode()).hexdigest()[:10]

    def _in_umpire_box(self, box) -> bool:
        u = self.cal.umpire
        if not u:
            return False
        cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
        return u.x <= cx <= u.x + u.w and u.y <= cy <= u.y + u.h

    def table_position(self, box) -> tuple[float, float]:
        """人框底部中央（腳下）的球桌座標。"""
        x, y, w, h = box
        return self.geometry.to_table(x + w / 2, y + h)

    def distance(self, box) -> float | None:
        """離球桌區域的「標準化距離」；None 表示不在範圍內。"""
        if self._in_umpire_box(box):
            return None
        if player_zones(self.cal) is not None:
            # 有畫選手區域：在區域內就算，越大（越近鏡頭、越像主選手）越優先
            if zone_of(self.cal, box) is None:
                return None
            return 1.0 / (1.0 + box[2] * box[3])
        s = self.settings
        L, W = self.table_position(box)
        dl = max(0.0, -L, L - TABLE_LENGTH) / s.end_margin
        dw = max(0.0, -W, W - TABLE_WIDTH) / s.side_margin
        if dl > 1 or dw > 1:
            return None
        # 同樣在範圍內時，越靠近球桌中心越優先
        return max(dl, dw) + 1e-3 * np.hypot(L - TABLE_LENGTH / 2, W - TABLE_WIDTH / 2)

    def select_boxes(self, boxes: list) -> list[int]:
        """回傳要保留的人框索引（最多 max_players 個，依原順序）。"""
        scored = [(d, i) for i, b in enumerate(boxes) if (d := self.distance(b)) is not None]
        scored.sort()
        return sorted(i for _, i in scored[:self.settings.max_players])

    def select(self, people: list) -> list:
        return [people[i] for i in self.select_boxes([p.box for p in people])]
