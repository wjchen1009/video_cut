"""在 Windows 上實測打包好的程式：產生測試影片 → info、cut、calib、rallies → 開啟視窗截圖。
失敗時用 GitHub 註記寫出原因。用法：python packaging/smoke_test.py dist/TableTennisEditor"""

import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(__file__))
from ci_run import annotate  # noqa: E402


def main() -> int:
    app = os.path.abspath(sys.argv[1])
    exe = os.path.join(app, "TableTennisEditor.exe")
    ff = os.path.join(app, "ffmpeg", "ffmpeg.exe")
    os.makedirs("smoke", exist_ok=True)
    subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=size=1280x720:rate=30:duration=12", "-f", "lavfi", "-i", "sine=frequency=1000:duration=12",
                    "-c:v", "libx264", "-c:a", "aac", "-shortest", "smoke/test.mp4"], check=True)
    with open("smoke/ai_list.csv", "w", encoding="utf-8") as f:
        f.write("point,serve_toss,last_hit,umpire_or_scoreboard,winner,confidence,note\n"
                "1,,0:02.5,,near,high,\n2,0:05.0,0:08.0,0:09.0,far,low,測試\n")
    steps = [("version", ["--version"]),
             ("import", ["import", "smoke/test.mp4", "smoke/ai_list.csv", "-o", "smoke/ai_project.json"]),
             ("title_card", None),
             ("export", ["export", "smoke/ai_project.json", "-o", "smoke/ai_export.mp4", "--preset", "ultrafast"]),
             ("info", ["info", "smoke/test.mp4"]),
             ("cut", ["cut", "smoke/test.mp4", "-o", "smoke/cut.mp4", "-s", "1-3,5-7", "--preset", "ultrafast"]),
             ("calib", ["calib", "smoke/test.mp4", "-t", "2", "-o", "smoke/test_calib.json",
                        "--table", "300,300 900,300 1000,600 200,600"]),
             ("rallies", ["rallies", "smoke/test.mp4", "-c", "smoke/test_calib.json", "--max-players", "2",
                          "--project", "smoke/test_project.json"])]
    def add_title_card():   # 匯入後在專案裡加上片頭設定，下一步 export 會把片頭加在最前面
        import json
        with open("smoke/ai_project.json", encoding="utf-8") as f:
            d = json.load(f)
        d.setdefault("settings", {})["title_card"] = {
            "enabled": True, "title": "2026全國菁英賽(北區)", "subtitle": "13歲女生組第一次賽", "badge": "冠軍戰",
            "left_name": "周品忻", "left_team": "東興國中", "right_name": "陳琦恩", "right_team": "海山高中",
            "seconds": 2.0}
        with open("smoke/ai_project.json", "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
    for name, args in steps:
        if args is None:
            add_title_card()
            continue
        log = os.path.abspath(f"smoke/{name}.log")
        env = dict(os.environ, RALLY_LOG=log)
        r = subprocess.run([exe, "--cli"] + args, env=env, timeout=600)
        text = open(log, encoding="utf-8", errors="replace").read() if os.path.isfile(log) else "(沒有輸出)"
        print(f"== {name} (exit {r.returncode})\n{text}", flush=True)
        if r.returncode != 0:
            annotate(f"smoke {name}", f"exit {r.returncode}\n" + "\n".join(text.splitlines()[-40:]))
            return 1
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", RALLY_GUI_SCREENSHOT=os.path.abspath("smoke/gui.png"),
               RALLY_GUI_SCREENSHOT_DELAY="8000", RALLY_LOG=os.path.abspath("smoke/gui.log"))
    r = subprocess.run([exe, "smoke/test_project.json"], env=env, timeout=300)
    if not os.path.isfile("smoke/gui.png"):
        annotate("smoke gui", f"視窗介面沒有成功開啟（exit {r.returncode}）")
        return 1
    print("視窗介面截圖 OK", flush=True)
    if not os.path.isfile("smoke/ai_export_片頭.png"):
        annotate("smoke title card", "輸出時沒有產生片頭圖")
        return 1

    # 播放測試：一般 H.264，以及 iPhone 那種 10-bit HEVC（還沒有預覽影片時直接播原影片）
    subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=size=1920x1080:rate=30:duration=12", "-f", "lavfi", "-i", "sine=frequency=800:duration=12",
                    "-c:v", "libx265", "-pix_fmt", "yuv420p10le", "-tag:v", "hvc1", "-x265-params", "log-level=error",
                    "-c:a", "aac", "-shortest", "smoke/hevc10.mov"], check=True)
    for name, video in (("h264", "smoke/test.mp4"), ("hevc10", "smoke/hevc10.mov")):
        proj = f"smoke/play_{name}.json"
        r = subprocess.run([exe, "--cli", "import", video, "smoke/ai_list.csv", "-o", proj],
                           env=dict(os.environ, RALLY_LOG=os.path.abspath(f"smoke/play_{name}_import.log")), timeout=300)
        result = os.path.abspath(f"smoke/play_{name}.txt")
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", RALLY_GUI_PLAYTEST=result,
                   RALLY_LOG=os.path.abspath(f"smoke/play_{name}.log"))
        subprocess.run([exe, proj], env=env, timeout=300)
        text = open(result, encoding="utf-8").read().strip() if os.path.isfile(result) else "(沒有結果)"
        print(f"== 播放測試 {name}: {text}", flush=True)
        fields = dict(x.split("=", 1) for x in text.split() if "=" in x)
        try:
            moved = int(fields.get("pos_end", 0)) - int(fields.get("pos_start", 0))
            good = int(fields.get("images", 0))
        except ValueError:
            moved, good = 0, 0
        if good < 10 or moved < 1500:
            annotate(f"smoke play {name}", f"按播放後畫面沒有在動：{text}")
            return 1
    print("播放測試 OK", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
