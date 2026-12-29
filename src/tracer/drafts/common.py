"""초안 파일을 읽는 모듈이 함께 쓰는 것."""

MAX_UNPACKED = 100 * 1024 * 1024
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


class DraftError(Exception):
    """사용자에게 그대로 보여 줄 이유."""
