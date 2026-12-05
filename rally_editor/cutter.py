"""剪接輸出：把多段時間區間一段一段編碼，再用 concat 無損接起來（硬切）。

一次用 filter 處理多段高解析度影片會記憶體不足，所以每段分開編碼。
"""

import os
import subprocess
import threading
import tempfile
from dataclasses import dataclass
from typing import Callable

from rally_editor.ffmpeg_tools import find_tool
from rally_editor.video_info import VideoInfo, probe


@dataclass
class Segment:
    start: float  # 原影片時間（秒）
    end: float

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass
class CutClip:
    source: Segment        # 原影片時間
    edited_start: float    # 剪輯版時間（依每段實際編碼長度累加）
    edited_end: float


@dataclass
class EncodeSettings:
    crf: int = 18             # x264 品質，越小越好；18 肉眼幾乎看不出差別
    preset: str = "medium"
    audio_bitrate: str = "192k"


def parse_time(text: str) -> float:
    """接受秒數（12.5）或時間碼（mm:ss.ms、hh:mm:ss.ms）。"""
    parts = text.strip().split(":")
    if len(parts) > 3 or not all(parts):
        raise ValueError(f"時間格式錯誤：{text}")
    seconds = 0.0
    for part in parts:
        seconds = seconds * 60 + float(part)
    return seconds


def parse_segments(text: str) -> list[Segment]:
    """解析「開始-結束」清單，以逗號或換行分隔；# 之後為註解。"""
    segments = []
    for item in text.replace(",", "\n").splitlines():
        item = item.split("#")[0].strip()
        if not item:
            continue
        start, sep, end = item.partition("-")
        if not sep:
            raise ValueError(f"區間格式錯誤（應為 開始-結束）：{item}")
        segments.append(Segment(parse_time(start), parse_time(end)))
    return segments


MERGE_GAP = 0.8      # 兩段間隔小於此秒數就接成一段（避免一閃而過的跳接）
AUDIO_FADE = 0.04    # 每段聲音頭尾淡入淡出（秒），避免硬切時「啵」一聲；畫面仍是硬切


def normalize_segments(segments: list[Segment], duration: float, merge_gap: float = MERGE_GAP) -> list[Segment]:
    """排序、裁到影片範圍內、合併重疊或間隔很短的區間，去掉長度為 0 的區間。"""
    result: list[Segment] = []
    for seg in sorted(segments, key=lambda s: s.start):
        start, end = max(0.0, seg.start), min(duration, seg.end)
        if end <= start:
            continue
        if result and start <= result[-1].end + merge_gap:
            result[-1].end = max(result[-1].end, end)
        else:
            result.append(Segment(start, end))
    return result


def _color_args(info: VideoInfo) -> list[str]:
    """保留原影片的色彩範圍與色彩空間標記。"""
    args = ["-color_range", "pc" if info.is_full_range else "tv"]
    for opt, value in (("-colorspace", info.color_space),
                       ("-color_primaries", info.color_primaries),
                       ("-color_trc", info.color_transfer)):
        if value and value != "unknown":
            args += [opt, value]
    return args


def _video_codec_args(info: VideoInfo, settings: EncodeSettings) -> list[str]:
    """8 位元來源用 H.264；10 位元來源（例如 iPhone HDR／HLG）用 10 位元 H.265，保留 HDR 與色彩深度。"""
    if "10" in info.pix_fmt:
        return ["-c:v", "libx265", "-crf", str(settings.crf), "-preset", settings.preset,
                "-pix_fmt", "yuv420p10le", "-tag:v", "hvc1", "-x265-params", "log-level=error"]
    pix_fmt = "yuvj420p" if info.is_full_range else "yuv420p"
    return ["-c:v", "libx264", "-crf", str(settings.crf), "-preset", settings.preset, "-pix_fmt", pix_fmt]


