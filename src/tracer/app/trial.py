"""체험판. 전용 링크를 받은 사람이 인터넷에서 이 PC의 Tracer를 써 본다.

Tailscale Funnel이 인터넷의 요청을 이 PC로 가져오고, 여기의 문(Gate)이 링크를 가진 사람만 들여보낸다.
입력한 글은 저장하지 않고, 이 PC의 모델만 쓰며, 받아 둔 공시를 읽기만 한다.

링크는 data/trial/link.json에 있다. 링크를 끄거나 기한이 지나면 켜 둔 체험판도 스스로 끝난다.
"""

import json
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from urllib.parse import urlsplit

from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import compile_path

from tracer.app.engine import Engine, Server, Turn
from tracer.app.server import LOCAL_HOSTS, Library, Trial, company_names, create_app, where
from tracer.config import DATA_DIR, ConfigError, read_setting
from tracer.llm.client import LLMUnavailable
from tracer.llm.models import CHOICES, DEFAULT, ModelChoice, connect
from tracer.store.repo import Repo

PORT = 8610
DAYS = 14
COOKIE = "tracer_trial"
GPU_TURN = r"D:\arbiter-data\gpu-turn"  # ARBITER와 그래픽카드를 번갈아 쓰려고 함께 보는 폴더. 없으면 혼자 쓴다
MAX_BODY = 12 * 1024 * 1024  # 올리는 파일은 10MB까지다
OFF = "지금은 모델이 꺼져 있어 답할 수 없습니다. 링크를 보낸 사람에게 알려 주세요. 입력한 내용은 어디에도 보내지 않았습니다."

# 지어낸 초안이다. 일부러 틀린 숫자와 공시로 확인할 수 없는 말을 섞었다
EXAMPLE = """빙그레 3분기 실적 점검
빙그레의 2026년 3분기 연결 매출액은 4,563억 원이다. 같은 기간 영업이익률은 16.3%를 기록했다. \
3분기 누적 매출액은 전년 같은 기간보다 감소했다.
2025년 연간 영업이익은 884억 원이었다. 회사는 미국과 중국, 베트남에 해외 법인을 두고 있다. \
아이스크림 브랜드의 소비자 만족도는 국내 1위다. 내년에는 해외 매출이 실적을 이끌 것으로 본다."""

# 밖에서 부를 수 있는 것은 이것뿐이다. server.py에 새 기능을 더해도 여기에 적지 않으면 열리지 않는다
OPEN = [
    (method, compile_path(path)[0])
    for method, path in (
        ("GET", "/"),
        ("GET", "/static/app.js"),
        ("GET", "/static/style.css"),
        ("GET", "/api/start"),
        ("GET", "/api/companies"),
        ("POST", "/api/companies/{code}/open"),
        ("POST", "/api/drafts/company"),
        ("POST", "/api/drafts/extract"),
        ("POST", "/api/verifications"),
        ("GET", "/api/jobs/{job_id}"),
        ("DELETE", "/api/jobs/{job_id}"),
        ("POST", "/api/chat"),
        ("GET", "/api/filings/{doc_id}/section"),
    )
]


@dataclass(frozen=True)
class Link:
    token: str
    until: datetime

    def is_open(self) -> bool:
        return datetime.now().astimezone() < self.until

    def opens_with(self, token: str) -> bool:
        return secrets.compare_digest(token.encode(), self.token.encode())


