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
    sub.add_parser("collect-disclosure", help="집단별 기업집단현황공시 연 1회분 (DART)")
    sub.add_parser("collect-ftc", help="지정 집단·소속회사·주주현황 (공정위 API)")
    b = sub.add_parser("build", help="그래프 A, 청크, 질문(최종·개발용), 출처 대조")
    b.add_argument("--source", default="disclosure", choices=["disclosure", "ftc"])
    b.add_argument("--seed", type=int, default=42)
    k = sub.add_parser("kaggle-inputs", help="Kaggle 비공개 데이터셋 폴더")
    k.add_argument("--dest", default="kaggle/upload/kog-inputs")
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

    if a.cmd in ("collect-dart", "collect-disclosure"):
        from ownership_graph.collect import DartCollector
        from ownership_graph.dart import DartClient

        col = DartCollector(s, DartClient(s, _ledger(s)), aliases)
        collect = col.collect_group if a.cmd == "collect-dart" else col.collect_disclosure
        for g in groups:
            print(json.dumps(collect(g), ensure_ascii=False))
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
        from ownership_graph.questions import question_key

        doc = P.build_graph_a(s, names, source=a.source)
        P._write(s.processed_dir / "graph_a.json", doc)
        stats = P.graph_stats(doc)
        P._write(P.RESULTS / "graph_stats.json", stats)
        print(json.dumps(stats, ensure_ascii=False, indent=1))
        print(json.dumps(P.make_corpus(s), ensure_ascii=False))
        dev = P.build_graph_a(s, names, source="dart")
        dev_qs = P.build_questions(dev)
        P._write(s.processed_dir / "dev" / "graph_a.json", dev)
        P._write(s.processed_dir / "dev" / "questions.json", dev_qs)
        qs = P.build_questions(doc, seed=a.seed, used=dev_qs)
        P._write(P.RESULTS / "questions.json", qs)
        reused = {question_key(q) for q in qs} & {question_key(q) for q in dev_qs}
        print(len(qs), P.question_counts(qs), "개발용과 겹침", len(reused))
        if a.source == "disclosure":
            check = P.disclosure_check(P.load_disclosures(s, names), doc)
            P._write(P.RESULTS / "disclosure_check.json", check)
        cc = P.crosscheck(s, doc)
        P._write(P.RESULTS / "crosscheck.json", cc)
        print("crosscheck", cc["summary"])
    elif a.cmd == "kaggle-inputs":
        from ownership_graph.pipeline import kaggle_inputs

        print("\n".join(kaggle_inputs(s, Path(a.dest))))
    elif a.cmd == "report":
        from ownership_graph.report import render, score

        print(render(score(s, a.out, a.extract, a.inputs)))
    elif a.cmd == "calls":
        print(json.dumps(_ledger(s).summary().get(kst_today(), {}), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
