"""한국투자증권 REST 호출. 공식 open-trading-api 예제로 확인한 TR만 쓴다.

- 토큰: POST /oauth2/tokenP
- 웹소켓 접속키: POST /oauth2/Approval (appkey, secretkey) → approval_key. 공식 예제는 하루마다 새로 받는다.
- 현재가: GET /uapi/domestic-stock/v1/quotations/inquire-price (FHKST01010100, 모의·실전 같음)
  등락(prdy_vrss·prdy_ctrt), 누적 거래량·대금(acml_vol·acml_tr_pbmn), 상·하한가, 호가단위(aspr_unit),
  임시정지(temp_stop_yn), 정리매매(sltr_yn), 관리종목(mang_issu_cls_code), 시장경고(mrkt_warn_cls_code)
- 일봉: GET /uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice (FHKST03010100, 한 번에 최대 100건)
- 현금 주문: POST /uapi/domestic-stock/v1/trading/order-cash
  (실전 매수 TTTC0012U, 매도 TTTC0011U / 모의 매수 VTTC0012U, 매도 VTTC0011U)
- 주식잔고조회: GET /uapi/domestic-stock/v1/trading/inquire-balance (실전 TTTC8434R / 모의 VTTC8434R)
  합계(output2): 예수금 dnca_tot_amt, D+1 nxdy_excc_amt, D+2 prvs_rcdl_excc_amt, 총평가 tot_evlu_amt,
  매입합계 pchs_amt_smtl_amt, 순자산 nass_amt, 전일총자산 bfdy_tot_asst_evlu_amt, 자산증감 asst_icdc_amt
- 기간별매매손익현황조회: GET /uapi/domestic-stock/v1/trading/inquire-period-trade-profit (TTTC8715R, 실전 전용)
  모의투자로 부르면 OPSQ0002(없는 서비스 코드)라서 모의 실현손익은 앱 체결 기록으로 계산한다.
- 주식일별주문체결조회(3개월 이내): GET /uapi/domestic-stock/v1/trading/inquire-daily-ccld
  (실전 TTTC0081R / 모의 VTTC0081R)
- 지정가: 같은 order-cash에 ORD_DVSN 00과 ORD_UNPR(주문단가)
- 정정취소: POST /uapi/domestic-stock/v1/trading/order-rvsecncl (실전 TTTC0013U / 모의 VTTC0013U)
  RVSE_CNCL_DVSN_CD 01 정정, 02 취소. 이미 체결된 수량은 정정·취소되지 않는다.
  정정취소가능주문조회(TTTC0084R)는 실전 전용이라 쓰지 않고, 잔여 수량은 주문체결조회의 rmn_qty로 확인한다.
- 매수가능조회: GET /uapi/domestic-stock/v1/trading/inquire-psbl-order (실전 TTTC8908R / 모의 VTTC8908R)
  미수 없이 살 수 있는 금액·수량은 nrcvb_buy_amt·nrcvb_buy_qty. 수량은 ORD_DVSN 01(시장가)로 물어야 증거금율이 반영된다.
- 연속조회: 응답 헤더 tr_cont가 M 또는 F면 다음 쪽이 있고, 요청 헤더 tr_cont=N과
  응답의 ctx_area_fk100·ctx_area_nk100을 CTX_AREA_FK100·CTX_AREA_NK100으로 다시 보낸다.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from backend.brokers.base import ORDER_LIMIT, ORDER_MARKET
from backend.brokers.types import (
    Balance,
    BrokerError,
    BuyingPower,
    DailyBar,
    Holding,
    OrderFill,
    OrderReceipt,
    QuoteDetail,
    RealizedProfit,
    TokenStatus,
)
from backend.utils.config import KIS_LIVE_BASE_URL, KIS_PAPER_BASE_URL, Settings

KST = ZoneInfo("Asia/Seoul")
TOKEN_PATH = "/oauth2/tokenP"
PRICE_PATH = "/uapi/domestic-stock/v1/quotations/inquire-price"
DAILY_PATH = "/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice"
ORDER_PATH = "/uapi/domestic-stock/v1/trading/order-cash"
PRICE_TR = "FHKST01010100"
DAILY_TR = "FHKST03010100"
ORDER_TR = {
    ("live", "buy"): "TTTC0012U",
    ("live", "sell"): "TTTC0011U",
    ("paper", "buy"): "VTTC0012U",
    ("paper", "sell"): "VTTC0011U",
}
ORDER_DVSN = {ORDER_MARKET: "01", ORDER_LIMIT: "00"}
REVISE_PATH = "/uapi/domestic-stock/v1/trading/order-rvsecncl"
REVISE_TR = {"live": "TTTC0013U", "paper": "VTTC0013U"}
REVISE_CODE = {"modify": "01", "cancel": "02"}
BUYABLE_PATH = "/uapi/domestic-stock/v1/trading/inquire-psbl-order"
BUYABLE_TR = {"live": "TTTC8908R", "paper": "VTTC8908R"}
BALANCE_PATH = "/uapi/domestic-stock/v1/trading/inquire-balance"
FILLS_PATH = "/uapi/domestic-stock/v1/trading/inquire-daily-ccld"
BALANCE_TR = {"live": "TTTC8434R", "paper": "VTTC8434R"}
FILLS_TR = {"live": "TTTC0081R", "paper": "VTTC0081R"}
FILLS_MAX_DAYS = 89
PERIOD_PROFIT_PATH = "/uapi/domestic-stock/v1/trading/inquire-period-trade-profit"
PERIOD_PROFIT_TR = "TTTC8715R"
MAX_PAGES = 10
RATE_LIMIT_CODE = "EGW00201"
# 초당 거래건수 초과는 HTTP 500으로 올 수 있고 msg_cd가 비어 있는 경우가 있어서, 문구로도 구분한다.
RATE_LIMIT_TEXT = "초당 거래건수"
TRANSIENT_CODES = {"OPSQ0008", RATE_LIMIT_CODE}
# 토큰이 무효·만료됐다는 응답. KIS는 이때 요청을 처리하지 않으므로 토큰을 새로 받아 조회를 한 번 다시 한다.
TOKEN_EXPIRED_CODES = {"EGW00121", "EGW00123"}
READ_RETRIES = 3
READ_RETRY_SECONDS = 1.0
DAILY_MAX_BARS = 100
TOKEN_MARGIN = timedelta(minutes=10)
APPROVAL_PATH = "/oauth2/Approval"
APPROVAL_LIFETIME = timedelta(hours=23)
MIN_INTERVAL_SECONDS = {"paper": 1.0, "live": 0.1}
TIMEOUT_SECONDS = 10.0

_transport: httpx.BaseTransport | None = None
_memory_tokens: dict[tuple[str, str], tuple[str, datetime]] = {}
_memory_approvals: dict[tuple[str, str], tuple[str, datetime]] = {}
_lock = threading.Lock()
_last_call: dict[str, float] = {}


KisApiError = BrokerError
KisDailyBar = DailyBar
KisOrderReceipt = OrderReceipt
KisHolding = Holding
KisBalance = Balance
KisOrderFill = OrderFill


@dataclass(frozen=True)
class KisCredentials:
    mode: str
    base_url: str
    app_key: str
    app_secret: str
    account_no: str
    product_code: str


def set_transport(transport: httpx.BaseTransport | None) -> None:
    """테스트에서 가짜 KIS 서버를 끼운다. 토큰 메모리 캐시도 비운다."""
    global _transport
    _transport = transport
    _memory_tokens.clear()
    _last_call.clear()


def credentials_for(settings: Settings, mode: str) -> KisCredentials | None:
    if mode == "live":
        key, secret = settings.kis_live_app_key.strip(), settings.kis_live_app_secret.strip()
        account, product = settings.kis_live_account_no, settings.kis_live_account_product_code
        base_url = KIS_LIVE_BASE_URL
    else:
        key, secret = settings.kis_app_key.strip(), settings.kis_app_secret.strip()
        account, product = settings.kis_account_no, settings.kis_account_product_code
        base_url = KIS_PAPER_BASE_URL
    cano, product_code = _split_account(account, product)
    if not key or not secret or not cano:
        return None
    return KisCredentials(mode, base_url, key, secret, cano, product_code)


def _split_account(account: str, product: str) -> tuple[str, str]:
    digits = "".join(ch for ch in account if ch.isdigit())
    product_code = "".join(ch for ch in product if ch.isdigit()) or "01"
    if len(digits) == 10:
        return digits[:8], digits[8:]
    if len(digits) == 8:
        return digits, product_code.zfill(2)[:2]
    return "", product_code


class KisClient:
    """BrokerService의 한국투자증권 구현."""

    provider = "kis"

    def __init__(
        self,
        credentials: KisCredentials,
        *,
        token_dir: Path,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.credentials = credentials
        self.mode = credentials.mode
        self.token_dir = token_dir
        self._sleep = sleep

    def account_label(self) -> str:
        account = self.credentials.account_no
        return f"{account[:4]}****-{self.credentials.product_code}"

    def token_status(self) -> TokenStatus:
        """저장된 토큰만 본다. 새로 발급하지 않는다."""
        cache_key = (self.credentials.mode, _key_hint(self.credentials.app_key))
        cached = _memory_tokens.get(cache_key) or self._read_token_file(cache_key[1])
        if cached is None:
            return TokenStatus(False, None)
        return TokenStatus(cached[1] > datetime.now(KST), cached[1])

    def quote(self, code: str) -> int:
        return self.quote_detail(code).price

    def quote_detail(self, code: str) -> QuoteDetail:
        body = self._request(
            "GET",
            PRICE_PATH,
            PRICE_TR,
            params={"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code},
        )
        output = body.get("output") or {}
        price = _to_int(output.get("stck_prpr"))
        if price is None or price < 1:
            raise KisApiError("KIS 현재가 응답에 가격(stck_prpr)이 없습니다.")

        def number(name: str) -> int:
            return _to_int(output.get(name)) or 0

        def flag(name: str) -> bool:
            return str(output.get(name) or "").strip().upper() == "Y"

        try:
            rate = float(str(output.get("prdy_ctrt") or "0").strip() or 0)
        except ValueError:
            rate = 0.0
        return QuoteDetail(
            code=code,
            price=price,
            change=number("prdy_vrss"),
            change_rate=rate,
            volume=number("acml_vol"),
            trade_amount=number("acml_tr_pbmn"),
            open=number("stck_oprc"),
            high=number("stck_hgpr"),
            low=number("stck_lwpr"),
            upper_limit=number("stck_mxpr"),
            lower_limit=number("stck_llam"),
            base_price=number("stck_sdpr"),
            tick_size=number("aspr_unit"),
            market_name=str(output.get("rprs_mrkt_kor_name") or "").strip(),
            halted=flag("temp_stop_yn"),
            liquidation=flag("sltr_yn"),
            administrative=flag("mang_issu_cls_code"),
            caution=flag("invt_caful_yn"),
            short_overheat=flag("short_over_yn"),
            warning_code=str(output.get("mrkt_warn_cls_code") or "").strip(),
            status_code=str(output.get("iscd_stat_cls_code") or "").strip(),
        )

    def daily_bars(self, code: str, start: date, end: date) -> list[KisDailyBar]:
        body = self._request(
            "GET",
            DAILY_PATH,
            DAILY_TR,
            params={
                "FID_COND_MRKT_DIV_CODE": "J",
                "FID_INPUT_ISCD": code,
                "FID_INPUT_DATE_1": start.strftime("%Y%m%d"),
                "FID_INPUT_DATE_2": end.strftime("%Y%m%d"),
                "FID_PERIOD_DIV_CODE": "D",
                "FID_ORG_ADJ_PRC": "0",
            },
        )
        bars: list[KisDailyBar] = []
        for row in body.get("output2") or []:
            if not isinstance(row, dict):
                continue
            day_text = str(row.get("stck_bsop_date") or "").strip()
            values = [_to_int(row.get(key)) for key in ("stck_oprc", "stck_hgpr", "stck_lwpr", "stck_clpr", "acml_vol")]
            if len(day_text) != 8 or any(value is None for value in values):
                continue
            open_, high, low, close, volume = values
            if min(open_, high, low, close) < 1:
                continue
            bars.append(KisDailyBar(datetime.strptime(day_text, "%Y%m%d").date(), open_, high, low, close, volume))
        bars.sort(key=lambda bar: bar.day)
        return bars

    def order_cash(self, side: str, code: str, quantity: int, price: int | None = None) -> KisOrderReceipt:
        """price가 없으면 시장가, 있으면 그 가격의 지정가로 낸다."""
        tr_id = ORDER_TR[(self.credentials.mode, side)]
        order_type = ORDER_MARKET if price is None else ORDER_LIMIT
        body = self._request(
            "POST",
            ORDER_PATH,
            tr_id,
            json_body={
                "CANO": self.credentials.account_no,
                "ACNT_PRDT_CD": self.credentials.product_code,
                "PDNO": code,
                "ORD_DVSN": ORDER_DVSN[order_type],
                "ORD_QTY": str(quantity),
                "ORD_UNPR": "0" if price is None else str(price),
                "EXCG_ID_DVSN_CD": "KRX",
                "SLL_TYPE": "",
                "CNDT_PRIC": "",
            },
            is_order=True,
        )
        return _receipt(body)

    def cancel_order(self, org_no: str, order_no: str, quantity: int, order_type: str) -> KisOrderReceipt:
        """남은 수량 전부를 취소한다."""
        return self._revise("cancel", org_no, order_no, quantity, None, order_type)

    def modify_order(self, org_no: str, order_no: str, quantity: int, price: int) -> KisOrderReceipt:
        """남은 수량 전부를 새 지정가로 정정한다."""
        return self._revise("modify", org_no, order_no, quantity, price, ORDER_LIMIT)

    def buying_power(self, code: str, price: int, order_type: str = ORDER_MARKET) -> BuyingPower:
        body = self._request(
            "GET",
            BUYABLE_PATH,
            BUYABLE_TR[self.credentials.mode],
            params={
                "CANO": self.credentials.account_no,
                "ACNT_PRDT_CD": self.credentials.product_code,
                "PDNO": code,
                "ORD_UNPR": str(price),
                "ORD_DVSN": ORDER_DVSN[order_type],
                "CMA_EVLU_AMT_ICLD_YN": "N",
                "OVRS_ICLD_YN": "N",
            },
        )
        output = next(iter(_rows(body.get("output"))), None)
        if output is None or _to_int(output.get("nrcvb_buy_qty")) is None:
            raise KisApiError("KIS 매수가능조회 응답에 미수없는매수수량(nrcvb_buy_qty)이 없습니다.")
        return BuyingPower(
            cash=_to_int(output.get("ord_psbl_cash")) or 0,
            amount=_to_int(output.get("nrcvb_buy_amt")) or 0,
            quantity=_to_int(output.get("nrcvb_buy_qty")) or 0,
            unit_price=_to_int(output.get("psbl_qty_calc_unpr")) or price,
        )

    def _revise(
        self, kind: str, org_no: str, order_no: str, quantity: int, price: int | None, order_type: str
    ) -> KisOrderReceipt:
        if not org_no or not order_no:
            raise KisApiError("원주문의 주문번호나 거래소 전송 조직번호가 없어 정정·취소할 수 없습니다.", rejected=True)
        body = self._request(
            "POST",
            REVISE_PATH,
            REVISE_TR[self.credentials.mode],
            json_body={
                "CANO": self.credentials.account_no,
                "ACNT_PRDT_CD": self.credentials.product_code,
                "KRX_FWDG_ORD_ORGNO": org_no,
                "ORGN_ODNO": order_no,
                "ORD_DVSN": ORDER_DVSN.get(order_type, "00"),
                "RVSE_CNCL_DVSN_CD": REVISE_CODE[kind],
                "ORD_QTY": str(quantity),
                "ORD_UNPR": "0" if price is None else str(price),
                "QTY_ALL_ORD_YN": "Y",
                "EXCG_ID_DVSN_CD": "KRX",
            },
            is_order=True,
        )
        return _receipt(body)

    def balance(self) -> KisBalance:
        pages = self._pages(
            BALANCE_PATH,
            BALANCE_TR[self.credentials.mode],
            {
                "CANO": self.credentials.account_no,
                "ACNT_PRDT_CD": self.credentials.product_code,
                "AFHR_FLPR_YN": "N",
                "OFL_YN": "",
                "INQR_DVSN": "02",
                "UNPR_DVSN": "01",
                "FUND_STTL_ICLD_YN": "N",
                "FNCG_AMT_AUTO_RDPT_YN": "N",
                "PRCS_DVSN": "00",
            },
        )
        holdings: list[KisHolding] = []
        for page in pages:
            for row in _rows(page.get("output1")):
                code = str(row.get("pdno") or "").strip()
                quantity = _to_int(row.get("hldg_qty")) or 0
                if not code or quantity < 1:
                    continue
                holdings.append(
                    KisHolding(
                        code=code,
                        name=str(row.get("prdt_name") or "").strip(),
                        quantity=quantity,
                        orderable=_to_int(row.get("ord_psbl_qty")) or 0,
                        avg_price=_to_won(row.get("pchs_avg_pric")),
                        last_price=_to_int(row.get("prpr")) or 0,
                        eval_amount=_to_int(row.get("evlu_amt")) or 0,
                        pnl=_to_int(row.get("evlu_pfls_amt")) or 0,
                        purchase_amount=_to_int(row.get("pchs_amt")) or 0,
                        pnl_rate=_to_float(row.get("evlu_pfls_rt")),
                        change_rate=_to_float(row.get("fltt_rt")),
                        today_buy_qty=_to_int(row.get("thdt_buyqty")) or 0,
                        today_sell_qty=_to_int(row.get("thdt_sll_qty")) or 0,
                    )
                )
        summary = next(iter(_rows(pages[-1].get("output2"))), None)
        if summary is None:
            raise KisApiError("KIS 잔고 응답에 계좌 합계(output2)가 없습니다.")

        def amount(name: str) -> int:
            return _to_int(summary.get(name)) or 0

        return KisBalance(
            cash=amount("dnca_tot_amt"),
            stock_value=amount("scts_evlu_amt"),
            total_value=amount("tot_evlu_amt"),
            pnl=amount("evlu_pfls_smtl_amt"),
            holdings=holdings,
            next_day_cash=amount("nxdy_excc_amt"),
            settlement_cash=amount("prvs_rcdl_excc_amt"),
            purchase_amount=amount("pchs_amt_smtl_amt"),
            net_asset=amount("nass_amt"),
            previous_total=amount("bfdy_tot_asst_evlu_amt"),
            asset_change=amount("asst_icdc_amt"),
            asset_change_rate=_to_float(summary.get("asst_icdc_erng_rt")),
            today_buy_amount=amount("thdt_buy_amt"),
            today_sell_amount=amount("thdt_sll_amt"),
            today_cost=amount("thdt_tlex_amt"),
        )

    def realized_profit(self, start: date, end: date) -> RealizedProfit:
        """기간별매매손익현황조회. 실전 전용 TR이고 모의투자에는 없는 서비스다(OPSQ0002)."""
        if self.credentials.mode != "live":
            raise KisApiError("KIS 모의투자는 기간별 실현손익 조회를 지원하지 않습니다.", rejected=True)
        pages = self._pages(
            PERIOD_PROFIT_PATH,
            PERIOD_PROFIT_TR,
            {
                "CANO": self.credentials.account_no,
                "ACNT_PRDT_CD": self.credentials.product_code,
                "SORT_DVSN": "00",
                "INQR_STRT_DT": start.strftime("%Y%m%d"),
                "INQR_END_DT": end.strftime("%Y%m%d"),
                "CBLC_DVSN": "00",
                "PDNO": "",
            },
        )
        summary = next(iter(_rows(pages[-1].get("output2"))), None)
        if summary is None:
            raise KisApiError("KIS 실현손익 응답에 합계(output2)가 없습니다.")
        trades = sum(len(_rows(page.get("output1"))) for page in pages)
        return RealizedProfit(
            start=start,
            end=end,
            realized=_to_int(summary.get("tot_rlzt_pfls")) or 0,
            rate=_to_float(summary.get("tot_pftrt")),
            buy_amount=_to_int(summary.get("buy_tr_amt_smtl")) or 0,
            sell_amount=_to_int(summary.get("sll_tr_amt_smtl")) or 0,
            fee=_to_int(summary.get("tot_fee")) or 0,
            tax=_to_int(summary.get("tot_tltx")) or 0,
            trades=trades,
        )

    def order_fills(self, start: date, end: date) -> list[KisOrderFill]:
        if end - start > timedelta(days=FILLS_MAX_DAYS):
            start = end - timedelta(days=FILLS_MAX_DAYS)
        pages = self._pages(
            FILLS_PATH,
            FILLS_TR[self.credentials.mode],
            {
                "CANO": self.credentials.account_no,
                "ACNT_PRDT_CD": self.credentials.product_code,
                "INQR_STRT_DT": start.strftime("%Y%m%d"),
                "INQR_END_DT": end.strftime("%Y%m%d"),
                "SLL_BUY_DVSN_CD": "00",
                "PDNO": "",
                "CCLD_DVSN": "00",
                "INQR_DVSN": "00",
                "INQR_DVSN_3": "00",
                "ORD_GNO_BRNO": "",
                "ODNO": "",
                "INQR_DVSN_1": "",
                "EXCG_ID_DVSN_CD": "KRX",
            },
        )
        fills: list[KisOrderFill] = []
        for page in pages:
            for row in _rows(page.get("output1")):
                order_no = str(row.get("odno") or "").strip()
                day_text = str(row.get("ord_dt") or "").strip()
                side_code = str(row.get("sll_buy_dvsn_cd") or "").strip()
                if not order_no or len(day_text) != 8 or side_code not in {"01", "02"}:
                    continue
                filled = _to_int(row.get("tot_ccld_qty")) or 0
                amount = _to_int(row.get("tot_ccld_amt")) or 0
                fills.append(
                    KisOrderFill(
                        order_no=order_no,
                        order_day=datetime.strptime(day_text, "%Y%m%d").date(),
                        order_time=str(row.get("ord_tmd") or "").strip(),
                        code=str(row.get("pdno") or "").strip(),
                        name=str(row.get("prdt_name") or "").strip(),
                        side="sell" if side_code == "01" else "buy",
                        ordered=_to_int(row.get("ord_qty")) or 0,
                        filled=filled,
                        filled_amount=amount,
                        avg_price=round(amount / filled) if filled and amount else _to_won(row.get("avg_prvs")),
                        remaining=_to_int(row.get("rmn_qty")),
                        rejected=_to_int(row.get("rjct_qty")) or 0,
                        cancelled=str(row.get("cncl_yn") or "").strip().upper() == "Y",
                        org_no=str(row.get("ord_gno_brno") or "").strip(),
                        original_order_no=str(row.get("orgn_odno") or "").strip(),
                        order_price=_to_int(row.get("ord_unpr")) or 0,
                        order_kind=str(row.get("ord_dvsn_name") or "").strip(),
                        cancel_confirmed=_to_int(row.get("cnc_cfrm_qty")) or 0,
                    )
                )
        return fills

    def access_token(self) -> str:
        cache_key = (self.credentials.mode, _key_hint(self.credentials.app_key))
        now = datetime.now(KST)
        cached = _memory_tokens.get(cache_key) or self._read_token_file(cache_key[1])
        if cached is not None and cached[1] - TOKEN_MARGIN > now:
            _memory_tokens[cache_key] = cached
            return cached[0]
        response = self._send(
            "POST",
            TOKEN_PATH,
            headers={"content-type": "application/json; charset=utf-8"},
            json_body={
                "grant_type": "client_credentials",
                "appkey": self.credentials.app_key,
                "appsecret": self.credentials.app_secret,
            },
            is_order=False,
        )
        if response.status_code != 200:
            raise KisApiError(f"KIS 토큰을 받지 못했습니다. 응답 코드 {response.status_code}.")
        payload = _json(response)
        token = str(payload.get("access_token") or "").strip()
        if not token:
            raise KisApiError("KIS 토큰 응답에 access_token이 없습니다.")
        expires_at = _token_expiry(payload, now)
        _memory_tokens[cache_key] = (token, expires_at)
        self._write_token_file(cache_key[1], token, expires_at)
        return token

    def _forget_token(self) -> None:
        cache_key = (self.credentials.mode, _key_hint(self.credentials.app_key))
        _memory_tokens.pop(cache_key, None)
        try:
            self._token_file(cache_key[1]).unlink(missing_ok=True)
        except OSError:
            pass

    def approval_key(self) -> str:
        """웹소켓 접속키. 메모리에만 두고 하루가 지나기 전에 새로 받는다."""
        cache_key = (self.credentials.mode, _key_hint(self.credentials.app_key))
        now = datetime.now(KST)
        cached = _memory_approvals.get(cache_key)
        if cached is not None and cached[1] > now:
            return cached[0]
        response = self._send(
            "POST",
            APPROVAL_PATH,
            headers={"content-type": "application/json; charset=utf-8"},
            json_body={
                "grant_type": "client_credentials",
                "appkey": self.credentials.app_key,
                "secretkey": self.credentials.app_secret,
            },
            is_order=False,
        )
        if response.status_code != 200:
            raise KisApiError(f"KIS 웹소켓 접속키를 받지 못했습니다. 응답 코드 {response.status_code}.")
        key = str(_json(response).get("approval_key") or "").strip()
        if not key:
            raise KisApiError("KIS 웹소켓 접속키 응답에 approval_key가 없습니다.")
        _memory_approvals[cache_key] = (key, now + APPROVAL_LIFETIME)
        return key

    def _pages(self, path: str, tr_id: str, params: dict) -> list[dict]:
        pages: list[dict] = []
        fk100 = nk100 = tr_cont = ""
        for _ in range(MAX_PAGES):
            body, next_cont = self._call(
                "GET",
                path,
                tr_id,
                params={**params, "CTX_AREA_FK100": fk100, "CTX_AREA_NK100": nk100},
                tr_cont=tr_cont,
            )
            pages.append(body)
            if next_cont not in {"M", "F"}:
                return pages
            fk100 = str(body.get("ctx_area_fk100") or "").strip()
            nk100 = str(body.get("ctx_area_nk100") or "").strip()
            tr_cont = "N"
        raise KisApiError(f"KIS 조회가 {MAX_PAGES}쪽을 넘어 멈췄습니다. 일부만 받은 결과는 쓰지 않습니다.")

    def _request(
        self,
        method: str,
        path: str,
        tr_id: str,
        *,
        params: dict | None = None,
        json_body: dict | None = None,
        is_order: bool = False,
    ) -> dict:
        body, _next = self._call(method, path, tr_id, params=params, json_body=json_body, is_order=is_order)
        return body

    def _call(self, method: str, path: str, tr_id: str, **kwargs) -> tuple[dict, str]:
        for attempt in range(READ_RETRIES + 1):
            try:
                return self._call_once(method, path, tr_id, **kwargs)
            except KisApiError as error:
                if method == "GET" and error.code in TOKEN_EXPIRED_CODES and attempt == 0:
                    self._forget_token()
                    continue
                if method != "GET" or error.code not in TRANSIENT_CODES or attempt == READ_RETRIES:
                    raise
                self._sleep(READ_RETRY_SECONDS * (attempt + 1))
        raise AssertionError("unreachable")

    def _call_once(
        self,
        method: str,
        path: str,
        tr_id: str,
        *,
        params: dict | None = None,
        json_body: dict | None = None,
        is_order: bool = False,
        tr_cont: str = "",
    ) -> tuple[dict, str]:
        token = self.access_token()
        headers = {
            "content-type": "application/json; charset=utf-8",
            "authorization": f"Bearer {token}",
            "appkey": self.credentials.app_key,
            "appsecret": self.credentials.app_secret,
            "tr_id": tr_id,
            "custtype": "P",
            "tr_cont": tr_cont,
        }
        response = self._send(method, path, headers=headers, params=params, json_body=json_body, is_order=is_order)
        payload = _json(response) if response.content else {}
        if response.status_code != 200:
            detail = str(payload.get("msg1") or "").strip()
            code = str(payload.get("msg_cd") or "")
            text = f"KIS 응답 코드 {response.status_code}." + (f" {detail}" if detail else "")
            if code == RATE_LIMIT_CODE or RATE_LIMIT_TEXT in detail:
                # 요청이 받아들여지지 않은 것이므로 주문은 나가지 않았다. 신규 주문을 멈출 이유가 아니다.
                raise KisApiError(text, code=RATE_LIMIT_CODE, rejected=True)
            raise KisApiError(text, code=code, uncertain=is_order)
        if str(payload.get("rt_cd")) != "0":
            message = str(payload.get("msg1") or "KIS가 요청을 거절했습니다.").strip()
            raise KisApiError(message, code=str(payload.get("msg_cd") or ""), rejected=True)
        return payload, str(response.headers.get("tr_cont") or "").strip()

    def _send(
        self,
        method: str,
        path: str,
        *,
        headers: dict,
        params: dict | None = None,
        json_body: dict | None = None,
        is_order: bool,
    ) -> httpx.Response:
        self._throttle()
        try:
            with httpx.Client(base_url=self.credentials.base_url, timeout=TIMEOUT_SECONDS, transport=_transport) as client:
                return client.request(
                    method,
                    path,
                    headers=headers,
                    params=params,
                    content=json.dumps(json_body, ensure_ascii=False).encode("utf-8") if json_body is not None else None,
                )
        except httpx.HTTPError as error:
            raise KisApiError(f"KIS에 연결하지 못했습니다. {type(error).__name__}", uncertain=is_order) from error

    def _throttle(self) -> None:
        # 초당 호출 한도는 앱 키마다 따로 있으므로, 사용자마다 따로 센다.
        interval = MIN_INTERVAL_SECONDS.get(self.credentials.mode, 0.5)
        bucket = f"{self.credentials.mode}:{_key_hint(self.credentials.app_key)}"
        with _lock:
            last = _last_call.get(bucket)
            now = time.monotonic()
            if last is not None and now - last < interval:
                self._sleep(interval - (now - last))
            _last_call[bucket] = time.monotonic()

    def _token_file(self, hint: str) -> Path:
        return self.token_dir / f"kis_{self.credentials.mode}_{hint}_token.json"

    def _read_token_file(self, hint: str) -> tuple[str, datetime] | None:
        path = self._token_file(hint)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return str(data["access_token"]), datetime.fromisoformat(data["expires_at"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _write_token_file(self, hint: str, token: str, expires_at: datetime) -> None:
        try:
            self.token_dir.mkdir(parents=True, exist_ok=True)
            self._token_file(hint).write_text(
                json.dumps({"access_token": token, "expires_at": expires_at.isoformat()}),
                encoding="utf-8",
            )
        except OSError:
            pass


def _key_hint(app_key: str) -> str:
    return hashlib.sha256(app_key.encode("utf-8")).hexdigest()[:12]


def _token_expiry(payload: dict, now: datetime) -> datetime:
    text = str(payload.get("access_token_token_expired") or "").strip()
    if text:
        try:
            return datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=KST)
        except ValueError:
            pass
    seconds = _to_int(payload.get("expires_in"))
    if seconds:
        return now + timedelta(seconds=seconds)
    return now + timedelta(hours=1)


def _receipt(body: dict) -> OrderReceipt:
    """공식 예제 기준 주문 응답은 대문자 키(ODNO), 정정취소 응답은 소문자 키(odno)다."""
    output = next(iter(_rows(body.get("output"))), {})

    def field(name: str) -> str:
        return str(output.get(name) or output.get(name.lower()) or "").strip()

    order_no = field("ODNO")
    if not order_no:
        raise KisApiError("KIS 주문 응답에 주문번호(ODNO)가 없습니다.", uncertain=True)
    return OrderReceipt(
        order_no=order_no,
        org_no=field("KRX_FWDG_ORD_ORGNO"),
        ordered_at=field("ORD_TMD"),
        message=str(body.get("msg1") or "").strip(),
    )


def _json(response: httpx.Response) -> dict:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _rows(value: object) -> list[dict]:
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    return []


def _to_won(value: object) -> int:
    text = str(value or "").strip().replace(",", "")
    try:
        return int(Decimal(text).quantize(Decimal("1"), rounding=ROUND_HALF_UP)) if text else 0
    except ArithmeticError:
        return 0


def _to_float(value: object) -> float:
    try:
        return float(str(value or "0").strip().replace(",", "") or 0)
    except ValueError:
        return 0.0


def _to_int(value: object) -> int | None:
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    try:
        return int(float(text))
    except ValueError:
        return None
