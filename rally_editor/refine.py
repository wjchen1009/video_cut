"""精修每一分的起訖點，套用剪輯規則的秒數。

最後一拍：在姿勢判斷的結束時間往前 1 秒內，找最後一聲擊球（兩分之間撿球、拍球、隔壁桌也有聲音，
  所以一定要先用姿勢圈出範圍）。沒有聲音時用姿勢的結束時間。
拋球：
  - 姿勢：對打區間的開始（兩端選手都擺好準備姿勢）。
  - 聲音：開始時間前後 1.5 秒內，前面安靜至少 0.8 秒的最後一聲擊球 = 發球，拋球約在 0.5 秒前。
  - 兩者取較早的：寧可多留一點發球前的畫面，也不要把發球剪掉。相差超過 1 秒時記在備註。
剪輯範圍：拋球前 1 秒 → 最後一拍後 1 秒（情況 B）。

情況 A（裁判舉手／翻計分板）：只在鏡頭固定、且標定了裁判／計分板框時使用（events.py）。
  最後一拍附近（前 2 秒～後 3.5 秒，且在下一分開始前）最早的事件，以及它之後 1.5 秒內的事件
  算同一次反應（裁判舉手、翻牌）；取其中較晚的開始時間，剪輯結束 = 該時間 + 1.5 秒。沒有聲音時，最後一拍改估為「最早的事件 − 0.5 秒」。
  手持鏡頭（IMG_0453 實測）框內畫面一直在變，誤判太多，維持情況 B。
"""

from dataclasses import dataclass, field

from rally_editor.rallies import RallyInterval


@dataclass
class RefineSettings:
    lead: float = 1.0            # 拋球前幾秒開始（規則）
    tail_case_b: float = 1.0     # 情況 B：最後一拍後幾秒結束（規則）
    tail_case_a: float = 1.5     # 情況 A：裁判舉手／翻牌後幾秒結束（規則）
    event_before: float = 2.0    # 事件可以比估計的最後一拍早多少秒（沒有聲音時最後一拍估計常偏晚）
    event_cluster: float = 1.5   # 第一個事件之後幾秒內的事件算同一次反應
    event_after: float = 3.5     # 事件最晚在最後一拍後幾秒
    event_to_last_hit: float = 0.5  # 沒有聲音時：最後一拍 ≈ 最早事件 − 此秒數
    last_hit_back: float = 1.0   # 最後一拍：姿勢結束時間往前找幾秒
    last_hit_fwd: float = 0.1    # 最後一拍：姿勢結束時間往後容許幾秒
    trailing_gap: float = 0.7    # 最後幾聲和前一聲間隔超過此秒數 → 視為打完後的零星聲音（球落地、撿球）
    trailing_max: float = 2.0    # 最多往前修掉幾秒
    serve_window: float = 1.5    # 發球：姿勢開始時間前後幾秒內找
    serve_silence: float = 0.8   # 發球聲前面要安靜多久
    toss_before_serve: float = 0.5  # 拋球大約在發球擊球前幾秒
    disagree: float = 1.0        # 聲音和姿勢相差超過幾秒就記在備註
    pose_toss_early: float = 1.1 # 用姿勢估拋球時再往前幾秒（寧早勿晚）
    prelude_gap: float = 2.0     # 擊球聲很少的短片段，若距離下一分不到此秒數 → 視為發球準備，併入下一分
    prelude_hits: int = 4         # 少於此數的擊球聲才算「短片段」


@dataclass
class RefinedPoint:
    rally: RallyInterval
    toss: float
    toss_source: str             # "姿勢" / "聲音"
    toss_pose: float
    toss_audio: float | None
    last_hit: float
    last_hit_source: str         # "聲音" / "姿勢"
    clip_start: float
    clip_end: float
    end_case: str = "B"
    notes: list[str] = field(default_factory=list)

    @property
    def needs_review(self) -> bool:
        return self.rally.needs_review


def _audio_serve(rally: RallyInterval, hits: list[float], s: RefineSettings) -> float | None:
    candidates = []
    for i, h in enumerate(hits):
        if rally.start - s.serve_window <= h <= rally.start + s.serve_window:
            if i == 0 or h - hits[i - 1] >= s.serve_silence:
                candidates.append(h)
    return candidates[-1] if candidates else None


