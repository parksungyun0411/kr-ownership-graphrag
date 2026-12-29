"""질문 생성기: 정답 호출을 그래프에서 다시 실행하면 정답과 같아야 한다."""

import random

from ownership_graph import answers as A
from ownership_graph.evaluate import is_correct
from ownership_graph.names import normalize
from ownership_graph.questions import PLAN, QuestionBuilder, fix_josa, question_key


def synthetic(seed=1):
    rng = random.Random(seed)
    edges, groups, listed = [], {}, set()
    for gi, gname in enumerate(["갑", "을", "병"]):
        names = [f"{gname}회사{i:02d}" for i in range(14)]
        for n in names:
            groups[normalize(n)] = gname
        listed |= {normalize(n) for n in names[:6]}
        for i, h in enumerate(names[:6]):
            for c in rng.sample(names[i + 1 :], k=min(4, len(names) - i - 1)):
                edges.append(
                    {
                        "holder": h,
                        "company": c,
                        "ratio": round(rng.uniform(1, 60), 2),
                        "group": gname,
                    }
                )
        if gi == 0:  # 고리 하나
            edges.append({"holder": names[5], "company": names[0], "ratio": 3.0, "group": gname})
    return A.build_graph(edges), listed, groups


def test_gold_reproduces_from_call():
    g, listed, groups = synthetic()
    qs = QuestionBuilder(g, listed, groups, seed=0).build()
    assert qs, "문항이 하나도 안 나옴"
    assert all(q["type"] == PLAN[q["kind"]][0] for q in qs)
    for q in qs:
        got = A.execute_call(g, q["call"], groups, listed)
        assert is_correct(q, got), (q["qid"], q["kind"], q["gold"], got)


def test_evidence_edges_have_listed_holders():
    g, listed, groups = synthetic()
    for q in QuestionBuilder(g, listed, groups, seed=0).build():
        if q["kind"] in ("direct_stake", "effective_stake", "stake_via", "path_count"):
            for path in q["evidence"]:
                assert all(h in listed for h in path[:-1])


def test_used_questions_come_back_only_when_candidates_run_out():
    g, listed, groups = synthetic()
    first = QuestionBuilder(g, listed, groups, seed=0).build()
    second = QuestionBuilder(g, listed, groups, seed=1, used=first).build()
    used = {question_key(q) for q in first}
    again = [q["kind"] for q in second if question_key(q) in used]
    assert len(first) == len(second)
    # 직접 지분은 후보가 넉넉하고, 순환출자는 집단이 셋뿐이라 셋 다 다시 나온다
    assert "direct_stake" not in again and again.count("cycle_count") == 3


def test_only_askable_companies_appear_in_questions():
    g, listed, groups = synthetic()
    hidden = {normalize("갑회사00"), normalize("을회사07")}
    askable = set(g.nodes) - hidden
    for q in QuestionBuilder(g, listed, groups, seed=0, askable=askable).build():
        assert not {normalize(e) for e in q["entities"]} & hidden


def test_fix_josa():
    assert fix_josa("현대모비스은(는) 기아을(를)") == "현대모비스는 기아를"
    assert fix_josa("삼성물산이(가)") == "삼성물산이"
