"""체험판이 쓰는 로컬 모델을 필요할 때 켜고, 쉬면 내린다.

그래픽카드 한 장을 이 PC의 ARBITER와 번갈아 쓴다. 서로 같은 폴더를 보고 차례를 맞춘다.
사람이 손으로 켠 모델은 그대로 쓰고 끄지 않는다.
"""

import re
import sqlite3
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

from tracer.config import ROOT, read_setting
from tracer.llm.client import LLMUnavailable
from tracer.llm.models import LOCAL_URL
from tracer.retrieval.rerank import connect_reranker

NEED = 14_000  # Qwen과 순위 모델이 쓰는 그래픽카드 메모리(MiB). 재 보니 13,990이었다
IDLE = 600  # 이 초 동안 아무도 안 쓰면 내린다
QUIET = 30  # ARBITER가 기다리고 있으면 이만큼만 더 본다. 답을 읽고 바로 더 묻는 사람이 있다
ASKING = 90  # 질문은 화면이 거듭 물어보며 기다린다. 이 초 동안 묻지 않으면 떠난 것으로 본다
TOO_LONG = 240  # 보통 45초면 켜진다
LOADING = "모델을 준비하고 있습니다. 1분쯤 걸립니다"
WAITING = "다른 프로그램이 그래픽카드를 쓰고 있어 기다리고 있습니다. 끝나면 이어서 합니다"


class Waking(Exception):
    """아직 쓸 수 없다. 문구는 화면에 보여 줄 말이다."""


class Left(Exception):
    """기다리던 사람이 떠났다."""


class Turn:
    """그래픽카드를 쓸 차례. ARBITER의 llm/turn.py와 같은 약속을 따른다.

    lock을 잠근 쪽이 쓴다. 프로그램이 죽으면 잠금도 저절로 풀린다. 기다리는 쪽은 "이름.wants"에 기다리기 시작한 때를
    적고 계속 새로 고친다. 쓰는 쪽은 그것을 보고 하던 일을 마치는 대로 비켜 준다. 폴더가 없으면 혼자 쓰는 것으로 본다.
    """

    FRESH = 90  # 이 초 동안 새로 고치지 않은 파일은 죽은 프로그램이 남긴 것으로 본다

    def __init__(self, folder: Path, name: str = "tracer"):
        self._folder, self._mine = folder, folder / f"{name}.wants"
        self._since: float | None = None
        self._db: sqlite3.Connection | None = None

    def take(self) -> bool:
        """쓸 차례면 잠그고 참을 준다. 아니면 기다린다고 적어 둔다."""
        if self._db or not self._folder.is_dir():
            return True
        self._since = self._since or time.time()
        if any(since < self._since for since in self._others()) or not self._lock():
            self._mine.write_text(f"{self._since}", encoding="ascii")
            return False
        self.forget()
        return True

    def _lock(self) -> bool:
        db = sqlite3.connect(self._folder / "lock", timeout=0, isolation_level=None, check_same_thread=False)
        try:
            db.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError:
            db.close()
            return False
        self._db = db
        return True

    def give(self) -> None:
        if self._db:
            self._db.close()
            self._db = None

    def forget(self) -> None:
        """이제 기다리지 않는다."""
        self._since = None
        self._mine.unlink(missing_ok=True)

    def wanted(self) -> bool:
        """다른 프로그램이 기다리고 있는지."""
        return bool(self._others())

    def _others(self) -> list[float]:
        found = []
        for path in self._folder.glob("*.wants"):
            try:
                if path != self._mine and time.time() - path.stat().st_mtime < self.FRESH:
                    found.append(float(path.read_text(encoding="ascii")))
            except (OSError, ValueError):
                pass  # 그사이 지웠거나 적는 중이다. 다음번에 다시 본다
        return found


