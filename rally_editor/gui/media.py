"""介面用的影音輔助：預覽用影片（proxy）與聲音波形。"""

import os
import subprocess

import numpy as np

from rally_editor.ffmpeg_tools import find_tool


def proxy_path(project_path: str) -> str:
    return os.path.splitext(project_path)[0] + "_預覽.mp4"


def make_proxy(video: str, out: str, height: int = 720) -> None:
    """預覽用影片：720p H.264、每 0.5 秒一個關鍵畫面（拖動、跳轉很順）、HDR 轉成一般色彩也能播放。
    只給介面預覽用，最後輸出一律用原影片。"""
    tmp = out + ".part.mp4"
    cmd = [find_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-i", video,
           "-map", "0:v:0", "-map", "0:a:0?", "-vf", f"scale=-2:{height},format=yuv420p",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-g", "15", "-keyint_min", "15",
           "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", tmp]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip())
    os.replace(tmp, out)


def waveform(video: str, rate: int = 50) -> np.ndarray:
    """每 1/rate 秒一個值的音量包絡（0～1），給時間軸畫波形用。沒有聲音回傳空陣列。"""
    cmd = [find_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-i", video, "-vn", "-map", "0:a:0?",
           "-ac", "1", "-ar", "8000", "-f", "f32le", "-"]
    r = subprocess.run(cmd, capture_output=True)
    data = np.frombuffer(r.stdout, dtype=np.float32)
    if not len(data):
        return np.zeros(0)
    hop = 8000 // rate
    n = len(data) // hop
    env = np.abs(data[:n * hop]).reshape(n, hop).max(axis=1)
    peak = np.percentile(env, 99.5) or 1.0
    return np.clip(env / peak, 0, 1)
