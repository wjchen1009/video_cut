"""球桌標定設定檔（JSON）與參考畫面。

座標一律是「轉正後的顯示畫面」像素座標，原點在左上角，x 向右、y 向下。
球桌四個角依畫面上的位置記錄：左上、右上、右下、左下（順時針）。
"""

import io
import json
import os
import subprocess
from dataclasses import dataclass, field

from PIL import Image, ImageDraw, ImageFont

from rally_editor.ffmpeg_tools import find_tool

FORMAT_VERSION = 1
CORNER_NAMES = ["左上", "右上", "右下", "左下"]
CORNER_LABELS = ["TL", "TR", "BR", "BL"]  # 圖上用英文縮寫，避免缺中文字型


@dataclass
class Box:
    x: float
    y: float
    w: float
    h: float

    def to_list(self) -> list[float]:
        return [self.x, self.y, self.w, self.h]


@dataclass
class Calibration:
    frame_width: int                        # 標定時的顯示畫面大小
    frame_height: int
    table: list[tuple[float, float]]        # 四個角：左上、右上、右下、左下
    umpire: Box | None = None               # 選填：裁判位置
    scoreboard: Box | None = None           # 選填：計分板位置
    source_video: str = ""
    reference_time: float = 0.0
    note: str = ""
    extra: dict = field(default_factory=dict)

    def validate(self) -> None:
        if len(self.table) != 4:
            raise ValueError("球桌必須剛好 4 個角")
        for name, (x, y) in zip(CORNER_NAMES, self.table):
            if not (0 <= x <= self.frame_width and 0 <= y <= self.frame_height):
                raise ValueError(f"球桌{name}角 ({x}, {y}) 超出畫面 {self.frame_width}×{self.frame_height}")
        # 四邊形必須是凸的且順時針（畫面座標 y 向下，順時針時外積為正）
        signs = []
        for i in range(4):
            (x1, y1), (x2, y2), (x3, y3) = self.table[i], self.table[(i + 1) % 4], self.table[(i + 2) % 4]
            signs.append((x2 - x1) * (y3 - y2) - (y2 - y1) * (x3 - x2))
        if not all(s > 0 for s in signs):
            raise ValueError("球桌四個角順序錯誤或形狀不合理，請依 左上、右上、右下、左下 的順序輸入")
        for name, box in (("裁判", self.umpire), ("計分板", self.scoreboard)):
            if box and (box.w <= 0 or box.h <= 0):
                raise ValueError(f"{name}框的寬高必須大於 0")

    def scaled_to(self, width: int, height: int) -> "Calibration":
        """套用到不同解析度（同角度）的影片時，依比例換算座標。"""
        sx, sy = width / self.frame_width, height / self.frame_height
        scale = lambda b: Box(b.x * sx, b.y * sy, b.w * sx, b.h * sy) if b else None
        extra = dict(self.extra)
        if extra.get("player_zones"):
            extra["player_zones"] = [[(x * sx, y * sy) for x, y in z] for z in extra["player_zones"]]
        return Calibration(width, height, [(x * sx, y * sy) for x, y in self.table],
                           scale(self.umpire), scale(self.scoreboard),
                           self.source_video, self.reference_time, self.note, extra)

    def contains(self, x: float, y: float, margin: float = 0.0) -> bool:
        """點是否在球桌範圍內（margin > 0 時往外擴，以球桌對角線長度的比例計）。"""
        pts = self.table
        if margin:
            cx = sum(p[0] for p in pts) / 4
            cy = sum(p[1] for p in pts) / 4
            pts = [(cx + (px - cx) * (1 + margin), cy + (py - cy) * (1 + margin)) for px, py in pts]
        for i in range(4):
            (x1, y1), (x2, y2) = pts[i], pts[(i + 1) % 4]
            if (x2 - x1) * (y - y1) - (y2 - y1) * (x - x1) < 0:
                return False
        return True

    def to_dict(self) -> dict:
        d = {
            "format_version": FORMAT_VERSION,
            "frame_size": [self.frame_width, self.frame_height],
            "table_corners": {name: [x, y] for name, (x, y) in zip(["top_left", "top_right", "bottom_right", "bottom_left"], self.table)},
            "umpire_box": self.umpire.to_list() if self.umpire else None,
            "scoreboard_box": self.scoreboard.to_list() if self.scoreboard else None,
            "source_video": self.source_video,
            "reference_time": self.reference_time,
            "note": self.note,
        }
        d.update(self.extra)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Calibration":
        if d.get("format_version", 1) > FORMAT_VERSION:
            raise ValueError("標定檔版本比程式新，請更新程式")
        for key in ("frame_size", "table_corners"):
            if key not in d:
                raise ValueError(f"標定檔缺少欄位：{key}")
        corners = d["table_corners"]
        keys = ["top_left", "top_right", "bottom_right", "bottom_left"]
        missing = [k for k in keys if k not in corners]
        if missing:
            raise ValueError(f"標定檔缺少球桌角：{', '.join(missing)}")
        box = lambda v: Box(*v) if v else None
        known = {"format_version", "frame_size", "table_corners", "umpire_box", "scoreboard_box",
                 "source_video", "reference_time", "note"}
        cal = cls(int(d["frame_size"][0]), int(d["frame_size"][1]),
                  [tuple(map(float, corners[k])) for k in keys],
                  box(d.get("umpire_box")), box(d.get("scoreboard_box")),
                  d.get("source_video", ""), float(d.get("reference_time", 0)), d.get("note", ""),
                  {k: v for k, v in d.items() if k not in known})
        cal.validate()
        return cal


