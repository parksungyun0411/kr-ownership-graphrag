"""Kaggle 출력 → 질문별 채점(results/per_question.jsonl) → 지표(results/metrics.json) → reports/RESULTS.md."""

from __future__ import annotations

import json
from pathlib import Path

from ownership_graph import answers as A
from ownership_graph.config import Settings
from ownership_graph.evaluate import METHODS, TYPES, call_matches, is_correct, summarize
from ownership_graph.extracted import build_edges, edge_metrics, load_extractions
from ownership_graph.pipeline import RESULTS, crosscheck, graph_stats, load_graph
from ownership_graph.sources import dart_edges, load_affiliates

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


def _stage_stats(out_dir: Path) -> dict:
    merged: dict[str, dict] = {}
    for path in sorted(out_dir.glob("stage_stats_*.json")):
        for stage, v in json.loads(path.read_text()).items():
            key = "extract" if stage.startswith("extract_") else stage
            m = merged.setdefault(
                key, {"sec": 0.0, "items": 0, "prompt_tokens": 0, "completion_tokens": 0}
            )
            for k in m:
                m[k] += v[k]
    return merged


def score(s: Settings, out_dir: Path) -> dict:
    a_doc = json.loads((s.processed_dir / "graph_a.json").read_text(encoding="utf-8"))
    g_a, group_a, listed_a = load_graph(a_doc)
    text_aff = load_affiliates(s.raw_dir)
    b_edges, b_stats = build_edges(load_extractions(out_dir), text_aff)
    g_b = A.build_graph(b_edges)
    group_b = {k: v["group"] for k, v in text_aff.items()}
    listed_b = {k for k, v in text_aff.items() if v["listed"]}

    questions = json.loads((RESULTS / "questions.json").read_text(encoding="utf-8"))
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
                "cypher": (cyp.get(qid) or {}).get("cypher_repaired")
                or (cyp.get(qid) or {}).get("cypher"),
                "cypher_error": (cyp.get(qid) or {}).get("error_after_repair")
                if (cyp.get(qid) or {}).get("repaired")
                else (cyp.get(qid) or {}).get("error"),
                "rag_retrieved": (rag.get(qid) or {}).get("retrieved"),
            }
        )
    with (RESULTS / "per_question.jsonl").open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    (RESULTS / "graph_b_edges.json").write_text(
        json.dumps(b_edges, ensure_ascii=False, indent=1), encoding="utf-8"
    )

    cc = crosscheck(s, a_doc)
    (RESULTS / "crosscheck.json").write_text(
        json.dumps(cc, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    metrics = {
        "summary": summarize(rows),
        "route_accuracy": sum(r["route_ok"] for r in rows) / len(rows),
        "phrased_ok": sum(bool(r["phrased_ok"]) for r in rows),
        "cypher": {
            "first_try_error": sum(1 for q in cyp.values() if q.get("error")),
            "error_after_repair": sum(
                1 for q in cyp.values() if q.get("repaired") and q.get("error_after_repair")
            ),
        },
        "b_extraction": b_stats,
        "b_edges_vs_a": edge_metrics(b_edges, a_doc, listed_a),
        # 같은 사업보고서에서 나온 DART 타법인 출자현황과 비교: 출처 차이 없이 추출 자체의 충실도
        "b_edges_vs_dart": edge_metrics(
            b_edges, {"edges": dart_edges(s.raw_dir, text_aff)}, listed_b
        ),
        "stage_stats": _stage_stats(out_dir),
        "crosscheck_summary": cc["summary"],
        "graph_a": graph_stats(a_doc),
        "corpus": json.loads((RESULTS / "corpus_stats.json").read_text()),
        "n_questions": len(rows),
        "by_kind": _by_kind(rows),
    }
    (RESULTS / "metrics.json").write_text(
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


def render(metrics: dict, path: Path = Path("reports/RESULTS.md")) -> str:
    acc = metrics["summary"]["accuracy"]
    lines = [
        "# 결과",
        "",
        "`make report` 가 `results/metrics.json` 에서 만든다. 손으로 고치지 않는다.",
        "",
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
    lines += ["", "방식 간 차이(행 − 열, %p)와 95% 구간. 구간이 0을 포함하면 '구분 안 됨'.", ""]
    lines += ["| 유형 | 비교 | 차이 | 95% 구간 | 판정 |", "|---|---|---:|---|---|"]
    for t in (*TYPES, "all"):
        for pair, v in metrics["summary"]["paired_diff"][t].items():
            lo, hi = v["ci95"]
            verdict = "구분됨" if v["distinguishable"] else "구분 안 됨"
            lines.append(
                f"| {TYPE_KO[t]} | {pair} | {_pct(v['diff'])} | [{_pct(lo)}, {_pct(hi)}] | {verdict} |"
            )
    lines += [
        "",
        "질문 유형별 정답 수",
        "",
        "| 유형 | n | A | B | C | D |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for kind, v in metrics["by_kind"].items():
        lines.append(f"| {kind} | {v['n']} | {v['A']} | {v['B']} | {v['C']} | {v['D']} |")
    be = metrics["b_edges_vs_a"]
    lines += [
        "",
        "## B: LLM 추출 그래프의 엣지",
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
    bd = metrics["b_edges_vs_dart"]
    lines += [
        "",
        "같은 사업보고서의 DART 타법인 출자현황(구조화 API)과 비교하면 출처 차이 없이 추출 자체를 본다.",
        "DART 쪽은 상장사가 출자회사인 엣지만 있으므로 재현율은 그 범위 기준이다.",
        "",
        "| 지표 | 값 |",
        "|---|---:|",
        f"| DART 엣지 수 | {bd['a_edges']} |",
        f"| 재현율(쌍 일치) | {_pct(bd['recall_all'])} |",
        f"| 재현율(지분율 ±0.1%p까지) | {_pct(bd['recall_listed_holder_ratio_0.1pp'])} |",
        f"| B 엣지 중 DART 에도 있는 비율 | {_pct(bd['precision'])} |",
        f"| 방향을 거꾸로 뽑은 엣지 | {bd['reversed_direction']} |",
    ]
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
    lines += [
        "",
        "## 두 출처의 지분율 대조(공정위 주주현황 vs DART 타법인 출자현황)",
        "",
        "출자회사가 상장사인 계열회사 간 엣지만 비교. 차이 0.1%p 초과를 불일치로 셈.",
        "",
        "| 상태 | 건수 |",
        "|---|---:|",
    ]
    ko = {
        "match": "일치",
        "ratio_diff": "지분율 불일치",
        "ftc_only": "공정위에만 있음",
        "dart_only": "DART에만 있음",
    }
    for k in ("match", "ratio_diff", "ftc_only", "dart_only"):
        lines.append(f"| {ko[k]} | {cc.get(k, 0)} |")
    lines += [
        "",
        "## 진단",
        "",
        f"- 라우터(A·B 공통) 함수·인자 일치: {_pct(metrics['route_accuracy'])}%",
        f"- 질문 문장 다듬기에서 회사 이름이 그대로 남은 문항: {metrics['phrased_ok']}/{metrics['n_questions']} (나머지는 템플릿 문장 사용)",
        f"- Cypher 첫 시도 실행 오류 {metrics['cypher']['first_try_error']}건, 한 번 고친 뒤에도 오류 {metrics['cypher']['error_after_repair']}건",
        "",
    ]
    text = "\n".join(lines)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return text
