"""精修每一分的起訖點，套用剪輯規則的秒數。

最後一拍：在姿勢判斷的結束時間往前 1 秒內，找最後一聲擊球（兩分之間撿球、拍球、隔壁桌也有聲音，
  所以一定要先用姿勢圈出範圍）。沒有聲音時用姿勢的結束時間。
拋球：
  - 姿勢：對打區間的開始（兩端選手都擺好準備姿勢）。
  - 聲音：開始時間前後 1.5 秒內，前面安靜至少 0.8 秒的最後一聲擊球 = 發球，拋球約在 0.5 秒前。
  - 兩者取較早的：寧可多留一點發球前的畫面，也不要把發球剪掉。相差超過 1 秒時記在備註。
剪輯範圍：拋球前 1 秒 → 最後一拍後 1 秒（情況 B）。

情況 A（裁判舉手／翻計分板）目前不判斷：在測試影片上，裁判框和計分板框內的畫面變化
主要來自鏡頭晃動和選手走過，看不出裁判舉手，誤判太多。所以每一分都用情況 B。
"""

from dataclasses import dataclass, field

from rally_editor.rallies import RallyInterval


@dataclass
class RefineSettings:
    lead: float = 1.0            # 拋球前幾秒開始（規則）
    tail_case_b: float = 1.0     # 情況 B：最後一拍後幾秒結束（規則）
    last_hit_back: float = 1.0   # 最後一拍：姿勢結束時間往前找幾秒
    last_hit_fwd: float = 0.1    # 最後一拍：姿勢結束時間往後容許幾秒
    serve_window: float = 1.5    # 發球：姿勢開始時間前後幾秒內找
    serve_silence: float = 0.8   # 發球聲前面要安靜多久
    toss_before_serve: float = 0.5  # 拋球大約在發球擊球前幾秒
    disagree: float = 1.0        # 聲音和姿勢相差超過幾秒就記在備註
    pose_toss_early: float = 0.5 # 用姿勢估拋球時再往前幾秒（姿勢判斷的開始常偏晚）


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


def refine_points(rallies: list[RallyInterval], hits: list[float] | None, duration: float,
                  settings: RefineSettings | None = None) -> list[RefinedPoint]:
    """hits：擊球聲時間（秒，已排序）；影片沒有聲音時傳 None。"""
    s = settings or RefineSettings()
    points = []
    for r in rallies:
        notes = []
        # 最後一拍
        near_end = [h for h in hits or [] if r.end - s.last_hit_back <= h <= r.end + s.last_hit_fwd]
        if near_end:
            last_hit, last_src = near_end[-1], "聲音"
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

        clip_start = 0.0 if r.starts_at_video_start else max(0.0, toss - s.lead)
        clip_end = duration if r.ends_at_video_end else min(duration, last_hit + s.tail_case_b)
        points.append(RefinedPoint(r, toss, toss_src, toss_pose, toss_audio, last_hit, last_src,
                                   clip_start, clip_end, "B", notes))
    return points
