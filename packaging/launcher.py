"""Windows 程式的進入點。

雙擊：開啟視窗介面。
加參數 --cli ...：執行指令版（例如 --cli info 影片.mp4）；沒有主控台時，輸出寫到環境變數 RALLY_LOG 指定的檔案。
附帶的 ffmpeg（ffmpeg\\）與模型（models\\）放在程式資料夾裡。
"""

import os
import sys


def _app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _hide_console_windows() -> None:
    """Windows 視窗程式呼叫 ffmpeg 時，不要每次都閃出黑色命令視窗。"""
    if os.name != "nt":
        return
    import subprocess
    original = subprocess.Popen.__init__

    def init(self, *args, **kwargs):
        kwargs.setdefault("creationflags", 0x08000000)  # CREATE_NO_WINDOW
        original(self, *args, **kwargs)
    subprocess.Popen.__init__ = init


def main() -> int:
    _hide_console_windows()
    base = _app_dir()
    if not getattr(sys, "frozen", False) and base not in sys.path:
        sys.path.insert(0, base)   # 直接執行原始碼時找得到 rally_editor
    if os.path.isdir(os.path.join(base, "ffmpeg")):
        os.environ.setdefault("FFMPEG_DIR", os.path.join(base, "ffmpeg"))
    if os.path.isdir(os.path.join(base, "models")):
        os.environ.setdefault("RALLY_MODEL_DIR", os.path.join(base, "models"))
    args = sys.argv[1:]
    if args and args[0] == "--cli":
        log = os.environ.get("RALLY_LOG")
        if sys.stdout is None or log:
            stream = open(log or os.path.join(base, "rally_cli.log"), "w", encoding="utf-8")
            sys.stdout = sys.stderr = stream
        from rally_editor.cli import main as cli_main
        return cli_main(args[1:])
    from rally_editor.gui.app import main as gui_main
    return gui_main(args)


if __name__ == "__main__":
    raise SystemExit(main())
