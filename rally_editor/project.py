"""專案檔（JSON）：存下分析結果，之後可以重新讀取、修改，直接輸出，不必重新分析。

使用者（或之後的微調介面）可以直接改專案檔：
  - "keep": false     → 不輸出這一分
  - "clip_start" / "clip_end" → 調整剪輯範圍（原影片秒數）
  - "winner"、"is_let"、"note" → 會帶到時間碼清單
改過的分請把 "edited" 設成 true（輸出時會在備註標示「已手動調整」）。
"""

import json
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime

from rally_editor import __version__
from rally_editor.cutter import CutClip, EncodeSettings, Segment, cut_video
from rally_editor.timecodes import UNKNOWN, ClipRecord, write_csv, write_text

FORMAT_VERSION = 1
_ORDER = {"🟢": 0, "🟡": 1, "🔴": 2}


@dataclass
class ProjectPoint:
    clip_start: float           # 剪輯範圍（原影片秒數）
    clip_end: float
    toss: float                 # 估計的拋球時間
    last_hit: float             # 估計的最後一拍
    toss_source: str = ""
    last_hit_source: str = ""
    end_case: str = "B"
    confidence: str = ""        # 🟢 / 🟡 / 🔴
    reasons: list[str] = field(default_factory=list)
    winner: str = UNKNOWN
    is_let: bool = False
    keep: bool = True           # false = 不輸出
    edited: bool = False        # 使用者手動調整過
    note: str = ""
    rally: dict = field(default_factory=dict)  # 姿勢判斷的原始區間（參考用）
    orig_start: float | None = None   # 匯入時（AI）的原始範圍與決定，「還原這一分」用
    orig_end: float | None = None
    orig_keep: bool | None = None
    ai: dict = field(default_factory=dict)   # AI 給的其他資訊（局、比分、發球方、翻分板、裁判示意），計分用


@dataclass
class Project:
    video: str                  # 原影片完整路徑
    duration: float
    points: list[ProjectPoint]
    calibration: str = ""       # 標定檔路徑
    settings: dict = field(default_factory=dict)
    created: str = ""
    program_version: str = __version__

    def to_dict(self) -> dict:
        d = asdict(self)
        d["format_version"] = FORMAT_VERSION
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Project":
        if d.get("format_version", 1) > FORMAT_VERSION:
            raise ValueError("專案檔版本比程式新，請更新程式")
        for key in ("video", "duration", "points"):
            if key not in d:
                raise ValueError(f"專案檔缺少欄位：{key}")
        known = set(ProjectPoint.__dataclass_fields__)
        points = [ProjectPoint(**{k: v for k, v in p.items() if k in known}) for p in d["points"]]
        return cls(d["video"], float(d["duration"]), points, d.get("calibration", ""),
                   d.get("settings", {}), d.get("created", ""), d.get("program_version", ""))

    def validate(self) -> None:
        for i, p in enumerate(self.points, 1):
            if not 0 <= p.clip_start < p.clip_end <= self.duration + 0.01:
                raise ValueError(f"第 {i} 分的剪輯範圍不合理：{p.clip_start} - {p.clip_end}（影片長 {self.duration:.3f} 秒）")


def build_project(video: str, duration: float, points, grades, calibration: str = "",
                  settings: dict | None = None) -> Project:
    """由精修結果（refine.RefinedPoint）與信心分數建立專案。"""
    items = []
    for p, (level, reasons) in zip(points, grades):
        r = p.rally
        items.append(ProjectPoint(
            clip_start=round(p.clip_start, 3), clip_end=round(p.clip_end, 3),
            toss=round(p.toss, 3), last_hit=round(p.last_hit, 3),
            toss_source=p.toss_source, last_hit_source=p.last_hit_source, end_case=p.end_case,
            confidence=level, reasons=list(reasons) + [n for n in p.notes if "情況 A" in n],
            rally={"start": r.start, "end": r.end, "rally_ratio": round(r.rally_ratio, 3),
                   "unknown_ratio": round(r.unknown_ratio, 3),
                   "starts_at_video_start": r.starts_at_video_start,
                   "ends_at_video_end": r.ends_at_video_end}))
    return Project(os.path.abspath(video), duration, items, os.path.abspath(calibration) if calibration else "",
                   settings or {}, datetime.now().isoformat(timespec="seconds"))


def save_project(project: Project, path: str) -> None:
    project.validate()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(project.to_dict(), f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def load_project(path: str) -> Project:
    with open(path, encoding="utf-8-sig") as f:
        project = Project.from_dict(json.load(f))
    project.validate()
    return project


def make_card_image(project: "Project", card, video: str, out_png: str) -> str:
    """用原影片的一格當背景畫出片頭，存成 PNG（也留給使用者看）。"""
    from rally_editor.calibration import extract_frame
    from rally_editor.titlecard import render_card
    from rally_editor.video_info import probe
    info = probe(video, check_silence=False)
    kept = sorted((p for p in project.points if p.keep), key=lambda p: p.clip_start)
    t = card.bg_time if card.bg_time is not None else (kept[0].clip_start + 1.0 if kept else 1.0)
    bg = extract_frame(video, min(max(0.0, t), max(0.0, info.duration - 0.5)))
    render_card(bg, card, info.display_size).save(out_png)
    return out_png


def export_project(project: Project, output: str, settings: EncodeSettings | None = None,
                   video: str | None = None, progress=None, percent=None) -> list[ClipRecord]:
    """依專案輸出剪輯版影片與時間碼清單（只輸出 keep 的分）。回傳時間碼清單的每一列。"""
    video = video or project.video
    kept = sorted((p for p in project.points if p.keep), key=lambda p: p.clip_start)
    if not kept:
        raise ValueError("專案中沒有要輸出的分（keep 都是 false）")
    intro = None
    card_png = None
    from rally_editor.titlecard import TitleCard
    card = TitleCard.from_dict(project.settings.get("title_card"))
    if card.enabled and card.has_content and card.seconds > 0:
        card_png = make_card_image(project, card, video, os.path.splitext(output)[0] + "_片頭.png")
        intro = (card_png, float(card.seconds))
    cut = cut_video(video, [Segment(p.clip_start, p.clip_end) for p in kept], output, settings, progress, percent,
                    intro=intro)
    records = []
    for c in cut:
        inside = [p for p in kept if c.source.start - 1e-6 <= p.clip_start and p.clip_end <= c.source.end + 1e-6]
        records.append(_record(c, inside))
    base = os.path.splitext(output)[0]
    write_csv(records, base + "_時間碼.csv")
    write_text(records, base + "_時間碼.txt", os.path.basename(video), os.path.basename(output))
    return records


def _record(clip: CutClip, inside: list[ProjectPoint]) -> ClipRecord:
    """剪輯範圍重疊的分會被合併成一段：信心取最差、原因合併。"""
    notes = []
    if len(inside) > 1:
        notes.append(f"{len(inside)} 分的剪輯範圍重疊，合併成一段")
    for p in inside:
        if p.edited:
            notes.append("已手動調整")
        notes.extend(p.reasons)
        if p.note:
            notes.append(p.note)
    level = max((p.confidence for p in inside), key=lambda v: _ORDER.get(v, -1), default="")
    winners = {p.winner for p in inside}
    return ClipRecord(clip,
                      end_case="/".join(dict.fromkeys(p.end_case for p in inside)),
                      winner=winners.pop() if len(winners) == 1 else UNKNOWN,
                      confidence=level,
                      is_let=any(p.is_let for p in inside),
                      review=level == "🔴" and not all(p.edited for p in inside),
                      note="；".join(dict.fromkeys(notes)))
