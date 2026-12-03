"""檢查用影片：720p、低畫質、檔案小，畫面左上角標出「第幾分、原影片時間、情況 A／B」，
底色表示信心（綠／黃／紅）。方便使用者快速看過整場，指出哪一分有問題。"""

import os
import subprocess
import tempfile

from rally_editor.ffmpeg_tools import find_tool
from rally_editor.project import Project

FONT_CANDIDATES = ["C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/msjh.ttc",
                   "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                   "/System/Library/Fonts/Helvetica.ttc"]
COLORS = {"🟢": "green", "🟡": "orange", "🔴": "red"}


def _font() -> str | None:
    return next((f for f in FONT_CANDIDATES if os.path.isfile(f)), None)


def _escape(path: str) -> str:
    return path.replace("\\", "/").replace(":", "\\:")


def make_review_video(project: Project, output: str, video: str | None = None, height: int = 720,
                      progress=None) -> int:
    video = video or project.video
    kept = sorted((p for p in project.points if p.keep), key=lambda p: p.clip_start)
    font = _font()
    with tempfile.TemporaryDirectory(prefix="rally_review_", dir=os.path.dirname(os.path.abspath(output))) as tmp:
        parts = []
        for i, p in enumerate(kept, 1):
            if progress:
                progress(i, len(kept))
            label = f"#{i}  %{{pts\\:hms\\:{p.clip_start:.3f}}}  case {p.end_case}"
            vf = f"scale=-2:{height},format=yuv420p"
            if font:
                vf += (f",drawtext=fontfile='{_escape(font)}':text='{label}':x=16:y=16:fontsize={height // 20}"
                       f":fontcolor=white:box=1:boxborderw=8:boxcolor={COLORS.get(p.confidence, 'gray')}@0.75")
            part = os.path.join(tmp, f"r_{i:04d}.mp4")
            cmd = [find_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
                   "-ss", f"{p.clip_start:.3f}", "-t", f"{p.clip_end - p.clip_start:.3f}", "-i", video,
                   "-map", "0:v:0", "-map", "0:a:0?", "-vf", vf,
                   "-c:v", "libx264", "-crf", "30", "-preset", "veryfast",
                   "-c:a", "aac", "-b:a", "96k", "-avoid_negative_ts", "make_zero", part]
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
            if r.returncode != 0:
                raise RuntimeError(f"檢查用影片第 {i} 分輸出失敗：{r.stderr.strip()}")
            parts.append(part)
        lst = os.path.join(tmp, "list.txt")
        with open(lst, "w", encoding="utf-8") as f:
            f.writelines(f"file '{q.replace(chr(92), '/')}'\n" for q in parts)
        r = subprocess.run([find_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-f", "concat",
                            "-safe", "0", "-i", lst, "-c", "copy", "-movflags", "+faststart", output],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode != 0:
            raise RuntimeError(f"檢查用影片接合失敗：{r.stderr.strip()}")
    return len(kept)
