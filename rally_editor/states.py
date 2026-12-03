"""選手狀態判斷：每一個取樣格判斷 對打／發球準備／空檔。

每位選手（已依球桌篩選）先算姿勢特徵：
  - 膝蓋角度（髖–膝–踝）：準備姿勢膝蓋彎曲
  - 上身前傾角度（髖中點→肩中點 與垂直線的夾角）
  - 是否彎腰撿東西（上身前傾很多且手腕低於膝蓋）
  - 動作量：和前一格同一人的關節點位移（已扣除鏡頭移動，以身高為單位）
「準備姿勢」＝膝蓋彎曲或上身前傾，且不是在撿東西。

整格的狀態：
  - 球桌兩端都有準備姿勢的選手 → 動作量大 = 對打（RALLY），動作量小 = 發球準備（SERVE）
  - 有選手但不符合 → 空檔（IDLE）
  - 找不到選手 → 未知（UNKNOWN）
"""

import csv
from dataclasses import dataclass, field

import numpy as np

from rally_editor.calibration import Calibration
from rally_editor.players import TABLE_LENGTH, TableGeometry, player_zones, zone_of
from rally_editor.pose import FramePoses

RALLY, SERVE, IDLE, UNKNOWN = "rally", "serve", "idle", "unknown"
SYMBOLS = {RALLY: "R", SERVE: "S", IDLE: ".", UNKNOWN: "?"}

# MediaPipe Pose 關節點編號
NOSE, L_SH, R_SH, L_WR, R_WR, L_HIP, R_HIP, L_KNEE, R_KNEE, L_ANK, R_ANK = 0, 11, 12, 15, 16, 23, 24, 25, 26, 27, 28
BODY = [L_SH, R_SH, L_HIP, R_HIP, L_KNEE, R_KNEE, L_ANK, R_ANK, L_WR, R_WR]


@dataclass
class StateSettings:
    knee_bent: float = 164.0     # 膝蓋角度小於此值算彎曲（度）；高角度拍攝時彎曲看起來不明顯
    lean_ready: float = 20.0     # 上身前傾超過此值算準備姿勢（度）
    lean_pickup: float = 50.0    # 前傾超過此值且手腕低於膝蓋 → 撿東西
    motion_rally: float = 0.06   # 平均動作量（身高/格）超過此值 → 對打，否則發球準備
    motion_window: float = 0.6   # 動作量平滑的時間窗（秒）
    smooth_frames: int = 3       # 狀態中位數平滑的格數（奇數）
    min_visibility: float = 0.5
    zone_motion_min: float = 3.0 # （有選手區域時）一端準備姿勢、另一端找不到人：兩區域動作量都超過此值（%）也算對打
    zone_continue: float = 3.0   # （有選手區域時）對打後兩區域仍持續有動作，最多再延續幾秒


@dataclass
class PlayerFeatures:
    end: int                 # 0 或 1：在球桌哪一端
    knee: float | None       # 膝蓋角度
    lean: float | None       # 前傾角度
    pickup: bool
    ready: bool
    motion: float | None     # 和前一格的動作量


@dataclass
class FrameState:
    time: float
    state: str
    raw_state: str
    motion: float            # 平滑後的動作量
    players: list[PlayerFeatures] = field(default_factory=list)


def _angle(a, b, c) -> float:
    v1, v2 = a - b, c - b
    cos = np.dot(v1, v2) / (np.linalg.norm(v1) * np.linalg.norm(v2) + 1e-9)
    return float(np.degrees(np.arccos(np.clip(cos, -1, 1))))


def _to_reference(points: np.ndarray, h: np.ndarray | None) -> np.ndarray:
    """畫面座標 → 標定參考畫面座標（扣除鏡頭移動）。"""
    if h is None:
        return points
    inv = np.linalg.inv(h)
    p = np.c_[points, np.ones(len(points))] @ inv.T
    return p[:, :2] / p[:, 2:3]


def _features(lm: np.ndarray, s: StateSettings) -> tuple[float | None, float | None, bool]:
    vis = lm[:, 2] >= s.min_visibility
    pts = lm[:, :2]
    knees = [_angle(pts[h], pts[k], pts[a]) for h, k, a in ((L_HIP, L_KNEE, L_ANK), (R_HIP, R_KNEE, R_ANK))
             if vis[h] and vis[k] and vis[a]]
    knee = float(np.mean(knees)) if knees else None
    lean = None
    if vis[[L_SH, R_SH, L_HIP, R_HIP]].all():
        up = (pts[L_SH] + pts[R_SH]) / 2 - (pts[L_HIP] + pts[R_HIP]) / 2
        lean = float(np.degrees(np.arctan2(abs(up[0]), -up[1])))  # 0 = 直立
    pickup = False
    if lean is not None and lean > s.lean_pickup:
        knee_y = np.mean([pts[k, 1] for k in (L_KNEE, R_KNEE) if vis[k]] or [np.inf])
        pickup = any(vis[w] and pts[w, 1] > knee_y for w in (L_WR, R_WR))
    return knee, lean, pickup


