"""指令入口：python -m rally_editor <子指令> ..."""

import argparse
import json
import os
import sys

import numpy as np

from rally_editor import __version__
from rally_editor.audio import HitSettings, detect_hits, write_hits_csv
from rally_editor.calibration import (Calibration, extract_frame, load_calibration, parse_box,
                                     parse_points, reference_image_path, render_reference,
                                     save_calibration)
from rally_editor.cutter import EncodeSettings, cut_video, parse_segments, parse_time
from rally_editor.timecodes import ClipRecord, format_text, write_csv, write_text
from rally_editor.timecodes import format_time as _format_time
from rally_editor.video_info import probe


def cmd_info(args: argparse.Namespace) -> int:
    for path in args.videos:
        info = probe(path)
        if args.json:
            print(json.dumps(info.to_dict(), ensure_ascii=False, indent=2))
            continue
        dw, dh = info.display_size
        print(f"檔案：{info.path}")
        print(f"  長度：{_format_time(info.duration)}（{info.duration:.3f} 秒）")
        print(f"  解析度：{info.width}×{info.height}（顯示 {dw}×{dh}）")
        print(f"  影格率：{info.fps:.3f} fps")
        print(f"  旋轉：{info.rotation}°")
        print(f"  影像：{info.video_codec}，{info.pix_fmt}，{'全範圍' if info.is_full_range else '有限範圍'}色彩")
        if info.has_audio:
            print(f"  聲音：有（{info.audio_codec}，{info.audio_sample_rate} Hz）")
        elif info.audio_track:
            print(f"  聲音：無（有 {info.audio_codec} 音軌但全靜音）")
        else:
            print("  聲音：無")
    return 0


def cmd_cut(args: argparse.Namespace) -> int:
    text = args.segments or ""
    if args.segments_file:
        with open(args.segments_file, encoding="utf-8") as f:
            text += "\n" + f.read()
    segments = parse_segments(text)
    settings = EncodeSettings(crf=args.crf, preset=args.preset)

    def progress(i, total, seg):
        print(f"[{i}/{total}] 編碼 {_format_time(seg.start)} - {_format_time(seg.end)}", flush=True)

    clips = cut_video(args.video, segments, args.output, settings, progress)
    records = [ClipRecord(c) for c in clips]
    print(f"完成：{args.output}")
    print(format_text(records), end="")
    if not args.no_list:
        base = os.path.splitext(args.output)[0]
        names = (os.path.basename(args.video), os.path.basename(args.output))
        write_csv(records, base + "_時間碼.csv")
        write_text(records, base + "_時間碼.txt", *names)
        print(f"時間碼清單：{base}_時間碼.csv、{base}_時間碼.txt")
    return 0


def cmd_frame(args: argparse.Namespace) -> int:
    cal = load_calibration(args.calibration) if args.calibration else None
    image = extract_frame(args.video, args.time)
    render_reference(image, cal, args.grid).save(args.output)
    print(f"參考畫面：{args.output}（{image.width}×{image.height}，時間 {_format_time(args.time)}）")
    return 0


def cmd_calib(args: argparse.Namespace) -> int:
    image = extract_frame(args.video, args.time)
    base = os.path.splitext(args.output)[0]
    extra = {"reference_image": os.path.basename(base) + "_參考畫面.jpg"}
    if args.long_side != "auto":
        extra["long_side"] = args.long_side
    if args.zones:
        zones = [parse_points(z) for z in args.zones.split("|")]
        if len(zones) != 2 or any(len(z) < 3 for z in zones):
            raise ValueError("選手區域要剛好兩個多邊形，每個至少 3 點，用 | 分開")
        extra["player_zones"] = [[list(p) for p in z] for z in zones]
    cal = Calibration(image.width, image.height, parse_points(args.table),
                      parse_box(args.umpire) if args.umpire else None,
                      parse_box(args.scoreboard) if args.scoreboard else None,
                      os.path.basename(args.video), args.time, args.note or "", extra)
    save_calibration(cal, args.output)
    image.save(base + "_參考畫面.jpg", quality=92)  # 鏡頭追蹤用，不要刪除
    preview = os.path.splitext(args.output)[0] + "_預覽.png"
    render_reference(image, cal, args.grid).save(preview)
    print(f"標定檔：{args.output}")
    print(f"預覽圖：{preview}（請確認綠色框是否貼齊球桌）")
    return 0


