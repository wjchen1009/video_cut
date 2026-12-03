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
    unknown_fill: float = 2.0    # 活動片段之間只有「找不到選手」（不是空檔）時，最長補多久
    video_start_grace: float = 2.5  # 影片開頭幾秒內就開始的分，視為「影片開頭就在對打」（從 0 秒剪）


def merge_close(rallies: list["RallyInterval"], event_times: list[float] | None = None,
                min_gap: float = 4.0) -> list["RallyInterval"]:
    """常識：兩分之間不可能不到幾秒就發下一球（要撿球、走回發球位置）。
    兩段間隔小於 min_gap 秒、而且中間沒有裁判／計分板動作 → 其實是同一分被切成兩段，合併。
    中間有翻牌或裁判動作 → 一定是兩分，不合併。"""
    events = sorted(event_times or [])
    result: list[RallyInterval] = []
    for r in rallies:
        if result:
            prev = result[-1]
            had_event = any(prev.end - 0.5 <= e <= r.start for e in events)
            if r.start - prev.end < min_gap and not had_event:
                result[-1] = RallyInterval(
                    prev.start, r.end,
                    (prev.rally_ratio * prev.length + r.rally_ratio * r.length) / max(1e-6, prev.length + r.length),
                    max(prev.unknown_ratio, r.unknown_ratio), prev.starts_at_video_start, r.ends_at_video_end)
                result[-1].needs_review = bool(result[-1].review_reasons())
                continue
        result.append(r)
    return result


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
                 duration: float | None = None, confirm_times: list[float] | None = None) -> list[RallyInterval]:
    """duration：影片長度，用來判斷是否到影片結尾（只分析一部分時不要誤判成影片開頭／結尾）。
    confirm_times：裁判／計分板事件時間；太短的片段若 3 秒內接著有事件，仍然保留（事件證明這一分有打）。"""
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
        if segments:
            prev = segments[-1][1]
            gap = states[i].time - states[prev].time
            only_unknown = all(st.state == UNKNOWN for st in states[prev + 1:i])
            if gap <= s.gap_fill + 1e-6 or (only_unknown and gap <= s.unknown_fill + 1e-6):
                segments[-1][1] = i
                continue
        segments.append([i, i])

    result = []
    for a, b in segments:
        length = states[b].time - states[a].time + step
        confirmed = any(states[b].time <= t <= states[b].time + 3.0 for t in confirm_times or [])
        if length < s.min_length and not (confirmed and length >= 2 * step):
            continue
        window = states[a:b + 1]
        n = len(window)
        unknown = sum(st.state == UNKNOWN for st in window) / n
        r = RallyInterval(
            start=states[a].time, end=states[b].time,
            rally_ratio=sum(st.state == RALLY for st in window) / n,
            unknown_ratio=unknown if unknown > s.unknown_review else 0.0,
            starts_at_video_start=at_video_start and states[a].time - states[0].time <= s.video_start_grace,
            ends_at_video_end=b == len(states) - 1 and at_video_end)
        r.needs_review = bool(r.review_reasons())
        result.append(r)
    return result

