"""글자가 들어 있는 PDF에서 글을 꺼낸다.

PDF에는 문단이 없고 줄만 있다. 줄 끝에서 끊긴 문장을 다시 잇되, 제목이나
표의 행처럼 짧은 줄은 그대로 둔다.
"""

import io
import logging
import re
from collections import Counter

import pypdf
from pypdf.errors import DependencyError, FileNotDecryptedError

from tracer.drafts.common import DraftError
from tracer.drafts.sentences import shared_kiwi

MAX_PAGES = 200
MIN_LETTERS = 20  # 한 쪽 평균. 이보다 적으면 스캔본으로 본다

_PAGE_NUMBER = re.compile(r"[^\w]*(?:p\.?|page)?\s*\d{1,4}(?:\s*/\s*\d{1,4})?[^\w%]*", re.I)
_END = re.compile(r"[.!?。:][\"'”’)\]]*$")
_BULLET = re.compile(r"\s*(?:[-*•·ㆍ▶▷■□●○◆◇※☞✓]|[①-⑳]|\(?(?:\d{1,2}|[가-하])[.)]\s)")
_LONG = 0.8  # 가까운 줄의 길이에 견줘 이만큼은 차야 문장이 줄 끝에서 끊긴 것으로 본다
_NARROWEST = 40  # 한글 20자
# 글꼴에 글자 정보가 없을 때 나오는 것
_BROKEN = re.compile(r"[\ufffd\ue000-\uf8ff\x00-\x08\x0e-\x1f]")


def pdf_text(body: bytes) -> str:
    logging.getLogger("pypdf").setLevel(logging.CRITICAL)
    try:
        reader = pypdf.PdfReader(io.BytesIO(body))
        if len(reader.pages) > MAX_PAGES:
            raise DraftError(f"PDF는 {MAX_PAGES}쪽까지 읽습니다.")
        pages = [page.extract_text().split("\n") for page in reader.pages]
    except DraftError:
        raise
    except (FileNotDecryptedError, DependencyError):
        raise DraftError("암호나 보안이 걸린 PDF입니다.") from None
    except Exception:  # 깨진 PDF에서는 온갖 오류가 난다
        raise DraftError("PDF를 열 수 없습니다.") from None
    pages = [[line for line in page if line.strip()] for page in pages]
    letters = "".join("".join(page) for page in pages)
    if len(re.sub(r"\s", "", letters)) < MIN_LETTERS * len(pages):
        raise DraftError("글자가 거의 없는 PDF입니다. 스캔한 문서라면 글을 붙여넣어 주세요.")
    if len(_BROKEN.findall(letters)) > len(letters) * 0.1:
        raise DraftError("글자 정보가 깨진 PDF입니다. 글을 붙여넣어 주세요.")
    text = join_lines([line for page in _without_margins(pages) for line in page])
    # Word는 숫자와 한글 사이를 벌려 찍어서 "2026 년"으로 읽힌다. 모두 그럴 때만 붙인다.
    if not re.search(r"\d[가-힣]", text):
        text = re.sub(r"(?<=\d) (?=[가-힣])", "", text)
    return text


def _without_margins(pages: list[list[str]]) -> list[list[str]]:
    """쪽 번호와, 절반 넘는 쪽에 되풀이되는 머리말과 꼬리말을 뺀다."""
    def shape(line: str) -> str:
        return re.sub(r"\d+", "0", line.strip())

    edges = Counter(s for page in pages for s in {shape(line) for line in page[:1] + page[-1:]})
    repeated = {s for s, n in edges.items() if len(pages) >= 3 and n > len(pages) / 2}

    def margin(line: str) -> bool:
        return shape(line) in repeated or bool(_PAGE_NUMBER.fullmatch(line.strip()))

    kept = []
    for page in pages:
        first = 1 if page and margin(page[0]) else 0
        last = len(page) - (1 if len(page) > first and margin(page[-1]) else 0)
        kept.append(page[first:last])
    return kept


def join_lines(lines: list[str]) -> str:
    """줄 끝에서 끊긴 문장을 잇는다."""
    if not lines:
        return ""
    widths = [_width(line) for line in lines]
    # 숫자에서 끊기고 한글로 이어지면 "2025년"처럼 단위로 본다.
    # Word는 낱말 사이에서 줄을 바꾸면 줄 끝에 빈칸을 남긴다. 빈칸이 없으면 낱말 가운데서 끊긴 것이다.
    keeps_spaces = sum(line.endswith(" ") for line in lines) > len(lines) / 2
    joined = [lines[0].strip()]
    for i, line in enumerate(lines[1:], 1):
        before = lines[i - 1]
        # 웹 주소처럼 홀로 긴 줄에 휘둘리지 않게 둘째로 긴 줄과 견준다.
        usual = sorted(widths[max(0, i - 3) : i + 3])[-2]
        cut = (
            widths[i - 1] >= max(usual * _LONG, _NARROWEST)
            and not _END.search(before.strip())
            and not _BULLET.match(line)
            and not _is_row(before)
        )
        if not cut:
            joined.append(line.strip())
        elif before.endswith(" ") or line.startswith(" "):
            joined[-1] += " " + line.strip()
        elif keeps_spaces or (before[-1].isdigit() and "가" <= line.strip()[0] <= "힣"):
            joined[-1] += line.strip()
        else:
            # 앞뒤 낱말만 보고 띄어 쓸지 정한다.
            left, right = joined[-1].rsplit(" ", 1)[-1], line.strip().split(" ", 1)[0]
            _, [space] = shared_kiwi().glue([left, right], return_space_insertions=True)
            joined[-1] += (" " if space else "") + line.strip()
    return "\n".join(joined)


def _width(line: str) -> int:
    return sum(2 if ord(c) > 0x1100 else 1 for c in line.strip())


def _is_row(line: str) -> bool:
    """숫자가 절반을 넘으면 표의 행으로 본다."""
    text = re.sub(r"\s", "", line)
    return len(re.sub(r"[^\d.,%()△▲-]", "", text)) > len(text) / 2