def cmd_hits(args: argparse.Namespace) -> int:
    settings = HitSettings(highpass_hz=args.highpass, threshold_db=args.threshold)
    hits = detect_hits(args.video, args.start, args.end, settings)
    print(f"找到 {len(hits)} 個候選擊球聲")
    if args.output:
        write_hits_csv(hits, args.output)
        print(f"清單：{args.output}")
    else:
        for h in hits:
            print(f"  {_format_time(h.time)}  {h.level_db:6.1f} dB  +{h.prominence:.1f} dB")
    return 0


def _player_filter(args: argparse.Namespace):
    """依 -c 標定檔建立選手篩選器（含鏡頭追蹤）；回傳（已換算到影片大小的標定, 篩選器）。"""
    from rally_editor.players import PlayerFilter, PlayerFilterSettings
    cal = load_calibration(args.calibration)
    info = probe(args.video, check_silence=False)
    ref_path = reference_image_path(args.calibration, cal)
    cal = cal.scaled_to(*info.display_size)
    tracker = None
    if ref_path and os.path.isfile(ref_path) and not args.no_tracking:
        from PIL import Image
        from rally_editor.tracking import CameraTracker
        ref = Image.open(ref_path).convert("RGB").resize(info.display_size)
        tracker = CameraTracker(np.asarray(ref))
    player_filter = PlayerFilter(cal, PlayerFilterSettings(max_players=args.max_players), tracker)
    print(f"只保留主球桌附近的人（最多 {args.max_players} 人，球桌長邊：{player_filter.geometry.long_side}，"
          f"鏡頭追蹤：{'開' if tracker else '關（標定檔沒有參考畫面）' if not args.no_tracking else '關'}）")
    return cal, player_filter


def _zone_motion(args: argparse.Namespace, cal, info):
    """標定檔有選手區域時，計算區域動作量（補救找人模型漏掉被擋住的選手）。"""
    from rally_editor.players import player_zones
    if player_zones(cal) is None:
        return None
    from rally_editor.motion import zone_motion
    print("計算選手區域動作量…", flush=True)
    return zone_motion(args.video, cal, info.display_size, args.start, args.end)


def _progress_printer():
    last = [-1.0]

    def progress(t, end):
        if t - last[0] >= 1.0:  # 每秒更新一次
            last[0] = t
            print(f"\r  姿勢分析中 {_format_time(min(t, end))} / {_format_time(end)}", end="", flush=True)
    return progress


def cmd_pose(args: argparse.Namespace) -> int:
    import time as _time
    from rally_editor.pose import PoseSettings, analyze_poses, draw_poses

    settings = PoseSettings(sample_fps=args.fps, pose_model=args.model)
    cal, player_filter = _player_filter(args) if args.calibration else (None, None)
    t0 = _time.time()

    frames = analyze_poses(args.video, args.start, args.end, settings, args.cache_dir,
                           _progress_printer(), player_filter)
    print()
    people = [len(f.people) for f in frames]
    posed = [sum(p.landmarks is not None for p in f.people) for f in frames]
    print(f"完成：{len(frames)} 格，平均每格 {np.mean(people) if frames else 0:.1f} 人"
          f"（有關節點 {np.mean(posed) if frames else 0:.1f} 人），耗時 {_time.time() - t0:.1f} 秒")
    if args.preview and frames:
        target = args.preview_time if args.preview_time is not None else frames[0].time
        frame = min(frames, key=lambda f: abs(f.time - target))
        image = extract_frame(args.video, frame.time)
        if cal:
            from rally_editor.tracking import transform_calibration
            shown = transform_calibration(cal, frame.homography) if frame.homography is not None else cal
            image = render_reference(image, shown, grid=0)
        draw_poses(image, frame.people).save(args.preview)
        print(f"預覽圖：{args.preview}（時間 {_format_time(frame.time)}，{len(frame.people)} 人）")
    return 0


def cmd_states(args: argparse.Namespace) -> int:
    from rally_editor.pose import PoseSettings, analyze_poses
    from rally_editor.states import classify, timeline, write_states_csv

    cal, player_filter = _player_filter(args)
    frames = analyze_poses(args.video, args.start, args.end, PoseSettings(sample_fps=args.fps),
                           args.cache_dir, _progress_printer(), player_filter)
    print()
    states = classify(frames, cal, zone_motion=_zone_motion(args, cal, probe(args.video, check_silence=False)))
    print("R 對打　S 發球準備　. 空檔　? 找不到選手（每格 {:.1f} 秒）".format(1 / args.fps))
    print(timeline(states))
    if args.output:
        write_states_csv(states, args.output)
        print(f"逐格狀態：{args.output}")
    return 0


