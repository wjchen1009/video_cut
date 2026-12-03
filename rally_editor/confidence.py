"""信心分數：每一分標示 🟢🟡🔴 與原因（規格 4.5）。

🔴 可能有問題（「只檢查有問題的」模式會停下）：
  - 無法判斷是否為對打：區間內判為對打的比例太低
  - 常常找不到選手
  - 回合很短、擊球聲很少：可能是重發（let）或誤判
  - 回合太長：可能把兩分接在一起（疑似漏掉一分）
🟡 不太確定（「完整微調」模式才會停下）：
  - 沒有聲音，起訖點只靠姿勢
  - 最後一拍或拋球找不到聲音，只靠姿勢
  - 發球時間：聲音和姿勢相差太多
  - 影片開頭就在對打（沒拍到發球）／影片結束時還在對打
  - 和前一分的剪輯範圍重疊
  - 前面一小段（發球準備或重發）已併入這一分
🟢 有把握：以上都沒有。

目前還不判斷裁判／計分板（情況 A），所以 🟢 代表「姿勢和聲音一致」。
"""

from dataclasses import dataclass

from rally_editor.refine import RefinedPoint

GREEN, YELLOW, RED = "🟢", "🟡", "🔴"
_ORDER = {GREEN: 0, YELLOW: 1, RED: 2}


@dataclass
class ConfidenceSettings:
    min_rally_ratio: float = 0.5   # 區間內判為對打的比例低於此值 → 🔴
    min_hits: int = 3              # 發球到最後一拍之間擊球聲少於此數 → 🔴（有聲音時）
    min_length: float = 1.5        # 拋球到最後一拍短於此秒數 → 🔴
    max_length: float = 25.0       # 長於此秒數 → 🔴
    disagree: float = 1.0          # 發球時間聲音和姿勢相差超過此秒數 → 🟡


def worst(levels: list[str]) -> str:
    return max(levels, key=_ORDER.get) if levels else GREEN


def assess(points: list[RefinedPoint], hits: list[float] | None,
           settings: ConfidenceSettings | None = None) -> list[tuple[str, list[str]]]:
    """回傳每一分的（等級, 原因清單）。"""
    s = settings or ConfidenceSettings()
    results = []
    for i, p in enumerate(points):
        red, yellow = [], []
        r = p.rally
        if r.rally_ratio < s.min_rally_ratio:
            red.append(f"無法確定是否為對打（只有 {r.rally_ratio:.0%} 的時間像對打）")
        if r.unknown_ratio > 0:
            red.append(f"{r.unknown_ratio:.0%} 的時間找不到選手")
        length = p.last_hit - p.toss
        if length < s.min_length:
            red.append(f"回合很短（{length:.1f} 秒），可能是重發或誤判")
        if length > s.max_length:
            red.append(f"回合很長（{length:.0f} 秒），可能把兩分接在一起")
        if hits is not None:
            start = p.toss_audio + 0.3 if p.toss_audio is not None else p.toss
            n = sum(1 for h in hits if start <= h <= p.last_hit + 1e-6)
            if n < s.min_hits:
                red.append(f"擊球聲只有 {n} 個，可能是重發或誤判")
        elif p.end_case != "A":
            yellow.append("沒有聲音，起訖點只靠姿勢")
        if hits is not None and p.last_hit_source not in ("聲音",):
            yellow.append("最後一拍找不到擊球聲，只靠姿勢")
        if hits is not None and p.toss_audio is None:
            yellow.append("找不到發球聲，拋球時間只靠姿勢")
        if p.toss_audio is not None and abs(p.toss_audio - p.toss_pose) > s.disagree:
            yellow.append(f"發球時間：聲音和姿勢差 {abs(p.toss_audio - p.toss_pose):.1f} 秒")
        yellow.extend(n for n in p.notes if n.startswith("前面一小段") or n.startswith("結尾有零星聲音"))
        if r.starts_at_video_start:
            yellow.append("影片開頭就在對打，沒拍到發球")
        if r.ends_at_video_end:
            yellow.append("影片結束時還在對打")
        if i > 0 and p.clip_start < points[i - 1].clip_end:
            yellow.append("和前一分的剪輯範圍重疊")
        level = RED if red else YELLOW if yellow else GREEN
        results.append((level, red + yellow))
    return results
