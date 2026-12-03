"""評估：把專案檔（自動剪輯結果）和參考答案（規格第 11 節）比對，檢查第 1 階段驗收標準（規格第 12 節）。

參考答案只有「拋球」和「最後一拍」，理想的剪輯範圍依剪輯規則換算：
  開始 = 拋球 − 1 秒（影片開頭就在對打的分 = 0 秒）
  結束 = 最後一拍 + 1 秒（情況 B；目前程式還不判斷裁判／計分板，一律用情況 B）

驗收標準：
  1. 不漏分、不多分
  2. 開始點「寧早勿晚」（使用者 2026-12 決定）：最多晚 0.5 秒（不剪掉拋球）、最多早 3.5 秒
     結束點：多數（超過一半）在 ±0.5 秒內，全部不超過 ±1 秒
     情況 A（裁判舉手／翻牌後 1.5 秒結束）的分：參考答案沒有事件時間，所以只要求結束點
     比「最後一拍 + 1 秒」早不超過 0.5 秒、晚不超過 3.5 秒（裁判通常在最後一拍後 0～2 秒動作）
  3. 誤差超過 0.5 秒的分必須標為 🟡 或 🔴
  4. （有給輸出影片時）解析度、影格率、色彩範圍與原影片一致
"""

import json
from dataclasses import dataclass, field

from rally_editor.project import Project, ProjectPoint

LEAD, TAIL = 1.0, 1.0
GOOD, MAX = 0.5, 1.0            # 結束點
CASE_A_EARLY, CASE_A_LATE = 0.5, 3.5  # 情況 A 結束點容許範圍
START_LATE, START_EARLY = 0.5, 3.5  # 開始點：最多晚、最多早（使用者決定放寬到 3.5 秒）


@dataclass
class Match:
    ref_index: int                    # 參考答案第幾分（1 起算）；None = 多出來的分
    ref: dict | None
    point: ProjectPoint | None        # None = 漏掉
    start_error: float | None = None  # 剪輯開始 − 理想開始（負 = 太早，正 = 太晚，會剪掉拋球）
    end_error: float | None = None    # 剪輯結束 − 理想結束（負 = 太早，會剪掉最後一拍）
    toss_error: float | None = None   # 估計拋球 − 參考拋球
    last_hit_error: float | None = None

    @property
    def start_ok(self) -> bool:
        return self.start_error is None or -START_EARLY <= self.start_error <= START_LATE

    @property
    def case_a(self) -> bool:
        return self.point is not None and self.point.end_case == "A"

    @property
    def end_ok(self) -> bool:
        if self.end_error is None:
            return True
        if self.case_a:
            return -CASE_A_EARLY <= self.end_error <= CASE_A_LATE
        return abs(self.end_error) <= MAX

    @property
    def end_good(self) -> bool:
        return self.end_ok if self.case_a else (self.end_error is None or abs(self.end_error) <= GOOD)

    @property
    def flagged_needed(self) -> bool:
        """誤差大到應該被標 🟡／🔴：開始點超出寧早勿晚的範圍，或結束點不在 ±0.5（情況 A 為容許範圍）內。"""
        return not self.start_ok or not self.end_good


@dataclass
class Report:
    video: str
    matches: list[Match]
    checks: list[tuple[str, bool, str]] = field(default_factory=list)  # （項目, 是否通過, 說明）

    @property
    def passed(self) -> bool:
        return all(ok for _, ok, _ in self.checks)


def load_reference(path: str) -> dict:
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def _ideal(ref: dict) -> tuple[float, float]:
    start = 0.0 if ref.get("toss") is None else max(0.0, ref["toss"] - LEAD)
    return start, ref["last_hit"] + TAIL


def match_points(project: Project, reference: dict) -> list[Match]:
    """依時間重疊配對：參考答案的「拋球～最後一拍」和程式的剪輯範圍重疊最多的配成一對。"""
    points = sorted((p for p in project.points if p.keep), key=lambda p: p.clip_start)
    used: set[int] = set()
    matches = []
    for i, ref in enumerate(reference["points"], 1):
        a = ref["toss"] if ref.get("toss") is not None else 0.0
        b = ref["last_hit"]
        best, best_overlap = None, 0.0
        for j, p in enumerate(points):
            overlap = min(b, p.clip_end) - max(a, p.clip_start)
            if j not in used and overlap > best_overlap:
                best, best_overlap = j, overlap
        if best is None:
            matches.append(Match(i, ref, None))
            continue
        used.add(best)
        p = points[best]
        ideal_start, ideal_end = _ideal(ref)
        matches.append(Match(
            i, ref, p,
            start_error=p.clip_start - ideal_start, end_error=p.clip_end - ideal_end,
            toss_error=None if ref.get("toss") is None else p.toss - ref["toss"],
            last_hit_error=p.last_hit - ref["last_hit"]))
    for j, p in enumerate(points):
        if j not in used:
            matches.append(Match(None, None, p))
    return matches


