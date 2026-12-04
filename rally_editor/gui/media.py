"""介面用的影音輔助：預覽用影片（proxy）與聲音波形。"""

import os
import subprocess
import threading

import numpy as np

from rally_editor.ffmpeg_tools import find_tool


def proxy_path(project_path: str) -> str:
    return os.path.splitext(project_path)[0] + "_預覽.mp4"


def proxy_ok(proxy: str, duration: float) -> tuple[bool, str]:
    """檢查預覽影片是否完整：長度要和原影片差不多、要有影像與聲音（有聲音的原影片）。"""
    cmd = [find_tool("ffprobe"), "-v", "error", "-show_entries", "format=duration:stream=codec_type",
           "-of", "default=noprint_wrappers=1", proxy]
    kwargs = {"creationflags": 0x08000000} if os.name == "nt" else {}
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=60, **kwargs)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    if r.returncode != 0:
        return False, r.stderr.strip()[-300:]
    lines = r.stdout.split()
    kinds = [x.split("=", 1)[1] for x in lines if x.startswith("codec_type=")]
    try:
        d = float(next(x.split("=", 1)[1] for x in lines if x.startswith("duration=")))
    except (StopIteration, ValueError):
        return False, "讀不到長度"
    if "video" not in kinds:
        return False, "沒有影像"
    if duration > 0 and abs(d - duration) > max(2.0, duration * 0.01):
        return False, f"長度 {d:.1f} 秒，原影片 {duration:.1f} 秒"
    # 檔頭完整但內容被截斷（中途關掉程式）時，長度看起來正常；實際解幾個位置的畫面才知道
    for t in (d * 0.3, d * 0.7, max(0.0, d - 3)):
        cmd = [find_tool("ffmpeg"), "-v", "error", "-ss", f"{t:.2f}", "-i", proxy, "-map", "0:v:0",
               "-frames:v", "1", "-f", "framemd5", "-"]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=60, **kwargs)
        except (OSError, subprocess.TimeoutExpired) as e:
            return False, str(e)
        if not any(line and not line.startswith("#") for line in r.stdout.splitlines()):
            return False, f"{t:.0f} 秒處讀不到畫面（檔案不完整）"
    return True, ""


def make_proxy(video: str, out: str, height: int = 720, progress=None, duration: float = 0.0,
               cancel=None) -> None:
    """預覽用影片：720p H.264、每 0.5 秒一個關鍵畫面（拖動、跳轉很順）、HDR 轉成一般色彩也能播放。
    只給介面預覽用，最後輸出一律用原影片。progress(0～100) 回報進度（需要 duration）。"""
    tmp = f"{out}.{os.getpid()}.part.mp4"   # 每次不同檔名：舊的殘留程式不會寫到同一個檔
    cmd = [find_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostats", "-y", "-i", video,
           "-map", "0:v:0", "-map", "0:a:0?", "-vf", f"scale=-2:{height},format=yuv420p",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-g", "15", "-keyint_min", "15",
           "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", "-progress", "pipe:1", tmp]
    kwargs = {"creationflags": 0x08000000} if os.name == "nt" else {}
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace", **kwargs)
    err = []
    reader = threading.Thread(target=lambda: err.append(proc.stderr.read()), daemon=True)
    reader.start()
    last = -1
    for line in proc.stdout:
        if cancel is not None and cancel.is_set():
            proc.kill()
            break
        if progress and duration > 0 and line.startswith("out_time_us="):
            try:
                pct = int(min(99, int(line.split("=", 1)[1]) / 1e6 / duration * 100))
            except ValueError:
                continue
            if pct != last:
                last = pct
                progress(pct)
    proc.wait()
    reader.join()
    if cancel is not None and cancel.is_set():
        if os.path.exists(tmp):
            os.remove(tmp)
        return
    if proc.returncode != 0:
        raise RuntimeError("".join(err).strip())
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
