"""選手區域的畫面動作量：不必認出人，只看兩端選手區域裡有多少像素在變化。

用在「找人模型漏掉選手」的情況（例如側面低角度，遠端選手被近端選手擋住）：
只要兩個選手區域同時有動作，就是有人在球桌兩端活動。
只有標定檔有 player_zones 時使用。
"""

import cv2
import numpy as np

from rally_editor.calibration import Calibration
from rally_editor.pose import read_frames

SCALE = 0.25          # 縮小計算
DIFF_LEVEL = 20       # 灰階差超過此值算「有變化」


def zone_motion(video: str, cal: Calibration, size: tuple[int, int], start: float = 0.0,
                end: float | None = None, fps: float = 10.0) -> list[tuple[float, list[float]]]:
    """回傳 [(時間, [區域1 變化比例%, 區域2 變化比例%])]。不做鏡頭追蹤（區域固定在標定位置）。"""
    duration = (end - start) if end is not None else 1e9
    masks, prev, rows = None, None, []
    for t, img in read_frames(video, start, duration, fps, size):
        g = cv2.cvtColor(cv2.resize(img, None, fx=SCALE, fy=SCALE, interpolation=cv2.INTER_AREA),
                         cv2.COLOR_RGB2GRAY).astype(np.int16)
        if masks is None:
            sx, sy = g.shape[1] / cal.frame_width, g.shape[0] / cal.frame_height
            masks = []
            for z in cal.extra["player_zones"]:
                m = np.zeros(g.shape, np.uint8)
                cv2.fillPoly(m, [(np.array(z) * [sx, sy]).astype(np.int32)], 1)
                masks.append(m.astype(bool))
        if prev is not None:
            changed = np.abs(g - prev) > DIFF_LEVEL
            rows.append((t, [float(changed[m].mean() * 100) if m.any() else 0.0 for m in masks]))
        prev = g
    return rows


def motion_at(rows: list[tuple[float, list[float]]], t: float, window: float = 0.5) -> list[float] | None:
    """時間 t 前後 window/2 秒內的平均動作量。"""
    vals = [m for tt, m in rows if abs(tt - t) <= window / 2]
    return list(np.mean(vals, axis=0)) if vals else None
