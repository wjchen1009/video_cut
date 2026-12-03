"""姿勢偵測：先用物體偵測找出畫面中的人，再對每個人裁切放大後跑姿勢模型（兩段式）。

MediaPipe 的姿勢模型直接用在整個廣角畫面時只抓得到靠近鏡頭的人，所以先找人再逐一偵測。
模型（Apache 2.0）第一次使用時自動下載到模型資料夾。

結果以 60 秒為一塊存成快取（.npz），中斷後重跑會直接讀已完成的部分。
座標一律是轉正後的顯示畫面像素。
"""

import hashlib
import json
import os
import subprocess
import urllib.request
from dataclasses import asdict, dataclass
from typing import Callable

import numpy as np

from rally_editor.ffmpeg_tools import find_tool
from rally_editor.video_info import probe

MODEL_URLS = {
    "efficientdet_lite0": "https://storage.googleapis.com/mediapipe-models/object_detector/efficientdet_lite0/float32/latest/efficientdet_lite0.tflite",
    "efficientdet_lite2": "https://storage.googleapis.com/mediapipe-models/object_detector/efficientdet_lite2/float32/latest/efficientdet_lite2.tflite",
    "pose_lite": "https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/latest/pose_landmarker_lite.task",
    "pose_full": "https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_full/float16/latest/pose_landmarker_full.task",
    "pose_heavy": "https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_heavy/float16/latest/pose_landmarker_heavy.task",
}
NUM_LANDMARKS = 33   # MediaPipe Pose 關節點數量
BLOCK_SEC = 60.0     # 快取分塊長度
CACHE_VERSION = 3


@dataclass
class PoseSettings:
    sample_fps: float = 5.0               # 每秒取幾格
    detector: str = "efficientdet_lite2"  # 找人的模型（lite0 較快但會漏掉人）
    pose_model: str = "pose_full"         # 姿勢模型：pose_lite / pose_full / pose_heavy
    person_score: float = 0.3             # 找人的最低信心
    max_people: int = 20
    crop_scale: float = 1.3               # 裁切範圍 = 人框的長邊 × 此倍數

    def key(self) -> str:
        text = json.dumps(asdict(self), sort_keys=True) + f"v{CACHE_VERSION}"
        return hashlib.sha1(text.encode()).hexdigest()[:10]


@dataclass
class Person:
    box: tuple[float, float, float, float]  # x, y, 寬, 高
    score: float
    landmarks: np.ndarray | None            # (33, 3)：x 像素、y 像素、可見度；姿勢失敗為 None


@dataclass
class FramePoses:
    time: float
    people: list[Person]
    homography: np.ndarray | None = None  # 標定參考畫面 → 這一格（有鏡頭追蹤時）


def model_dir() -> str:
    return os.environ.get("RALLY_MODEL_DIR") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models")


def default_cache_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "rally_editor", "cache")


def ensure_model(name: str) -> str:
    """回傳模型檔路徑；沒有的話自動下載。"""
    url = MODEL_URLS[name]
    path = os.path.join(model_dir(), os.path.basename(url))
    if not os.path.isfile(path):
        os.makedirs(model_dir(), exist_ok=True)
        print(f"下載模型 {name} …", flush=True)
        tmp = path + ".part"
        urllib.request.urlretrieve(url, tmp)
        os.replace(tmp, path)
    return path


