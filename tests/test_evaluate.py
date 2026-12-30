"""채점·B 그래프·라우터 출력·공정위 응답 파서."""

import json
from pathlib import Path

import pytest

from ownership_graph.evaluate import (
    bootstrap_ci,
    call_matches,
    is_correct,
    is_malformed,
    parse_number,
    summarize,
)
from ownership_graph.extracted import build_edges, edge_metrics, wrong_edges
from ownership_graph.ftc import FtcError, parse_response
from ownership_graph.prompts import FUNCTIONS, ROUTE_SCHEMA, parse_json, route_to_call, short_answer


def q(kind, gold):
    return {"answer_type": kind, "gold": gold}


def test_number_tolerance():
    assert parse_number("약 34.2%입니다") == 34.2
    assert parse_number("1,234.5") == 1234.5
    assert parse_number("모름") is None
    assert is_correct(q("number", 34.2), "34.4")  # 0.3%p 이내
    assert not is_correct(q("number", 34.2), "35.0")  # 2% = 0.684 넘음
    assert is_correct(q("number", 60.0), 61.1)  # 2% = 1.2
    assert not is_correct(q("number", 1.0), None)


def test_count_and_entity():
    assert is_correct(q("count", 4), "4개")
    assert not is_correct(q("count", 4), "4.5")
    assert is_correct(q("entity", "현대모비스"), "현대모비스(주)")
    assert is_correct(q("entity", "삼성에스디아이"), "삼성SDI")
    assert is_correct(q("entity", "현대모비스"), "현대모비스입니다")
    assert is_correct(q("entity", "씨제이"), "CJ㈜이다.")
    assert not is_correct(q("entity", "현대모비스"), "현대자동차")


@pytest.mark.parametrize(
    ("gold", "pred"),
    [
        ("씨제이", "씨제이제일제당(주)"),
        ("한화", "한화솔루션"),
        ("한화솔루션", "한화"),
        ("한화", ""),
    ],
)
def test_affiliate_sharing_the_prefix_is_wrong(gold, pred):
    assert not is_correct(q("entity", gold), pred)


def test_call_matches_normalizes_names_and_group_suffix():
    gold = {"function": "cycle_count", "args": {"group": "현대자동차"}}
    assert call_matches(gold, {"function": "cycle_count", "args": {"group": "현대자동차 기업집단"}})
    gold = {"function": "stake_via", "args": {"path": ["가(주)", "나", "다"]}}
    assert call_matches(gold, {"function": "stake_via", "args": {"path": ["가", "나㈜", "다"]}})
    assert not call_matches(gold, {"function": "stake_via", "args": {"path": ["나", "가", "다"]}})


def test_route_to_call_drops_unused_args():
    obj = parse_json(
        '{"function": "direct_stake", "holder": "가", "company": "나", "group": "", "path": []}'
    )
    assert route_to_call(obj) == {
        "function": "direct_stake",
        "args": {"holder": "가", "company": "나"},
    }
    assert route_to_call({"function": "unknown"}) is None


def test_route_schema_allows_only_the_functions_own_args():
    by_fn = {s["properties"]["function"]["const"]: s for s in ROUTE_SCHEMA["anyOf"]}
    assert set(by_fn) == set(FUNCTIONS)
    assert by_fn["largest_holder"]["required"] == ["function", "company"]
    assert set(by_fn["stake_via"]["properties"]) == {"function", "path"}
    assert all(s["additionalProperties"] is False for s in by_fn.values())


def test_malformed_answers():
    ok = [
        "47.1",
        "100.0%",
        "7곳",
        "모름",
        "기아",
        "한화솔루션㈜",
        "(주)엘지",
        "KZ TRADING SINGAPORE PTE. LTD.",
    ]
    bad = [
        "}47.1{",
        "fmt",
        "Yes",
        "fmt: 15.13",
        "가전자 → 나화학",
        "100.0, 17.0",
        "He is a good student.",
    ]
    assert not any(is_malformed(x) for x in [*ok, "", None])
    assert all(is_malformed(x) for x in bad)


@pytest.mark.parametrize(
    ("folder", "correct", "malformed"), [("results", 14, 16), ("results/dev", 10, 10)]
)
def test_first_run_counts_in_readme(folder, correct, malformed):
    """README 가 인용한 첫 실행의 정답 수와 형식 오류 수를 커밋한 답에서 다시 센다."""
    path = Path(__file__).parents[1] / folder / "first_run" / "rag.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 60
    assert all(is_correct(r, r["answer"]) == r["correct"] for r in rows)
    assert all(is_malformed(r["answer"]) == r["malformed"] for r in rows)
    assert (sum(r["correct"] for r in rows), sum(r["malformed"] for r in rows)) == (
        correct,
        malformed,
    )


def test_short_answer_strips_label_and_marks():
    assert short_answer("\n**답: 47.1%**\n이유는") == "47.1%"
    assert short_answer('"씨제이(주)"') == "씨제이(주)"
    assert short_answer("답십리개발") == "답십리개발"
    assert short_answer(" \n") is None


