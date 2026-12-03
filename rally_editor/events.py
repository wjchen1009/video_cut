"""裁判／計分板事件。只在鏡頭固定時使用：手持鏡頭的晃動會讓框內一直有變化（IMG_0453 實測）。

計分板（翻牌）：像人看計分板一樣，比較「之前」和「之後」的數字是否不同。
  每秒 5 格，取計分板框在 前 1 秒 和 後 1 秒 的中位數畫面（中位數會濾掉一閃而過的手），
  兩者差異大（灰階差 > 25 的像素超過 35%）= 真的翻了牌；4 秒內的算同一次，取差異最大的時間。
  只看「一陣動作」會把裁判的手在計分板前動、寫東西都算進去（IMG_7786 整場 159 次，太多）。
裁判（舉手）：每秒 10 格，裁判框內灰階變化超過 20 的像素比例；超過門檻（至少 10%，且至少中位數的
  6 倍）並持續 0.3 秒以上算一次事件，記錄開始時間。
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
    """依姿勢分析時的鏡頭追蹤結果，判斷鏡頭是否固定：99% 的時間球桌角點移動不超過 max_shift 像素。
    （用 99 百分位而不是最大值：整場只要有一格追蹤失誤，不該就整場放棄裁判／計分板。）"""
    from rally_editor.tracking import transform_points
    pts = np.array(cal.table)
    shifts = [np.abs(np.array(transform_points(f.homography, cal.table)) - pts).max()
              for f in frames if f.homography is not None]
    return bool(shifts) and float(np.percentile(shifts, 99)) <= max_shift


def detect_flips(video: str, cal: Calibration, size: tuple[int, int], start: float = 0.0,
                 end: float | None = None, fps: float = 5.0, window: float = 1.0,
                 threshold: float = 35.0, merge: float = 4.0) -> list[Event]:
    """計分板翻牌：前後中位數畫面比較（見檔案開頭說明）。"""
    b = cal.scoreboard
    if not b:
        return []
    sx, sy = size[0] / cal.frame_width, size[1] / cal.frame_height
    x, y, w, h = int(b.x * sx), int(b.y * sy), max(1, int(b.w * sx)), max(1, int(b.h * sy))
    times, crops = [], []
    duration = (end - start) if end is not None else 1e9
    for t, img in read_frames(video, start, duration, fps, size):
        times.append(t)
        crops.append(cv2.cvtColor(np.ascontiguousarray(img[y:y + h, x:x + w]), cv2.COLOR_RGB2GRAY).astype(np.int16))
    k = max(2, int(round(window * fps)))
    if len(crops) <= 2 * k:
        return []
    crops = np.array(crops)
    scores = np.zeros(len(times))
    for i in range(k, len(times) - k):
        before = np.median(crops[i - k:i - 1], axis=0)
        after = np.median(crops[i + 2:i + k + 1], axis=0)
        scores[i] = float((np.abs(after - before) > 25).mean() * 100)
    events: list[Event] = []
    for i in np.where(scores >= threshold)[0]:
        t = times[i]
        if events and t - events[-1].end <= merge:
            e = events[-1]
            e.end = t
            if scores[i] > e.peak:
                e.start, e.peak = t, float(scores[i])  # 取差異最大的時間
        else:
            events.append(Event("計分板", t, t, float(scores[i])))
    return events


def detect_events(video: str, cal: Calibration, size: tuple[int, int], start: float = 0.0,
                  end: float | None = None, fps: float = 10.0, min_duration: float = 0.3,
                  merge_gap: float = 0.5) -> list[Event]:
    """裁判舉手（畫面動作）＋計分板翻牌（前後比較）。"""
    flips = detect_flips(video, cal, size, start, end)
    boxes = {name: b for name, b in (("裁判", cal.umpire),) if b}
    if not boxes:
        return sorted((e for e in flips if e.start >= start + 0.5), key=lambda e: e.start)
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
    return sorted((e for e in events + flips if e.start >= start + 0.5), key=lambda e: e.start)