def _export(project, output: str, args: argparse.Namespace, video: str | None = None) -> None:
    from rally_editor.project import export_project

    def progress(i, total, seg):
        print(f"\r  輸出第 {i}/{total} 段", end="", flush=True)

    records = export_project(project, output, EncodeSettings(crf=args.crf, preset=args.preset), video, progress)
    base = os.path.splitext(output)[0]
    print(f"\n剪輯版：{output}（{len(records)} 段，{_format_time(records[-1].clip.edited_end)}）")
    print(f"時間碼清單：{base}_時間碼.csv、{base}_時間碼.txt")


def cmd_export(args: argparse.Namespace) -> int:
    from rally_editor.project import load_project
    project = load_project(args.project)
    video = args.video or project.video
    if not os.path.isfile(video):
        raise FileNotFoundError(f"找不到原影片：{video}（影片搬家了的話，用 --video 指定新位置）")
    info = probe(video, check_silence=False)
    if abs(info.duration - project.duration) > 0.5:
        raise ValueError(f"影片長度（{info.duration:.1f} 秒）和專案記錄的（{project.duration:.1f} 秒）不同，可能不是同一支影片")
    kept = [p for p in project.points if p.keep]
    print(f"專案：{args.project}（{len(project.points)} 分，輸出 {len(kept)} 分）")
    _export(project, args.output, args, video)
    return 0


def cmd_gui(args: argparse.Namespace) -> int:
    from rally_editor.gui.app import main
    return main([args.project] if args.project else [])


def cmd_review(args: argparse.Namespace) -> int:
    from rally_editor.project import load_project
    from rally_editor.review import make_review_video
    project = load_project(args.project)
    n = make_review_video(project, args.output, args.video,
                          progress=lambda i, t: print(f"\r  輸出第 {i}/{t} 分", end="", flush=True))
    print(f"\n檢查用影片：{args.output}（{n} 分；左上角：第幾分、原影片時間、情況 A／B；底色 = 信心）")
    return 0


def cmd_evaluate(args: argparse.Namespace) -> int:
    from rally_editor.evaluate import evaluate, format_report, load_reference
    from rally_editor.project import load_project
    project = load_project(args.project)
    ref_path = args.reference
    if not ref_path:
        name = os.path.splitext(os.path.basename(project.video))[0]
        ref_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "reference", name + ".json")
        if not os.path.isfile(ref_path):
            raise FileNotFoundError(f"找不到 {name} 的參考答案，請用 --reference 指定")
    output_info = source_info = None
    if args.output_video:
        output_info = probe(args.output_video, check_silence=False)
        source_info = probe(args.video or project.video, check_silence=False)
    report = evaluate(project, load_reference(ref_path), output_info, source_info)
    text = format_report(report)
    print(text)
    if args.save:
        with open(args.save, "w", encoding="utf-8-sig") as f:
            f.write(text + "\n")
        print(f"評估報告：{args.save}")
    return 0 if report.passed else 2


