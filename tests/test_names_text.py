"""이름 정규화와 사업보고서 XML → 평문 변환."""

from ownership_graph.collect import parse_affiliates, pick_annual_report
from ownership_graph.names import normalize
from ownership_graph.text import find_sections, render


def test_normalize_forms_and_acronyms():
    assert normalize("삼성SDI") == normalize("삼성에스디아이(주)") == "삼성에스디아이"
    assert normalize("(주)LG") == normalize("㈜엘지") == "엘지"
    assert normalize("삼성E&A") == normalize("삼성이앤에이(주)")
    assert normalize("씨제이제일제당 주식회사") == normalize("CJ제일제당")


XML = """<DOCUMENT><BODY>
<SECTION-1><TITLE ATOC="Y">IX. 계열회사 등에 관한 사항</TITLE>
<P>가. 계열회사간 출자현황</P>
<TABLE><THEAD><TR><TH>피출자회사＼출자회사</TH><TH>나전자(주)</TH><TH>다화학(주)</TH></TR></THEAD>
<TBODY><TR><TD>가홀딩스(주)</TD><TD>60.0</TD><TD>30.0</TD></TR>
<TR><TD>나전자(주)</TD><TD></TD><TD>20.0</TD></TR></TBODY></TABLE>
</SECTION-1>
<SECTION-1><TITLE ATOC="Y">X. 대주주 등과의 거래내용</TITLE><P>무관</P></SECTION-1>
<SECTION-1><TITLE>XII. 상세표</TITLE>
<SECTION-2><TITLE>2. 계열회사 현황(상세)</TITLE>
<TABLE><TBODY><TR><TD>상장여부</TD><TD>회사수</TD><TD>기업명</TD><TD>법인등록번호</TD></TR>
<TR><TE>상장</TE><TE>1</TE><TE>가홀딩스(주)</TE><TE>110111-0000001</TE></TR>
<TR><TE>비상장</TE><TE>2</TE><TE>나전자(주)</TE><TE>110111-0000002</TE></TR>
<TR><TE>다화학 &amp; 소재(주)</TE><TE>110111-0000003</TE></TR></TBODY></TABLE>
<P>나. 해외법인</P>
<TABLE><TBODY><TR><TD>1</TD><TD>Overseas Inc.</TD><TD>1234567890</TD></TR></TBODY></TABLE>
</SECTION-2></SECTION-1>
</BODY></DOCUMENT>"""


def test_find_sections_and_render_keeps_empty_cells():
    secs = find_sections(XML)
    assert set(secs) == {"IX. 계열회사 등에 관한 사항", "2. 계열회사 현황(상세)"}
    text = render(secs["IX. 계열회사 등에 관한 사항"])
    assert "피출자회사＼출자회사 | 나전자(주) | 다화학(주)" in text
    assert "나전자(주) |  | 20.0" in text
    assert "무관" not in text


def test_parse_affiliates_stops_at_overseas():
    text = render(find_sections(XML)["2. 계열회사 현황(상세)"])
    rows = parse_affiliates(text)
    assert [r["name"] for r in rows] == ["가홀딩스(주)", "나전자(주)", "다화학 & 소재(주)"]
    assert [r["listed"] for r in rows] == [True, False, False]
    assert rows[0]["jurir"] == "1101110000001"


def test_pick_annual_report_prefers_latest_body_correction():
    reps = [
        {"report_nm": "반기보고서 (2026.06)", "rcept_no": "20260814000001"},
        {"report_nm": "사업보고서 (2025.12)", "rcept_no": "20260310000001"},
        {"report_nm": "[기재정정]사업보고서 (2025.12)", "rcept_no": "20260401000001"},
        {"report_nm": "[첨부정정]사업보고서 (2025.12)", "rcept_no": "20260501000001"},
    ]
    assert pick_annual_report(reps, "2025")["rcept_no"] == "20260401000001"
    assert pick_annual_report(reps, "2024") is None