class PoseDetector:
    def __init__(self, settings: PoseSettings):
        # 延後匯入：只有用到姿勢偵測時才需要 mediapipe
        import mediapipe as mp
        from mediapipe.tasks import python as mpt
        from mediapipe.tasks.python import vision
        self._mp = mp
        self.settings = settings
        self._detector = vision.ObjectDetector.create_from_options(vision.ObjectDetectorOptions(
            base_options=mpt.BaseOptions(model_asset_path=ensure_model(settings.detector)),
            category_allowlist=["person"], score_threshold=settings.person_score,
            max_results=settings.max_people))
        self._pose = vision.PoseLandmarker.create_from_options(vision.PoseLandmarkerOptions(
            base_options=mpt.BaseOptions(model_asset_path=ensure_model(settings.pose_model)),
            num_poses=1, min_pose_detection_confidence=0.3, min_pose_presence_confidence=0.3))

    def close(self) -> None:
        self._detector.close()
        self._pose.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _image(self, array: np.ndarray):
        return self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=np.ascontiguousarray(array))

    def detect(self, frame: np.ndarray, player_filter=None) -> tuple[list[Person], np.ndarray | None]:
        """找人並偵測姿勢。有 player_filter 時只保留主球桌附近的人，也只對他們跑姿勢（省時間）。
        回傳（人物清單, 鏡頭換算矩陣或 None）。"""
        h, w = frame.shape[:2]
        people = []
        homography = None
        detections = self._detector.detect(self._image(frame)).detections
        if player_filter is not None:
            player_filter, homography = player_filter.at_frame(frame)
            boxes = [(d.bounding_box.origin_x, d.bounding_box.origin_y,
                      d.bounding_box.width, d.bounding_box.height) for d in detections]
            detections = [detections[i] for i in player_filter.select_boxes(boxes)]
        for det in detections:
            b = det.bounding_box
            cx, cy = b.origin_x + b.width / 2, b.origin_y + b.height / 2
            half = max(b.width, b.height) * self.settings.crop_scale / 2
            x0, y0 = int(max(0, cx - half)), int(max(0, cy - half))
            x1, y1 = int(min(w, cx + half)), int(min(h, cy + half))
            landmarks = None
            if x1 - x0 > 8 and y1 - y0 > 8:
                result = self._pose.detect(self._image(frame[y0:y1, x0:x1]))
                if result.pose_landmarks:
                    landmarks = np.array([(x0 + p.x * (x1 - x0), y0 + p.y * (y1 - y0), p.visibility)
                                          for p in result.pose_landmarks[0]], dtype=np.float32)
                    if not _inside_box(landmarks, b):
                        landmarks = None  # 骨架跑到旁邊重疊的人身上，視為失敗
            people.append(Person((float(b.origin_x), float(b.origin_y), float(b.width), float(b.height)),
                                 float(det.categories[0].score), landmarks))
        return people, homography


def _inside_box(landmarks: np.ndarray, b, pad: float = 0.15, need: float = 0.7) -> bool:
    """可見的關節點至少 need 比例落在人框（往外擴 pad）內，才算是這個人的骨架。"""
    visible = landmarks[landmarks[:, 2] > 0.5]
    if len(visible) < 5:
        visible = landmarks
    px, py = b.width * pad, b.height * pad
    inside = ((visible[:, 0] >= b.origin_x - px) & (visible[:, 0] <= b.origin_x + b.width + px)
              & (visible[:, 1] >= b.origin_y - py) & (visible[:, 1] <= b.origin_y + b.height + py))
    return inside.mean() >= need


