"""切出對打區間：把逐格狀態整理成「每一分大致從幾秒到幾秒」。

1. 對打（R）和發球準備（S）都算「活動中」。
2. 活動中的片段之間，空檔短於 gap_fill 秒就補起來（對打中偶爾判斷失誤）。
3. 補完後短於 min_length 秒的片段去掉（雜訊）。
4. 找不到選手（?）的格子不算空檔也不算活動；若區間內大量是 ?，標記為需要檢查。

這裡得到的是大致範圍（約略 拋球 → 最後一拍），精確起訖點由任務 10 用聲音和姿勢修正。
"""

from dataclasses import dataclass

from rally_editor.states import RALLY, SERVE, UNKNOWN, FrameState


@dataclass
class RallySettings:
    gap_fill: float = 1.0      # 短於此秒數的空檔補起來
    min_length: float = 1.0    # 短於此秒數的片段去掉
    unknown_review: float = 0.3  # 區間內「找不到選手」比例超過此值 → 需要檢查


@dataclass
class RallyInterval:
    start: float               # 第一個活動格
    end: float                 # 最後一個活動格
    rally_ratio: float         # 區間內判為對打的比例
    unknown_ratio: float       # 區間內找不到選手的比例
    starts_at_video_start: bool = False  # 影片開頭就在對打（沒拍到發球）
    ends_at_video_end: bool = False
    needs_review: bool = False           # 開頭／結尾被截斷，或常常找不到選手

    @property
    def length(self) -> float:
        return self.end - self.start

    def review_reasons(self) -> list[str]:
        reasons = []
        if self.starts_at_video_start:
            reasons.append("影片開頭就在對打")
        if self.ends_at_video_end:
            reasons.append("影片結束時還在對打")
        if self.unknown_ratio > 0:
            reasons.append(f"{self.unknown_ratio:.0%} 的時間找不到選手")
        return reasons


def find_rallies(states: list[FrameState], settings: RallySettings | None = None,
                 duration: float | None = None) -> list[RallyInterval]:
    """duration：影片長度，用來判斷是否到影片結尾（只分析一部分時不要誤判成影片開頭／結尾）。"""
    s = settings or RallySettings()
    if not states:
        return []
    step = (states[-1].time - states[0].time) / max(1, len(states) - 1)
    at_video_start = states[0].time <= step + 1e-6
    at_video_end = duration is not None and states[-1].time >= duration - 2 * step
    active = [st.state in (RALLY, SERVE) for st in states]

    # 活動片段（索引範圍，含頭尾）
    segments: list[list[int]] = []
    for i, a in enumerate(active):
        if not a:
            continue
        if segments and (states[i].time - states[segments[-1][1]].time) <= s.gap_fill + 1e-6:
            segments[-1][1] = i
        else:
            segments.append([i, i])

    result = []
    for a, b in segments:
        length = states[b].time - states[a].time + step
        if length < s.min_length:
            continue
        window = states[a:b + 1]
        n = len(window)
        unknown = sum(st.state == UNKNOWN for st in window) / n
        r = RallyInterval(
            start=states[a].time, end=states[b].time,
            rally_ratio=sum(st.state == RALLY for st in window) / n,
            unknown_ratio=unknown if unknown > s.unknown_review else 0.0,
            starts_at_video_start=a == 0 and at_video_start,
            ends_at_video_end=b == len(states) - 1 and at_video_end)
        r.needs_review = bool(r.review_reasons())
        result.append(r)
    return result


def rough_clips(rallies: list[RallyInterval], duration: float,
                lead: float = 1.0, tail: float = 1.0) -> list[tuple[float, float]]:
    """大致的剪輯範圍：開始前 lead 秒、結束後 tail 秒（對應規則的「拋球前 1 秒」與情況 B「最後一拍後 1 秒」）。
    影片開頭就在對打的從 0 開始。"""
    clips = []
    for r in rallies:
        start = 0.0 if r.starts_at_video_start else max(0.0, r.start - lead)
        clips.append((start, min(duration, r.end + tail)))
    return clips
