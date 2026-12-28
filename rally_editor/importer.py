"""匯入其他 AI（或人工）判斷的時間清單，建立專案，再到視窗介面微調。

格式（CSV，第一行是欄位名稱；AI 回覆裡的其他文字、``` 符號會自動忽略）：
    point,type,serve_toss,last_hit,umpire_or_scoreboard,game,score_after,winner,confidence,note
    1,rally,0:04.8,0:08.3,0:09.8,1,1-0,near,high,
    2,let,0:14.0,0:16.0,,1,1-0,unknown,medium,
（舊格式 point,serve_toss,last_hit,umpire_or_scoreboard,winner,confidence,note 也能讀。）
時間可寫 1:23.4、01:23、83.4、0:01:23.4；空白 = 不知道。
serve_toss 空白表示影片開頭就在對打。

剪輯範圍由程式依剪輯規則換算（和自動判斷一致）：
    開始 = 拋球 − 1 秒（影片開頭就在對打 = 0）
    結束 = 裁判／計分板時間 + 1.5 秒（情況 A）；沒有就 最後一拍 + 1 秒（情況 B）
"""

import csv
import io
import os
import re
from datetime import datetime

from rally_editor.project import Project, ProjectPoint
from rally_editor.timecodes import UNKNOWN

FIELDS = ["point", "type", "serve_toss", "last_hit", "umpire_or_scoreboard", "game", "score_after", "winner",
          "server", "board_after", "umpire_signal", "confidence", "note"]
PREV_FIELDS = ["point", "type", "serve_toss", "last_hit", "umpire_or_scoreboard", "game", "score_after", "winner",
               "confidence", "note"]   # v0.20 的 10 欄格式
OLD_FIELDS = ["point", "serve_toss", "last_hit", "umpire_or_scoreboard", "winner", "confidence", "note"]
ALIASES = {
    "point": ["point", "no", "#", "分", "編號", "第幾分", "回合", "回合數"],
    "serve_toss": ["serve_toss", "toss", "serve", "start", "拋球", "發球", "開始", "開始時間", "拋球時間"],
    "last_hit": ["last_hit", "lasthit", "end", "最後一拍", "結束", "結束時間", "最後一拍時間"],
    "umpire_or_scoreboard": ["umpire_or_scoreboard", "umpire", "scoreboard", "裁判", "計分板", "裁判／計分板"],
    "winner": ["winner", "得分", "得分方", "勝方", "勝方/狀態", "勝方／狀態", "得分方/狀態"],
    "confidence": ["confidence", "信心", "把握"],
    "note": ["note", "notes", "備註", "說明"],
    "type": ["type", "event_type", "類型"],
    "game": ["game", "局", "局數"],
    "score_after": ["score_after", "score", "比分"],
    "server": ["server", "發球方"],
    "board_after": ["board_after", "board", "翻分板"],
    "umpire_signal": ["umpire_signal", "裁判示意", "裁判手勢"],
}
CONFIDENCE = {"high": "🟢", "高": "🟢", "medium": "🟡", "mid": "🟡", "中": "🟡", "low": "🔴", "低": "🔴"}
WINNER = {"near": "近端", "far": "遠端", "left": "左方", "right": "右方", "unknown": UNKNOWN, "": UNKNOWN}


def parse_time(text: str) -> float | None:
    """1:23.4、01:23、83.4、0:01:23.4 → 秒數；空白或 - → None。"""
    t = (text or "").strip().replace("：", ":").replace("，", ".")
    if t in ("", "-", "—", "na", "n/a", "none", "null", "unknown", "無"):
        return None
    if not re.fullmatch(r"\d+(:\d+){0,2}(\.\d+)?", t):
        raise ValueError(f"看不懂的時間：{text}")
    seconds = 0.0
    for part in t.split(":"):
        seconds = seconds * 60 + float(part)
    return seconds


