"""裁判／計分板事件：在標定的裁判框、計分板框內偵測「一陣明顯的動作」（舉手、翻牌）。

做法：每秒 10 格，計算框內灰階變化超過 20 的像素比例；超過門檻（至少 10%，且至少中位數的 6 倍）
並持續 0.3 秒以上的一段算一次事件，記錄開始時間。
只在鏡頭固定時使用：手持鏡頭的晃動會讓框內一直有變化（IMG_0453 實測），誤判太多。
"""

from dataclasses import dataclass

import cv2
import numpy as np

from rally_editor.calibration import Calibration
from rally_editor.pose import read_frames

DIFF_LEVEL = 20


@dataclass
class Event:
    source: str      # "裁判" / "計分板"
    start: float     # 開始時間（原影片秒數）
    end: float
    peak: float      # 最大變化比例（%）


def camera_is_static(frames, cal: Calibration, max_shift: float = 8.0) -> bool:
    """依姿勢分析時的鏡頭追蹤結果，判斷鏡頭是否固定（球桌角點最多移動 max_shift 像素）。"""
    from rally_editor.tracking import transform_points
    pts = np.array(cal.table)
    shifts = [np.abs(np.array(transform_points(f.homography, cal.table)) - pts).max()
              for f in frames if f.homography is not None]
    return bool(shifts) and max(shifts) <= max_shift


def detect_events(video: str, cal: Calibration, size: tuple[int, int], start: float = 0.0,
                  end: float | None = None, fps: float = 10.0, min_duration: float = 0.3,
                  merge_gap: float = 0.5) -> list[Event]:
    boxes = {name: b for name, b in (("裁判", cal.umpire), ("計分板", cal.scoreboard)) if b}
    if not boxes:
        return []
    sx, sy = size[0] / cal.frame_width, size[1] / cal.frame_height
    rects = {n: (int(b.x * sx), int(b.y * sy), max(1, int(b.w * sx)), max(1, int(b.h * sy))) for n, b in boxes.items()}
    series = {n: [] for n in rects}
    prev = None
    duration = (end - start) if end is not None else 1e9
    for t, img in read_frames(video, start, duration, fps, size):
        g = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY).astype(np.int16)
        if prev is not None:
            for n, (x, y, w, h) in rects.items():
                series[n].append((t, float((np.abs(g[y:y + h, x:x + w] - prev[y:y + h, x:x + w]) > DIFF_LEVEL).mean() * 100)))
        prev = g
    events = []
    for n, vals in series.items():
        if not vals:
            continue
        v = np.array([x for _, x in vals])
        thr = max(10.0, 6 * float(np.median(v)))
        run = None
        for t, x in vals + [(vals[-1][0] + 1, 0.0)]:
            if x >= thr:
                if run and t - run[1] <= merge_gap:
                    run = [run[0], t, max(run[2], x)]
                else:
                    if run and run[1] - run[0] >= min_duration:
                        events.append(Event(n, run[0], run[1], run[2]))
                    run = [t, t, x]
        if run and run[1] - run[0] >= min_duration:
            events.append(Event(n, run[0], run[1], run[2]))
    # 分析開頭 0.5 秒內的變化多半是錄影開始的畫面變動，不算
    return sorted((e for e in events if e.start >= start + 0.5), key=lambda e: e.start)
