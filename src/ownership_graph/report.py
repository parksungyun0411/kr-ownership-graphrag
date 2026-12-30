"""Kaggle 출력 → 질문별 채점(per_question.jsonl) → 지표(metrics.json) → 보고서.

그래프 A 의 출처에 따라 쓰는 곳이 다르다. 최종 비교(disclosure, ftc)는 results/ 와 reports/RESULTS.md,
개발용 DART 그래프(dart)는 results/dev/ 와 reports/RESULTS_DEV.md. 두 결과가 섞이지 않게 하려는 것이다.
"""

from __future__ import annotations

import json
from pathlib import Path

from ownership_graph import answers as A
from ownership_graph.config import Settings
from ownership_graph.evaluate import (
    METHODS,
    TYPES,
    call_matches,
    is_correct,
    is_malformed,
    summarize,
)
from ownership_graph.extracted import build_edges, edge_metrics, load_extractions, wrong_edges
from ownership_graph.pipeline import RESULTS, crosscheck, graph_stats, load_graph
from ownership_graph.sources import dart_edges, load_affiliates

SOURCE_KO = {"disclosure": "기업집단현황공시", "ftc": "공정위 주주현황"}
TYPE_KO = {"single": "단일 홉", "multi": "다중 홉", "aggregate": "집계", "all": "전체"}