def _encode_segment(info: VideoInfo, seg: Segment, out_path: str, settings: EncodeSettings,
                    on_time: Callable[[float], None] | None = None) -> None:
    """編碼一段；on_time(已編碼秒數) 會在編碼過程中被呼叫（用來顯示百分比）。"""
    cmd = [find_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostats", "-y",
           "-ss", f"{seg.start:.3f}", "-t", f"{seg.duration:.3f}", "-i", info.path,
           "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn", "-map_metadata", "-1",
           *_video_codec_args(info, settings), *_color_args(info),
           "-af", f"afade=t=in:d={AUDIO_FADE},afade=t=out:st={max(0.0, seg.duration - AUDIO_FADE):.3f}:d={AUDIO_FADE}",
           "-c:a", "aac", "-b:a", settings.audio_bitrate,
           "-avoid_negative_ts", "make_zero", "-progress", "pipe:1", out_path]
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000   # CREATE_NO_WINDOW
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace", **kwargs)
    err_chunks = []
    reader = threading.Thread(target=lambda: err_chunks.append(proc.stderr.read()), daemon=True)
    reader.start()
    for line in proc.stdout:
        if on_time and line.startswith("out_time_us="):
            try:
                on_time(max(0.0, int(line.split("=", 1)[1]) / 1e6))
            except ValueError:
                pass
    proc.wait()
    reader.join()
    if proc.returncode != 0:
        raise RuntimeError(f"編碼 {seg.start:.3f}-{seg.end:.3f} 失敗：{''.join(err_chunks).strip()}")


def _media_duration(path: str) -> float:
    cmd = [find_tool("ffprobe"), "-v", "error", "-show_entries", "format=duration",
           "-of", "default=noprint_wrappers=1:nokey=1", path]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    return float(result.stdout.strip())


def _concat(parts: list[str], output: str) -> None:
    list_path = output + ".concat.txt"
    with open(list_path, "w", encoding="utf-8") as f:
        for part in parts:
            f.write("file '" + part.replace("\\", "/").replace("'", "'\\''") + "'\n")
    cmd = [find_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
           "-f", "concat", "-safe", "0", "-i", list_path,
           "-c", "copy", "-movflags", "+faststart", output]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    finally:
        os.remove(list_path)
    if result.returncode != 0:
        raise RuntimeError(f"接合失敗：{result.stderr.strip()}")


def cut_video(input_path: str, segments: list[Segment], output: str,
              settings: EncodeSettings | None = None,
              progress: Callable[[int, int, Segment], None] | None = None,
              percent: Callable[[float], None] | None = None,
              intro: tuple[str, float] | None = None) -> list[CutClip]:
    """依時間區間剪出影片，回傳每段的原影片時間與剪輯版時間。

    每段編碼後的長度會因聲音封包對齊而比區間略長（約數十毫秒），
    剪輯版時間用實際長度累加，避免長影片時間碼越來越偏。
    percent(0～100) 依「已編碼的秒數／總秒數」回報整體進度（接合約佔最後 1%）。
    intro=(片頭圖檔, 秒數)：在最前面加片頭，剪輯版時間全部往後移片頭的長度。
    """
    settings = settings or EncodeSettings()
    info = probe(input_path, check_silence=False)
    segments = normalize_segments(segments, info.duration)
    if not segments:
        raise ValueError("沒有有效的時間區間")

    out_dir = os.path.dirname(os.path.abspath(output))
    with tempfile.TemporaryDirectory(prefix="rally_cut_", dir=out_dir) as tmp:
        parts, clips, edited = [], [], 0.0
        total = sum(s.duration for s in segments) or 1.0
        done = 0.0
        for i, seg in enumerate(segments, 1):
            if progress:
                progress(i, len(segments), seg)
            part = os.path.join(tmp, f"part_{i:04d}.mp4")
            on_time = None
            if percent:
                base = done
                on_time = lambda t, base=base, d=seg.duration: percent(99.0 * (base + min(t, d)) / total)
            _encode_segment(info, seg, part, settings, on_time)
            done += seg.duration
            parts.append(part)
            length = _media_duration(part)
            clips.append(CutClip(seg, edited, edited + length))
            edited += length
        if intro:
            from rally_editor.titlecard import encode_intro
            intro_part = os.path.join(tmp, "intro.mp4")
            encode_intro(intro[0], intro[1], parts[0], intro_part, _video_codec_args(info, settings),
                         _color_args(info), info.color_space, info.is_full_range, settings.audio_bitrate)
            shift = _media_duration(intro_part)
            parts.insert(0, intro_part)
            clips = [CutClip(c.source, c.edited_start + shift, c.edited_end + shift) for c in clips]
        _concat(parts, output)
    if percent:
        percent(100.0)
    return clips
