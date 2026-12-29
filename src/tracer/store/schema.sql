-- 받은 원본은 data/raw에 있고, 여기에는 다시 만들 수 있는 결과만 둔다.
-- 예외는 api_call과 label이다.

CREATE TABLE IF NOT EXISTS company (
    corp_code    TEXT PRIMARY KEY,
    stock_code   TEXT NOT NULL,
    name         TEXT NOT NULL,
    fiscal_month INTEGER NOT NULL       -- 결산월
);

-- 화면에서 회사를 고르면 공시를 받는다. finished_at이 비어 있으면 처음 받다가 멈춘 것이다.
CREATE TABLE IF NOT EXISTS fetch (
    stock_code  TEXT PRIMARY KEY,
    finished_at TEXT                    -- 마지막으로 끝까지 받은 시각
);

CREATE TABLE IF NOT EXISTS filing (
    rcept_no         TEXT PRIMARY KEY,
    corp_code        TEXT NOT NULL,
    stock_code       TEXT NOT NULL,
    report_name      TEXT NOT NULL,
    category         TEXT NOT NULL,     -- A 정기공시, B 주요사항보고
    kind             TEXT,              -- 사업보고서, 반기보고서, 분기보고서
    rcept_date       TEXT NOT NULL,     -- YYYYMMDD
    period           TEXT,              -- 2025.12
    group_id         TEXT,
    correction_order INTEGER,           -- 원본 0, 첫 정정 1
    withdrawn        INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS filing_group ON filing (group_id, rcept_no);
CREATE INDEX IF NOT EXISTS filing_corp ON filing (corp_code, rcept_date);

CREATE TABLE IF NOT EXISTS span (
    span_id        TEXT PRIMARY KEY,    -- 접수번호#tbl-3#r2c2
    rcept_no       TEXT NOT NULL REFERENCES filing (rcept_no),
    kind           TEXT NOT NULL,       -- 문단, 표, 셀
    text           TEXT NOT NULL,
    toc_path       TEXT,
    row_header     TEXT,
    col_header     TEXT,
    unit           TEXT,
    source_hash    TEXT NOT NULL,
    parser_version TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fact (
    fact_id      INTEGER PRIMARY KEY,
    account_code TEXT NOT NULL,
    label        TEXT NOT NULL,
    value        INTEGER,               -- 원 단위
    start_date   TEXT,                  -- 재무상태표는 비워 둔다
    end_date     TEXT NOT NULL,
    period_type  TEXT NOT NULL,         -- 3개월, 누적, 기준일
    fs_div       TEXT NOT NULL,         -- CFS 연결, OFS 별도
    rcept_no     TEXT NOT NULL REFERENCES filing (rcept_no),
    span_id      TEXT REFERENCES span (span_id),
    source       TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS fact_key
    ON fact (rcept_no, account_code, fs_div, period_type, end_date);
CREATE INDEX IF NOT EXISTS span_filing ON span (rcept_no);

-- 어느 공시를 어느 버전의 코드로 나눴는지. 버전이 바뀌면 저장된 원본으로 다시 나눈다.
CREATE TABLE IF NOT EXISTS parse_run (
    rcept_no       TEXT PRIMARY KEY REFERENCES filing (rcept_no),
    parser_version TEXT NOT NULL,
    parsed_at      TEXT NOT NULL,
    warnings       TEXT NOT NULL        -- JSON 목록
);

CREATE TABLE IF NOT EXISTS claim (
    claim_id    INTEGER PRIMARY KEY,
    job_id      TEXT NOT NULL,
    sentence_no INTEGER NOT NULL,
    char_start  INTEGER,
    char_end    INTEGER,
    kind        TEXT NOT NULL,
    account     TEXT,
    value       TEXT,                   -- Decimal을 글자로 저장
    unit        TEXT,
    period      TEXT,
    fs_div      TEXT,
    basis       TEXT
);

CREATE TABLE IF NOT EXISTS verdict (
    claim_id       INTEGER PRIMARY KEY REFERENCES claim (claim_id),
    verdict        TEXT NOT NULL,
    filing_value   TEXT,
    formula        TEXT,
    evidence_spans TEXT,                -- JSON 목록
    cause          TEXT,
    model_version  TEXT,
    prompt_version TEXT
);

-- 사람이 단 정답. AI 초안은 data/labels에 따로 있다.
CREATE TABLE IF NOT EXISTS label (
    item_id        TEXT NOT NULL,
    labeler        TEXT NOT NULL,
    first_verdict  TEXT,                -- AI 답을 보기 전에 고른 판정. 일괄 확정하면 비어 있다
    verdict        TEXT,                -- 확정한 판정. 아직이면 비어 있다
    evidence_spans TEXT NOT NULL,       -- JSON 목록
    seconds        REAL,                -- 첫 답을 저장하기까지 걸린 시간
    memo           TEXT NOT NULL,
    saved_at       TEXT NOT NULL,
    PRIMARY KEY (item_id, labeler)
);

-- 인증키는 params에 넣지 않는다.
CREATE TABLE IF NOT EXISTS api_call (
    id        INTEGER PRIMARY KEY,
    called_at TEXT NOT NULL,
    endpoint  TEXT NOT NULL,
    params    TEXT NOT NULL,
    status    TEXT NOT NULL,
    bytes     INTEGER NOT NULL
);
