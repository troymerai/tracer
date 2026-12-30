"""사진으로 붙은 표에서 글자를 읽는다. 이 PC에서만 돌고 밖으로 보내지 않는다.

RapidOCR(Apache-2.0)의 한국어 모델을 쓴다. 모델 파일(약 23MB)은 처음 쓸 때 한 번 받는다. 글자를 잘못
읽을 수 있어, 읽은 값은 사람이 확인한 뒤에만 대조한다.
"""

import base64
import io
import re
import threading
from functools import cache

from tracer.config import DATA_DIR
from tracer.drafts.layout import Box, Word

DPI = 200
SURE = 0.6  # 이보다 자신 없는 글자는 버린다
_lock = threading.Lock()


class PhotoError(RuntimeError):
    pass


@cache
def _engine():
    from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR

    folder = DATA_DIR / "ocr"
    folder.mkdir(parents=True, exist_ok=True)
    return RapidOCR(
        params={
            "Rec.lang_type": LangRec.KOREAN,
            "Rec.ocr_version": OCRVersion.PPOCRV5,
            "Rec.model_type": ModelType.MOBILE,
            "Global.use_cls": False,
            "Global.log_level": "error",
            "Global.model_root_dir": str(folder),
        }
    )


def read_photo(image, box: Box) -> list[Word]:
    """그림(PIL)에서 낱말을 읽는다. 자리는 쪽의 좌표(pt)로 돌려준다."""
    import numpy

    pixels = numpy.asarray(image.convert("RGB"))[:, :, ::-1]
    try:
        with _lock:
            found = _engine()(pixels)
    except Exception as error:  # 모델을 받지 못했거나 읽다가 멈췄다
        raise PhotoError(f"글자 인식을 쓸 수 없습니다 ({type(error).__name__})") from error
    if found.txts is None:
        return []
    across, down = box.width / image.width, box.height / image.height
    words = []
    for corners, text, sure in zip(found.boxes.tolist(), found.txts, found.scores):
        if sure < SURE or not text.strip():
            continue
        x0, x1 = min(p[0] for p in corners), max(p[0] for p in corners)
        y0, y1 = min(p[1] for p in corners), max(p[1] for p in corners)
        parts = _tidy(text).split()
        ink = pixels[int(y0) : int(y1) + 1, int(x0) : int(x1) + 1]
        for part, (left, right) in zip(parts, _places(ink, parts)):
            words.append(
                Word(
                    part, box.x0 + (x0 + left) * across, box.x0 + (x0 + right) * across,
                    box.top + y0 * down, box.top + y1 * down, (y1 - y0) * down * 0.8, True,
                )
            )
    return _commas(_quarters(words))


def _places(ink, parts: list[str]) -> list[tuple[float, float]]:
    """한 번에 읽힌 낱말들이 놓인 자리(픽셀). 표의 머리처럼 멀리 떨어진 낱말은 글자 수로 나누면 어긋난다.

    글자가 없는 세로줄이 길게 이어진 곳부터 낱말 사이로 본다. 글자 사이보다 뚜렷이 넓지 않으면 글자 수로 나눈다.
    """
    import numpy

    height, width = ink.shape[:2]
    if len(parts) < 2 or not height or not width:
        return [(0, width)] * len(parts)
    paper = numpy.median(ink.reshape(-1, 3), axis=0)
    marked = (abs(ink.astype(int) - paper).max(axis=2) > 60).any(axis=0)
    at = numpy.flatnonzero(marked).tolist()
    gaps = sorted(((b - a, a + 1, b) for a, b in zip(at, at[1:]) if b - a > 1), reverse=True)
    between, letters = gaps[: len(parts) - 1], gaps[len(parts) - 1 :]
    if len(between) < len(parts) - 1 or letters and between[-1][0] < 1.5 * letters[0][0]:
        each, places, start = width / len(" ".join(parts)), [], 0
        for part in parts:
            places.append((start * each, (start + len(part)) * each))
            start += len(part) + 1
        return places
    between.sort(key=lambda g: g[1])
    return list(zip([at[0], *(g[2] for g in between)], [*(g[1] for g in between), at[-1] + 1]))


_QUARTER = re.compile(r"([1-4])[0QOoG9](\d\d)([EFPA]?)")


def _tidy(text: str) -> str:
    """흔히 잘못 읽는 것. 뜻이 하나뿐일 때만 고친다."""
    text = re.sub(r"(?<=\d)[，、](?=\d)", ",", text).replace("−", "-").replace("–", "-")
    # 38,455,9는 38,455.9이고 2,34는 2.34다. 쉼표 뒤에는 늘 세 자리가 온다
    text = re.sub(r"(?<![\d,.])(\d{1,3}(?:,\d{3})*),(\d{1,2})(?![\d,.])", r"\1.\2", text)
    # 566.409.3은 566,409.3이다
    return re.sub(
        r"(?<![\d,.])\d{1,3}(?:[.,]\d{3})+[.,]\d{1,2}(?![\d,.])",
        lambda m: re.sub(r"[.,](?=\d{3})", ",", m.group()), text,
    )


def _quarters(words: list[Word]) -> list[Word]:
    """머리 줄의 1Q26을 1026으로 읽는다. 2026은 해일 수도 있어, 1026 다음이나 3026 앞에 있을 때만 고친다."""
    for word in words:
        row = [w for w in words if abs(w.middle - word.middle) < 0.5 * word.size and _QUARTER.fullmatch(w.text)]
        row.sort(key=lambda w: w.x0)
        if row[:1] != [word] or sum(w.text[0] != "2" for w in row) < 2:
            continue
        names = [_QUARTER.fullmatch(w.text) for w in row]
        for at, (w, name) in enumerate(zip(row, names)):
            before, after = names[at - 1] if at else None, names[at + 1] if at + 1 < len(names) else None
            beside = before and before[1] + before[2] == "1" + name[2] or after and after[1] + after[2] == "3" + name[2]
            if name[1] != "2" or beside:
                w.text = f"{name[1]}Q{name[2]}{name[3]}"
    return words


def _commas(words: list[Word]) -> list[Word]:
    """14,558을 14.558로 읽는다. 같은 줄의 다른 숫자가 모두 쉼표로 끊은 정수일 때만 고친다."""
    for word in words:
        if not re.fullmatch(r"-?\d{1,3}\.\d{3}", word.text):
            continue
        beside = [
            w.text for w in words
            if w is not word and abs(w.middle - word.middle) < 0.5 * word.size and re.fullmatch(r"-?[\d,.]*\d", w.text)
        ]
        if sum("," in t for t in beside) >= 2 and not any("." in t for t in beside):
            word.text = word.text.replace(".", ",")
    return words


def as_link(image, width: int = 900) -> str:
    """화면에 나란히 보여 줄 그림. 파일로 저장하지 않고 글자로 담아 보낸다."""
    if image.width > width:
        image = image.resize((width, round(image.height * width / image.width)))
    out = io.BytesIO()
    image.convert("RGB").save(out, "JPEG", quality=80)
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode("ascii")
