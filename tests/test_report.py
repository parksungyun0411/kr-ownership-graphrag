"""Kaggle 출력 채점: 최종 비교 그래프면 results/, 개발용 DART 그래프면 results/dev/ 에 쓰는지."""

import json

import pytest

from ownership_graph.config import Settings
from ownership_graph.report import render, score

NAMES = [("가홀딩스", True), ("나전자", True), ("다화학", False)]


def _dump(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def _lines(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


@pytest.fixture
def world(tmp_path, monkeypatch):
    """회사 3곳, 질문 1건. DART 는 가→나 60, 나→다 20, 최종 그래프는 나→다를 25 로 둔다."""
    monkeypatch.chdir(tmp_path)
    dart = tmp_path / "data" / "raw" / "dart"
    aff = [{"name": n, "listed": li, "jurir": f"{i:013d}"} for i, (n, li) in enumerate(NAMES)]
    _dump(dart / "affiliates_가.json", {"summary": {"group": "가"}, "affiliates": aff})
    _dump(dart / "reports.json", {"1": {"corp_name": "가홀딩스"}, "2": {"corp_name": "나전자"}})
    _dump(dart / "invest" / "1.json", [{"inv_prm": "나전자㈜", "trmend_blce_qota_rt": "60.0"}])
    _dump(dart / "invest" / "2.json", [{"inv_prm": "다화학", "trmend_blce_qota_rt": "20.0"}])
    _dump(tmp_path / "results" / "corpus_stats.json", {"chunks": 1})

    call = {"function": "direct_stake", "args": {"holder": "나전자", "company": "다화학"}}
    question = {
        "qid": "q01", "type": "single", "kind": "direct_stake", "group": "가", "call": call,
        "answer_type": "number", "gold": 25.0, "template_question": "나전자는 다화학 지분을 몇 % ...?",
    }  # fmt: skip
    edges = [
        {"holder": "가홀딩스", "company": "나전자", "ratio": 60.0, "group": "가"},
        {"holder": "나전자", "company": "다화학", "ratio": 25.0, "group": "가"},
    ]
    nodes = [{"name": n, "group": "가", "listed": li} for n, li in NAMES]
    for source, folder in (("disclosure", "in_final"), ("dart", "in_dart")):
        _dump(
            tmp_path / folder / "graph_a.json", {"source": source, "nodes": nodes, "edges": edges}
        )
        _dump(tmp_path / folder / "questions.json", [question])

    extracted = [{"holder": "나전자", "company": "다화학", "ratio": 20.0}]
    _lines(tmp_path / "k1" / "extract_0.jsonl", [{"id": "c1", "edges": extracted}])
    _lines(tmp_path / "k2" / "route.jsonl", [{"id": "q01", "call": call}])
    _lines(
        tmp_path / "k2" / "rag.jsonl",
        [{"id": "q01", "answer": None, "retrieved": ["c1"], "finish": "length"}],
    )
    _lines(tmp_path / "k2" / "cypher.jsonl", [{"id": "q01", "cypher": "...", "rows": [[25.0]]}])
    return tmp_path


def test_final_result_goes_to_results_with_crosscheck(world):
    m = score(Settings(), world / "k2", world / "k1", world / "in_final")
    assert m["crosscheck_summary"] == {"match": 1, "ratio_diff": 1}
    assert m["unparsed"] == {"route": 0, "rag": 1}
    acc = m["summary"]["accuracy"]["all"]
    assert [acc[k]["acc"] for k in "ABCD"] == [1.0, 0.0, 0.0, 1.0]
    text = render(m)
    assert "두 출처의 지분율 대조(기업집단현황공시 vs" in text and "개발용" not in text
    assert m["same_gold_in_dart"]["all"]["n"] == 0  # DART 로는 20 이라 정답 25 와 다르다
    assert (world / "reports" / "RESULTS.md").exists()
    assert not (world / "results" / "dev").exists()


def test_cut_work_and_first_run_are_reported(world):
    row = {"answer_type": "number", "gold": 25.0, "answer": "25.0"}
    first = world / "results" / "first_run" / "rag.jsonl"
    _lines(first, [row, {**row, "answer": "fmt"}])
    m = score(Settings(), world / "k2", world / "k1", world / "in_final")
    assert (m["rag_work_cut"], m["rag_work_cut_correct"]) == (1, 0)
    assert m["rag_first_run"] == {"n": 2, "correct": 1, "malformed": 1}
    assert "첫 실행은 1/2(50.0%)" in render(m)
    saved = json.loads((world / "results" / "per_question.jsonl").read_text())
    assert saved["rag_finish"] == "length"


def test_dart_result_is_kept_apart_as_dev(world):
    m = score(Settings(), world / "k2", world / "k1", world / "in_dart")
    assert m["crosscheck_summary"] is None
    text = render(m)
    assert text.startswith("# 개발용 점검 결과") and "두 출처의 지분율 대조" not in text
    assert (world / "results" / "dev" / "per_question.jsonl").exists()
    assert not (world / "results" / "per_question.jsonl").exists()


def test_missing_extraction_is_an_error_not_an_empty_graph(world):
    with pytest.raises(FileNotFoundError):
        score(Settings(), world / "k2", None, world / "in_final")
