"""로컬 모델 바꿔 켜기. 그래픽카드에 모델이 하나만 들어가서 Qwen으로 답을 다 만든 뒤 Gemma로 바꾼다."""

import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from tracer.llm.client import LLMUnavailable, OpenAIBackend

URL = "http://127.0.0.1:8000/v1"
GEMMA = "google/gemma-4-12B-it"
SCRIPTS = Path(__file__).parents[2] / "scripts"
WAIT = 600


def gemma() -> OpenAIBackend:
    backend = OpenAIBackend("local", GEMMA, URL, {"temperature": 0}, local=True)
    backend.check()
    return backend


def swap(script: str) -> subprocess.Popen:
    """켜져 있던 모델을 끄고 scripts/의 다른 것을 켠다. 준비될 때까지 기다린다."""
    subprocess.run(["wsl", "-d", "tracer", "--", "pkill", "-f", "[v]llm serve"], check=False)
    until = time.monotonic() + 60
    while _answers() and time.monotonic() < until:
        time.sleep(2)
    path = (SCRIPTS / script).as_posix()
    path = f"/mnt/{path[0].lower()}{path[2:]}"
    server = subprocess.Popen(
        ["wsl", "-d", "tracer", "--", "bash", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    until = time.monotonic() + WAIT
    while not _answers():
        if server.poll() is not None or time.monotonic() > until:
            raise LLMUnavailable(f"scripts/{script}로 모델을 켜지 못했습니다.")
        time.sleep(3)
    return server


def _answers() -> bool:
    try:
        with urllib.request.urlopen(f"{URL}/models", timeout=3):
            return True
    except (urllib.error.URLError, OSError):
        return False
