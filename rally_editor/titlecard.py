"""片頭：用比賽畫面當背景，疊上比賽名稱、組別、標籤（例如「冠軍戰」）與雙方選手，放在剪輯版最前面。

資料由使用者填寫，存在專案的 settings["title_card"]。
"""

import os
import subprocess
from dataclasses import asdict, dataclass, fields

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from rally_editor.ffmpeg_tools import find_tool


@dataclass
class TitleCard:
    enabled: bool = False
    title: str = ""          # 比賽名稱，例如 2026全國菁英賽(北區)
    subtitle: str = ""       # 組別／場次，例如 13歲女生組第一次賽
    badge: str = ""          # 右上角標籤，例如 冠軍戰
    left_name: str = ""      # 左邊選手（雙打可寫「王小明／李大華」）
    left_team: str = ""      # 左邊單位，例如 東興國中
    right_name: str = ""
    right_team: str = ""
    seconds: float = 3.0     # 片頭長度
    bg_time: float | None = None   # 背景用原影片哪一秒的畫面（空白＝第一分開始後 1 秒）

    @classmethod
    def from_dict(cls, d: dict | None) -> "TitleCard":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (d or {}).items() if k in known})

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def has_content(self) -> bool:
        return any((self.title, self.subtitle, self.badge, self.left_name, self.right_name))


_FONT_CANDIDATES = {
    True: [r"C:\Windows\Fonts\msjhbd.ttc", r"C:\Windows\Fonts\msjh.ttc", r"C:\Windows\Fonts\mingliub.ttc",
           "/System/Library/Fonts/PingFang.ttc",
           "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
           "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
           "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"],
    False: [r"C:\Windows\Fonts\msjh.ttc", r"C:\Windows\Fonts\mingliu.ttc",
            "/System/Library/Fonts/PingFang.ttc",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"],
}


def _font(size: int, bold: bool = True):
    for path in _FONT_CANDIDATES[bold] + _FONT_CANDIDATES[not bold]:
        if os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _fit(draw, text, size, max_width, bold=True, stroke=0):
    """字太長就縮小到放得下。回傳（字型, 寬, 高, 筆畫寬）。"""
    size = int(size)
    while True:
        font = _font(size, bold)
        sw = int(size * stroke)
        box = draw.textbbox((0, 0), text, font=font, stroke_width=sw)
        w, h = box[2] - box[0], box[3] - box[1]
        if w <= max_width or size <= 12:
            return font, w, h, sw, box
        size = int(size * 0.92)


def _label(img, draw, text, x, y, size, max_width, fill, color, anchor_right=False, radius=0.25):
    """圓角色塊＋文字（標題、組別、右上角標籤）。"""
    if not text:
        return y
    font, w, h, _, box = _fit(draw, text, size, max_width)
    pad_x, pad_y = int(size * 0.45), int(size * 0.28)
    bw, bh = w + pad_x * 2, h + pad_y * 2
    left = x - bw if anchor_right else x
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).rounded_rectangle((left, y, left + bw, y + bh), radius=int(bh * radius), fill=fill)
    img.alpha_composite(layer)
    draw.text((left + pad_x - box[0], y + pad_y - box[1]), text, font=font, fill=color)
    return y + bh


def _outlined(draw, text, cx, top, size, max_width):
    """白字黑邊（選手名字、單位），以 cx 置中。"""
    if not text:
        return 0
    font, w, h, sw, box = _fit(draw, text, size, max_width, stroke=0.07)
    draw.text((cx - w / 2 - box[0], top - box[1]), text, font=font, fill=(255, 255, 255),
              stroke_width=sw, stroke_fill=(0, 0, 0))
    return h


