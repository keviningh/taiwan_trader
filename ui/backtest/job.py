"""
從網頁開始的那一次回測。在另一個程式裡跑（`run_job.py`），網頁才不會卡住；一次只跑一個。
"""

import json
import subprocess
import sys
from pathlib import Path
from threading import Thread
from typing import Any, NamedTuple

SCRIPT = Path(__file__).parent / "run_job.py"


class JobStatus(NamedTuple):
    state: str  # idle 還沒跑過、running、done、failed、stopped 被停掉
    lines: list[str]  # 到現在印出來的；失敗的話，最後一行是原因
    run: str | None  # 跑完的那次，資料夾的名字


class Job:
    """正在跑的，或最近一次跑的。"""

    def __init__(self) -> None:
        self._process: subprocess.Popen[str] | None = None
        self._lines: list[str] = []
        self._run: str | None = None
        self._reader: Thread | None = None

    def start(self, settings: dict[str, Any]) -> bool:
        """`settings` 跟 `settings.json` 一樣。還有一個在跑就不開始，回傳 False。"""
        if self._process and self._process.poll() is None:
            return False
        if self._reader:
            self._reader.join()  # 上一次的讀完，才不會混在一起
        self._lines, self._run = [], None
        self._process = subprocess.Popen(
            [sys.executable, "-u", str(SCRIPT)],  # -u：印了馬上看得到
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        self._process.stdin.write(json.dumps(settings))
        self._process.stdin.close()
        self._reader = Thread(target=self._read, daemon=True)
        self._reader.start()
        return True

    def stop(self) -> None:
        if self._process:
            self._process.terminate()  # 已經結束的不會有事

    def status(self) -> JobStatus:
        if self._process is None:
            return JobStatus("idle", [], None)
        code = self._process.poll()
        if code is None:
            return JobStatus("running", list(self._lines), None)
        self._reader.join()  # 最後幾行可能還沒讀到
        # 負的是被訊號停掉
        state = "done" if code == 0 else "stopped" if code < 0 else "failed"
        return JobStatus(state, self._lines, self._run)

    def _read(self) -> None:
        for line in self._process.stderr:
            self._lines.append(line.rstrip("\n"))
        self._run = self._process.stdout.read().strip() or None