def read_frames(video: str, start: float, duration: float, fps: float, size: tuple[int, int]):
    """依固定取樣率讀出畫面（已轉正），逐格產生 (時間, RGB 陣列)。一次只在記憶體放一格。"""
    w, h = size
    cmd = [find_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin",
           "-ss", f"{start:.3f}", "-t", f"{duration:.3f}", "-i", video,
           "-map", "0:v:0", "-vf", f"fps={fps}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    frame_bytes = w * h * 3
    i = 0
    try:
        while True:
            data = proc.stdout.read(frame_bytes)
            if len(data) < frame_bytes:
                break
            yield start + i / fps, np.frombuffer(data, dtype=np.uint8).reshape(h, w, 3)
            i += 1
    finally:
        proc.stdout.close()
        proc.wait()


# ---- 快取 ----

def _video_key(video: str) -> str:
    st = os.stat(video)
    text = f"{os.path.basename(video)}|{st.st_size}|{int(st.st_mtime)}"
    return os.path.basename(video) + "_" + hashlib.sha1(text.encode()).hexdigest()[:8]


def _pack(frames: list[FramePoses]) -> dict:
    times = np.array([f.time for f in frames], dtype=np.float64)
    frame_idx, boxes, scores, lms = [], [], [], []
    for i, f in enumerate(frames):
        for p in f.people:
            frame_idx.append(i)
            boxes.append(p.box)
            scores.append(p.score)
            lms.append(p.landmarks if p.landmarks is not None
                       else np.full((NUM_LANDMARKS, 3), np.nan, dtype=np.float32))
    return {"times": times,
            "frame_idx": np.array(frame_idx, dtype=np.int32),
            "boxes": np.array(boxes, dtype=np.float32).reshape(-1, 4),
            "scores": np.array(scores, dtype=np.float32),
            "landmarks": np.array(lms, dtype=np.float32).reshape(-1, NUM_LANDMARKS, 3),
            "homography": np.array([f.homography if f.homography is not None else np.full((3, 3), np.nan)
                                    for f in frames], dtype=np.float64).reshape(-1, 3, 3)}


def _unpack(data) -> list[FramePoses]:
    hs = data["homography"] if "homography" in data else [None] * len(data["times"])
    frames = [FramePoses(float(t), [], None if h is None or np.isnan(h).any() else h)
              for t, h in zip(data["times"], hs)]
    for i, box, score, lm in zip(data["frame_idx"], data["boxes"], data["scores"], data["landmarks"]):
        frames[i].people.append(Person(tuple(float(v) for v in box), float(score),
                                       None if np.isnan(lm).all() else lm))
    return frames


def analyze_poses(video: str, start: float = 0.0, end: float | None = None,
                  settings: PoseSettings | None = None, cache_dir: str | None = None,
                  progress: Callable[[float, float], None] | None = None,
                  player_filter=None) -> list[FramePoses]:
    """回傳 [start, end) 期間每個取樣格的人物與關節點。

    取樣時間固定在 區塊開頭 + k / fps 的格點上，所以不同次分析的結果可以合併。
    快取以 60 秒為一塊，每塊記錄已算過的格點；只計算還沒算過的部分。
    player_filter（players.PlayerFilter）：只保留主球桌附近的人；不同標定使用不同快取。
    """
    settings = settings or PoseSettings()
    info = probe(video, check_silence=False)
    end = info.duration if end is None else min(end, info.duration)
    key = settings.key() + (f"_players_{player_filter.key()}" if player_filter else "_all")
    folder = os.path.join(cache_dir or default_cache_dir(), _video_key(video), key)
    os.makedirs(folder, exist_ok=True)
    fps = settings.sample_fps

    result: list[FramePoses] = []
    detector = None
    try:
        block = int(start // BLOCK_SEC)
        while block * BLOCK_SEC < end:
            b_start = block * BLOCK_SEC
            b_end = min(b_start + BLOCK_SEC, info.duration)
            # 這一塊需要的格點範圍 [k0, k1)
            k0 = max(0, int(np.ceil((max(start, b_start) - b_start) * fps - 1e-6)))
            k1 = int(np.ceil((min(end, b_end) - b_start) * fps - 1e-6))
            path = os.path.join(folder, f"block_{block:05d}.npz")
            cached: dict[int, FramePoses] = {}
            if os.path.isfile(path):
                with np.load(path) as data:
                    for f in _unpack(data):
                        cached[round((f.time - b_start) * fps)] = f
            missing = [k for k in range(k0, k1) if k not in cached]
            if missing:
                if detector is None:
                    detector = PoseDetector(settings)
                m0, m1 = missing[0], missing[-1] + 1
                for i, (t, image) in enumerate(read_frames(video, b_start + m0 / fps, (m1 - m0) / fps,
                                                           fps, info.display_size)):
                    k = m0 + i
                    if k not in cached:
                        people, homography = detector.detect(image, player_filter)
                        cached[k] = FramePoses(b_start + k / fps, people, homography)
                    if progress:
                        progress(b_start + k / fps, end)
                tmp = path + ".tmp.npz"
                np.savez_compressed(tmp, **_pack([cached[k] for k in sorted(cached)]))
                os.replace(tmp, path)
            result.extend(cached[k] for k in range(k0, k1) if k in cached)
            block += 1
    finally:
        if detector:
            detector.close()
    return result


# ---- 預覽圖 ----

SKELETON = [(11, 12), (11, 13), (13, 15), (12, 14), (14, 16), (11, 23), (12, 24), (23, 24),
            (23, 25), (25, 27), (24, 26), (26, 28), (0, 11), (0, 12)]


def draw_poses(image, people: list[Person]):
    """在 PIL 圖片上畫出人框與骨架。"""
    from PIL import ImageDraw
    img = image.copy()
    draw = ImageDraw.Draw(img)
    lw = max(2, img.width // 700)
    for p in people:
        x, y, w, h = p.box
        draw.rectangle((x, y, x + w, y + h), outline=(255, 200, 0) if p.landmarks is not None else (128, 128, 128), width=lw)
        if p.landmarks is None:
            continue
        for a, b in SKELETON:
            if p.landmarks[a, 2] > 0.3 and p.landmarks[b, 2] > 0.3:
                draw.line([tuple(p.landmarks[a, :2]), tuple(p.landmarks[b, :2])], fill=(0, 255, 0), width=lw)
    return img