def test_bootstrap_and_summary():
    lo, hi = bootstrap_ci([1.0] * 10, reps=200)
    assert lo == hi == 1.0
    rows = [
        {"type": "single", "correct": {"A": True, "B": True, "C": False, "D": True}},
        {"type": "multi", "correct": {"A": True, "B": False, "C": False, "D": False}},
    ]
    out = summarize(rows, reps=200)
    assert out["accuracy"]["all"]["A"]["acc"] == 1.0
    assert out["accuracy"]["multi"]["C"]["acc"] == 0.0
    assert out["paired_diff"]["all"]["A-C"]["diff"] == 1.0


AFF = {
    "가홀딩스": {"display": "가홀딩스", "group": "가", "listed": True},
    "나전자": {"display": "나전자", "group": "가", "listed": True},
    "다화학": {"display": "다화학", "group": "가", "listed": False},
    "라물산": {"display": "라물산", "group": "라", "listed": True},
}


def test_build_edges_filters_and_votes():
    ext = [
        {"edges": [{"holder": "가홀딩스(주)", "company": "나전자㈜", "ratio": 60.0}]},
        {
            "edges": [
                {"holder": "가홀딩스", "company": "나전자", "ratio": 60.0},
                {"holder": "가홀딩스", "company": "나전자", "ratio": 59.9},
            ]
        },  # fmt: skip
        {"edges": [{"holder": "가홀딩스", "company": "라물산", "ratio": 5}]},  # 다른 집단
        {"edges": [{"holder": "가홀딩스", "company": "외부회사", "ratio": 5}]},  # 계열회사 아님
        {"edges": [{"holder": "나전자", "company": "다화학", "ratio": 0}]},  # 0%
        {"edges": None},
    ]
    edges, stats = build_edges(ext, AFF)
    assert edges == [{"holder": "가홀딩스", "company": "나전자", "ratio": 60.0, "group": "가"}]
    assert stats["cross_group"] == 1 and stats["not_affiliate_pair"] == 1
    assert stats["bad_ratio"] == 1 and stats["chunks_unparsed"] == 1


def test_edge_metrics_counts_reversed_and_ratio_tolerance():
    a_doc = {"edges": [
        {"holder": "가홀딩스", "company": "나전자", "ratio": 60.0},
        {"holder": "나전자", "company": "다화학", "ratio": 20.0},
        {"holder": "다화학", "company": "가홀딩스", "ratio": 1.0},
    ]}  # fmt: skip
    b = [
        {"holder": "가홀딩스", "company": "나전자", "ratio": 60.05},
        {"holder": "다화학", "company": "나전자", "ratio": 20.0},  # 방향 반대
    ]
    m = edge_metrics(b, a_doc, listed={"가홀딩스", "나전자"})
    assert m["precision"] == 0.5
    assert m["recall_listed_holder"] == 0.5
    assert m["recall_all"] == pytest.approx(1 / 3)
    assert m["reversed_direction"] == 1
    assert m["precision_listed_holder"] == 1.0  # 비상장사(다화학)가 출자한 엣지는 빼고 센다
    assert m["ratio_within_0.1pp"] == 1.0


def test_wrong_edges_are_sorted_by_cause():
    def e(h, c, r):
        return {"holder": h, "company": c, "ratio": r, "group": "가"}

    truth = [[e("가", "나", 60.0), e("가", "다", 20.0)], [e("나", "다", 30.0)]]
    b = [
        e("가", "나", 1.0),  # 쌍이 맞으면 지분율이 달라도 틀린 엣지로 세지 않는다
        e("다", "나", 30.0),  # 나 → 다 의 반대
        e("가", "라", 20.05),  # 가 → 다 의 지분율
        e("나", "라", 60.0),  # 가 의 지분율이지 나 의 지분율이 아니다
        e("나", "마", 100.0),
    ]
    assert wrong_edges(b, truth) == {
        "wrong": 4, "reversed": 1, "full": 1, "other_company": 1, "rest": 1, "by_chance": 1.0,
    }  # fmt: skip


def test_ftc_parse_response_items_and_gateway_error():
    ok = """<response><header><resultCode>00</resultCode><resultMsg>OK</resultMsg></header>
    <body><items><item><entrprsNm>A(주)</entrprsNm><nrmltyQotaRate>12.5</nrmltyQotaRate></item>
    <item><entrprsNm>B(주)</entrprsNm><nrmltyQotaRate>1</nrmltyQotaRate></item></items>
    <totalCount>2</totalCount></body></response>""".encode()
    rows, total = parse_response(ok, "stockholderCompSttus")
    assert total == 2 and rows[0] == {"entrprsNm": "A(주)", "nrmltyQotaRate": "12.5"}
    err = b"""<OpenAPI_ServiceResponse><cmmMsgHeader><errMsg>SERVICE_KEY_IS_NOT_REGISTERED_ERROR</errMsg>
    <returnReasonCode>30</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>"""
    with pytest.raises(FtcError) as e:
        parse_response(err, "x")
    assert e.value.code == "30"
