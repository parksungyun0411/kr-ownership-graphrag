"""ownership 명령. Makefile 이 이 명령들을 순서대로 부른다."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from ownership_graph.config import Settings
from ownership_graph.ledger import CallLedger, kst_today

CONFIG = Path("configs/groups.toml")


def _ledger(s: Settings) -> CallLedger:
    return CallLedger(
        s.state_dir / "calls.json", {"dart": s.dart_daily_budget, "ftc": s.ftc_daily_budget}
    )


def _groups() -> tuple[list[dict], dict]:
    from ownership_graph.collect import load_config

    cfg = load_config(CONFIG)
    return cfg["group"], cfg.get("aliases", {})


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="ownership")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("collect-dart", help="집단별 상장 계열사 사업보고서·타법인 출자현황 (DART)")
    sub.add_parser("collect-ftc", help="지정 집단·소속회사·주주현황 (공정위)")
    b = sub.add_parser("build", help="그래프 A, 청크, 질문, 교차 검증")
    b.add_argument("--source", default="ftc", choices=["ftc", "dart"])
    b.add_argument("--seed", type=int, default=42)
    k = sub.add_parser("kaggle-inputs", help="Kaggle 비공개 데이터셋 폴더")
    k.add_argument("--dest", default="kaggle/upload/kog-inputs")
    k.add_argument("--no-questions", action="store_true")
    r = sub.add_parser("report", help="Kaggle 출력 채점 → results/, reports/")
    r.add_argument(
        "--out", type=Path, required=True, help="질의 단계 출력 폴더(steps.log 가 있는 곳)"
    )
    r.add_argument("--extract", type=Path, help="B 추출 출력 폴더(--out 과 다른 커널일 때)")
    r.add_argument("--inputs", type=Path, help="커널에 준 입력 폴더(questions.json, graph_a.json)")
    sub.add_parser("calls", help="오늘(KST) 호출 수")
    a = ap.parse_args(argv)
    s = Settings()
    groups, aliases = _groups()
    names = [g["name"] for g in groups]

    if a.cmd == "collect-dart":
        from ownership_graph.collect import DartCollector
        from ownership_graph.dart import DartClient

        col = DartCollector(s, DartClient(s, _ledger(s)), aliases)
        for g in groups:
            print(json.dumps(col.collect_group(g), ensure_ascii=False))
    elif a.cmd == "collect-ftc":
        from ownership_graph.ftc import FtcClient
        from ownership_graph.pipeline import collect_ftc

        print(
            json.dumps(
                collect_ftc(s, FtcClient(s, _ledger(s)), names), ensure_ascii=False, indent=1
            )
        )
    elif a.cmd == "build":
        from ownership_graph import pipeline as P

        doc = P.build_graph_a(s, names, source=a.source)
        stats = P.graph_stats(doc)
        P._write(P.RESULTS / "graph_stats.json", stats)
        print(json.dumps(stats, ensure_ascii=False, indent=1))
        print(json.dumps(P.make_corpus(s), ensure_ascii=False))
        qs = P.make_questions(doc, seed=a.seed)
        print(len(qs), P.question_counts(qs))
        cc = P.crosscheck(s, doc)
        P._write(P.RESULTS / "crosscheck.json", cc)
        print("crosscheck", cc["summary"])
    elif a.cmd == "kaggle-inputs":
        from ownership_graph.pipeline import kaggle_inputs

        print("\n".join(kaggle_inputs(s, Path(a.dest), with_questions=not a.no_questions)))
    elif a.cmd == "report":
        from ownership_graph.report import render, score

        print(render(score(s, a.out, a.extract, a.inputs)))
    elif a.cmd == "calls":
        print(json.dumps(_ledger(s).summary().get(kst_today(), {}), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
