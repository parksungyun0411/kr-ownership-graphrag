"""Kùzu 적재: 프롬프트가 알려 주는 질의 형태로 정답 계산기와 같은 값이 나오는지."""

import pytest
from test_answers import EDGES

from ownership_graph import answers as A

pytest.importorskip("kuzu")
from ownership_graph.cypher import load_kuzu, run  # noqa: E402


@pytest.fixture(scope="module")
def conn(tmp_path_factory):
    g = A.build_graph(EDGES)
    # 아직 없는 하위 폴더를 줘도 만들어서 연다
    _, c = load_kuzu(
        g, {n: "가" for n in g}, {"가홀딩스", "나전자"}, tmp_path_factory.mktemp("k") / "sub"
    )
    return c


def test_direct_stake(conn):
    rows, err = run(
        conn,
        "MATCH (a:Company {name: '가홀딩스'})-[r:OWNS]->(b:Company {name: '나전자'}) RETURN r.ratio",
    )
    assert err is None and rows == [[60.0]]


def test_effective_stake_matches_answers(conn):
    q = (
        "MATCH p = (a:Company {name: '가홀딩스'})-[:OWNS* ACYCLIC 1..8]->(b:Company {name: '라물산'}) "
        "RETURN sum(list_product(list_transform(rels(p), r -> r.ratio / 100.0))) * 100"
    )
    rows, err = run(conn, q)
    assert err is None
    assert rows[0][0] == pytest.approx(
        A.effective_stake(A.build_graph(EDGES), "가홀딩스", "라물산")
    )


def test_offset_is_not_a_write(conn):
    assert run(conn, "WITH 1 AS offset RETURN offset ") == ([[1]], None)


def test_write_blocked_and_syntax_error(conn):
    assert run(conn, "MATCH (a:Company) DELETE a") == (None, "읽기 질의만 허용")
    assert run(conn, "MATCH (a:Company) SET\na.grp = '나'") == (None, "읽기 질의만 허용")
    rows, err = run(conn, "MATCH (x RETURN")
    assert rows is None and err
