"""이전 기록. 질문과 초안 대조를 이 PC의 data/history.db에 남긴다.

공시가 든 tracer.db는 지우고 다시 만들 수 있지만 기록은 그럴 수 없어 파일을 나누었다.
기록을 읽고 쓰는 SQL은 모두 여기에 있다. 다른 DB로 옮길 때는 이 파일만 바꾸면 된다.
"""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path

ASK, DRAFT = "ask", "draft"
TITLE_LENGTH = 80

SCHEMA = """
CREATE TABLE IF NOT EXISTS record (
    id         TEXT PRIMARY KEY,
    kind       TEXT NOT NULL,           -- ask 질문, draft 초안 대조
    title      TEXT NOT NULL,
    code       TEXT NOT NULL,           -- 종목코드
    company    TEXT NOT NULL,
    created_at TEXT NOT NULL,
    used_at    TEXT NOT NULL,           -- 마지막으로 묻거나 고친 때
    about      TEXT NOT NULL            -- JSON. 초안 작성일, 쓴 모델, 호출 수, 멈춘 까닭
);
CREATE INDEX IF NOT EXISTS record_used ON record (used_at);

-- 질문 하나 또는 초안의 조각 하나가 한 줄이다. 화면에 나온 그대로 둔다.
CREATE TABLE IF NOT EXISTS content (
    record_id TEXT NOT NULL REFERENCES record (id) ON DELETE CASCADE,
    place     INTEGER NOT NULL,         -- 몇 번째인지. 0부터
    body      TEXT NOT NULL,            -- JSON
    words     TEXT NOT NULL,            -- 검색할 글
    done      TEXT,                     -- 초안에서 사람이 한 일. 대조가 끝나며 body가 바뀌어도 남는다
    edited    TEXT,                     -- 사람이 고친 문장
    PRIMARY KEY (record_id, place)
);

CREATE TABLE IF NOT EXISTS setting (
    name  TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class HistoryError(Exception):
    pass


class History:
    """저장이 꺼져 있으면 아무것도 새로 쓰지 않는다. 쓰는 함수는 정말로 저장했는지를 돌려준다."""

    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=10)) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys = ON")
                db.execute("PRAGMA secure_delete = ON")  # 지운 초안이 파일 안에 남지 않게 덮어쓴다
                db.executescript(SCHEMA)
                with db:
                    yield db
        except (OSError, sqlite3.Error) as error:
            raise HistoryError(f"기록 파일({self.path.name})을 읽거나 쓰지 못했습니다.") from error

    # 저장 켜고 끄기

    def is_on(self) -> bool:
        with self._open() as db:
            return _is_on(db)

    def turn(self, on: bool) -> None:
        with self._open() as db:
            db.execute("INSERT OR REPLACE INTO setting VALUES ('on', ?)", (str(int(on)),))

    # 쓰기

    def start_draft(
        self, record_id: str, title: str, code: str, company: str, about: dict, pieces: list[dict]
    ) -> bool:
        with self._open() as db:
            if not _is_on(db):
                return False
            _add_record(db, record_id, DRAFT, title, code, company, about)
            db.executemany(
                "INSERT INTO content (record_id, place, body, words) VALUES (?, ?, ?, ?)",
                [(record_id, i, _json(p), p["text"]) for i, p in enumerate(pieces)],
            )
            return True

    def add_question(self, record_id: str, question: str, code: str, company: str) -> int | None:
        """질문을 기록 끝에 붙이고 몇 번째인지 준다. 첫 질문이면 기록을 새로 만든다."""
        with self._open() as db:
            if not _is_on(db):
                return None
            found = db.execute("SELECT kind, code FROM record WHERE id = ?", (record_id,)).fetchone()
            if not found:
                _add_record(db, record_id, ASK, question, code, company, {})
            elif tuple(found) != (ASK, code):
                return None  # 다른 회사의 기록에 섞지 않는다
            place = db.execute(
                "SELECT COALESCE(MAX(place) + 1, 0) FROM content WHERE record_id = ?", (record_id,)
            ).fetchone()[0]
            db.execute(
                "INSERT INTO content (record_id, place, body, words) VALUES (?, ?, ?, ?)",
                (record_id, place, _json({"question": question}), question),
            )
            _touch(db, record_id)
            return place

    def fill(self, record_id: str, bodies: dict[int, dict], words: dict[int, str] | None = None) -> bool:
        """답이 나왔거나 문장의 대조가 끝났다. 그사이 기록을 지웠으면 쓰지 않는다."""
        with self._open() as db:
            if not _is_on(db):
                return False
            changed = 0
            for place, body in bodies.items():
                changed += db.execute(
                    "UPDATE content SET body = ?, words = COALESCE(?, words) WHERE record_id = ? AND place = ?",
                    (_json(body), (words or {}).get(place), record_id, place),
                ).rowcount
            return changed == len(bodies)

    def finish(self, record_id: str, about: dict) -> bool:
        """대조가 끝났거나 멈췄다."""
        with self._open() as db:
            return _is_on(db) and bool(
                db.execute("UPDATE record SET about = ? WHERE id = ?", (_json(about), record_id)).rowcount
            )

    def mark(self, record_id: str, place: int, done: str | None, edited: str | None) -> bool:
        """사람이 초안의 문장을 고쳤거나, 고친 것을 되돌렸다."""
        with self._open() as db:
            if not _is_on(db):
                return False
            _touch(db, record_id)
            return bool(
                db.execute(
                    "UPDATE content SET done = ?, edited = ? WHERE record_id = ? AND place = ?",
                    (done, edited, record_id, place),
                ).rowcount
            )

    def rename(self, record_id: str, title: str) -> bool:
        with self._open() as db:
            return bool(
                db.execute("UPDATE record SET title = ? WHERE id = ?", (_title(title), record_id)).rowcount
            )

    def remove(self, record_id: str) -> None:
        with self._open() as db:
            db.execute("DELETE FROM record WHERE id = ?", (record_id,))

    def remove_all(self) -> None:
        with self._open() as db:
            db.execute("DELETE FROM record")

    # 읽기

    def recent(self, query: str = "", limit: int = 100) -> tuple[list[dict], bool]:
        """최근에 쓴 차례로, 목록에 보일 것만. 뒤에 더 있는지도 함께 준다."""
        like = "%" + "".join(f"\\{c}" if c in "\\%_" else c for c in query.strip()) + "%"
        where = (
            " WHERE title LIKE :q ESCAPE '\\' OR company LIKE :q ESCAPE '\\' OR code LIKE :q ESCAPE '\\'"
            " OR EXISTS (SELECT 1 FROM content WHERE record_id = record.id"
            "  AND (words LIKE :q ESCAPE '\\' OR edited LIKE :q ESCAPE '\\'))"
        )
        with self._open() as db:
            rows = db.execute(
                f"SELECT id, kind, title, code, company, used_at FROM record{where if query.strip() else ''}"
                " ORDER BY used_at DESC, rowid DESC LIMIT :limit",
                {"q": like, "limit": limit + 1},
            ).fetchall()
        return [dict(r) for r in rows[:limit]], len(rows) > limit

    def open(self, record_id: str) -> dict | None:
        with self._open() as db:
            record = db.execute("SELECT * FROM record WHERE id = ?", (record_id,)).fetchone()
            rows = db.execute(
                "SELECT body, done, edited FROM content WHERE record_id = ? ORDER BY place", (record_id,)
            ).fetchall()
        if not record:
            return None
        marks = [{k: r[k] for k in ("done", "edited") if r[k] is not None} for r in rows]
        return dict(record) | {
            "about": json.loads(record["about"]),
            "contents": [json.loads(r["body"]) | m for r, m in zip(rows, marks, strict=True)],
        }


class NoHistory:
    """아무것도 남기지 않는 기록. 체험하는 사람이 쓴 글은 디스크에 닿지 않는다."""

    def is_on(self) -> bool:
        return False

    def start_draft(self, *args) -> bool:
        return False

    def add_question(self, *args) -> None:
        return None

    def recent(self, *args) -> tuple[list[dict], bool]:
        return [], False

    def open(self, record_id: str) -> None:
        return None

    def _nothing(self, *args) -> bool:
        return False

    turn = fill = finish = mark = rename = remove = remove_all = _nothing


def _is_on(db: sqlite3.Connection) -> bool:
    row = db.execute("SELECT value FROM setting WHERE name = 'on'").fetchone()
    return not row or row[0] == "1"  # 고른 적이 없으면 켜져 있다


def _add_record(
    db: sqlite3.Connection, record_id: str, kind: str, title: str, code: str, company: str, about: dict
) -> None:
    now = _now()
    db.execute(
        "INSERT INTO record VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (record_id, kind, _title(title), code, company, now, now, _json(about)),
    )


def _touch(db: sqlite3.Connection, record_id: str) -> None:
    db.execute("UPDATE record SET used_at = ? WHERE id = ?", (_now(), record_id))


def _title(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) <= TITLE_LENGTH else line[: TITLE_LENGTH - 1].rstrip() + "…"


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _json(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False)