def save_calibration(cal: Calibration, path: str) -> None:
    cal.validate()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cal.to_dict(), f, ensure_ascii=False, indent=2)
        f.write("\n")


def load_calibration(path: str) -> Calibration:
    with open(path, encoding="utf-8-sig") as f:
        return Calibration.from_dict(json.load(f))


def parse_points(text: str) -> list[tuple[float, float]]:
    """「x1,y1 x2,y2 ...」→ 座標清單。"""
    points = []
    for item in text.split():
        x, sep, y = item.partition(",")
        if not sep:
            raise ValueError(f"座標格式錯誤（應為 x,y）：{item}")
        points.append((float(x), float(y)))
    return points


def parse_box(text: str) -> Box:
    values = [float(v) for v in text.split(",")]
    if len(values) != 4:
        raise ValueError(f"框的格式錯誤（應為 x,y,寬,高）：{text}")
    return Box(*values)


def reference_image_path(cal_path: str, cal: Calibration) -> str | None:
    """標定檔記錄的參考畫面（鏡頭追蹤用）路徑；相對於標定檔所在資料夾。"""
    name = cal.extra.get("reference_image")
    if not name:
        return None
    return os.path.join(os.path.dirname(os.path.abspath(cal_path)), name)


def order_corners(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """任意順序點的四個角 → 左上、右上、右下、左下（畫面上順時針，從最靠左上的角開始）。"""
    import math
    cx = sum(p[0] for p in points) / len(points)
    cy = sum(p[1] for p in points) / len(points)
    pts = sorted(points, key=lambda p: math.atan2(p[1] - cy, p[0] - cx))  # y 向下 → 順時針
    first = min(range(len(pts)), key=lambda i: pts[i][0] + pts[i][1])
    return pts[first:] + pts[:first]


def create_calibration(video: str, output: str, time: float, table, umpire: Box | None = None,
                       scoreboard: Box | None = None, zones=None, long_side: str = "auto",
                       note: str = "", image: Image.Image | None = None) -> Calibration:
    """建立標定檔，並另存參考畫面（鏡頭追蹤用）。table 可以是任意順序的四個角。"""
    image = image or extract_frame(video, time)
    base = os.path.splitext(output)[0]
    extra = {"reference_image": os.path.basename(base) + "_參考畫面.jpg"}
    if long_side != "auto":
        extra["long_side"] = long_side
    if zones:
        if len(zones) != 2 or any(len(z) < 3 for z in zones):
            raise ValueError("選手區域要剛好兩個多邊形，每個至少 3 點")
        extra["player_zones"] = [[list(map(float, p)) for p in z] for z in zones]
    cal = Calibration(image.width, image.height, order_corners([tuple(map(float, p)) for p in table]),
                      umpire, scoreboard, os.path.basename(video), time, note, extra)
    save_calibration(cal, output)
    image.save(base + "_參考畫面.jpg", quality=92)  # 鏡頭追蹤用，不要刪除
    return cal


def extract_frame(video: str, time: float) -> Image.Image:
    """取出指定時間的一格（已依旋轉資訊轉正）。"""
    cmd = [find_tool("ffmpeg"), "-hide_banner", "-loglevel", "error",
           "-ss", f"{time:.3f}", "-i", video, "-frames:v", "1",
           "-f", "image2pipe", "-vcodec", "png", "-"]
    result = subprocess.run(cmd, capture_output=True)
    if result.returncode != 0 or not result.stdout:
        raise RuntimeError(f"取出畫面失敗：{result.stderr.decode('utf-8', 'replace').strip()}")
    return Image.open(io.BytesIO(result.stdout)).convert("RGB")


def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1
        return ImageFont.load_default()


def render_reference(image: Image.Image, cal: Calibration | None = None, grid: int = 100) -> Image.Image:
    """在畫面上畫座標格線（每 grid 像素一條、標上數字），有標定時畫出球桌與框。"""
    img = image.copy()
    draw = ImageDraw.Draw(img, "RGBA")
    w, h = img.size
    font_size = max(14, w // 80)
    font = _font(font_size)

    def label(xy, text, fill):
        x, y = xy
        bbox = draw.textbbox((x, y), text, font=font)
        draw.rectangle((bbox[0] - 2, bbox[1] - 2, bbox[2] + 2, bbox[3] + 2), fill=(0, 0, 0, 160))
        draw.text((x, y), text, fill=fill, font=font)

    if grid > 0:
        for x in range(0, w, grid):
            major = x % (grid * 5) == 0
            draw.line([(x, 0), (x, h)], fill=(255, 255, 0, 150 if major else 70), width=2 if major else 1)
            label((x + 3, 3), str(x), (255, 255, 0))
        for y in range(grid, h, grid):
            major = y % (grid * 5) == 0
            draw.line([(0, y), (w, y)], fill=(255, 255, 0, 150 if major else 70), width=2 if major else 1)
            label((3, y + 3), str(y), (255, 255, 0))

    if cal:
        if (cal.frame_width, cal.frame_height) != (w, h):
            cal = cal.scaled_to(w, h)
        line_w = max(2, w // 600)
        draw.polygon(cal.table, outline=(0, 255, 0, 255), fill=(0, 255, 0, 40), width=line_w)
        r = line_w * 3
        for name, (x, y) in zip(CORNER_LABELS, cal.table):
            draw.ellipse((x - r, y - r, x + r, y + r), fill=(255, 0, 0, 255))
            label((x + r + 2, y + r + 2), f"{name} ({x:.0f},{y:.0f})", (255, 255, 255))
        for i, zone in enumerate(cal.extra.get("player_zones") or []):
            draw.polygon([tuple(p) for p in zone], outline=(255, 128, 0, 255), width=line_w)
            label(tuple(zone[0]), f"Player zone {i + 1}", (255, 160, 0))
        for name, box, color in (("Umpire", cal.umpire, (0, 200, 255, 255)),
                                 ("Scoreboard", cal.scoreboard, (255, 0, 255, 255))):
            if box:
                draw.rectangle((box.x, box.y, box.x + box.w, box.y + box.h), outline=color, width=line_w)
                label((box.x, box.y + box.h + 2), name, color[:3])
    return img