def _header_map(row: list[str]) -> dict[str, int] | None:
    found = {}
    for i, name in enumerate(row):
        key = name.strip().lower().replace(" ", "_")
        for field, names in ALIASES.items():
            if key in [n.lower() for n in names] and field not in found:
                found[field] = i
    return found if {"last_hit"} <= set(found) else None


def parse_list(text: str) -> tuple[list[dict], list[str]]:
    """回傳（每一分的資料, 警告訊息）。找不到欄位名稱時，依 FIELDS 的順序讀。"""
    lines = [l for l in text.replace("\r", "").split("\n") if l.strip() and not l.strip().startswith("```")]
    rows, warnings, header = [], [], None
    duplicates = 0
    for lineno, line in enumerate(lines, 1):
        if "," not in line:
            continue  # AI 的說明文字
        cells = next(csv.reader(io.StringIO(line)))
        if header is not None and _header_map(cells):
            continue  # 表格重複出現時的欄位名稱那一行
        if header is None:
            h = _header_map(cells)
            if h:
                header = h
                continue
            if not any(ch.isdigit() for ch in line):
                warnings.append("看不懂欄位名稱「" + line.strip()[:80] + "」：這不是提示詞指定的格式，"
                                "沒有匯入任何一分。請確認 AI 用的是本程式的提示詞（第一行應該是 "
                                "point,type,serve_toss,last_hit,…）。")
                return [], warnings
            layout = (FIELDS if len(cells) >= len(FIELDS) else
                      PREV_FIELDS if len(cells) >= len(PREV_FIELDS) else OLD_FIELDS)
            header = {f: i for i, f in enumerate(layout)}
        get = lambda f: cells[header[f]].strip() if f in header and header[f] < len(cells) else ""
        try:
            row = {"toss": parse_time(get("serve_toss")), "last_hit": parse_time(get("last_hit")),
                   "event": parse_time(get("umpire_or_scoreboard")), "winner": get("winner"),
                   "confidence": get("confidence"), "note": get("note"), "label": get("point"),
                   "type": get("type").lower(), "game": get("game"), "score": get("score_after"),
                   "ai": {k: get(k).lower() for k in ("server", "board_after", "umpire_signal") if get(k)}}
        except ValueError as e:
            warnings.append(f"第 {lineno} 行略過：{e}")
            continue
        if row["last_hit"] is None:
            warnings.append(f"第 {lineno} 行略過：沒有最後一拍時間")
            continue
        same = lambda a, b: (a is None and b is None) or (a is not None and b is not None and abs(a - b) < 0.05)
        if any(same(r["toss"], row["toss"]) and same(r["last_hit"], row["last_hit"]) for r in rows):
            duplicates += 1   # AI 回覆裡同一張表出現兩次（常見）
            continue
        rows.append(row)
    if duplicates:
        warnings.append(f"有 {duplicates} 列和前面重複（同一張表貼了兩次），已略過")
    return rows, warnings


LET_WORDS = ("重發", "let")


def is_let(row: dict) -> bool:
    """有 type 欄位就看 type（let／重發）；沒有才從備註找「重發」。"""
    if row.get("winner", "").strip().lower() in ("let", "重發", "重發球"):
        return True
    if row.get("type"):
        return row["type"] in ("let", "重發", "重發球")
    if row.get("winner", "").strip().lower() not in ("", "unknown", "?", "不明", "未知"):
        return False   # 已經寫了誰得分，就不是重發（備註「重發後多拍對拉」之類不算）
    return any(w in (row.get("note") or "").lower() for w in LET_WORDS)


NEAR_LET = "緊鄰重發球：AI 可能把重發判在隔壁這一分，請確認這一分是正常得分"


