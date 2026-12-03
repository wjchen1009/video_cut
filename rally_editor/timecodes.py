"""時間碼清單輸出：CSV（給 Excel／程式讀）與易讀文字檔。"""

import csv
from dataclasses import dataclass

from rally_editor.cutter import CutClip

UNKNOWN = "unknown"


def format_time(seconds: float) -> str:
    """秒數 → hh:mm:ss.mmm（先四捨五入到毫秒，避免出現 60.000 秒）。"""
    ms = round(seconds * 1000)
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def format_seconds(seconds: float) -> str:
    """與 format_time 相同的毫秒四捨五入，兩種欄位才會一致。"""
    return f"{round(seconds * 1000) / 1000:.3f}"


@dataclass
class ClipRecord:
    """時間碼清單的一列。判斷相關欄位在之後的任務（切出每一分、信心分數）填入。"""
    clip: CutClip
    end_case: str = ""          # "A"（依裁判／計分板）或 "B"（依最後一拍）
    winner: str = UNKNOWN       # 誰得分；無法判斷寫 unknown
    confidence: str = ""        # 🟢 / 🟡 / 🔴
    is_let: bool = False        # 重發球
    review: bool = False        # 需要使用者檢查
    note: str = ""


CSV_FIELDS = ["編號", "原片開始", "原片結束", "剪輯版開始", "剪輯版結束", "長度(秒)",
              "原片開始(秒)", "原片結束(秒)", "剪輯版開始(秒)", "剪輯版結束(秒)",
              "結束判斷", "得分方", "信心", "重發球", "需檢查", "備註"]


def write_csv(records: list[ClipRecord], path: str) -> None:
    # utf-8-sig：Windows 的 Excel 直接開啟中文不會亂碼
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(CSV_FIELDS)
        for i, r in enumerate(records, 1):
            c = r.clip
            writer.writerow([
                i, format_time(c.source.start), format_time(c.source.end),
                format_time(c.edited_start), format_time(c.edited_end),
                format_seconds(c.edited_end - c.edited_start),
                format_seconds(c.source.start), format_seconds(c.source.end),
                format_seconds(c.edited_start), format_seconds(c.edited_end),
                r.end_case, r.winner, r.confidence,
                "是" if r.is_let else "", "是" if r.review else "", r.note,
            ])


def format_text(records: list[ClipRecord], source_name: str = "", output_name: str = "") -> str:
    lines = []
    if source_name:
        lines.append(f"原影片：{source_name}")
    if output_name:
        lines.append(f"剪輯版：{output_name}")
    total = records[-1].clip.edited_end if records else 0.0
    lines.append(f"共 {len(records)} 段，剪輯版長度 {format_time(total)}")
    lines.append("")
    for i, r in enumerate(records, 1):
        c = r.clip
        flags = []
        if r.end_case:
            flags.append(f"情況 {r.end_case}")
        flags.append(f"得分：{r.winner}")
        if r.confidence:
            flags.append(r.confidence)
        if r.is_let:
            flags.append("重發球")
        if r.review:
            flags.append("⚠ 需檢查")
        lines.append(f"{i:3d}. 原片 {format_time(c.source.start)} - {format_time(c.source.end)}"
                     f" ｜ 剪輯版 {format_time(c.edited_start)} - {format_time(c.edited_end)}"
                     f" ｜ {'，'.join(flags)}")
        if r.note:
            lines.append(f"     備註：{r.note}")
    review = [i for i, r in enumerate(records, 1) if r.review or r.is_let]
    if review:
        lines.append("")
        lines.append("需要檢查的段落：" + "、".join(str(i) for i in review))
    unsure = [i for i, r in enumerate(records, 1) if r.confidence == "🟡"]
    if unsure:
        lines.append("不太確定的段落（有空再看）：" + "、".join(str(i) for i in unsure))
    return "\n".join(lines) + "\n"


def write_text(records: list[ClipRecord], path: str, source_name: str = "", output_name: str = "") -> None:
    with open(path, "w", encoding="utf-8-sig") as f:
        f.write(format_text(records, source_name, output_name))
