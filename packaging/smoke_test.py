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
             ("info", ["info", "smoke/test.mp4"]),
             ("cut", ["cut", "smoke/test.mp4", "-o", "smoke/cut.mp4", "-s", "1-3,5-7", "--preset", "ultrafast"]),
             ("calib", ["calib", "smoke/test.mp4", "-t", "2", "-o", "smoke/test_calib.json",
                        "--table", "300,300 900,300 1000,600 200,600"]),
             ("rallies", ["rallies", "smoke/test.mp4", "-c", "smoke/test_calib.json", "--max-players", "2",
                          "--project", "smoke/test_project.json"])]
    for name, args in steps:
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
