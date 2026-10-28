"""청크 분할: 표 머리 행 반복, 임원 겸직 소항목 제거, 중복 제거."""

import json

from ownership_graph.corpus import build_corpus, chunk_section, drop_officer_tables, header_rows

MATRIX = "\n".join(
    ["피출자회사＼출자회사 | 나전자(주) | 다화학(주)"]
    + [f"회사{i:02d}(주) | {i}.0 | " for i in range(60)]
)


def test_header_rows_stop_at_first_numeric_row():
    lines = MATRIX.splitlines()
    assert header_rows(lines) == [lines[0]]


def test_long_table_is_split_with_header_repeated():
    chunks = chunk_section(MATRIX, 400)
    assert len(chunks) > 1
    assert all(c.startswith("피출자회사＼출자회사 | 나전자(주) | 다화학(주)") for c in chunks)
    body = [ln for c in chunks for ln in c.splitlines()[1:]]
    assert len(body) == 60


def test_officer_tables_removed_including_glued_heading():
    text = "\n".join(
        [
            "다. 관련법령 요약 라. 회사와 계열회사간 임원 겸직 현황",
            "",
            "겸직자 | 겸직회사",
            "홍길동 | 가(주)",
            "",
            "2. 타법인출자 현황(요약)",
            "출자목적 | 회사수",
        ]
    )
    out = drop_officer_tables(text)
    assert "홍길동" not in out and "겸직" not in out
    assert "다. 관련법령 요약" in out and "2. 타법인출자 현황(요약)" in out


def test_build_corpus_dedups_identical_bodies(tmp_path):
    for code, name in (("001", "가홀딩스"), ("002", "나전자")):
        doc = {
            "corp_code": code,
            "corp_name": name,
            "group": "가",
            "report_nm": "사업보고서 (2025.12)",
            "sections": {
                "IX. 계열회사 등에 관한 사항": MATRIX,
                "3. 타법인출자 현황(상세)": f"{name} 고유 내용",
            },
        }
        (tmp_path / f"{code}.json").write_text(
            json.dumps(doc, ensure_ascii=False), encoding="utf-8"
        )
    chunks, stats = build_corpus(tmp_path, 2000)
    assert stats["chunks_before_dedup"] == 4
    assert stats["chunks"] == 3
    assert chunks[0]["text"].startswith(
        "[가홀딩스 사업보고서 (2025.12) · IX. 계열회사 등에 관한 사항]"
    )
