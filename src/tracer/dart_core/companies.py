"""상장사 찾기. 오픈다트의 회사 고유번호 목록에서 이름이나 종목코드로 고른다."""

import re
import time
import zipfile
from collections.abc import Container
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from lxml import etree

from tracer.dart_core.client import DartClient
from tracer.dart_core.files import write_atomic

DAY = 24 * 60 * 60
# 상장폐지된 회사도 목록에 남아 있다. 오래 고치지 않은 이름은 뒤에 놓는다.
OLD = "20180101"
# LG와 엘지, HD현대와 에이치디현대를 같은 이름으로 본다.
LETTERS = dict(
    zip(
        "abcdefghijklmnopqrstuvwxyz",
        "에이 비 씨 디 이 에프 지 에이치 아이 제이 케이 엘 엠 엔 오 피 큐 알 에스 티 유 브이"
        " 더블유 엑스 와이 제트".split(),
        strict=True,
    )
)


class CompanyNotFound(Exception):
    pass


@dataclass(frozen=True)
class Company:
    corp_code: str
    name: str
    stock_code: str
    english: str = ""
    modified: str = ""  # 오픈다트가 회사 정보를 고친 날

    @property
    def is_old(self) -> bool:
        return self.modified < OLD


class CompanyList:
    def __init__(self, data_dir: Path):
        self._path = data_dir / "corp_code.zip"

    def older_than(self, days: float) -> bool:
        return not self._path.exists() or time.time() - self._path.stat().st_mtime > days * DAY

    def refresh(self, client: DartClient) -> None:
        write_atomic(self._path, client.get_zip("corpCode.xml"))

    def all(self) -> list[Company]:
        return _read(self._path, self._path.stat().st_mtime_ns)

    def get(self, stock_code: str) -> Company | None:
        return next((c for c in self.all() if c.stock_code == stock_code), None)

    def search(self, query: str, limit: int = 20, only: Container[str] | None = None) -> list[Company]:
        """이름이 똑같은 회사, 앞이 같은 회사, 들어 있는 회사 순서로 준다. only는 이 종목코드 가운데서만 찾는다."""
        if not _plain(query):
            return []
        found = []
        for company in self.all():
            if only is not None and company.stock_code not in only:
                continue
            rank = _rank(query, company)
            if rank is not None:
                found.append((rank, company.is_old, len(company.name), company.name, company))
        return [row[-1] for row in sorted(found, key=lambda row: row[:4])[:limit]]


def listed_names(data_dir: Path) -> frozenset[str]:
    """상장회사 이름. 받아 둔 목록이 없으면 비어 있다."""
    try:
        return frozenset(c.name for c in CompanyList(data_dir).all())
    except (OSError, ValueError, zipfile.BadZipFile):
        return frozenset()


def find_company(client: DartClient, data_dir: Path, query: str) -> Company:
    """종목코드나 정확한 회사명으로 한 곳을 찾는다. 못 찾으면 목록을 새로 받아 한 번 더 본다."""
    companies = CompanyList(data_dir)
    query = query.strip()
    found = []
    for attempt in range(2):
        if attempt or companies.older_than(float("inf")):
            companies.refresh(client)
        found = [c for c in companies.all() if query in (c.stock_code, c.name)]
        if found:
            break
    if not found:
        raise CompanyNotFound(f"'{query}'에 맞는 상장사가 없습니다.")
    if len(found) > 1:
        names = ", ".join(f"{c.name}({c.stock_code})" for c in found)
        raise CompanyNotFound(f"여러 회사가 있습니다. 종목코드로 골라 주세요: {names}")
    return found[0]


@lru_cache(maxsize=2)
def _read(path: Path, changed: int) -> list[Company]:
    """회사 11만 곳이 든 파일이라 읽는 데 1초가 넘는다. 파일이 바뀔 때만 다시 읽는다."""
    with zipfile.ZipFile(path) as archive:
        root = etree.fromstring(archive.read(archive.namelist()[0]))
    companies = []
    for row in root.iter("list"):
        code, name, stock, english, modified = (
            (row.findtext(tag) or "").strip()
            for tag in ("corp_code", "corp_name", "stock_code", "corp_eng_name", "modify_date")
        )
        if stock:
            companies.append(Company(code, name, stock, english, modified))
    return companies


def _plain(text: str) -> str:
    return re.sub(r"\(주\)|㈜|주식회사|[\s.,&()'-]", "", text).casefold()


def _sound(text: str) -> str:
    return "".join(LETTERS.get(letter, letter) for letter in text)


def _rank(query: str, company: Company) -> int | None:
    typed, plain = _plain(query), _plain(company.name)
    wanted, name, code = _sound(typed), _sound(plain), company.stock_code.casefold()
    if wanted == name or typed == code:
        return 0
    if name.startswith(wanted) or code.startswith(typed):
        return 1
    if wanted in name:
        return 2
    if len(typed) >= 3 and _plain(company.english).startswith(typed):
        return 3
    # 현대차로 현대자동차를, 삼전으로 삼성전자를 찾는다.
    if len(typed) >= 2 and plain[0] == typed[0]:
        letters = iter(plain)
        if all(letter in letters for letter in typed):
            return 4
    return None