def evaluate(project: Project, reference: dict, output_info=None, source_info=None) -> Report:
    matches = match_points(project, reference)
    report = Report(reference.get("video", ""), matches)
    missed = [m.ref_index for m in matches if m.point is None]
    extra = [m for m in matches if m.ref is None]
    report.checks.append(("不漏分", not missed, f"漏掉第 {'、'.join(map(str, missed))} 分" if missed else "全部找到"))
    report.checks.append(("不多分", not extra,
                          "多出 " + "、".join(f"{m.point.clip_start:.1f}–{m.point.clip_end:.1f} 秒" for m in extra)
                          if extra else "沒有多切"))

    found = [m for m in matches if m.point and m.ref]
    starts = [m.start_error for m in found if m.start_error is not None]
    bad_start = [m.ref_index for m in found if not m.start_ok]
    report.checks.append(("開始點不晚於 0.5 秒、不早於 3.5 秒", not bad_start,
                          (f"第 {'、'.join(map(str, bad_start))} 分超出；" if bad_start else "")
                          + (f"最晚 {max(starts):+.2f}、最早 {min(starts):+.2f} 秒" if starts else "")))
    ends = [m for m in found if m.end_error is not None]
    good = sum(m.end_good for m in ends)
    n_a = sum(m.case_a for m in ends)
    report.checks.append(("多數結束點在 ±0.5 秒內", bool(ends) and good * 2 > len(ends),
                          f"{good}/{len(ends)} 個符合" + (f"（其中 {n_a} 個情況 A 用 -0.5～+3.5 秒）" if n_a else "")))
    bad_end = [m.ref_index for m in ends if not m.end_ok]
    report.checks.append(("結束點都在容許範圍", not bad_end,
                          (f"第 {'、'.join(map(str, bad_end))} 分超出" if bad_end else "都在範圍內")
                          + (f"；情況 B 最大誤差 {max(abs(m.end_error) for m in ends if not m.case_a):.2f} 秒"
                             if any(not m.case_a for m in ends) else "")))

    unflagged = [m.ref_index for m in found if m.flagged_needed and m.point.confidence not in ("🟡", "🔴")]
    report.checks.append(("誤差大的分有標 🟡／🔴", not unflagged,
                          f"第 {'、'.join(map(str, unflagged))} 分誤差大卻是 🟢" if unflagged else "都有標出"))

    if output_info is not None and source_info is not None:
        same_size = output_info.display_size == source_info.display_size
        same_fps = abs(output_info.fps - source_info.fps) < 0.5
        same_range = output_info.is_full_range == source_info.is_full_range
        detail = (f"解析度 {output_info.display_size[0]}×{output_info.display_size[1]}"
                  f"{'' if same_size else '（不同）'}，影格率 {output_info.fps:.2f}{'' if same_fps else '（不同）'}，"
                  f"{'全範圍' if output_info.is_full_range else '有限範圍'}色彩{'' if same_range else '（不同）'}")
        report.checks.append(("畫質與原影片一致", same_size and same_fps and same_range, detail))
    return report


def format_report(report: Report) -> str:
    f = lambda v: "   -  " if v is None else f"{v:+6.2f}"
    lines = [f"影片：{report.video}", "",
             " 分  參考 拋球→最後一拍    程式剪輯範圍         開始誤差 結束誤差 拋球誤差 末拍誤差 信心 情況",
             "（誤差：負 = 太早，正 = 太晚；開始太晚會剪掉拋球，結束太早會剪掉最後一拍）"]
    for m in report.matches:
        if m.ref is None:
            p = m.point
            lines.append(f"  +  （參考答案沒有）       {p.clip_start:7.2f}–{p.clip_end:7.2f}   多出來的分 {p.confidence}")
            continue
        toss = "開頭" if m.ref.get("toss") is None else f"{m.ref['toss']:.2f}"
        ref_text = f"{toss:>6}→{m.ref['last_hit']:6.2f}"
        if m.point is None:
            lines.append(f"{m.ref_index:3d}  {ref_text}        （漏掉）")
            continue
        flag = " ⚠" if not (m.start_ok and m.end_ok) else (" △" if m.flagged_needed else "")
        lines.append(f"{m.ref_index:3d}  {ref_text}        {m.point.clip_start:7.2f}–{m.point.clip_end:7.2f}   "
                     f"{f(m.start_error)}  {f(m.end_error)}  {f(m.toss_error)}  {f(m.last_hit_error)}  "
                     f"{m.point.confidence} {m.point.end_case}{flag}")
    lines.append("")
    lines.append("驗收標準（規格第 12 節）：")
    for name, ok, detail in report.checks:
        lines.append(f"  {'✅' if ok else '❌'} {name}：{detail}")
    lines.append(f"結果：{'合格' if report.passed else '不合格'}")
    return "\n".join(lines)