def build_project_from_list(video: str, duration: float, rows: list[dict], lead: float = 1.0,
                            tail_b: float = 1.0, tail_a: float = 1.5,
                            drop_lets: bool = True) -> tuple[Project, list[str]]:
    """依剪輯規則換算剪輯範圍，建立專案。回傳（專案, 警告訊息）。
    drop_lets：剪輯規則是重發球一律刪除；note 寫「重發」的分設為剪除（仍以灰色留在清單裡，AI 誤判時可以恢復）。"""
    warnings, points = [], []
    for i, r in enumerate(sorted(rows, key=lambda r: r["toss"] if r["toss"] is not None else 0.0), 1):
        toss, last, event = r["toss"], r["last_hit"], r["event"]
        start = 0.0 if toss is None else max(0.0, toss - lead)
        case = "A" if event is not None and event >= last - 0.5 else "B"
        end = min(duration, (event + tail_a) if case == "A" else (last + tail_b))
        reasons = []   # 只放需要使用者注意的事；有把握又沒備註的分就是空的
        if toss is None:
            reasons.append("影片開頭就在對打")
        if event is not None and case == "B":
            reasons.append("裁判／計分板時間比最後一拍早，改用情況 B")
        if end <= start or last > duration + 1 or (toss is not None and toss > last):
            warnings.append(f"第 {r['label'] or i} 分的時間不合理（拋球 {toss}、最後一拍 {last}），已略過")
            continue
        conf = CONFIDENCE.get(r["confidence"].strip().lower(), "🟡")
        let = is_let(r)
        if let:
            conf = "🔴"   # AI 判斷重發不穩定（同一支影片兩次分析，重發的是哪一分會互換），一律請人確認
            reasons.append("重發球，已刪除（AI 判斷重發常出錯，請確認；不是重發就按 Enter 恢復）"
                           if drop_lets else "重發球（AI 判斷重發常出錯，請確認）")
        elif conf != "🟢":
            reasons.append("AI 沒把握" if conf == "🔴" else "AI 不太確定")
        if r["note"] and not (let and r["note"].strip().lower() in ("重發", "重發球", "let")):
            reasons.append(r["note"])
        # 局數、比分只是參考：寫進備註（時間碼清單看得到），不放進判斷理由
        info = "　".join(x for x in (f"第 {r['game']} 局" if r.get("game") else "",
                                     f"比分 {r['score']}" if r.get("score") else "") if x)
        points.append(ProjectPoint(clip_start=round(start, 3), clip_end=round(end, 3),
                                   toss=round(toss if toss is not None else 0.0, 3), last_hit=round(last, 3),
                                   toss_source="AI", last_hit_source="AI", end_case=case, confidence=conf,
                                   reasons=reasons, winner=WINNER.get(r["winner"].strip().lower(), r["winner"] or UNKNOWN),
                                   is_let=let, keep=not (let and drop_lets),
                                   orig_start=round(start, 3), orig_end=round(end, 3),
                                   orig_keep=not (let and drop_lets),
                                   ai=dict(r.get("ai") or {}, **{k: v for k, v in (("game", r.get("game")),
                                                                ("score_after", r.get("score"))) if v}),
                                   note="；".join(x for x in (info, r["note"]) if x)))
    # 重發球前後一分也標成不確定：AI 常把「哪一分是重發」弄錯成隔壁那一分
    for i, p in enumerate(points):
        if not p.is_let:
            continue
        for j in (i - 1, i + 1):
            if 0 <= j < len(points) and not points[j].is_let:
                q = points[j]
                if q.confidence == "🟢":
                    q.confidence = "🟡"
                q.reasons = [r for r in q.reasons if r != "AI 不太確定"]
                if NEAR_LET not in q.reasons:
                    q.reasons.insert(0, NEAR_LET)
    kept = [p for p in points if p.keep]
    for a, b in zip(kept, kept[1:]):
        if b.clip_start < a.clip_end:
            warnings.append(f"{a.clip_start:.1f} 秒和 {b.clip_start:.1f} 秒開始的兩分剪輯範圍重疊，輸出時會合併成一段")
    project = Project(os.path.abspath(video), duration, points, "", {"source": "AI 時間清單"},
                      datetime.now().isoformat(timespec="seconds"))
    return project, warnings
