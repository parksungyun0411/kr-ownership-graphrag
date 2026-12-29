# 데이터 출처와 이용 조건

2026-10-28 확인. "확인"은 공개 명세를 읽었거나 직접 호출해 본 것이다.

## 공정위 기업집단포털 API (data.go.kr, 제공기관 공정거래위원회)

| 데이터 | data.go.kr 번호 | 엔드포인트 | 쓰는 필드 |
|---|---|---|---|
| 지정 대규모기업집단 조회 | 15091886 | `apis.data.go.kr/1130000/appnGroupSttusList/appnGroupSttusListApi` | unityGrupNm, unityGrupCode, sumCmpnyCo |
| 대규모기업집단 소속회사 조회 | 15091891 | `apis.data.go.kr/1130000/appnGroupAffiList/appnGroupAffiListApi` | entrprsNm, jurirno |
| 대규모기업집단 소속회사 주주현황 | 15091900 | `apis.data.go.kr/1130000/stockholderCompSttusList/stockholderCompSttusListApi` | entrprsNm, shrholdrNm, shrholdrSe, nrmltyQotaRate |

- 요청: ServiceKey, pageNo, numOfRows, presentnYear(지정년월 YYYYMM), unityGrupCode(집단 코드).
- 응답: XML. 게이트웨이 오류는 `OpenAPI_ServiceResponse/cmmMsgHeader/returnReasonCode`.
- 명세 근거: 각 상세 페이지에 내장된 Swagger(수정일 2026-05-19).
- 당해 정보는 5월 1일 지정 발표와 함께 제공된다(상세 페이지 설명).
- 이용허락범위: 세 페이지 모두 "제한 없음", 비용 무료, 개발계정 자동승인·일 10,000건.
- 직접 호출: 2026-10-28 소유자 키로 세 API 를 각 1회 호출했을 때 모두 HTTP 403
  `SERVICE_KEY_IS_NOT_REGISTERED_ERROR`(코드 30). 활용신청 전 상태다.
  2026-11-12, 2026-12-29 에 지정 집단 조회를 1회씩 다시 불렀을 때도 같았다.

## OpenDART (금융감독원)

| 데이터 | 엔드포인트 | 쓰는 필드 |
|---|---|---|
| 고유번호 | `corpCode.xml` (ZIP) | corp_code, corp_name, stock_code, modify_date |
| 공시검색 | `list.json` | report_nm, rcept_no |
| 타법인 출자현황 | `otrCprInvstmntSttus.json` (reprt_code 11011) | inv_prm, trmend_blce_qota_rt |
| 공시서류 원본 | `document.xml` (ZIP) | 본문 XML |

- 오류는 HTTP 200 본문의 `status` 로 온다. `document.xml` 은 첨부정정 보고서에 대해 014(파일 없음)를 돌려줘서,
  사업보고서는 정정본 중 '첨부정정'이 아닌 가장 늦은 접수분을 쓴다.
- `list.json` 에 `pblntf_detail_ty=A001` 을 줘도 분기·반기보고서가 함께 왔다. 보고서명으로 다시 거른다.
- 키당 일 20,000건 한도를 다른 측정과 나눠 쓰므로 이 저장소는 하루 400건에서 멈춘다(`.state/calls.json`).

## 사업보고서 본문에서 쓰는 장

`IX. 계열회사 등에 관한 사항`, `XII. 상세표`의 `2. 계열회사 현황(상세)`, `3. 타법인출자 현황(상세)`.
집단마다 계열회사 간 출자를 싣는 방식이 다르다.

- LG 를 뺀 다섯 집단은 IX 장에 집단 전체의 출자 행렬 표를 싣는다. 다섯 집단 상장사 57곳 가운데 한화리츠만 싣지 않았다.
- 삼성·현대자동차·한화·영풍은 행이 출자회사, 열이 피출자회사다. CJ 만 반대로 열이 출자회사다.
  칸의 지분율을 기업집단현황공시와 맞춰 확인했다(2026-12-29).
- 표 머리 칸 표기는 방향의 근거가 되지 못한다. '피출자회사＼출자회사'(삼성), '계열사＼주요주주사'(현대자동차),
  '피투자회사 투자회사'(한화), '출자회사(소속회사)＼피출자회사'(CJ)로 다르고, 영풍은 비어 있다. CJ 는 표기와 실제가 반대다.
- LG 계열 상장사 보고서에는 이 행렬이 없고, 각 사의 '타법인출자 현황(상세)'만 있다.
- 행렬 표가 있는 집단은 같은 표를 상장 계열사마다 다시 싣기 때문에 본문 중복이 많다.

## 저장소에 넣는 것과 넣지 않는 것

- 넣지 않음: 수집 원본(`data/raw`), 사업보고서 평문(`data/text`), 청크(`data/processed`). 공정위 주주현황에는
  자연인 주주 이름이 있다. 사업보고서 본문에는 임원 이름이 있다.
- 넣음: 코드, 질문 60문항과 정답(회사 이름과 계산한 수치), 방식별 답, 집계 지표, 회사 간 엣지.
  모두 회사(법인) 단위이며 자연인 이름은 없다. 엣지 파일은 셋이다.
  - `results/graph_a.json`: 기업집단현황공시로 만든 그래프 A
  - `results/crosscheck.json`: 그래프 A 와 DART 타법인 출자현황의 지분율 대조. `dart` 값이 있는 행이 DART 엣지 전부(363개)다.
  - `results/dev/graph_b_edges.json`: LLM 이 뽑은 그래프 B. 위 두 파일과 맞추면 정밀도·재현율을 다시 계산할 수 있다.
- 청크를 만들 때 '임원 겸직 현황' 소항목은 지운다. 지분 관계와 무관하고 개인 이름만 담고 있다.
