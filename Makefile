# 순서: collect-dart → collect-disclosure → build → kaggle(수동: inputs 업로드 후 커널 실행) → report
RUN = uv run $(if $(wildcard .env),--env-file .env,)
OUT ?= kaggle/out/k2/out
EXTRACT ?= kaggle/out/k1/out

.PHONY: setup test lint collect-dart collect-disclosure collect-ftc build inputs report report-dev calls

setup:
	uv sync --extra cypher

test:
	uv run pytest -q

lint:
	uv run ruff check .
	uv run ruff format --check .

collect-dart:  ## 상장 계열사 사업보고서·타법인 출자현황. DART 하루 400건에서 멈추고 다음 날 이어 받는다
	$(RUN) ownership collect-dart

collect-disclosure:  ## 집단별 기업집단현황공시(연 1회, 대표회사용) 원본. 그래프 A 의 출처
	$(RUN) ownership collect-disclosure

collect-ftc:  ## 공정위 API 지정 집단·소속회사·주주현황 (data.go.kr 활용신청 필요). build --source ftc 용
	$(RUN) ownership collect-ftc

build:  ## 그래프 A(기업집단현황공시), 청크, 최종·개발용 질문, 출처 대조 → results/
	$(RUN) ownership build

inputs:  ## Kaggle 비공개 데이터셋 폴더 → kaggle/upload/kog-inputs
	$(RUN) ownership kaggle-inputs

report:  ## 최종 채점: 질의 출력(OUT) + B 추출 출력(EXTRACT) → results/, reports/RESULTS.md
	$(RUN) ownership report --out $(OUT) --extract $(EXTRACT)

report-dev:  ## 개발용 채점: k2 의 dev 출력(DART 그래프 질문) → results/dev/, reports/RESULTS_DEV.md
	$(RUN) ownership report --out $(OUT)/dev --extract $(EXTRACT) --inputs data/processed/dev

calls:  ## 오늘(KST) API 호출 수
	$(RUN) ownership calls