class Server:
    """WSL에서 도는 모델 서버(scripts/serve_qwen.sh)."""

    def __init__(self):
        self._child: subprocess.Popen | None = None
        self._said: deque[str] = deque(maxlen=15)
        self._open = build_opener(ProxyHandler({})).open
        self._url = read_setting("LOCAL_LLM_URL", LOCAL_URL)

    def room(self) -> bool:
        """그래픽카드에 올릴 자리가 있는지. 게임이나 손으로 켠 다른 모델이 쓰고 있으면 없다."""
        ask = ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"]
        try:
            return int(subprocess.run(ask, capture_output=True, text=True, timeout=20).stdout.split()[0]) >= NEED
        except (OSError, ValueError, IndexError, subprocess.SubprocessError):
            return True

    def start(self) -> None:
        script = f"/mnt/{ROOT.drive[0].lower()}{ROOT.as_posix()[2:]}/scripts/serve_qwen.sh"
        # 서버가 하는 말은 파일에 적지 않는다. 켜지 못했을 때 까닭을 보려고 끝의 몇 줄만 기억한다
        self._child = subprocess.Popen(
            ["wsl", "-d", "tracer", "--", "bash", script, "--leash"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding="utf-8", errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._said.clear()
        threading.Thread(target=self._listen, args=(self._child.stdout,), daemon=True).start()

    def _listen(self, lines) -> None:
        for line in lines:
            self._said.append(line.rstrip()[:300])

    def stop(self) -> None:
        """입력을 닫으면 WSL 안의 모델도 함께 끝난다."""
        if not self._child:
            return
        self._child.stdin.close()
        try:
            self._child.wait(20)
        except subprocess.TimeoutExpired:
            self._child.kill()
            self._child.wait(10)
        self._child = None

    def died(self) -> bool:
        return bool(self._child) and self._child.poll() is not None

    def last_words(self) -> str:
        return "\n".join(self._said)

    def ready(self) -> bool:
        return self._get(f"{self._url}/models") is not None and connect_reranker() is not None

    def count(self) -> tuple[float, float]:
        """(지금 하고 있는 일, 지금까지 읽은 글의 양). 평소 화면이나 채점이 이 모델을 쓰는지도 이것으로 안다."""
        page = self._get(f"{self._url.removesuffix('/v1')}/metrics") or ""

        def total(name: str) -> float:
            return sum(float(n) for n in re.findall(rf"^vllm:{name}(?:{{.*}})? (\S+)$", page, re.M))

        return total("num_requests_running") + total("num_requests_waiting"), total("prompt_tokens_total")

    def _get(self, url: str) -> str | None:
        try:
            with self._open(url, timeout=3) as answer:
                return answer.read().decode("utf-8", "replace")
        except OSError:
            return None


class Engine:
    """모델의 상태를 지켜보며 켜고 끄는 일은 이 안의 한 줄기(thread)만 한다."""

    def __init__(self, turn: Turn, server: Server, say: Callable[[str], None] = print, off: str = "", pause: float = 1):
        self._turn, self._server, self._say, self._off, self._pause = turn, server, say, off, pause
        self._guard = threading.Lock()
        self._state = "off"  # off, waiting, loading, on
        self._ours = False  # 우리가 켠 것인지
        self._users = 0
        self._asked_until = 0.0
        self._used_at = self._began_at = 0.0
        self._count = (0.0, 0.0)
        self._fails, self._failed_at = 0, 0.0
        self._ended = threading.Event()
        self._thread = threading.Thread(target=self._work, daemon=True)
        self._thread.start()

    @contextmanager
    def ready_or_wake(self) -> Iterator[None]:
        """켜져 있으면 쓰고, 아니면 켜기 시작하고 Waking을 낸다. 부르는 쪽이 조금 뒤에 다시 부른다."""
        with self._guard:
            on = self._state == "on"
            self._asked_until = 0 if on else time.monotonic() + ASKING
            self._users += on
        if not on:
            self._check()
            raise Waking(self.step())
        try:
            yield
        finally:
            self._leave()

    @contextmanager
    def ready(self, tell: Callable[[str], None], left: Callable[[], bool]) -> Iterator[None]:
        """켜질 때까지 기다렸다가 쓴다. 기다리는 까닭을 tell로 알리고, left가 참이면 그만둔다."""
        with self._guard:
            self._users += 1
        try:
            while self._state != "on":
                if left():
                    raise Left
                self._check()
                tell(self.step())
                time.sleep(self._pause / 4)
            tell("")
            yield
        finally:
            self._leave()

    def _leave(self) -> None:
        with self._guard:
            self._users -= 1
            self._used_at = time.monotonic()

    def _check(self) -> None:
        if self._broken():
            raise LLMUnavailable(self._off)

    def _broken(self) -> bool:
        """두 번 잇달아 켜지 못했다. 1분 뒤에 다시 해 본다."""
        return self._fails >= 2 and time.monotonic() - self._failed_at < 60

    def step(self) -> str:
        return WAITING if self._state == "waiting" else LOADING

    def close(self) -> None:
        self._ended.set()
        self._thread.join(40)

    def _work(self) -> None:
        while not self._ended.wait(self._pause):
            try:
                self.look()
            except Exception as error:  # 지켜보는 일이 멈추면 모델을 켜지도 끄지도 못한다
                self._say(f"모델을 살피다가 문제가 생겼습니다 ({type(error).__name__}).")
        self._down()
        self._turn.forget()

    def look(self) -> None:
        now = time.monotonic()
        need = self._users > 0 or now < self._asked_until
        if self._state in ("off", "waiting"):
            self._look_off(need, now)
        elif self._state == "loading":
            self._look_loading(now)
        else:
            self._look_on(need, now)

    def _look_off(self, need: bool, now: float) -> None:
        if not need or self._broken():
            if self._state == "waiting":
                self._turn.forget()
            self._state = "off"
        elif self._server.ready():  # 사람이 손으로 켜 두었다
            self._turn.forget()
            self._state, self._ours, self._used_at = "on", False, now
        elif not self._turn.take():
            self._state = "waiting"
        elif not self._server.room():
            self._turn.give()
            self._state = "waiting"
        else:
            self._server.start()
            self._began_at = now
            self._state, self._ours = "loading", True

    def _look_loading(self, now: float) -> None:
        if self._server.died() or now - self._began_at > TOO_LONG:
            self._say(f"모델을 켜지 못했습니다.\n{self._server.last_words()}")
            self._fails = self._fails + 1 if now - self._failed_at < TOO_LONG * 2 else 1
            self._failed_at = now
            self._down()
        elif self._server.ready():
            self._say(f"모델을 켰습니다 ({now - self._began_at:.0f}초).")
            self._fails, self._used_at, self._state = 0, now, "on"

    def _look_on(self, need: bool, now: float) -> None:
        if self._ours and self._server.died():
            self._say("모델이 꺼졌습니다. 다음에 쓸 때 다시 켭니다.")
            return self._down()
        if need:
            return
        if not self._ours:  # 사람이 그사이 껐을 수 있다. 한참 뒤에 쓸 때는 켜져 있는지 다시 본다
            if now - self._used_at > QUIET:
                self._state = "off"
            return
        count = self._server.count()
        if count[0] or count != self._count:
            self._count, self._used_at = count, now
            return
        if now - self._used_at < (QUIET if self._turn.wanted() else IDLE):
            return
        with self._guard:
            if self._users or time.monotonic() < self._asked_until:
                return
            self._state = "off"
        self._say("쉬는 동안 모델을 내려 그래픽카드를 비웁니다.")
        self._down()

    def _down(self) -> None:
        """그래픽카드를 비운 뒤에 차례를 넘긴다."""
        self._state = "off"
        if self._ours:
            self._server.stop()
            self._ours = False
        self._turn.give()
