"""정답 계산기: 손으로 계산한 값과 비교한다."""

import numpy as np
import pytest

from ownership_graph import answers as A

# 가: 지주 → 나(60%), 다(30%) / 나 → 다(20%), 라(50%) / 다 → 라(10%) / 라 → 가(5%) 로 고리 하나
EDGES = [
    {"holder": "가홀딩스(주)", "company": "나전자㈜", "ratio": 60},
    {"holder": "가홀딩스(주)", "company": "다화학(주)", "ratio": 30},
    {"holder": "나전자㈜", "company": "다화학(주)", "ratio": 20},
    {"holder": "나전자㈜", "company": "라물산 주식회사", "ratio": 50},
    {"holder": "다화학(주)", "company": "라물산 주식회사", "ratio": 10},
    {"holder": "라물산 주식회사", "company": "가홀딩스(주)", "ratio": 5},
]


@pytest.fixture
def g():
    return A.build_graph(EDGES)


def test_direct_stake_and_name_variants(g):
    assert A.direct_stake(g, "가홀딩스", "나전자(주)") == 60
    assert A.direct_stake(g, "나전자", "가홀딩스") == 0.0
    assert A.direct_stake(g, "없는회사", "나전자") is None


def test_effective_stake_sums_simple_paths(g):
    # 가→라: 가→나→라 0.6*0.5=0.30, 가→다→라 0.3*0.1=0.03, 가→나→다→라 0.6*0.2*0.1=0.012
    assert A.effective_stake(g, "가홀딩스", "라물산") == pytest.approx(34.2)
    paths = A.ownership_paths(g, "가홀딩스", "라물산")
    assert len(paths) == 3
    assert paths[0] == ["가홀딩스", "나전자", "라물산"]


def test_stake_via_and_broken_path(g):
    assert A.stake_via(g, ["가홀딩스", "나전자", "다화학"]) == pytest.approx(12.0)
    assert A.stake_via(g, ["다화학", "나전자"]) == 0.0


def test_largest_holder_and_chain(g):
    assert A.largest_holder(g, "다화학") == "가홀딩스"
    assert A.largest_holder(g, "라물산") == "나전자"
    # 라 → 나(최대주주) → 가 → 라(이미 지남) 에서 멈춤
    assert A.top_of_chain(g, "라물산") == "가홀딩스"


def test_aggregates(g):
    assert A.total_affiliate_stake(g, "다화학") == 50
    assert A.holdings_count(g, "가홀딩스") == 2
    assert A.most_investing(g, g.nodes, set(g.nodes)) == "가홀딩스"  # 가·나 모두 2곳, 이름순
    assert A.most_investing(g, g.nodes, {"나전자"}) == "나전자"  # 상장사만 후보


def test_cycles_canonical(g):
    cyc = A.cycles(g)
    assert ("가홀딩스", "나전자", "라물산") in cyc
    assert ("가홀딩스", "다화학", "라물산") in cyc
    assert ("가홀딩스", "나전자", "다화학", "라물산") in cyc
    assert len(cyc) == 3


def test_effective_stake_matches_matrix_form_without_cycles():
    acyclic = [e for e in EDGES if e["holder"] != "라물산 주식회사"]
    g = A.build_graph(acyclic)
    keys = list(g.nodes)
    w = np.zeros((len(keys), len(keys)))
    for a, b, r in g.edges(data="ratio"):
        w[keys.index(a), keys.index(b)] = r / 100
    total = np.linalg.inv(np.eye(len(keys)) - w) - np.eye(len(keys))
    i, j = keys.index("가홀딩스"), keys.index("라물산")
    assert A.effective_stake(g, "가홀딩스", "라물산") == pytest.approx(total[i, j] * 100)


def test_duplicate_edges_are_summed():
    g = A.build_graph(
        [
            {"holder": "가(주)", "company": "나(주)", "ratio": 10},
            {"holder": "가 주식회사", "company": "나㈜", "ratio": 2.5},
        ]
    )
    assert A.direct_stake(g, "가", "나") == 12.5


def test_enumeration_cap_returns_none_on_dense_graph():
    # 회사 12곳이 서로 모두 출자한 그래프: 고리·경로가 MAX_ENUM 을 훌쩍 넘는다
    names = [f"회사{i:02d}" for i in range(12)]
    g = A.build_graph(
        {"holder": a, "company": b, "ratio": 1.0} for a in names for b in names if a != b
    )
    group_of = dict.fromkeys(names, "가")
    assert A.ownership_paths(g, names[0], names[1]) is None
    assert A.effective_stake(g, names[0], names[1]) is None
    call = {"function": "cycle_count", "args": {"group": "가"}}
    assert A.execute_call(g, call, group_of, set(names)) is None
