"""문제를 쓸 때와 정답을 다시 풀 때 볼 글을 만든다. Tracer의 답은 나오지 않는다.

uv run python -m eval.random20.sheet write 3        세 번째 회사의 뽑힌 자리와 재무 숫자 (문제를 쓰는 사람이 본다)
uv run python -m eval.random20.sheet raw            공시 원문을 글로 풀어 data/random20/plain에 둔다 (다시 푸는 사람이 본다)
"""

import csv
import json
import re
import sqlite3
import sys
import zipfile
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from pathlib import Path

from lxml import etree

from eval.random20.draw import AS_OF, FOLDER, HERE

PLAIN = FOLDER / "plain"
ACCOUNTS = {
    "revenue": "매출액", "cost_of_sales": "매출원가", "gross_profit": "매출총이익", "sga": "판매비와관리비",
    "operating_income": "영업이익", "net_income": "당기순이익", "assets": "자산총계", "liabilities": "부채총계",
    "equity": "자본총계",
}


def companies() -> list[dict]:
    with (HERE / "companies.csv").open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def block(db, span: str, size: int = 1100) -> str:
    rowid, filing, kind, text, toc, unit = db.execute(
        "SELECT rowid, rcept_no, kind, text, toc_path, unit FROM span WHERE span_id = ?", (span,)).fetchone()
    name = db.execute("SELECT report_name FROM filing WHERE rcept_no = ?", (filing,)).fetchone()[0]
    before = db.execute(
        "SELECT text FROM span WHERE rcept_no = ? AND rowid < ? AND kind != '셀' ORDER BY rowid DESC LIMIT 2",
        (filing, rowid)).fetchall()
    lead = " / ".join(t[-110:].replace("\n", " ") for (t,) in reversed(before))
    more = f" …({len(text)}자)" if len(text) > size else ""
    return f"[{span}] {name} > {toc} ({kind}{', ' + unit if unit else ''})\n  앞: {lead}\n{text[:size]}{more}"


def figures(db, code: str) -> str:
    """문장에 쓸 만한 기간만 억 원으로. 같은 기간이면 가장 늦게 낸 값이다."""
    found: dict[tuple, dict[str, int]] = {}
    for account, value, start, end, kind, basis in db.execute(
        "SELECT account_code, value, start_date, end_date, period_type, fs_div FROM fact JOIN filing USING (rcept_no)"
        " WHERE stock_code = ? AND rcept_date <= ? AND withdrawn = 0 ORDER BY rcept_no", (code, AS_OF)):
        if value is not None and account in ACCOUNTS:
            found.setdefault((basis, kind, end, start or ""), {})[account] = value
    lines = []
    for (basis, kind, end, start), row in sorted(found.items()):
        year, month = end[:4], end[5:7]
        if year < "2023" or year == "2023" and (month != "12" or kind == "3개월") or month in ("03",) and year < "2026":
            continue
        if basis == "OFS" and any(k[0] == "CFS" for k in found) and not (year == "2026" and month == "09" or month == "12"):
            continue
        said = " ".join(f"{ACCOUNTS[a]} {v / 1e8:,.2f}" for a, v in row.items())
        lines.append(f"{basis} {kind} {start[:7]}~{end[:7]}: {said}")
    return "\n".join(lines)


NOTHING = re.compile(r"해당\s*사항\s*(이\s*)?없|해당없음|기재하지\s*(아니|않)|기재를\s*생략|참조하|참고하")


def unusable(text: str) -> str:
    """README.md에 정해 둔 까닭으로 건너뛸 자리. 나머지는 문제를 쓰는 사람이 보고 정한다."""
    if NOTHING.search(text) and len(text) < 250:
        return "해당사항 없음이나 기재 생략"
    if len(re.sub(r"[\s|()\-:,%]|기준일|단위|백만|천|원|주|년|월|일|\d", "", text)) < 12:
        return "빈 표나 머리말뿐"
    return ""


def write(n: int) -> None:
    row, drawn = companies()[n - 1], json.loads((HERE / "slots.json").read_text(encoding="utf-8"))
    code = row["stock_code"]
    with closing(sqlite3.connect(FOLDER / "tracer.db")) as db:
        print("#", n, *row.values())
        names = db.execute("SELECT rcept_no, report_name FROM filing WHERE stock_code = ? ORDER BY rcept_no DESC LIMIT 12",
                           (code,))
        print("; ".join(" ".join(f) for f in names))
        print(figures(db, code))
        for slot in drawn["sentences"] + drawn["questions"]:
            if slot["stock_code"] != code:
                continue
            print("\n==", slot["id"], slot.get("goal") or slot["kind"], "|", ", ".join(slot.get("mistakes", [])),
                  "|", " / ".join(" ".join(m.values()) for m in slot.get("money", [])))
            shown = 0
            for k, span in enumerate(slot.get("spots", []), 1):
                text = db.execute("SELECT text FROM span WHERE span_id = ?", (span,)).fetchone()[0]
                if why := unusable(text):
                    print(f"  ({k} 건너뜀: {why})")
                elif shown < 2:
                    print(f"{k})", block(db, span, 650 if shown == 0 else 260))
                    shown += 1


def plain(path: Path) -> str:
    """원문 XML을 차례대로 글로 푼다. Tracer의 읽기 코드를 쓰지 않아, 거기서 잘못 읽은 것이 정답에 섞이지 않는다."""
    with zipfile.ZipFile(path) as box:
        name = min(box.namelist(), key=len)  # 본문은 접수번호.xml이고 첨부는 뒤에 번호가 더 붙는다
        data = box.read(name)
    root = etree.fromstring(data, etree.XMLParser(recover=True, huge_tree=True))
    lines: list[str] = []

    def words(node) -> str:
        return re.sub(r"\s+", " ", "".join(node.itertext())).strip()

    def walk(node) -> None:
        for child in node:
            if not isinstance(child.tag, str):
                continue
            tag = child.tag.upper()
            if tag == "TR":
                lines.append(" | ".join(words(c) for c in child))
            elif tag in ("P", "TITLE", "SPAN", "COVER-TITLE", "TU", "TE"):
                if text := words(child):
                    lines.append(f"## {text}" if "TITLE" in tag else text)
            else:
                walk(child)
                if tag == "TABLE":
                    lines.append("")

    walk(root)
    return "\n".join(lines)


def one(folder: Path) -> int:
    if not (folder / "document.zip").exists():
        return 0
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))["listing"]
    report = re.sub(r'[\\/:*?"<>|\s]+', "", meta.get("report_nm", ""))
    target = PLAIN / folder.parent.name / f"{folder.name}_{report}.txt"
    target.parent.mkdir(parents=True, exist_ok=True)
    text = plain(folder / "document.zip")
    target.write_text(text, encoding="utf-8")
    return len(text)


def raw() -> None:
    folders = [f for c in companies() for d in (FOLDER / "raw").glob(f"{c['stock_code']}_*") for f in d.iterdir() if f.is_dir()]
    with ProcessPoolExecutor(6) as pool:
        sizes = list(pool.map(one, folders))
    print(f"공시 {len(folders)}건 가운데 {sum(s > 0 for s in sizes)}건을 글로 풀었습니다. 짧은 것 {sum(0 < s < 500 for s in sizes)}건")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if sys.argv[1] == "raw":
        raw()
    else:
        write(int(sys.argv[2]))
