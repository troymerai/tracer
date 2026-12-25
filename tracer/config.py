"""프로젝트 경로와 .env 읽기."""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"


class ConfigError(Exception):
    pass


def read_setting(name: str, default: str = "", root: Path = ROOT) -> str:
    """환경 변수, .env 순서로 읽는다."""
    value = os.environ.get(name, "").strip()
    # 메모장으로 저장하면 이름이 .env.txt가 되는 경우가 있다.
    for filename in (".env", ".env.txt"):
        path = root / filename
        if value or not path.exists():
            continue
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            left, sep, right = line.partition("=")
            if sep and left.strip() == name:
                value = right.strip().strip("'\"")
    return value or default


def load_api_key(root: Path = ROOT) -> str:
    """DART_API_KEY를 읽는다. 오류 문구에는 값을 절대 넣지 않는다."""
    key = read_setting("DART_API_KEY", root=root)
    if not key:
        raise ConfigError(f"{root}\\.env 파일에 DART_API_KEY가 없습니다.")
    if len(key) != 40:
        raise ConfigError(f"DART_API_KEY는 40자여야 하는데 {len(key)}자입니다.")
    return key
