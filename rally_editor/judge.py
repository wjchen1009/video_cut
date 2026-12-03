"""像人一樣判斷「是不是在打球」：證據加分 ＋ 看前後文 ＋ 常識。

舊做法（states.classify → rallies.find_rallies）是一連串「而且」條件，任何一項不成立就判成空檔，
例如遠端選手被擋住、找人模型漏掉，整分就不見了。人不是這樣看比賽的。新的做法：

1. 證據加分：每一格把各種線索加總成「在打球」的分數（正 = 像在打球、負 = 像空檔），
   每個線索的分量 = 它在「對打中」和「沒在打」時出現比例的對數比（越能分辨，分量越大），
   沒有任何單一線索能否決。線索：兩端都準備、一端準備另一端看不到、大家站直、撿東西、
   球桌附近沒人、兩個選手區域都在動、附近有擊球節奏。
2. 看前後文：把整段影片當成「打球中 ↔ 沒在打」兩種狀態的流程（Viterbi），
   切換狀態要付出代價，所以短暫的看不清楚、判斷失誤不會讓狀態跳來跳去。
3. 常識：
   - 兩段之間不到 min_gap 秒、而且中間沒有裁判／計分板動作 → 同一分（現實中不可能這麼快就發下一球）
   - 中間有翻牌或裁判動作 → 一定是兩分
   - 太短的段（< min_length）去掉，除非有擊球聲或裁判／計分板動作證明真的打了
"""

from dataclasses import dataclass

import numpy as np

from rally_editor.rallies import RallyInterval
from rally_editor.states import UNKNOWN, FrameState


CUES = ["both_ready", "one_hidden", "upright", "pickup", "nobody", "zones", "rhythm"]

# 每個線索「對打中出現的比例 / 沒在打時出現的比例」，由 3 支測試影片（IMG_0453、IMG_0457、Test）統計。
# 分數 = log(P(線索|對打) / P(線索|沒在打))；線索沒出現時用 log((1−P對打) / (1−P沒在打))。
# 這就是「每個線索依它實際的可信度給分量」：常常在兩分之間也出現的線索（例如擊球聲）分量就很小。
# 之後可以用 learn_cue_rates() 從使用者修正過的專案重新統計。
DEFAULT_CUE_RATES = {
    #              (對打中, 沒在打)   ← learn_cue_rates() 從 3 支測試影片的參考答案統計（1,015 格）
    "both_ready": (0.53, 0.17),
    "one_hidden": (0.05, 0.07),
    "upright":    (0.13, 0.30),
    "pickup":     (0.02, 0.02),
    "nobody":     (0.02, 0.09),
    "zones":      (0.69, 0.33),   # 只在有選手區域時使用
    "rhythm":     (0.70, 0.66),   # 只在有聲音時使用；兩分之間也很吵，所以幾乎沒有分量
}


@dataclass
class JudgeSettings:
    cue_rates: dict | None = None
    prior_play: float = 0.30     # 一場比賽大約多少比例的時間在打球
    switch_cost: float = 4.0     # 切換狀態的代價（越大越不容易跳來跳去）
    min_gap: float = 4.0         # 兩段間隔小於此秒數且中間沒有事件 → 同一分
    min_length: float = 1.2      # 短於此秒數的段去掉（除非有證據）
    zone_motion_min: float = 3.0
    rhythm_window: float = 0.8
    rhythm_hits: int = 3

    def rates(self) -> dict:
        return self.cue_rates or DEFAULT_CUE_RATES


def frame_cues(st: FrameState, settings: JudgeSettings, zone_motion=None, hits_arr=None) -> dict:
    """這一格每個線索有沒有出現；None = 這支影片沒有這種資訊（例如沒有聲音、沒標選手區域）。"""
    from rally_editor.motion import motion_at
    ready = {p.end for p in st.players if p.ready}
    present = {p.end for p in st.players}
    cues = {
        "both_ready": ready == {0, 1},
        "one_hidden": len(ready) == 1 and len(present) == 1,
        "upright": bool(st.players) and not ready,
        "pickup": any(p.pickup for p in st.players),
        "nobody": not st.players,
        "zones": None, "rhythm": None,
    }
    if zone_motion:
        m = motion_at(zone_motion, st.time)
        cues["zones"] = m is not None and min(m) >= settings.zone_motion_min
    if hits_arr is not None:
        cues["rhythm"] = int(np.sum(np.abs(hits_arr - st.time) <= settings.rhythm_window)) >= settings.rhythm_hits
    return cues


