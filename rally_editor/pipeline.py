"""完整分析流程（指令 rallies 與視窗介面共用）：

姿勢（含選手篩選、鏡頭追蹤）→ 擊球聲 → 選手區域動作量 → 裁判／計分板（鏡頭固定時）
→ 切出每一分 → 精修起訖點 → 信心分數 → 專案。
"""

import os
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from rally_editor.calibration import load_calibration, reference_image_path
from rally_editor.video_info import probe


@dataclass
class AnalyzeOptions:
    max_players: int = 4          # 單打 2、雙打 4
    fps: float = 5.0
    start: float = 0.0
    end: float | None = None
    use_audio: bool = True
    use_events: bool = True
    tracking: bool = True
    judge: str = "rules"          # rules / evidence（實驗）
    gap_fill: float = 1.0
    min_length: float = 1.0
    min_gap: float = 4.0
    cache_dir: str | None = None


@dataclass
class AnalyzeResult:
    project: object
    points: list
    grades: list
    hits: list | None
    events: list = field(default_factory=list)


def build_player_filter(video: str, calibration: str, opts: AnalyzeOptions, info=None):
    """回傳（已換算到影片大小的標定, 選手篩選器）。有參考畫面時做鏡頭追蹤。"""
    from rally_editor.players import PlayerFilter, PlayerFilterSettings
    cal = load_calibration(calibration)
    info = info or probe(video, check_silence=False)
    ref_path = reference_image_path(calibration, cal)
    cal = cal.scaled_to(*info.display_size)
    tracker = None
    if ref_path and os.path.isfile(ref_path) and opts.tracking:
        from PIL import Image
        from rally_editor.tracking import CameraTracker
        tracker = CameraTracker(np.asarray(Image.open(ref_path).convert("RGB").resize(info.display_size)))
    return cal, PlayerFilter(cal, PlayerFilterSettings(max_players=opts.max_players), tracker)


def analyze(video: str, calibration: str, opts: AnalyzeOptions | None = None,
            log: Callable[[str], None] = print,
            progress: Callable[[str, float], None] | None = None) -> AnalyzeResult:
    """log(訊息)：文字訊息；progress(階段名稱, 0～1)：進度。"""
    from rally_editor.confidence import assess
    from rally_editor.pose import PoseSettings, analyze_poses
    from rally_editor.project import build_project
    from rally_editor.rallies import RallySettings, find_rallies, merge_close
    from rally_editor.refine import refine_points
    from rally_editor.states import classify

    opts = opts or AnalyzeOptions()
    prog = progress or (lambda stage, f: None)
    info = probe(video)
    duration = info.duration
    end = duration if opts.end is None else min(opts.end, duration)

    cal, player_filter = build_player_filter(video, calibration, opts, info)
    log(f"只保留主球桌附近的人（最多 {opts.max_players} 人，鏡頭追蹤：{'開' if player_filter.tracker else '關'}）")
    span = max(1e-6, end - opts.start)
    frames = analyze_poses(video, opts.start, opts.end, PoseSettings(sample_fps=opts.fps), opts.cache_dir,
                           lambda t, e: prog("姿勢分析", min(1.0, (t - opts.start) / span)), player_filter)

    hits = None
    if info.has_audio and opts.use_audio:
        prog("聲音分析", 0.0)
        from rally_editor.audio import detect_hits
        hits = [h.time for h in detect_hits(video, max(0.0, opts.start - 3), None if opts.end is None else opts.end + 3)]

    zm = None
    from rally_editor.players import player_zones
    if player_zones(cal) is not None:
        prog("選手區域動作量", 0.0)
        from rally_editor.motion import zone_motion
        zm = zone_motion(video, cal, info.display_size, opts.start, opts.end)

    events = []
    if (cal.umpire or cal.scoreboard) and opts.use_events:
        from rally_editor.events import camera_is_static, detect_events
        if camera_is_static(frames, cal):
            prog("裁判／計分板", 0.0)
            events = detect_events(video, cal, info.display_size, opts.start, opts.end)
            log("鏡頭固定：裁判／計分板動作 " + (f"{len(events)} 次" if events else "沒有偵測到"))
        else:
            log("鏡頭會移動：不使用裁判／計分板（一律情況 B）")

    prog("切出每一分", 0.0)
    event_times = [e.start for e in events]
    if opts.judge == "evidence":
        from rally_editor.judge import judge_rallies
        rallies = judge_rallies(classify(frames, cal), zone_motion=zm, hits=hits, duration=duration,
                                event_times=event_times)
    else:
        rallies = find_rallies(classify(frames, cal, zone_motion=zm),
                               RallySettings(gap_fill=opts.gap_fill, min_length=opts.min_length), duration,
                               event_times)
        rallies = merge_close(rallies, event_times, opts.min_gap)
    points = refine_points(rallies, hits, duration, events=events)
    grades = assess(points, hits)
    project = build_project(video, duration, points, grades, calibration,
                            {"fps": opts.fps, "max_players": opts.max_players, "audio": hits is not None,
                             "gap_fill": opts.gap_fill, "min_length": opts.min_length, "min_gap": opts.min_gap})
    prog("完成", 1.0)
    return AnalyzeResult(project, points, grades, hits, events)