def _jsonl(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    return {r["id"]: r for r in rows}


def _cypher_answer(row: dict | None):
    if not row or not row.get("rows"):
        return None
    first = row["rows"][0]
    return first[0] if isinstance(first, list) and first else first


def _stage_stats(out_dir: Path, extract_dir: Path) -> dict:
    """추출 커널에서는 추출 단계만 센다. 그 커널이 함께 돌린 질의 단계는 이번 답과 관계없다."""
    merged: dict[str, dict] = {}
    for path in sorted(p for d in {out_dir, extract_dir} for p in d.glob("stage_stats_*.json")):
        for stage, v in json.loads(path.read_text()).items():
            key = "extract" if stage.startswith("extract_") else stage
            if key != "extract" and path.parent != out_dir:
                continue
            m = merged.setdefault(
                key, {"sec": 0.0, "items": 0, "prompt_tokens": 0, "completion_tokens": 0}
            )
            for k in m:
                m[k] += v[k]
    return merged


def _first_run(path: Path) -> dict | None:
    """RAG 답 형식을 고치기 전 첫 실행(커밋해 둔 답). 파일이 없으면 None."""
    if not path.exists():
        return None
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    return {
        "n": len(rows),
        "correct": sum(is_correct(r, r["answer"]) for r in rows),
        "malformed": sum(is_malformed(r["answer"]) for r in rows),
    }


def score(
    s: Settings, out_dir: Path, extract_dir: Path | None = None, inputs: Path | None = None
) -> dict:
    """out_dir: 질의 단계 출력. extract_dir: B 추출 출력(다른 커널에서 돌았을 때). inputs: 커널에 준 입력 폴더
    (questions.json, graph_a.json). 주지 않으면 지금 로컬에 만들어 둔 것을 쓴다."""
    extract_dir = extract_dir or out_dir
    a_path = (inputs or RESULTS) / "graph_a.json"
    a_doc = json.loads(a_path.read_text(encoding="utf-8"))
    dev = a_doc["source"] == "dart"
    results = RESULTS / "dev" if dev else RESULTS
    results.mkdir(parents=True, exist_ok=True)
    g_a, group_a, listed_a = load_graph(a_doc)
    text_aff = load_affiliates(s.raw_dir)
    extractions = load_extractions(extract_dir)
    if not extractions:
        raise FileNotFoundError(f"{extract_dir} 에 extract_*.jsonl 이 없습니다 (--extract 로 지정)")
    b_edges, b_stats = build_edges(extractions, text_aff)
    g_b = A.build_graph(b_edges)
    group_b = {k: v["group"] for k, v in text_aff.items()}
    listed_b = {k for k, v in text_aff.items() if v["listed"]}

    q_path = (inputs or RESULTS) / "questions.json"
    questions = json.loads(q_path.read_text(encoding="utf-8"))
    d_edges = dart_edges(s.raw_dir, text_aff)
    g_d = A.build_graph(d_edges)
    phrased, route = _jsonl(out_dir / "phrased.jsonl"), _jsonl(out_dir / "route.jsonl")
    rag, cyp = _jsonl(out_dir / "rag.jsonl"), _jsonl(out_dir / "cypher.jsonl")
    rows = []
    for q in questions:
        qid = q["qid"]
        call = (route.get(qid) or {}).get("call")
        preds = {
            "A": A.execute_call(g_a, call, group_a, listed_a),
            "B": A.execute_call(g_b, call, group_b, listed_b),
            "C": (rag.get(qid) or {}).get("answer"),
            "D": _cypher_answer(cyp.get(qid)),
        }
        rows.append(
            {
                "qid": qid,
                "type": q["type"],
                "kind": q["kind"],
                "group": q["group"],
                "question": (phrased.get(qid) or {}).get("question", q["template_question"]),
                "phrased_ok": (phrased.get(qid) or {}).get("phrased_ok"),
                "gold": q["gold"],
                "pred": {m: (round(v, 4) if isinstance(v, float) else v) for m, v in preds.items()},
                "correct": {m: is_correct(q, v) for m, v in preds.items()},
                "route_call": call,
                "route_ok": call_matches(q["call"], call),
                # 라우터 오류를 뺀 B: 정답 호출을 그래프 B 에서 실행한 값이 맞는지
                "b_with_gold_call": is_correct(
                    q, A.execute_call(g_b, q["call"], group_b, listed_b)
                ),
                "cypher": (cyp.get(qid) or {}).get("cypher_repaired")
                or (cyp.get(qid) or {}).get("cypher"),
                "cypher_error": (cyp.get(qid) or {}).get("error_after_repair")
                if (cyp.get(qid) or {}).get("repaired")
                else (cyp.get(qid) or {}).get("error"),
                "rag_retrieved": (rag.get(qid) or {}).get("retrieved"),
                # "length" 면 풀이가 출력 한도에서 끊긴 채 답한 문항
                "rag_finish": (rag.get(qid) or {}).get("finish"),
            }
        )
        if not dev:  # 본문과 같은 시점(전년 말)의 DART 타법인 출자현황으로 계산해도 정답이 같은지
            same = is_correct(q, A.execute_call(g_d, q["call"], group_b, listed_b))
            rows[-1]["same_gold_in_dart"] = same
    with (results / "per_question.jsonl").open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    (results / "graph_b_edges.json").write_text(
        json.dumps(b_edges, ensure_ascii=False, indent=1), encoding="utf-8"
    )

    cc = None
    if not dev:  # DART 그래프를 DART 와 대조하는 것은 의미가 없다
        cc = crosscheck(s, a_doc)
        (results / "crosscheck.json").write_text(
            json.dumps(cc, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    metrics = {
        "summary": summarize(rows),
        "same_gold_in_dart": None
        if dev
        else summarize([r for r in rows if r["same_gold_in_dart"]])["accuracy"],
        "route_accuracy": sum(r["route_ok"] for r in rows) / len(rows),
        "b_with_gold_call": sum(r["b_with_gold_call"] for r in rows),
        "phrased_ok": sum(bool(r["phrased_ok"]) for r in rows),
        # 출력 한도에 걸려 JSON 이 닫히지 않은 문항. 답이 없으므로 오답으로 센다
        "unparsed": {
            "route": sum(1 for r in route.values() if r["call"] is None),
            "rag": sum(1 for r in rag.values() if r["answer"] is None),
        },
        # 풀이가 한도에서 끊긴 채로 답을 물은 문항. 답은 있으므로 그대로 채점한다
        "rag_work_cut": sum(r["rag_finish"] == "length" for r in rows),
        "rag_work_cut_correct": sum(
            r["rag_finish"] == "length" and r["correct"]["C"] for r in rows
        ),
        "rag_malformed": sum(is_malformed(r["pred"]["C"]) for r in rows),
        "rag_first_run": _first_run(results / "first_run" / "rag.jsonl"),
        "cypher": {
            "first_try_error": sum(1 for q in cyp.values() if q.get("error")),
            "error_after_repair": sum(
                1 for q in cyp.values() if q.get("repaired") and q.get("error_after_repair")
            ),
        },
        "b_extraction": b_stats,
        "b_edges_vs_a": edge_metrics(b_edges, a_doc, listed_a),
        # 같은 사업보고서에서 나온 DART 타법인 출자현황과 비교: 출처 차이 없이 추출 자체의 충실도
        "b_edges_vs_dart": edge_metrics(b_edges, {"edges": d_edges}, listed_b),
        "b_wrong_edges": None if dev else wrong_edges(b_edges, [a_doc["edges"], d_edges]),
        "b_edges_vs_dart_by_group": {
            grp: edge_metrics(
                [e for e in b_edges if e["group"] == grp],
                {"edges": [e for e in d_edges if e["group"] == grp]},
                listed_b,
            )
            for grp in sorted({e["group"] for e in d_edges})
        },
        "stage_stats": _stage_stats(out_dir, extract_dir),
        "crosscheck_summary": cc and cc["summary"],
        "graph_a": graph_stats(a_doc),
        "corpus": json.loads((RESULTS / "corpus_stats.json").read_text()),
        "n_questions": len(rows),
        "by_kind": _by_kind(rows),
    }
    (results / "metrics.json").write_text(
        json.dumps(metrics, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return metrics


def _by_kind(rows: list[dict]) -> dict:
    out: dict[str, dict] = {}
    for r in rows:
        k = out.setdefault(r["kind"], {"n": 0, **{m: 0 for m in METHODS}})
        k["n"] += 1
        for m in METHODS:
            k[m] += int(r["correct"][m])
    return out


def _pct(x) -> str:
    return "" if x is None else f"{x * 100:.1f}"


DEV_NOTE = """이 표는 최종 결과가 아니다. 정답을 기업집단현황공시가 아니라 DART 타법인 출자현황(상장사가 출자회사인 엣지)으로
만든 개발용 질문으로 파이프라인을 끝까지 돌려 본 점검 기록이다. 정답과 본문(B·C 입력)이 같은 사업보고서에서 나오고,
A·D 는 정답을 만든 그래프를 그대로 조회한다. 그래서 A 의 오답은 모두 라우터가 함수나 인자를 잘못 낸 것이다."""


def render(metrics: dict, reports: Path = Path("reports")) -> str:
    dev = metrics["graph_a"]["source"] == "dart"
    path = reports / ("RESULTS_DEV.md" if dev else "RESULTS.md")
    acc = metrics["summary"]["accuracy"]
    a_ko = SOURCE_KO.get(metrics["graph_a"]["source"])
    lines = [
        "# 개발용 점검 결과" if dev else "# 결과",
        "",
        f"`make report{'-dev' if dev else ''}` 가 `results/{'dev/' if dev else ''}metrics.json` 에서 만든다. 손으로 고치지 않는다.",
        "",
        *([DEV_NOTE, ""] if dev else []),
        f"질문 {metrics['n_questions']}문항. 정확도(%)와 부트스트랩 95% 구간(질문 재표집 10,000회).",
        "",
        "| 유형 | n | A 그래프 검색 | B LLM 추출 그래프 | C vanilla RAG | D Text2Cypher |",
        "|---|---:|---|---|---|---|",
    ]
    for t in (*TYPES, "all"):
        cells = []
        for m in METHODS:
            v = acc[t][m]
            lo, hi = v["ci95"]
            cells.append(f"{_pct(v['acc'])} [{_pct(lo)}, {_pct(hi)}]")
        lines.append(f"| {TYPE_KO[t]} | {acc[t]['n']} | " + " | ".join(cells) + " |")
    first = metrics["rag_first_run"]
    if first:
        lines += [
            "",
            f"C 는 답 형식을 고치고 다시 잰 값이다. 고치기 전 첫 실행은 {first['correct']}/{first['n']}"
            f"({_pct(first['correct'] / first['n'])}%)였고, 답이 요청한 형식(숫자, 회사 이름, '모름')이 아닌 문항이 "
            f"{first['malformed']}개였다(다시 잰 뒤 {metrics['rag_malformed']}개). "
            f"첫 실행의 답은 `results/{'dev/' if dev else ''}first_run/rag.jsonl` 에 있다.",
        ]
    lines += ["", "방식 간 차이(행 − 열, %p)와 95% 구간. 구간이 0을 포함하면 '구분 안 됨'.", ""]
    lines += ["| 유형 | 비교 | 차이 | 95% 구간 | 판정 |", "|---|---|---:|---|---|"]
    for t in (*TYPES, "all"):
        for pair, v in metrics["summary"]["paired_diff"][t].items():
            lo, hi = v["ci95"]
            verdict = "구분됨" if v["distinguishable"] else "구분 안 됨"
            lines.append(
                f"| {TYPE_KO[t]} | {pair} | {_pct(v['diff'])} | [{_pct(lo)}, {_pct(hi)}] | {verdict} |"
            )
    if not dev:
        same = metrics["same_gold_in_dart"]
        cells = [
            f"{_pct(same['all'][m]['acc'])} [{', '.join(_pct(x) for x in same['all'][m]['ci95'])}]"
            for m in METHODS
        ]
        lines += [
            "",
            f"정답 그래프는 {a_ko} {metrics['graph_a']['present_ym']} 기준이고 본문은 전년 말 기준 사업보고서다.",
            "같은 질문을 전년 말 기준 DART 타법인 출자현황으로 계산해도 정답이 같은 문항만 따로 채점한 값:",
            "",
            "| n | A | B | C | D |",
            "|---:|---|---|---|---|",
            f"| {same['all']['n']} | " + " | ".join(cells) + " |",
        ]
    lines += [
        "",
        "질문 유형별 정답 수",
        "",
        "| 유형 | n | A | B | C | D |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for kind, v in metrics["by_kind"].items():
        lines.append(f"| {kind} | {v['n']} | {v['A']} | {v['B']} | {v['C']} | {v['D']} |")
    lines += ["", "## B: LLM 추출 그래프의 엣지"]
    if not dev:
        be = metrics["b_edges_vs_a"]
        lines += [
            "",
            "| 지표 | 값 |",
            "|---|---:|",
            f"| B 엣지 수(계열회사 쌍만) | {be['b_edges']} |",
            f"| A 엣지 수 / 출자회사가 상장사인 A 엣지 | {be['a_edges']} / {be['a_edges_listed_holder']} |",
            f"| 정밀도(방향 포함 쌍 일치) | {_pct(be['precision'])} |",
            f"| 재현율(출자회사 상장사 A 엣지 기준) | {_pct(be['recall_listed_holder'])} |",
            f"| 재현율(A 전체 기준) | {_pct(be['recall_all'])} |",
            f"| 정밀도(지분율 ±0.1%p까지 일치) | {_pct(be['precision_ratio_0.1pp'])} |",
            f"| 재현율(지분율 ±0.1%p까지, 상장사 기준) | {_pct(be['recall_listed_holder_ratio_0.1pp'])} |",
            f"| 방향을 거꾸로 뽑은 엣지 | {be['reversed_direction']} |",
            f"| 맞힌 엣지의 지분율 차이 중앙값(%p) | {be['ratio_median_abs_diff']} |",
        ]
        w = metrics["b_wrong_edges"]
        lines += [
            "",
            f"{a_ko}와 DART 타법인 출자현황 어디에도 없는 B 엣지 {w['wrong']}개를 나누면",
            "",
            "| 종류 | 엣지 |",
            "|---|---:|",
            f"| 같은 출자회사가 다른 회사에 가진 지분율과 ±0.1%p 안에서 같음(우연이면 {w['by_chance']:.0f}개) | {w['other_company']} |",
            f"| 방향이 거꾸로 | {w['reversed']} |",
            f"| 지분율이 100%라 위 구분을 할 수 없음 | {w['full']} |",
            f"| 나머지 | {w['rest']} |",
        ]
    bd = metrics["b_edges_vs_dart"]
    lines += [
        "",
        "같은 사업보고서의 DART 타법인 출자현황(구조화 API)과 비교하면 출처 차이 없이 추출 자체를 본다.",
        "DART 쪽은 상장사가 출자회사인 엣지만 있으므로 재현율은 그 범위 기준이다.",
        "",
        "| 지표 | 값 |",
        "|---|---:|",
        f"| B 엣지 수(계열회사 쌍만) | {bd['b_edges']} |",
        f"| DART 엣지 수 | {bd['a_edges']} |",
        f"| 재현율(쌍 일치) | {_pct(bd['recall_all'])} |",
        f"| 재현율(지분율 ±0.1%p까지) | {_pct(bd['recall_listed_holder_ratio_0.1pp'])} |",
        f"| B 엣지 중 출자회사가 상장사인 것 | {bd['b_edges_listed_holder']} |",
        f"| 정밀도(출자회사가 상장사인 B 엣지 중 DART 에도 있는 비율) | {_pct(bd['precision_listed_holder'])} |",
        f"| 방향을 거꾸로 뽑은 엣지 | {bd['reversed_direction']} |",
        "",
        "집단별(출자회사가 상장사인 엣지, 쌍 일치 기준)",
        "",
        "| 집단 | DART 엣지 | B 엣지 | 맞은 엣지 | 정밀도 | 재현율 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for grp, v in metrics["b_edges_vs_dart_by_group"].items():
        lines.append(
            f"| {grp} | {v['a_edges']} | {v['b_edges_listed_holder']} | {v['matched']} | {_pct(v['precision_listed_holder'])} | {_pct(v['recall_all'])} |"
        )
    st = metrics["stage_stats"]
    lines += [
        "",
        "## 비용(Kaggle T4, 단계별 벽시계)",
        "",
        "| 단계 | 초 | 항목 | 입력 토큰 | 출력 토큰 |",
        "|---|---:|---:|---:|---:|",
    ]
    for k, v in st.items():
        lines.append(
            f"| {k} | {v['sec']:.0f} | {v['items']} | {v['prompt_tokens']} | {v['completion_tokens']} |"
        )
    cc = metrics["crosscheck_summary"]
    if cc:
        lines += [
            "",
            f"## 두 출처의 지분율 대조({a_ko} vs DART 타법인 출자현황)",
            "",
            "출자회사가 상장사인 계열회사 간 엣지만 비교. 차이 0.1%p 초과를 불일치로 셈.",
            "",
            "| 상태 | 건수 |",
            "|---|---:|",
        ]
        ko = {
            "match": "일치",
            "ratio_diff": "지분율 불일치",
            "a_only": f"{a_ko}에만 있음",
            "dart_only": "DART에만 있음",
        }
        for k in ("match", "ratio_diff", "a_only", "dart_only"):
            lines.append(f"| {ko[k]} | {cc.get(k, 0)} |")
    lines += [
        "",
        "## 진단",
        "",
        f"- 출력 한도에서 끊겨 답이 없는 문항(오답 처리): 라우터 {metrics['unparsed']['route']}, RAG {metrics['unparsed']['rag']}",
        f"- RAG 풀이가 한도(1,200토큰)에서 끊긴 채 답한 문항: {metrics['rag_work_cut']} (정답 {metrics['rag_work_cut_correct']})",
        f"- 라우터(A·B 공통) 함수·인자 일치: {_pct(metrics['route_accuracy'])}%",
        f"- 라우터가 모두 맞았다고 치고 정답 호출을 그래프 B 에서 실행하면 {metrics['b_with_gold_call']}/{metrics['n_questions']} 정답",
        f"- 질문 문장 다듬기에서 회사 이름이 그대로 남은 문항: {metrics['phrased_ok']}/{metrics['n_questions']} (나머지는 템플릿 문장 사용)",
        f"- Cypher 첫 시도 실행 오류 {metrics['cypher']['first_try_error']}건, 한 번 고친 뒤에도 오류 {metrics['cypher']['error_after_repair']}건",
        "",
    ]
    text = "\n".join(lines)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return text