def frame_scores(states: list[FrameState], settings: JudgeSettings, zone_motion=None,
                 hits: list[float] | None = None) -> np.ndarray:
    rates = settings.rates()
    hits_arr = np.array(hits) if hits is not None else None
    prior = np.log(settings.prior_play / (1 - settings.prior_play))
    scores = []
    for st in states:
        score = prior
        for cue, present in frame_cues(st, settings, zone_motion, hits_arr).items():
            if present is None:
                continue
            p_in, p_out = rates[cue]
            score += np.log(p_in / p_out) if present else np.log((1 - p_in) / (1 - p_out))
        scores.append(score)
    return np.array(scores)


def learn_cue_rates(samples: list[tuple[dict, bool]], smoothing: float = 1.0) -> dict:
    """從（線索, 是否在打球）樣本統計每個線索的出現比例（加上平滑，避免 0）。
    樣本可以來自有參考答案的影片，或使用者修正過的專案。"""
    rates = {}
    for cue in CUES:
        n = {True: [0.0, 0.0], False: [0.0, 0.0]}  # [出現次數, 總數]
        for cues, playing in samples:
            if cues.get(cue) is None:
                continue
            n[playing][0] += bool(cues[cue])
            n[playing][1] += 1
        if n[True][1] and n[False][1]:
            rates[cue] = tuple((n[k][0] + smoothing) / (n[k][1] + 2 * smoothing) for k in (True, False))
        else:
            rates[cue] = DEFAULT_CUE_RATES[cue]
    return rates


def viterbi_play(scores: np.ndarray, switch_cost: float) -> np.ndarray:
    """兩狀態（0 = 沒在打、1 = 打球中）。在打球狀態每格得 score 分、沒在打得 −score 分，切換扣 switch_cost。"""
    n = len(scores)
    if n == 0:
        return np.zeros(0, dtype=bool)
    best = np.array([-scores[0], scores[0]], dtype=float)
    back = np.zeros((n, 2), dtype=np.int8)
    for i in range(1, n):
        new = np.empty(2)
        for state, gain in ((0, -scores[i]), (1, scores[i])):
            stay, switch = best[state], best[1 - state] - switch_cost
            back[i, state] = state if stay >= switch else 1 - state
            new[state] = max(stay, switch) + gain
        best = new
    path = np.zeros(n, dtype=np.int8)
    path[-1] = int(np.argmax(best))
    for i in range(n - 1, 0, -1):
        path[i - 1] = back[i, path[i]]
    return path.astype(bool)


def judge_rallies(states: list[FrameState], settings: JudgeSettings | None = None, zone_motion=None,
                  hits: list[float] | None = None, event_times: list[float] | None = None,
                  duration: float | None = None, video_start_grace: float = 2.5) -> list[RallyInterval]:
    s = settings or JudgeSettings()
    if not states:
        return []
    times = np.array([st.time for st in states])
    step = float(np.median(np.diff(times))) if len(times) > 1 else 0.2
    scores = frame_scores(states, s, zone_motion, hits)
    play = viterbi_play(scores, s.switch_cost)

    segs, i = [], 0
    while i < len(play):
        if play[i]:
            j = i
            while j + 1 < len(play) and play[j + 1]:
                j += 1
            segs.append([i, j])
            i = j + 1
        else:
            i += 1

    events = sorted(event_times or [])
    # 常識：間隔很短、中間沒有裁判／計分板動作 → 同一分
    merged: list[list[int]] = []
    for a, b in segs:
        if merged:
            pa, pb = merged[-1]
            gap = times[a] - times[pb]
            had_event = any(times[pb] - 0.5 <= e <= times[a] for e in events)
            if gap < s.min_gap and not had_event:
                merged[-1][1] = b
                continue
        merged.append([a, b])

    hits_arr = np.array(hits or [])
    at_video_start = times[0] <= step + 1e-6
    at_video_end = duration is not None and times[-1] >= duration - 2 * step
    result = []
    for a, b in merged:
        length = times[b] - times[a] + step
        if length < s.min_length:
            evidence = (len(hits_arr) and np.sum((hits_arr >= times[a]) & (hits_arr <= times[b] + 0.5)) >= 2) \
                or any(times[b] <= e <= times[b] + 3.0 for e in events)
            if not evidence:
                continue
        window = states[a:b + 1]
        unknown = sum(st.state == UNKNOWN or not st.players for st in window) / len(window)
        r = RallyInterval(
            start=float(times[a]), end=float(times[b]),
            rally_ratio=float(np.mean(scores[a:b + 1] > 0)),
            unknown_ratio=unknown if unknown > 0.3 else 0.0,
            starts_at_video_start=at_video_start and times[a] - times[0] <= video_start_grace,
            ends_at_video_end=b == len(states) - 1 and at_video_end)
        r.needs_review = bool(r.review_reasons())
        result.append(r)
    return result
