"""받은 파일을 안전하게 쓰고 읽는다."""

import json
import os
from pathlib import Path


def write_atomic(path: Path, data: bytes) -> None:
    """임시 파일에 다 쓴 뒤 이름을 바꾼다. 끊긴 파일이 정상 파일로 남지 않는다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".part")
    temp.write_bytes(data)
    os.replace(temp, path)


def write_json(path: Path, data: dict) -> None:
    write_atomic(path, json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
