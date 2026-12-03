"""鏡頭追蹤：手持或微動的鏡頭會讓球桌在畫面中移動，標定的位置要跟著移。

比對標定參考畫面和目前畫面的 ORB 特徵點，用 RANSAC 算出透視換算（homography），
再把球桌四角、裁判框、計分板框換算到目前畫面。
"""

import cv2
import numpy as np

from rally_editor.calibration import Box, Calibration


class CameraTracker:
    def __init__(self, reference: np.ndarray, scale: float = 0.5, min_inliers: int = 40):
        """reference：標定時的參考畫面（RGB 陣列，顯示畫面大小）。"""
        self.scale = scale
        self.min_inliers = min_inliers
        self._orb = cv2.ORB_create(3000)
        self._matcher = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
        self._ref_kp, self._ref_desc = self._orb.detectAndCompute(self._gray(reference), None)
        self.last_h = np.eye(3)
        self.last_inliers = 0

    def _gray(self, image: np.ndarray) -> np.ndarray:
        small = cv2.resize(image, None, fx=self.scale, fy=self.scale, interpolation=cv2.INTER_AREA)
        return cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)

    def track(self, frame: np.ndarray) -> np.ndarray:
        """回傳 參考畫面 → 目前畫面 的換算矩陣（顯示畫面像素座標）。失敗時沿用上一次的結果。"""
        kp, desc = self._orb.detectAndCompute(self._gray(frame), None)
        self.last_inliers = 0
        if desc is None or self._ref_desc is None or len(kp) < self.min_inliers:
            return self.last_h
        matches = sorted(self._matcher.match(self._ref_desc, desc), key=lambda m: m.distance)[:800]
        if len(matches) < self.min_inliers:
            return self.last_h
        src = np.float32([self._ref_kp[m.queryIdx].pt for m in matches])
        dst = np.float32([kp[m.trainIdx].pt for m in matches])
        h, mask = cv2.findHomography(src, dst, cv2.RANSAC, 3.0)
        if h is None or mask.sum() < self.min_inliers:
            return self.last_h
        s = np.diag([self.scale, self.scale, 1.0])
        self.last_h = np.linalg.inv(s) @ h @ s  # 換回原始像素座標
        self.last_inliers = int(mask.sum())
        return self.last_h


def transform_points(h: np.ndarray, points) -> list[tuple[float, float]]:
    pts = cv2.perspectiveTransform(np.array(points, np.float64).reshape(-1, 1, 2), h)
    return [(float(x), float(y)) for x, y in pts.reshape(-1, 2)]


def transform_calibration(cal: Calibration, h: np.ndarray) -> Calibration:
    """把標定（球桌四角、裁判框、計分板框）換算到目前畫面。"""
    def box(b: Box | None) -> Box | None:
        if not b:
            return None
        pts = transform_points(h, [(b.x, b.y), (b.x + b.w, b.y), (b.x + b.w, b.y + b.h), (b.x, b.y + b.h)])
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return Box(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))
    extra = dict(cal.extra)
    if extra.get("player_zones"):
        extra["player_zones"] = [transform_points(h, z) for z in extra["player_zones"]]
    return Calibration(cal.frame_width, cal.frame_height, transform_points(h, cal.table),
                       box(cal.umpire), box(cal.scoreboard), cal.source_video,
                       cal.reference_time, cal.note, extra)
