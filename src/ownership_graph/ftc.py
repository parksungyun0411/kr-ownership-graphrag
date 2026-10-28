"""공정위 기업집단포털 API 3종 (data.go.kr, 기관코드 1130000).

명세 출처: data.go.kr 상세 페이지 내장 Swagger (2026-10-28 확인, 수정일 2026-05-19).

- 15091886 ``appnGroupSttusList/appnGroupSttusListApi``: ServiceKey, pageNo, numOfRows,
  presentnYear(YYYYMM) → unityGrupNm, unityGrupCode, smerNm(동일인), repreCmpny, sumCmpnyCo,
  invstmntLmtt(상호출자제한/공시대상), entrprsCl
- 15091891 ``appnGroupAffiList/appnGroupAffiListApi``: + unityGrupCode → entrprsNm, jurirno,
  rprsntvNm, fondDe, grinil(계열편입일), bizrno
- 15091900 ``stockholderCompSttusList/stockholderCompSttusListApi``: + unityGrupCode, jurirno, bizrno
  → entrprsNm·jurirno(법인등록번호를 안 줬을 때만), shrholdrNm, shrholdrSe(주주구분), posesnStockCo,
  allQotaRate, onskCo, nrmltyQotaRate(보통주 지분율), prstkCo, priorQotaRate
- 응답은 XML(Swagger ``produces: application/xml``). 게이트웨이 오류는
  ``OpenAPI_ServiceResponse/cmmMsgHeader/returnReasonCode`` (30 = 활용신청 안 된 키).

미확인 (활용신청 뒤 첫 호출에서 확인할 것)
- 목록을 감싸는 태그 이름(``item``/``items`` 또는 Swagger 의 객체 이름). 파서는 둘 다 받는다.
- numOfRows 최댓값.
"""

from __future__ import annotations

import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from typing import Any

import httpx

from ownership_graph.config import Settings
from ownership_graph.ledger import CallLedger

OPS = {
    "group": ("appnGroupSttusList/appnGroupSttusListApi", "appnGroupSttus"),
    "affiliate": ("appnGroupAffiList/appnGroupAffiListApi", "appnGroupAffi"),
    "stockholder": ("stockholderCompSttusList/stockholderCompSttusListApi", "stockholderCompSttus"),
}
OK_CODES = {"00", "0", "000"}


class FtcError(RuntimeError):
    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.code = code


def parse_response(xml_bytes: bytes, item_tag: str) -> tuple[list[dict], int]:
    """(행 목록, totalCount). 게이트웨이 오류와 결과코드 오류는 FtcError."""
    root = ET.fromstring(xml_bytes)
    reason = root.findtext(".//returnReasonCode")
    if reason:
        raise FtcError(f"gateway {root.findtext('.//errMsg')}", reason.strip())
    code = (root.findtext(".//resultCode") or "").strip()
    if code and code not in OK_CODES:
        raise FtcError(f"result {code} {root.findtext('.//resultMsg')}", code)
    rows = root.findall(f".//{item_tag}") or root.findall(".//item")
    out = [{c.tag: (c.text or "").strip() for c in row} for row in rows]
    total = int((root.findtext(".//totalCount") or "0").strip() or 0)
    return out, total


class FtcClient:
    def __init__(
        self,
        settings: Settings,
        ledger: CallLedger,
        http: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        page_size: int = 100,
    ):
        if not settings.service_key:
            raise RuntimeError("DATA_GO_KR_SERVICE_KEY가 비어 있습니다 (.env.example 참고)")
        self.settings = settings
        self.ledger = ledger
        self.http = http or httpx.Client(base_url=settings.ftc_base, timeout=60)
        self.sleep = sleep
        self.page_size = page_size
        self._min_interval = 1.0 / settings.calls_per_second if settings.calls_per_second > 0 else 0
        self._last = 0.0

    def _page(self, op: str, params: dict[str, Any], page: int) -> tuple[list[dict], int]:
        path, tag = OPS[op]
        wait = self._min_interval - (time.monotonic() - self._last)
        if wait > 0:
            self.sleep(wait)
        self.ledger.charge(f"ftc.{op}")
        self._last = time.monotonic()
        query = {
            "serviceKey": self.settings.service_key,
            "pageNo": page,
            "numOfRows": self.page_size,
        }
        try:
            resp = self.http.get(f"/{path}", params={**query, **params})
        except httpx.HTTPError as e:
            raise FtcError(f"{op}: {type(e).__name__}") from None
        try:
            return parse_response(resp.content, tag)
        except ET.ParseError:
            raise FtcError(
                f"{op}: HTTP {resp.status_code} XML 아님 {resp.content[:120]!r}"
            ) from None

    def fetch_all(self, op: str, **params: Any) -> list[dict]:
        rows, total = self._page(op, params, 1)
        page = 1
        while len(rows) < total:
            page += 1
            more, _ = self._page(op, params, page)
            if not more:
                break
            rows.extend(more)
        return rows

    def groups(self, present_ym: str) -> list[dict]:
        return self.fetch_all("group", presentnYear=present_ym)

    def affiliates(self, present_ym: str, group_code: str) -> list[dict]:
        return self.fetch_all("affiliate", presentnYear=present_ym, unityGrupCode=group_code)

    def stockholders(self, present_ym: str, group_code: str) -> list[dict]:
        return self.fetch_all("stockholder", presentnYear=present_ym, unityGrupCode=group_code)