def cmd_rallies(args: argparse.Namespace) -> int:
    from rally_editor.cutter import Segment
    from rally_editor.pose import PoseSettings, analyze_poses
    from rally_editor.rallies import RallySettings, find_rallies, merge_close
    from rally_editor.confidence import GREEN, RED, YELLOW, assess
    from rally_editor.project import build_project, save_project
    from rally_editor.refine import refine_points
    from rally_editor.states import classify

    cal, player_filter = _player_filter(args)
    frames = analyze_poses(args.video, args.start, args.end, PoseSettings(sample_fps=args.fps),
                           args.cache_dir, _progress_printer(), player_filter)
    print()
    info = probe(args.video)
    duration = info.duration
    hits = None
    if info.has_audio and not args.no_audio:
        from rally_editor.audio import detect_hits
        hits = [h.time for h in detect_hits(args.video, max(0.0, args.start - 3), None if args.end is None else args.end + 3)]
    zm = _zone_motion(args, cal, info)
    events = []
    if (cal.umpire or cal.scoreboard) and not args.no_events:
        from rally_editor.events import camera_is_static, detect_events
        if camera_is_static(frames, cal):
            print("鏡頭固定：偵測裁判／計分板動作…", flush=True)
            events = detect_events(args.video, cal, info.display_size, args.start, args.end)
            print("  " + ("、".join(f"{e.source} {e.start:.1f}" for e in events) if events else "沒有偵測到"))
        else:
            print("鏡頭會移動：不使用裁判／計分板（一律情況 B）")
    if args.judge == "evidence":
        from rally_editor.judge import judge_rallies
        rallies = judge_rallies(classify(frames, cal), zone_motion=zm, hits=hits, duration=duration,
                                event_times=[e.start for e in events])
    else:
        rallies = find_rallies(classify(frames, cal, zone_motion=zm),
                               RallySettings(gap_fill=args.gap_fill, min_length=args.min_length), duration,
                               [e.start for e in events])
        rallies = merge_close(rallies, [e.start for e in events], args.min_gap)
    points = refine_points(rallies, hits, duration, events=events)
    grades = assess(points, hits)
    print(f"找到 {len(points)} 分（聲音：{'有' if hits is not None else '無'}；"
          f"情況 A {sum(p.end_case == 'A' for p in points)} 分、情況 B {sum(p.end_case == 'B' for p in points)} 分）")
    for i, (p, (level, reasons)) in enumerate(zip(points, grades), 1):
        print(f"  {i:3d}. {level} 拋球 {_format_time(p.toss)}（{p.toss_source}） 最後一拍 {_format_time(p.last_hit)}（{p.last_hit_source}）"
              f" ｜ 情況 {p.end_case} ｜ 剪輯 {_format_time(p.clip_start)} - {_format_time(p.clip_end)}")
        for reason in reasons:
            print(f"         - {reason}")
    counts = {lv: sum(1 for g, _ in grades if g == lv) for lv in (GREEN, YELLOW, RED)}
    print(f"信心：🟢 {counts[GREEN]}　🟡 {counts[YELLOW]}　🔴 {counts[RED]}")
    project = build_project(args.video, duration, points, grades, args.calibration,
                            {"fps": args.fps, "max_players": args.max_players, "audio": hits is not None,
                             "gap_fill": args.gap_fill, "min_length": args.min_length})
    project_path = args.project or (os.path.splitext(args.cut)[0] + "_專案.json" if args.cut else None)
    if project_path:
        save_project(project, project_path)
        print(f"專案檔：{project_path}（可修改後用 export 指令直接輸出）")
    if args.cut and points:
        _export(project, args.cut, args)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="rally_editor", description="桌球對打自動剪輯（指令版）")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_info = sub.add_parser("info", help="印出影片基本資訊")
    p_info.add_argument("videos", nargs="+", help="影片檔路徑")
    p_info.add_argument("--json", action="store_true", help="以 JSON 輸出")
    p_info.set_defaults(func=cmd_info)

    p_frame = sub.add_parser("frame", help="輸出一張帶座標格線的參考畫面（PNG）")
    p_frame.add_argument("video", help="影片檔")
    p_frame.add_argument("-o", "--output", required=True, help="輸出圖片（.png）")
    p_frame.add_argument("-t", "--time", type=parse_time, default=1.0, help="取哪個時間的畫面（預設 1 秒）")
    p_frame.add_argument("--grid", type=int, default=100, help="格線間距（像素，0 = 不畫）")
    p_frame.add_argument("-c", "--calibration", help="標定檔；有的話會畫出球桌與框")
    p_frame.set_defaults(func=cmd_frame)

    p_calib = sub.add_parser("calib", help="建立球桌標定檔（JSON）並輸出預覽圖")
    p_calib.add_argument("video", help="影片檔")
    p_calib.add_argument("-o", "--output", required=True, help="標定檔（.json）")
    p_calib.add_argument("--table", required=True,
                         help='球桌四個角，依 左上 右上 右下 左下，例如 "612,540 1300,540 1450,760 470,760"')
    p_calib.add_argument("--umpire", help="選填：裁判位置 x,y,寬,高")
    p_calib.add_argument("--scoreboard", help="選填：計分板位置 x,y,寬,高")
    p_calib.add_argument("-t", "--time", type=parse_time, default=1.0, help="預覽用的畫面時間")
    p_calib.add_argument("--grid", type=int, default=100, help="預覽圖格線間距（0 = 不畫）")
    p_calib.add_argument("--note", help="備註，例如場地名稱")
    p_calib.add_argument("--zones", help='選填：兩端選手活動區域（鏡頭很低時用），例如 "x,y x,y x,y x,y | x,y x,y x,y x,y"')
    p_calib.add_argument("--long-side", default="auto", choices=["auto", "top", "left"],
                         help="球桌長邊：top＝左上到右上那邊、left＝左上到左下那邊（預設依畫面長度自動判斷）")
    p_calib.set_defaults(func=cmd_calib)

    p_hits = sub.add_parser("hits", help="偵測擊球聲，輸出時間點清單")
    p_hits.add_argument("video", help="影片檔")
    p_hits.add_argument("-s", "--start", type=parse_time, default=0.0, help="從哪裡開始分析")
    p_hits.add_argument("-e", "--end", type=parse_time, help="分析到哪裡（預設到結尾）")
    p_hits.add_argument("-o", "--output", help="輸出 CSV；沒指定則印在畫面上")
    p_hits.add_argument("--highpass", type=float, default=1500.0, help="高通濾波頻率（Hz，預設 1500）")
    p_hits.add_argument("--threshold", type=float, default=8.0, help="比背景大聲多少 dB（預設 8）")
    p_hits.set_defaults(func=cmd_hits)

    p_pose = sub.add_parser("pose", help="姿勢偵測：找出人物關節點並存成快取")
    p_pose.add_argument("video", help="影片檔")
    p_pose.add_argument("-s", "--start", type=parse_time, default=0.0, help="從哪裡開始")
    p_pose.add_argument("-e", "--end", type=parse_time, help="到哪裡（預設到結尾）")
    p_pose.add_argument("--fps", type=float, default=5.0, help="每秒取幾格（預設 5）")
    p_pose.add_argument("--model", default="pose_full", choices=["pose_lite", "pose_full", "pose_heavy"])
    p_pose.add_argument("--cache-dir", help="快取資料夾（預設在使用者的本機快取資料夾）")
    p_pose.add_argument("-c", "--calibration", help="標定檔；有的話只保留主球桌附近的人（較快）")
    p_pose.add_argument("--no-tracking", action="store_true", help="不做鏡頭追蹤（鏡頭完全固定時可省一點時間）")
    p_pose.add_argument("--max-players", type=int, default=4, help="最多保留幾位選手（單打 2、雙打 4，預設 4）")
    p_pose.add_argument("--preview", help="輸出一張畫出骨架的預覽圖（.png）")
    p_pose.add_argument("--preview-time", type=parse_time, help="預覽圖的時間（預設第一格）")
    p_pose.set_defaults(func=cmd_pose)

    p_states = sub.add_parser("states", help="判斷每一格的選手狀態（對打／發球準備／空檔）")
    p_states.add_argument("video", help="影片檔")
    p_states.add_argument("-c", "--calibration", required=True, help="標定檔")
    p_states.add_argument("-s", "--start", type=parse_time, default=0.0, help="從哪裡開始")
    p_states.add_argument("-e", "--end", type=parse_time, help="到哪裡（預設到結尾）")
    p_states.add_argument("--fps", type=float, default=5.0, help="每秒取幾格（預設 5）")
    p_states.add_argument("--max-players", type=int, default=4, help="單打 2、雙打 4（預設 4）")
    p_states.add_argument("--no-tracking", action="store_true", help="不做鏡頭追蹤")
    p_states.add_argument("--cache-dir", help="快取資料夾")
    p_states.add_argument("-o", "--output", help="輸出逐格狀態 CSV（含膝蓋、前傾角度）")
    p_states.set_defaults(func=cmd_states)

    p_r = sub.add_parser("rallies", help="自動找出每一分並精修起訖點；加 --cut 直接輸出剪輯版")
    p_r.add_argument("video", help="影片檔")
    p_r.add_argument("-c", "--calibration", required=True, help="標定檔")
    p_r.add_argument("-s", "--start", type=parse_time, default=0.0, help="從哪裡開始")
    p_r.add_argument("-e", "--end", type=parse_time, help="到哪裡（預設到結尾）")
    p_r.add_argument("--fps", type=float, default=5.0, help="每秒取幾格（預設 5）")
    p_r.add_argument("--max-players", type=int, default=4, help="單打 2、雙打 4（預設 4）")
    p_r.add_argument("--no-tracking", action="store_true", help="不做鏡頭追蹤")
    p_r.add_argument("--cache-dir", help="快取資料夾")
    p_r.add_argument("--gap-fill", type=float, default=1.0, help="短於此秒數的空檔補起來（預設 1）")
    p_r.add_argument("--min-length", type=float, default=1.0, help="短於此秒數的片段去掉（預設 1）")
    p_r.add_argument("--min-gap", type=float, default=4.0,
                     help="兩分間隔小於此秒數、中間又沒有裁判／計分板動作 → 視為同一分（預設 4）")
    p_r.add_argument("--judge", choices=["rules", "evidence"], default="rules",
                     help="判斷方式：rules（預設，規則）或 evidence（實驗中：證據加分＋前後文）")
    p_r.add_argument("--no-audio", action="store_true", help="不用聲音（只靠姿勢）")
    p_r.add_argument("--no-events", action="store_true", help="不偵測裁判／計分板（一律情況 B）")
    p_r.add_argument("--cut", help="直接輸出剪輯版影片（.mp4）與時間碼清單；同時存專案檔 <名稱>_專案.json")
    p_r.add_argument("--project", help="把分析結果存成專案檔（.json），之後可用 export 輸出")
    p_r.add_argument("--crf", type=int, default=18, help="畫質（預設 18）")
    p_r.add_argument("--preset", default="medium", help="x264 速度（預設 medium）")
    p_r.set_defaults(func=cmd_rallies)

    p_ex = sub.add_parser("export", help="讀取專案檔，直接輸出剪輯版（不重新分析）")
    p_ex.add_argument("project", help="專案檔（.json）")
    p_ex.add_argument("-o", "--output", required=True, help="輸出影片（.mp4）")
    p_ex.add_argument("--video", help="原影片的新位置（影片搬家時用）")
    p_ex.add_argument("--crf", type=int, default=18, help="畫質（預設 18）")
    p_ex.add_argument("--preset", default="medium", help="x264 速度（預設 medium）")
    p_ex.set_defaults(func=cmd_export)

    p_gui = sub.add_parser("gui", help="開啟視窗介面（逐段確認、微調、合併輸出）")
    p_gui.add_argument("project", nargs="?", help="專案檔（.json）")
    p_gui.set_defaults(func=cmd_gui)

    p_rv = sub.add_parser("review", help="從專案檔輸出檢查用影片（720p，標出第幾分、原影片時間、信心）")
    p_rv.add_argument("project", help="專案檔（.json）")
    p_rv.add_argument("-o", "--output", required=True, help="輸出影片（.mp4）")
    p_rv.add_argument("--video", help="原影片的新位置")
    p_rv.set_defaults(func=cmd_review)

    p_ev = sub.add_parser("evaluate", help="把專案檔和參考答案比對，檢查驗收標準")
    p_ev.add_argument("project", help="專案檔（.json）")
    p_ev.add_argument("--reference", help="參考答案（預設 reference/<影片名稱>.json）")
    p_ev.add_argument("--output-video", help="剪輯版影片；有的話也檢查畫質是否和原影片一致")
    p_ev.add_argument("--video", help="原影片的新位置（影片搬家時用）")
    p_ev.add_argument("--save", help="把評估報告存成文字檔")
    p_ev.set_defaults(func=cmd_evaluate)

    p_cut = sub.add_parser("cut", help="依時間區間剪出影片（硬切）")
    p_cut.add_argument("video", help="原影片檔")
    p_cut.add_argument("-o", "--output", required=True, help="輸出影片檔（.mp4）")
    p_cut.add_argument("-s", "--segments", help='時間區間，例如 "5-12.5,00:20-00:31.2"')
    p_cut.add_argument("-f", "--segments-file", help="時間區間檔，每行一段「開始-結束」")
    p_cut.add_argument("--crf", type=int, default=18, help="畫質（越小越好，預設 18）")
    p_cut.add_argument("--preset", default="medium", help="x264 速度（預設 medium）")
    p_cut.add_argument("--no-list", action="store_true", help="不輸出時間碼清單（CSV／文字檔）")
    p_cut.set_defaults(func=cmd_cut)
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # Windows 主控台顯示中文
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (FileNotFoundError, RuntimeError, ValueError) as e:
        print(f"錯誤：{e}", file=sys.stderr)
        return 1
