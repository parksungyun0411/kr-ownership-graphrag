"""기업집단현황공시 표 읽기: 병합 칸, 각주, 국외 계열회사, 행렬 표와 순환출자 표."""

import pytest

from ownership_graph import disclosure as D
from ownership_graph.collect import pick_group_disclosure
from ownership_graph.pipeline import disclosure_check, disclosure_graph


def _row(*cells, tag="TD"):
    return "<TR>" + "".join(f"<{tag}>{c}</{tag}>" for c in cells) + "</TR>"


def _holder(company, relation, name, ratio):
    return _row(
        "비금융", company, "동일인측", relation, relation, name, "10", ratio, "-", "-", "10", ratio
    )


XML = f"""
<TITLE>정 정 신 고</TITLE><TABLE>{_row("소속회사명", "정정 전", "정정 후")}</TABLE>
<TITLE ATOC="Y">(1) 회사개요</TITLE>
<TABLE><TR><TH COLSPAN="2">소속회사명</TH><TH>대표자</TH><TH>기업공개여부</TH></TR>
<TR><TD ROWSPAN="3">비금융회사</TD><TD>(주)가홀딩스</TD><TD>-</TD><TD>상장</TD></TR>
{_row("나전자(주) 주1)", "-", "상장")}{_row("다화학(주)", "-", "비상장")}
{_row("합계", "3개사", "-", "-")}</TABLE>
<TITLE>(1) 소유지분현황</TITLE>
<TABLE>{_holder("나전자(주) 주1)", "계열회사", "(주)가홀딩스", "60.00")}
{_holder("나전자(주) 주1)", "친족", "자연인", "5.00")}
{_holder("나전자(주) 주1)", "계열회사", "Ga America Inc.", "1.00")}
{_holder("다화학(주)", "계열회사", "나전자(주)", "25.00")}
{_holder("가홀딩스", "계열회사", "다화학(주)", "3.00")}
{_holder("다화학(주)", "계열회사", "(주)가홀딩스", "-")}</TABLE>
<TITLE>(2) 국내 계열회사간 주식소유현황</TITLE>
<TABLE><TR><TH COLSPAN="4" ROWSPAN="2">피출자회사</TH><TH COLSPAN="2">(주)가홀딩스</TH><TH COLSPAN="2">나전자(주)</TH><TH COLSPAN="2">다화학(주)</TH></TR>
<TR><TH>주식수</TH><TH>지분율</TH><TH>주식수</TH><TH>지분율</TH><TH>주식수</TH><TH>지분율</TH></TR>
{_row("비금융", "1", "(주)가홀딩스", "보통주", "-", "-", "-", "-", "3", "3.00")}
{_row("비금융", "2", "나전자(주)", "보통주", "6", "60.00", "1", "9.00", "-", "-")}
{_row("비금융", "3", "다화학(주)", "보통주", "-", "-", "2", "20.00", "-", "-")}
{_row("비금융", "3", "다화학(주)", "우선주", "1", "7.00", "-", "-", "-", "-")}</TABLE>
<TITLE>(1) 국내 계열회사간 순환출자 현황</TITLE>
<TABLE>{_row("1", "★나전자(주)", "→", "다화학(주)", "→", "(주)가홀딩스", "→", "★나전자(주)")}</TABLE>
<TITLE>5. 다음 절</TITLE><TABLE>{_row("2", "라", "→", "마", "→", "라")}</TABLE>
"""


def test_grid_expands_merged_cells():
    xml = '<TABLE><TR><TD ROWSPAN="2">가</TD><TD COLSPAN="2">나</TD></TR><TR><TD>다</TD><TD>라</TD></TR></TABLE>'
    assert D.grid(xml) == [["가", "나", "나"], ["가", "다", "라"]]


def test_companies_skip_correction_notice_and_check_total():
    assert D.companies(XML) == [
        {"name": "(주)가홀딩스", "listed": True},
        {"name": "나전자(주)", "listed": True},
        {"name": "다화학(주)", "listed": False},
    ]
    with pytest.raises(ValueError, match="합계 행은 4곳"):
        D.companies(XML.replace("3개사", "4개사"))


def test_graph_keeps_domestic_affiliates_only():
    aff, edges = disclosure_graph({"가": XML}, {"나전자": {"display": "나전자㈜"}})
    # 사업보고서에 있는 회사는 그 표기를 쓴다
    assert [a["display"] for a in aff.values()] == ["가홀딩스", "나전자㈜", "다화학"]
    got = {(e["holder"], e["company"], e["ratio"]) for e in edges}
    assert got == {
        ("가홀딩스", "나전자㈜", 60.0),
        ("나전자㈜", "다화학", 25.0),
        ("다화학", "가홀딩스", 3.0),
    }


def test_check_against_other_tables_of_the_same_filing():
    aff, edges = disclosure_graph({"가": XML}, {})
    nodes = [
        {"name": v["display"], "group": v["group"], "listed": v["listed"]} for v in aff.values()
    ]
    c = disclosure_check({"가": XML}, {"source": "disclosure", "nodes": nodes, "edges": edges})[
        "가"
    ]
    assert (c["edges"], c["matrix_edges"], c["same_ratio"]) == (3, 3, 2)  # 자기주식 9% 는 빠진다
    assert c["ratio_diff"] == [["나전자", "다화학", 25.0, 20.0]]
    assert c["cycles"] == c["cycles_reported"] == 1 and c["cycles_same"]


def test_pick_latest_annual_filing():
    def r(no, name):
        return {"rcept_no": no, "report_nm": name}

    annual = "대규모기업집단현황공시[연1회공시및1/4분기용(대표회사)]"
    rows = [
        r("1", annual),
        r("2", "[기재정정]" + annual),
        r("3", "[첨부정정]" + annual),
        r("4", "대규모기업집단현황공시[연1회공시및1/4분기용(개별회사)]"),
        r("5", "대규모기업집단현황공시[분기별공시(대표회사)]"),
    ]
    assert pick_group_disclosure(rows)["rcept_no"] == "2"
    assert pick_group_disclosure(rows[3:]) is None
