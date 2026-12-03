"""聲音分析：偵測短促的擊球／彈跳聲，輸出候選時間點。

做法：ffmpeg 高通濾波 → 分塊讀取，算每一小格（約 5 毫秒）的音量（dB）
→ 和前後約 0.5 秒的背景音量（中位數）比較，突然大聲且是局部最大值的地方就是候選擊球聲。
只保存每格音量，不把整條音軌載入記憶體，長影片也能處理。

注意：這裡只找「聲音」，分不出是不是主球桌；隔壁桌的擊球聲也會被找到，
要在之後的任務配合選手狀態過濾（規格 4.3）。
"""

import csv
import subprocess
from dataclasses import dataclass

import numpy as np

from rally_editor.ffmpeg_tools import find_tool

SAMPLE_RATE = 32000
HOP = 160                       # 5 毫秒一格
FRAME_SEC = HOP / SAMPLE_RATE


@dataclass
class HitSettings:
    highpass_hz: float = 1500.0   # 擊球聲主要在高頻，濾掉人聲、腳步等低頻
    threshold_db: float = 8.0     # 比背景大聲多少 dB 才算（寧可多抓，之後用選手狀態過濾）
    min_level_db: float = -55.0   # 絕對音量下限，避免安靜時的小雜音
    min_gap: float = 0.08         # 兩個擊球聲最短間隔（秒）
    background_sec: float = 0.5   # 背景音量的視窗長度


@dataclass
class Hit:
    time: float       # 原影片時間（秒）
    level_db: float   # 該格音量
    prominence: float # 比背景大聲多少 dB


def _frame_levels(video: str, start: float, duration: float | None, highpass_hz: float) -> np.ndarray:
    """回傳每格（HOP 樣本）的 RMS 音量（dBFS）。"""
    cmd = [find_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin"]
    if start > 0:
        cmd += ["-ss", f"{start:.3f}"]
    if duration is not None:
        cmd += ["-t", f"{duration:.3f}"]
    cmd += ["-i", video, "-vn", "-sn", "-dn", "-map", "0:a:0",
            "-af", f"highpass=f={highpass_hz}:poles=2,highpass=f={highpass_hz}:poles=2",
            "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "f32le", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    levels, rest = [], np.zeros(0, dtype=np.float32)
    chunk_bytes = HOP * 4 * 2000  # 每次讀約 10 秒
    while True:
        data = proc.stdout.read(chunk_bytes)
        if not data:
            break
        samples = np.concatenate([rest, np.frombuffer(data, dtype=np.float32)])
        n = len(samples) // HOP
        frames = samples[:n * HOP].reshape(n, HOP)
        rest = samples[n * HOP:]
        rms = np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=1))
        levels.append(20 * np.log10(rms + 1e-10))
    err = proc.stderr.read().decode("utf-8", "replace")
    if proc.wait() != 0:
        raise RuntimeError(f"讀取聲音失敗：{err.strip()}")
    return np.concatenate(levels) if levels else np.zeros(0)


def _rolling_median(x: np.ndarray, window: int, block: int = 50000) -> np.ndarray:
    """中位數背景；分塊計算以控制記憶體。"""
    half = window // 2
    padded = np.pad(x, half, mode="edge")
    out = np.empty_like(x)
    for i in range(0, len(x), block):
        view = np.lib.stride_tricks.sliding_window_view(padded[i:i + block + 2 * half], 2 * half + 1)
        out[i:i + len(view)] = np.median(view, axis=1)
    return out


def detect_hits(video: str, start: float = 0.0, end: float | None = None,
                settings: HitSettings | None = None) -> list[Hit]:
    """偵測候選擊球聲，回傳原影片時間。"""
    settings = settings or HitSettings()
    duration = None if end is None else max(0.0, end - start)
    levels = _frame_levels(video, start, duration, settings.highpass_hz)
    if len(levels) < 3:
        return []
    background = _rolling_median(levels, max(3, int(settings.background_sec / FRAME_SEC)))
    prominence = levels - background

    # 局部最大值：比前後格都大，且超過門檻
    is_peak = np.zeros(len(levels), dtype=bool)
    is_peak[1:-1] = (levels[1:-1] >= levels[:-2]) & (levels[1:-1] > levels[2:])
    candidates = np.flatnonzero(is_peak & (prominence >= settings.threshold_db)
                                & (levels >= settings.min_level_db))

    # 太接近的只留較大聲的（由大到小挑）
    min_frames = int(settings.min_gap / FRAME_SEC)
    taken = np.zeros(len(levels), dtype=bool)
    chosen = []
    for idx in candidates[np.argsort(-prominence[candidates])]:
        lo, hi = max(0, idx - min_frames), idx + min_frames + 1
        if not taken[lo:hi].any():
            taken[idx] = True
            chosen.append(idx)
    chosen.sort()
    # 時間取該格中心
    return [Hit(round(start + (i + 0.5) * FRAME_SEC, 3), round(float(levels[i]), 1),
                round(float(prominence[i]), 1)) for i in chosen]


def write_hits_csv(hits: list[Hit], path: str) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["時間(秒)", "音量(dB)", "高出背景(dB)"])
        for h in hits:
            writer.writerow([f"{h.time:.3f}", f"{h.level_db:.1f}", f"{h.prominence:.1f}"])