def merge_preludes(rallies: list[RallyInterval], hits: list[float] | None,
                   s: RefineSettings) -> tuple[list[RallyInterval], set[int]]:
    """發球前的準備（雙方擺好姿勢但還沒發球）有時被切成獨立的一小段，緊接著才是真正的一分。
    擊球聲很少、又緊接下一分的片段併入下一分（寧早勿晚；不刪除，避免把重發丟掉）。
    回傳（新的區間清單, 併入了前段的區間索引）。沒有聲音時不合併。"""
    if hits is None:
        return rallies, set()
    result: list[RallyInterval] = []
    merged: set[int] = set()
    pending: RallyInterval | None = None
    for i, r in enumerate(rallies):
        if pending is not None:
            r = RallyInterval(pending.start, r.end, r.rally_ratio, max(r.unknown_ratio, pending.unknown_ratio),
                              pending.starts_at_video_start, r.ends_at_video_end, r.needs_review)
            merged.add(len(result))
            pending = None
        nxt = rallies[i + 1] if i + 1 < len(rallies) else None
        n_hits = sum(1 for h in hits if r.start <= h <= r.end)
        if nxt is not None and n_hits < s.prelude_hits and nxt.start - r.end <= s.prelude_gap:
            pending = r
            continue
        result.append(r)
    return result, merged


def refine_points(rallies: list[RallyInterval], hits: list[float] | None, duration: float,
                  settings: RefineSettings | None = None, events=None) -> list[RefinedPoint]:
    """hits：擊球聲時間（秒，已排序）；影片沒有聲音時傳 None。
    events：裁判／計分板事件（events.Event）；None 或空 = 一律情況 B。"""
    s = settings or RefineSettings()
    rallies, merged = merge_preludes(rallies, hits, s)
    points = []
    for idx, r in enumerate(rallies):
        next_start = rallies[idx + 1].start if idx + 1 < len(rallies) else float("inf")
        notes = []
        if idx in merged:
            notes.append("前面一小段（發球準備或重發）已併入這一分")
        # 最後一拍
        near_end = [h for h in hits or [] if r.end - s.last_hit_back <= h <= r.end + s.last_hit_fwd]
        if near_end:
            last_hit, last_src = near_end[-1], "聲音"
            in_rally = [h for h in hits if r.start <= h < last_hit]
            trimmed = False
            while in_rally and last_hit - in_rally[-1] > s.trailing_gap and near_end[-1] - in_rally[-1] <= s.trailing_max:
                last_hit = in_rally.pop()
                trimmed = True
            if trimmed:
                notes.append(f"結尾有零星聲音，最後一拍取 {last_hit:.1f} 秒（對打節奏結束處）")
        else:
            last_hit, last_src = r.end, "姿勢"
        # 拋球
        toss_audio = None
        if hits is not None:
            serve = _audio_serve(r, hits, s)
            if serve is not None and serve < last_hit:
                toss_audio = serve - s.toss_before_serve
        toss_pose = r.start - s.pose_toss_early
        toss, toss_src = toss_pose, "姿勢"
        if toss_audio is not None:
            if abs(toss_audio - toss_pose) > s.disagree:
                notes.append(f"發球時間：聲音和姿勢差 {abs(toss_audio - toss_pose):.1f} 秒")
            if toss_audio < toss:
                toss, toss_src = toss_audio, "聲音"
        if hits is None:
            notes.append("沒有聲音，起訖點只靠姿勢")
        notes.extend(r.review_reasons())

        # 情況 A：最後一拍附近的裁判／計分板事件
        end_case, end_event = "B", None
        near = [e for e in events or []
                if last_hit - s.event_before <= e.start <= last_hit + s.event_after and e.start < next_start]
        if near:
            first = near[0].start
            firsts = {}
            for e in near:
                if e.start <= first + s.event_cluster:
                    firsts.setdefault(e.source, e.start)
            end_event = max(firsts.values())
            end_case = "A"
            notes.append("、".join(f"{k} {v:.1f} 秒" for k, v in firsts.items()) + " 有動作（情況 A）")
            if hits is None:
                last_hit, last_src = max(toss + 0.5, min(firsts.values()) - s.event_to_last_hit), "裁判／計分板"

        clip_start = 0.0 if r.starts_at_video_start else max(0.0, toss - s.lead)
        if end_case == "A":
            clip_end = min(duration, end_event + s.tail_case_a)
        else:
            clip_end = duration if r.ends_at_video_end else min(duration, last_hit + s.tail_case_b)
        points.append(RefinedPoint(r, toss, toss_src, toss_pose, toss_audio, last_hit, last_src,
                                   clip_start, clip_end, end_case, notes))
    return points