class LinkFile:
    """링크는 한 번에 하나다. 새로 만들면 앞의 것은 쓸 수 없다."""

    def __init__(self, data_dir: Path = DATA_DIR):
        self.path = data_dir / "trial" / "link.json"

    def read(self) -> Link | None:
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            return Link(saved["token"], datetime.fromisoformat(saved["until"]))
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def issue(self, days: float = DAYS) -> Link:
        # 메일이나 메신저가 주소를 잘못 끊지 않게 글자와 숫자만 쓴다
        link = Link(secrets.token_hex(16), datetime.now().astimezone() + timedelta(days=days))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        saved = {"token": link.token, "until": link.until.isoformat(timespec="seconds")}
        self.path.write_text(json.dumps(saved), encoding="utf-8")
        return link

    def turn_off(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text('"off"', encoding="utf-8")

    def is_off(self) -> bool:
        return self.path.exists() and self.path.read_text(encoding="utf-8") == '"off"'

    def forget(self) -> None:
        self.path.unlink(missing_ok=True)


class Shelves(Library):
    """여러 폴더에 나누어 받아 둔 회사를 함께 보여 준다. 읽기만 한다."""

    def __init__(self, data_dir: Path):
        super().__init__(data_dir)
        self._folders: dict[str, Path] = {}  # 종목코드나 접수번호가 어느 폴더에 있는지
        self._names: dict[str, str] = {}
        self._checked: dict[str, str | None] = {}
        for path in [data_dir / "tracer.db", *sorted(data_dir.glob("*/tracer.db"))]:
            if path.exists():
                self._add(path)

    def _add(self, path: Path) -> None:
        repo = Repo(path, read_only=True)
        try:
            names = {c: n for c, n in company_names(path.parent, repo).items() if c not in self._folders}
            filings = {row[0] for code in names for row in repo.company_filings(code)}
            self._checked |= {c: at for c, at in repo.fetched().items() if c in names}
        except sqlite3.Error:
            return  # 공시가 든 파일이 아니다
        finally:
            repo.close()
        self._names |= names
        self._folders |= dict.fromkeys([*names, *filings], path.parent)

    def folder(self, stock_code: str = "", doc_id: str = "") -> Path:
        return self._folders.get(stock_code or doc_id[:14], self.data_dir)

    def repo(self, stock_code: str = "", doc_id: str = "") -> Repo:
        return Repo(self.folder(stock_code, doc_id) / "tracer.db", read_only=True)

    def companies(self, repo: Repo) -> dict[str, str]:
        return dict(sorted(self._names.items(), key=lambda row: row[1]))

    def checked(self, repo: Repo) -> dict[str, str | None]:
        return self._checked


class TooBig(Exception):
    pass


class Gate:
    """링크를 가진 사람만 들여보낸다. 링크를 누르면 쿠키를 주고, 그 뒤로는 쿠키를 본다."""

    def __init__(self, app, links: LinkFile, hosts: frozenset[str]):
        self._app = app
        self._links = links
        self._hosts = hosts

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "lifespan":
            return await self._app(scope, receive, send)
        if scope["type"] != "http":
            return await send({"type": "websocket.close", "code": 1008})
        answer = self._stop(scope)
        if answer:
            return await answer(scope, receive, send)
        await self._pass(scope, receive, send)

    def _stop(self, scope) -> Response | None:
        """들여보내지 않을 때 대신 줄 답."""
        method, path = scope["method"], scope["path"]
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        if urlsplit(f"//{headers.get('host', '')}").hostname not in self._hosts:
            return closed(path)
        link = self._links.read()
        if path.startswith("/t/") and method in ("GET", "HEAD"):
            if not link or not link.opens_with(path[3:]):
                return closed(path)
            if not link.is_open():
                return closed(path, ENDED)
            answer = RedirectResponse("/", 303, headers=SAFE)
            left = int((link.until - datetime.now().astimezone()).total_seconds())
            answer.set_cookie(COOKIE, link.token, max_age=left, secure=True, httponly=True, samesite="lax")
            return answer
        if not link or not link.opens_with(cookie(headers.get("cookie", ""))):
            return closed(path)
        if not link.is_open():
            return closed(path, ENDED)
        if not any(method == m and pattern.fullmatch(path) for m, pattern in OPEN):
            return JSONResponse({"detail": "체험판에서는 쓸 수 없는 기능입니다."}, 404, SAFE)
        return None

    async def _pass(self, scope, receive, send) -> None:
        began, size = False, 0

        async def take():
            nonlocal size
            message = await receive()
            size += len(message.get("body", b""))
            if size > MAX_BODY:
                raise TooBig
            return message

        async def give(message) -> None:
            nonlocal began
            if not began:
                # 안에서 오류가 나면 영어로 된 500을 먼저 보내려 한다. 삼키고 아래에서 까닭을 알려 준다
                if size > MAX_BODY or message["type"] != "http.response.start" or message["status"] == 500:
                    return
                began = True
                more = [(k.lower().encode(), v.encode()) for k, v in SAFE.items()]
                had = {k for k, _ in more}
                message["headers"] = [h for h in message["headers"] if h[0].lower() not in had] + more
            await send(message)

        try:
            await self._app(scope, take, give)
        except Exception as error:
            big = size > MAX_BODY  # TooBig은 다른 오류에 싸여 올라오기도 한다
            if not big:  # 오류 문구에는 체험하는 사람의 글이 섞일 수 있어 종류만 적는다
                print(f"{scope['method']} 요청에서 {where(error)}", file=sys.stderr)
            if not began:
                await JSONResponse({"detail": BIG if big else BROKEN}, 413 if big else 500, SAFE)(scope, receive, send)


SAFE = {
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "X-Robots-Tag": "noindex, nofollow",
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
}
WRONG = "이 주소로는 들어올 수 없습니다. 받은 링크를 처음부터 끝까지 그대로 열어 주세요."
BIG = "보낸 내용이 너무 큽니다."
BROKEN = "Tracer에서 문제가 생겼습니다. 다시 해도 같으면 링크를 보낸 사람에게 알려 주세요."
ENDED = "체험 기간이 끝났습니다. 더 써 보고 싶으시면 링크를 보낸 사람에게 알려 주세요."


def closed(path: str, why: str = WRONG) -> Response:
    """무엇을 하는 곳인지 드러내지 않고 돌려보낸다."""
    if path.startswith("/api/"):
        return JSONResponse({"detail": why}, 403, SAFE)
    page = (
        '<!DOCTYPE html><html lang="ko"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1"><title>들어올 수 없습니다</title>'
        f"<p>{why}</p></html>"
    )
    return HTMLResponse(page, 403, SAFE)


def cookie(header: str) -> str:
    try:
        found = SimpleCookie(header).get(COOKIE)
    except CookieError:
        return ""
    return found.value if found else ""


def connect_local(choice: ModelChoice):
    """이 PC의 모델에만 연결한다. 꺼져 있어도 다른 곳으로 보내지 않는다. 켜는 일은 engine.py가 한다."""
    try:
        return connect(CHOICES[DEFAULT], check=False)
    except (ConfigError, LLMUnavailable):
        raise LLMUnavailable(OFF) from None


def create_trial(
    data_dir: Path = DATA_DIR, hosts: frozenset[str] = frozenset(), connect_model=connect_local,
    engine: Engine | None = None,
) -> Gate:
    links = LinkFile(data_dir)
    hosts = frozenset(LOCAL_HOSTS) | hosts

    def view() -> dict:
        link = links.read()
        return {"until": f"{link.until:%Y-%m-%d}" if link else "", "example": EXAMPLE}

    app = create_app(
        data_dir, connect_model, trial=Trial(Shelves(data_dir), CHOICES[DEFAULT], hosts, view, engine)
    )
    return Gate(app, links, hosts)


# 켜고 끄기


class NotReady(Exception):
    """체험판을 열 수 없는 까닭."""


def tailscale() -> str:
    found = shutil.which("tailscale") or r"C:\Program Files\Tailscale\tailscale.exe"
    if not Path(found).exists():
        raise NotReady("Tailscale이 설치되어 있지 않습니다.")
    return found


def public_host() -> str:
    """이 PC의 Tailscale 이름. 링크의 주소가 된다."""
    done = subprocess.run([tailscale(), "status", "--json"], capture_output=True, encoding="utf-8", timeout=30)
    try:
        status = json.loads(done.stdout)
    except ValueError:
        status = {}
    name = (status.get("Self") or {}).get("DNSName", "").rstrip(".")
    if status.get("BackendState") != "Running" or not name:
        raise NotReady("Tailscale이 꺼져 있거나 로그인되어 있지 않습니다.")
    return name.lower()


def address(host: str, port: int, link: Link) -> str:
    return f"https://{host}{'' if port == 443 else f':{port}'}/t/{link.token}"


class Funnel:
    """인터넷에서 이 PC의 포트 하나로 오는 길. 다른 프로그램이 Tailscale로 열어 둔 것은 건드리지 않는다."""

    PORTS = (443, 8443, 10000)  # Funnel이 쓸 수 있는 것은 이 셋뿐이다

    def __init__(self, host: str, inside: int = PORT):
        self._host, self._inside = host, inside
        self._child: subprocess.Popen | None = None

    def open(self, say: Callable[[str], None]) -> int:
        """열고 밖의 포트를 준다. Funnel을 허용하지 않았으면 승인 페이지를 알리고, 허용할 때까지 기다린다."""
        config = self._config()
        port = self._mine(config) or next((p for p in self.PORTS if str(p) not in (config.get("TCP") or {})), None)
        if not port:
            raise NotReady("Funnel이 쓸 수 있는 포트를 다른 프로그램이 모두 쓰고 있습니다.")
        self._child = subprocess.Popen(
            [tailscale(), "funnel", "--bg", f"--https={port}", str(self._inside)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
        )
        said = []
        for line in self._child.stdout:
            said.append(line.strip())
            if said[-1].startswith("https://login.tailscale.com/"):
                say(f"Funnel을 아직 허용하지 않았습니다. 이 페이지에서 허용하면 이어서 엽니다.\n{said[-1]}")
        self._child.wait()
        if self.outside() != port:
            raise NotReady(f"Funnel을 열지 못했습니다. {' '.join(filter(None, said))}")
        return port

    def close(self) -> None:
        if self._child and self._child.poll() is None:  # 아직 허용을 기다리고 있다
            self._child.terminate()
            self._child.wait(10)
        port = self.outside()
        if port:
            _run("funnel", f"--https={port}", "off")

    def outside(self) -> int | None:
        return self._mine(self._config())

    def _mine(self, config: dict) -> int | None:
        """체험판으로 이어지는 밖의 포트."""
        for port in self.PORTS:
            name = f"{self._host}:{port}"
            web = (config.get("Web") or {}).get(name) or {}
            target = ((web.get("Handlers") or {}).get("/") or {}).get("Proxy", "")
            if (config.get("AllowFunnel") or {}).get(name) and urlsplit(target).port == self._inside:
                return port
        return None

    def _config(self) -> dict:
        try:
            return json.loads(_run("serve", "status", "--json")) or {}
        except ValueError:
            return {}


def _run(*args: str) -> str:
    return subprocess.run([tailscale(), *args], capture_output=True, encoding="utf-8", timeout=30).stdout


def serve(port: int = PORT, days: float = DAYS) -> int:
    """체험판을 켠다. 링크가 없으면 Funnel이 열린 때에 만든다. 링크를 끄거나 기한이 지나면 스스로 끝난다."""
    import uvicorn

    links = LinkFile()
    if links.is_off():
        links.forget()
    link = links.read()
    if link and not link.is_open():
        say(f"{link.until:%Y-%m-%d}에 끝난 링크입니다. 새 링크를 만들려면 uv run tracer trial --new 를 실행하세요.")
        return 1
    try:
        host = public_host()
    except NotReady as error:
        say(str(error))
        return 1
    engine = Engine(Turn(Path(read_setting("GPU_TURN_DIR", GPU_TURN))), Server(), say, OFF)
    app = create_trial(hosts=frozenset({host}), engine=engine)
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False, proxy_headers=False)
    )
    funnel = Funnel(host, port)

    def open_up() -> None:
        try:
            outside = funnel.open(say)
        except (NotReady, OSError, subprocess.SubprocessError) as error:
            if not server.should_exit:
                say(str(error))
                server.should_exit = True
            return
        if links.is_off():
            return
        link = links.read() or links.issue(days)
        say(f"체험판을 열었습니다. {link.until:%Y-%m-%d %H:%M}까지 쓸 수 있습니다.\n{address(host, outside, link)}")
        say("모델은 누가 쓰기 시작할 때 저절로 켜고, 10분 동안 아무도 안 쓰면 내립니다.")

    def watch() -> None:
        while not server.should_exit:
            time.sleep(2)
            link = links.read()
            if links.is_off() or link and not link.is_open():
                say("링크를 껐거나 기한이 지나 체험판을 닫습니다.")
                server.should_exit = True

    threading.Thread(target=open_up, daemon=True).start()
    threading.Thread(target=watch, daemon=True).start()
    try:
        server.run()
    finally:
        funnel.close()
        engine.close()
    return 0


def turn_off() -> int:
    """링크를 바로 막고 Funnel을 닫는다. 켜 둔 체험판은 몇 초 안에 스스로 끝난다."""
    LinkFile().turn_off()
    say("링크를 껐습니다. 이제 아무도 들어올 수 없습니다.")
    try:
        Funnel(public_host()).close()
    except (NotReady, OSError, subprocess.SubprocessError) as error:
        say(f"Funnel은 닫지 못했습니다. {error}")
        return 1
    return 0


def renew(days: float = DAYS) -> int:
    """새 링크를 만든다. 앞의 링크는 바로 쓸 수 없게 된다."""
    link = LinkFile().issue(days)
    say(f"새 링크를 만들었습니다. {link.until:%Y-%m-%d %H:%M}까지 쓸 수 있고, 앞의 링크는 막혔습니다.")
    try:
        host = public_host()
        say(address(host, Funnel(host).outside() or 443, link))
    except NotReady as error:
        say(str(error))
    say("체험판이 꺼져 있으면 uv run tracer trial 로 켜 주세요.")
    return 0


def say(text: str) -> None:
    print(text, flush=True)
