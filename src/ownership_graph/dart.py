"""OpenDART 클라이언트: 고유번호, 공시검색, 타법인 출자현황, 최대주주 현황, 공시서류 원본.

명세 출처: opendart.fss.or.kr 개발가이드 DS001(공시정보)·DS002(정기보고서 주요정보) (2026-10-28 확인).

- ``corpCode.xml``: ZIP(CORPCODE.xml) → corp_code, corp_name, stock_code, modify_date
- ``list.json``: corp_code, bgn_de, end_de, pblntf_ty(A 정기공시, J 공정위공시), pblntf_detail_ty(A001 사업보고서),
  page_no, page_count(≤100) → list[corp_code, corp_name, report_nm, rcept_no, rcept_dt]
- ``otrCprInvstmntSttus.json`` (타법인 출자현황): corp_code, bsns_year, reprt_code(11011 사업보고서)
  → list[inv_prm(법인명), trmend_blce_qy(기말 수량), trmend_blce_qota_rt(기말 지분율), ...]
- ``hyslrSttus.json`` (최대주주 현황): 같은 요청 → list[nm, relate, stock_knd, trmend_posesn_stock_co,
  trmend_posesn_stock_qota_rt, ...]
- ``document.xml``: rcept_no → ZIP(공시서류 원본 XML)
- 오류는 HTTP 200 + ``{"status": "010", "message": ...}`` 로 온다(ZIP 응답도 오류일 때는 XML/JSON 본문).

DART 키 한도(키당 일 20,000건)는 다른 측정과 나눠 쓰므로 모든 호출을 장부(``CallLedger``)에 먼저 적는다.
"""

from __future__ import annotations

import io
import json
import time
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from ownership_graph.config import Settings
from ownership_graph.ledger import CallLedger

OK = "000"
NO_DATA = "013"
ANNUAL_REPORT = "11011"


class DartError(RuntimeError):
    pass


def parse_corpcode_xml(xml_bytes: bytes) -> list[dict]:
    root = ET.fromstring(xml_bytes)
    return [
        {
            "corp_code": (el.findtext("corp_code") or "").strip(),
            "corp_name": (el.findtext("corp_name") or "").strip(),
            "stock_code": (el.findtext("stock_code") or "").strip() or None,
            "modify_date": (el.findtext("modify_date") or "").strip(),
        }
        for el in root.iter("list")
    ]


class DartClient:
    def __init__(
        self,
        settings: Settings,
        ledger: CallLedger,
        http: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if not settings.dart_key:
            raise RuntimeError("OPENDART_API_KEY가 비어 있습니다 (.env.example 참고)")
        self.settings = settings
        self.ledger = ledger
        self.http = http or httpx.Client(base_url=settings.dart_base, timeout=60)
        self.sleep = sleep
        self._min_interval = 1.0 / settings.calls_per_second if settings.calls_per_second > 0 else 0
        self._last = 0.0

    def _raw(self, endpoint: str, params: dict[str, Any]) -> bytes:
        wait = self._min_interval - (time.monotonic() - self._last)
        if wait > 0:
            self.sleep(wait)
        self.ledger.charge(f"dart.{endpoint.split('.')[0]}")
        self._last = time.monotonic()
        try:
            resp = self.http.get(
                f"/{endpoint}", params={"crtfc_key": self.settings.dart_key, **params}
            )
        except httpx.HTTPError as e:
            # 예외 문자열에 요청 URL(키 포함)이 들어갈 수 있어 형식 이름만 남긴다
            raise DartError(f"{endpoint}: {type(e).__name__}") from None
        if resp.status_code != 200:
            raise DartError(f"{endpoint}: HTTP {resp.status_code}")
        return resp.content

    def _json(self, endpoint: str, params: dict[str, Any]) -> dict | None:
        body = json.loads(self._raw(endpoint, params))
        status = str(body.get("status", ""))
        if status == NO_DATA:
            return None
        if status != OK:
            raise DartError(f"{endpoint}: status {status} {body.get('message', '')}")
        return body

    def corp_codes(self, cache: Path) -> list[dict]:
        """corpCode.xml 은 한 번만 받아 ``.state`` 에 둔다."""
        if not cache.exists():
            data = self._raw("corpCode.xml", {})
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                xml = zf.read(zf.namelist()[0])
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_bytes(xml)
        return parse_corpcode_xml(cache.read_bytes())

    def annual_reports(self, corp_code: str, bgn_de: str, end_de: str) -> list[dict]:
        body = self._json(
            "list.json",
            {
                "corp_code": corp_code,
                "bgn_de": bgn_de,
                "end_de": end_de,
                "pblntf_ty": "A",
                "pblntf_detail_ty": "A001",
                "page_count": 100,
            },
        )
        return body["list"] if body else []

    def group_disclosures(self, corp_code: str, bgn_de: str, end_de: str) -> list[dict]:
        """공정위공시(J) 목록. 기업집단현황공시가 여기에 있다."""
        body = self._json(
            "list.json",
            {
                "corp_code": corp_code,
                "bgn_de": bgn_de,
                "end_de": end_de,
                "pblntf_ty": "J",
                "page_count": 100,
            },
        )
        return body["list"] if body else []

    def report_items(self, endpoint: str, corp_code: str, bsns_year: str) -> list[dict] | None:
        """정기보고서 주요정보(DS002). 해당 보고서에 항목이 없으면 None."""
        body = self._json(
            endpoint, {"corp_code": corp_code, "bsns_year": bsns_year, "reprt_code": ANNUAL_REPORT}
        )
        return body["list"] if body else None

    def document(self, rcept_no: str) -> dict[str, bytes]:
        """공시서류 원본 ZIP → {파일명: 바이트}."""
        data = self._raw("document.xml", {"rcept_no": rcept_no})
        if not data.startswith(b"PK"):
            raise DartError(f"document.xml {rcept_no}: ZIP 아님 {data[:200]!r}")
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            return {name: zf.read(name) for name in zf.namelist()}
