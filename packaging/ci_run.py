"""CI 用：執行一個指令，失敗時把最後 40 行輸出寫成 GitHub 註記（annotation），方便從 API 讀到錯誤原因。

用法：python packaging/ci_run.py 步驟名稱 -- 指令 參數...
"""

import subprocess
import sys


def annotate(title: str, text: str) -> None:
    msg = text.replace("%", "%25").replace("\r", "").replace("\n", "%0A")
    print(f"::error title={title}::{msg}", flush=True)


def main() -> int:
    sep = sys.argv.index("--")
    title, cmd = " ".join(sys.argv[1:sep]), sys.argv[sep + 1:]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          encoding="utf-8", errors="replace")
    print(proc.stdout, flush=True)
    if proc.returncode != 0:
        tail = "\n".join(proc.stdout.strip().splitlines()[-40:])
        annotate(title, f"exit {proc.returncode}\n{tail}")
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
