"""읽지 못한 표 목록."""

from tracer.dart_core.parser import parse_document
from tracer.facts.model import Fact
from tracer.pipeline.unread import NOT_LINKED, PICTURE, UNIT, unread_tables
from tracer.store.repo import Repo


def test_unread_list_has_place_and_reason(tmp_path):
    repo = Repo(tmp_path / "tracer.db")
    source = (
        "<DOCUMENT><BODY><SECTION-1><TITLE>II. 사업의 내용</TITLE>"
        "<TABLE><TBODY><TR><TD>조직도</TD><TD><IMAGE/></TD></TR></TBODY></TABLE>"
        "<P>(단위: 원, 주)</P>"
        "<TABLE><TBODY><TR><TD>발행주식</TD><TD>10</TD></TR></TBODY></TABLE>"
        "</SECTION-1></BODY></DOCUMENT>"
    )
    document = parse_document("20260101000001", source.encode())
    item = {
        "rcept_no": "20260101000001", "corp_code": "1", "stock_code": "111111",
        "report_nm": "사업보고서 (2025.12)", "category": "A", "rcept_dt": "20260101",
    }
    repo.save_filings([item])
    lost = Fact(
        "sga", "판매비와관리비", 1, "2025-01-01", "2025-12-31", "누적", "CFS",
        item["rcept_no"], None, "xbrl",
    )
    repo.save_parsed(item["rcept_no"], "test", [document], [lost], document.warnings)
    found = [(u.reason, u.toc, u.place) for u in unread_tables(repo, "111111")]
    repo.close()
    assert found == [
        (PICTURE, "II. 사업의 내용", "20260101000001#tbl-1"),
        (UNIT, "II. 사업의 내용", "20260101000001#tbl-2"),
        (NOT_LINKED, "", "20260101000001"),
    ]