def render_card(background: Image.Image, card: TitleCard, size: tuple[int, int]) -> Image.Image:
    """畫出片頭畫面（RGB，大小 = 輸出影片的畫面大小）。"""
    W, H = size
    img = background.convert("RGB").resize((W, H), Image.LANCZOS)
    img = img.filter(ImageFilter.GaussianBlur(radius=max(1, W // 900))).convert("RGBA")
    # 下半部漸暗，名字比較清楚
    shade = Image.new("L", (1, H))
    for yy in range(H):
        shade.putpixel((0, yy), int(150 * max(0.0, (yy / H - 0.45) / 0.55)))
    dark = Image.new("RGBA", (W, H), (0, 0, 0, 255))
    dark.putalpha(shade.resize((W, H)))
    img.alpha_composite(dark)
    draw = ImageDraw.Draw(img)
    unit = min(W, H * 16 / 9) / 1920 * 1.0   # 以 1920 寬為基準
    hbase = H if W >= H else W * 9 / 16
    margin = int(W * 0.025)

    # 左上：比賽名稱（深藍底白字）＋組別（白底深藍字）
    y = _label(img, draw, card.title, margin, margin, hbase * 0.072, W * 0.62,
               (16, 38, 92, 235), (255, 255, 255))
    if card.subtitle:
        _label(img, draw, card.subtitle, margin + int(10 * unit), y + int(hbase * 0.012), hbase * 0.042, W * 0.55,
               (255, 255, 255, 240), (16, 38, 92))
    # 右上：標籤（青綠底白字）
    _label(img, draw, card.badge, W - margin, margin, hbase * 0.072, W * 0.3,
           (0, 140, 150, 240), (255, 255, 255), anchor_right=True)

    # 下方：選手 VS 選手，單位在下面
    name_size, team_size = hbase * 0.13, hbase * 0.062
    top = H * 0.62
    col = W * 0.40
    h1 = _outlined(draw, card.left_name, W * 0.26, top, name_size, col)
    h2 = _outlined(draw, card.right_name, W * 0.74, top, name_size, col)
    if card.left_name or card.right_name:
        _outlined(draw, "VS", W * 0.5, top + max(h1, h2) * 0.08, name_size * 0.95, W * 0.12)
    team_top = top + max(h1, h2, name_size * 0.8) + hbase * 0.05
    for text, cx in ((card.left_team, W * 0.26), (card.right_team, W * 0.74)):
        if text:
            _outlined(draw, f"({text})" if not text.startswith(("(", "（")) else text, cx, team_top, team_size, col)
    return img.convert("RGB")


def _probe_streams(path: str) -> dict:
    """讀第一段剪輯的影像／聲音參數，片頭照著做才能直接接起來。"""
    cmd = [find_tool("ffprobe"), "-v", "error", "-show_entries",
           "stream=codec_type,width,height,r_frame_rate,time_base,sample_rate,channels,pix_fmt",
           "-of", "json", path]
    import json
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       **({"creationflags": 0x08000000} if os.name == "nt" else {}))
    data = json.loads(r.stdout or "{}")
    out = {}
    for s in data.get("streams", []):
        out.setdefault(s.get("codec_type"), s)
    return out


_MATRIX = {"bt2020nc": "bt2020", "bt2020c": "bt2020", "bt709": "bt709", "smpte170m": "bt601",
           "bt470bg": "bt601", "fcc": "fcc", "smpte240m": "smpte240m"}


def encode_intro(card_png: str, seconds: float, reference_part: str, out_path: str,
                 video_args: list[str], color_args: list[str], color_space: str, full_range: bool,
                 audio_bitrate: str) -> None:
    """把片頭圖做成一段影片，解析度、畫面速率、時間基準、聲音格式都和第一段剪輯一樣（才能直接接）。"""
    ref = _probe_streams(reference_part)
    v, a = ref.get("video", {}), ref.get("audio")
    w, h = int(v.get("width", 1920)), int(v.get("height", 1080))
    rate = v.get("r_frame_rate", "30/1")
    tb = v.get("time_base", "1/15360")
    timescale = tb.split("/")[1] if "/" in tb else "15360"
    matrix = _MATRIX.get(color_space or "", "bt709")
    vf = (f"scale={w}:{h}:out_color_matrix={matrix}:out_range={'full' if full_range else 'tv'},"
          f"setsar=1,fps={rate}")
    cmd = [find_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
           "-loop", "1", "-framerate", rate, "-i", card_png]
    if a:
        layout = "mono" if str(a.get("channels")) == "1" else "stereo"
        cmd += ["-f", "lavfi", "-i", f"anullsrc=r={a.get('sample_rate', 48000)}:cl={layout}"]
    cmd += ["-t", f"{seconds:.3f}", "-map", "0:v:0"]
    if a:
        cmd += ["-map", "1:a:0", "-c:a", "aac", "-b:a", audio_bitrate]
    cmd += ["-vf", vf, *video_args, *color_args, "-video_track_timescale", timescale,
            "-map_metadata", "-1", out_path]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       **({"creationflags": 0x08000000} if os.name == "nt" else {}))
    if r.returncode != 0:
        raise RuntimeError(f"片頭製作失敗：{r.stderr.strip()[-600:]}")
