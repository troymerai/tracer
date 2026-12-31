"""오픈다트 요청, 재시도, 호출 기록.

인증키는 요청 주소에 들어간다. httpx의 예외와 로그에는 주소가 그대로
담기므로, 둘 다 밖으로 내보내지 않는다.
"""

import io
import json
import logging
import threading
import time
import zipfile
from collections.abc import Callable

import httpx
from lxml import etree

BASE_URL = "https://opendart.fss.or.kr/api/"
NO_DATA = {"013", "014"}

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


class DartError(Exception):
    def __init__(self, status: str, message: str, endpoint: str):
        super().__init__(f"{endpoint}: [{status}] {message}")
        self.status = status


class NoData(DartError):
    """요청은 정상이지만 오픈다트에 자료가 없다."""


# (endpoint, 인증키를 뺀 params, status, 받은 바이트 수)
CallLogger = Callable[[str, dict, str, int], None]


class DartClient:
    def __init__(
        self,
        api_key: str,
        on_call: CallLogger | None = None,
        min_interval: float = 0.3,
        max_attempts: int = 4,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._key = api_key
        self._on_call = on_call
        self._min_interval = min_interval
        self._max_attempts = max_attempts
        self._sleep = sleep
        self._next = 0.0  # 다음 요청을 보내도 되는 때
        self._lock = threading.Lock()
        self._http = httpx.Client(base_url=BASE_URL, timeout=60, transport=transport)
        self.calls = 0

    def close(self) -> None:
        self._http.close()

    def get_json(self, endpoint: str, **params) -> tuple[dict, bytes]:
        """해석한 값과 받은 그대로의 바이트를 함께 돌려준다."""
        body = self._get(endpoint, params, _json_status)
        return json.loads(body), body

    def get_zip(self, endpoint: str, **params) -> bytes:
        return self._get(endpoint, params, _zip_status)

    def _get(self, endpoint: str, params: dict, read_status) -> bytes:
        problem = ""
        for attempt in range(self._max_attempts):
            if attempt:
                self._sleep(2**attempt)
            self._wait_turn()

            try:
                response = self._http.get(endpoint, params={"crtfc_key": self._key, **params})
            except httpx.TransportError as error:
                problem = type(error).__name__
                self._log(endpoint, params, problem, 0)
                continue

            body = response.content
            if response.status_code != 200:
                problem = f"HTTP {response.status_code}"
                self._log(endpoint, params, problem, len(body))
                if response.status_code < 500 and response.status_code != 429:
                    break
                continue

            try:
                status, message = read_status(body)
            except ValueError as error:
                # 중간에 끊긴 응답은 다시 받는다.
                problem = str(error)
                self._log(endpoint, params, "깨진 응답", len(body))
                continue

            self._log(endpoint, params, status, len(body))
            if status == "000":
                return body
            if status in NO_DATA:
                raise NoData(status, message, endpoint)
            raise DartError(status, message, endpoint)

        # 원래 예외를 이어 붙이면 주소 속 인증키가 드러날 수 있어 문구만 남긴다.
        raise DartError("연결", f"응답을 받지 못했습니다 ({problem})", endpoint)

    def _wait_turn(self) -> None:
        """여럿이 함께 불러도 min_interval마다 하나씩만 보낸다."""
        with self._lock:
            self.calls += 1
            now = time.monotonic()
            turn = max(now, self._next)
            self._next = turn + self._min_interval
        if turn > now:
            self._sleep(turn - now)

    def _log(self, endpoint: str, params: dict, status: str, size: int) -> None:
        if self._on_call:
            self._on_call(endpoint, params, status, size)


def _json_status(body: bytes) -> tuple[str, str]:
    try:
        data = json.loads(body)
        return data["status"], data.get("message", "")
    except (ValueError, KeyError, TypeError):
        raise ValueError("JSON 응답을 읽을 수 없음") from None


def _zip_status(body: bytes) -> tuple[str, str]:
    """성공하면 zip이, 실패하면 상태 코드가 든 XML이 온다."""
    if body[:2] == b"PK":
        try:
            broken = zipfile.ZipFile(io.BytesIO(body)).testzip()
        except zipfile.BadZipFile:
            broken = "전체"
        if broken:
            raise ValueError("압축 파일이 깨짐")
        return "000", ""
    try:
        root = etree.fromstring(body, etree.XMLParser(resolve_entities=False))
    except etree.XMLSyntaxError:
        raise ValueError("zip도 XML도 아닌 응답") from None
    status = root.findtext("status")
    if not status:
        raise ValueError("상태 코드가 없는 응답")
    return status, root.findtext("message") or ""