def classify(frames: list[FramePoses], cal: Calibration, settings: StateSettings | None = None,
             zone_motion: list | None = None) -> list[FrameState]:
    """依選手姿勢判斷每格狀態。frames 應是已經過選手篩選的姿勢結果。
    zone_motion（motion.zone_motion 的結果，有選手區域時才有）：補救找人模型漏掉選手的情況。"""
    from rally_editor.motion import motion_at
    from rally_editor.tracking import transform_calibration
    s = settings or StateSettings()
    results: list[FrameState] = []
    prev: list[tuple[np.ndarray, np.ndarray]] = []  # 上一格每人的（參考座標腳點, 參考座標關節點）
    raw_motion = []
    for f in frames:
        frame_cal = transform_calibration(cal, f.homography) if f.homography is not None else cal
        geometry = TableGeometry(frame_cal)
        players, current = [], []
        for p in f.people:
            x, y, w, hgt = p.box
            if player_zones(frame_cal) is not None:
                end = zone_of(frame_cal, p.box)
                end = 0 if end is None else end
            else:
                L, _ = geometry.to_table(x + w / 2, y + hgt)
                end = 0 if L < TABLE_LENGTH / 2 else 1
            if p.landmarks is None:
                players.append(PlayerFeatures(end, None, None, False, False, None))
                continue
            knee, lean, pickup = _features(p.landmarks, s)
            ready = not pickup and ((knee is not None and knee < s.knee_bent)
                                    or (lean is not None and lean > s.lean_ready))
            # 動作量：和上一格最近的人比較（參考畫面座標，以身高為單位）
            ref = _to_reference(p.landmarks[BODY, :2].astype(np.float64), f.homography)
            foot = ref[6:8].mean(axis=0)
            height = max(1.0, float(np.ptp(ref[:, 1])))
            motion = None
            if prev:
                j = int(np.argmin([np.linalg.norm(foot - pf) for pf, _ in prev]))
                if np.linalg.norm(foot - prev[j][0]) < height:
                    motion = float(np.mean(np.linalg.norm(ref - prev[j][1], axis=1)) / height)
            current.append((foot, ref))
            players.append(PlayerFeatures(end, knee, lean, pickup, ready, motion))
        prev = current
        motions = [p.motion for p in players if p.motion is not None]
        raw_motion.append(float(np.mean(motions)) if motions else np.nan)
        results.append(FrameState(f.time, UNKNOWN, UNKNOWN, 0.0, players))

    # 動作量在時間窗內平滑
    if len(frames) > 1:
        step = np.median(np.diff([f.time for f in frames]))
        half = max(0, int(round(s.motion_window / step / 2)))
    else:
        half = 0
    arr = np.array(raw_motion)
    for i, r in enumerate(results):
        window = arr[max(0, i - half):i + half + 1]
        window = window[~np.isnan(window)]
        r.motion = float(window.mean()) if len(window) else 0.0
        if not r.players:
            r.raw_state = UNKNOWN
        elif {p.end for p in r.players if p.ready} == {0, 1}:
            r.raw_state = RALLY if r.motion >= s.motion_rally else SERVE
        elif zone_motion and _one_end_missing(r) and _both_zones_moving(zone_motion, r.time, s):
            r.raw_state = RALLY   # 一端在準備姿勢、另一端找不到人但區域裡有動作（被擋住）
        else:
            r.raw_state = IDLE

    # 有選手區域時：對打之後兩個區域都還在動 → 延續對打（姿勢判斷常提早結束，例如選手站直回球）
    if zone_motion:
        last_rally = None
        for r in results:
            if r.raw_state == RALLY:
                last_rally = r.time
            elif (last_rally is not None and r.time - last_rally <= s.zone_continue and r.players
                  and _both_zones_moving(zone_motion, r.time, s)):
                r.raw_state = RALLY
            else:
                last_rally = None

    # 狀態平滑（多數決）
    k = max(1, s.smooth_frames) // 2
    for i, r in enumerate(results):
        window = [x.raw_state for x in results[max(0, i - k):i + k + 1]]
        r.state = max(set(window), key=lambda v: (window.count(v), v == r.raw_state))
    return results


def _one_end_missing(r: FrameState) -> bool:
    ready = {p.end for p in r.players if p.ready}
    present = {p.end for p in r.players}
    return len(ready) == 1 and len(present) == 1


def _both_zones_moving(zone_motion, t: float, s: StateSettings) -> bool:
    from rally_editor.motion import motion_at
    m = motion_at(zone_motion, t)
    return m is not None and min(m) >= s.zone_motion_min


def timeline(states: list[FrameState], per_line: float = 10.0) -> str:
    """文字時間軸：R 對打、S 發球準備、. 空檔、? 未知。"""
    lines, current, line_start = [], "", None
    for st in states:
        if line_start is None or st.time >= line_start + per_line - 1e-6:
            if current:
                lines.append(current)
            line_start = (st.time // per_line) * per_line
            current = f"{line_start:6.1f}s |"
        current += SYMBOLS[st.state]
    if current:
        lines.append(current)
    return "\n".join(lines)


def write_states_csv(states: list[FrameState], path: str) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["時間(秒)", "狀態", "原始狀態", "動作量", "人數", "準備姿勢人數", "兩端準備",
                    "膝蓋角度", "前傾角度"])
        for st in states:
            ready = [p for p in st.players if p.ready]
            fmt = lambda vals: " ".join(f"{v:.0f}" if v is not None else "-" for v in vals)
            w.writerow([f"{st.time:.2f}", st.state, st.raw_state, f"{st.motion:.3f}", len(st.players),
                        len(ready), "是" if {p.end for p in ready} == {0, 1} else "",
                        fmt(p.knee for p in st.players), fmt(p.lean for p in st.players)])
