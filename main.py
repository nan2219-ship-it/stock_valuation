"""Stock Valuation Streamlit entrypoint.

Responsibilities kept in this file:
- st.set_page_config and global metric CSS hook
- @st.cache_data loader wrappers (all data caching lives here)
- main() page routing
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import logging

import pandas as pd
import streamlit as st

import data_sources as ds
from ui.components import Loaders, _render_footer, get_bundle, render_sidebar
from ui.formatting import apply_metric_css
from ui.pages.ai_scenario import render_ai_scenario
from ui.pages.company_overview import render_company_overview
from ui.pages.dashboard import render_dashboard
from ui.pages.financials import render_financials
from ui.pages.methodology import render_methodology
from ui.pages.screener import (
    _screen_kr_row,
    _screen_us_basic,
    _screen_us_detail,
    _screen_us_row,
    render_screener,
)
from ui.pages.technical_analysis import render_chart_analysis
from ui.pages.valuation import render_valuation

st.set_page_config(page_title="Stock Valuation", page_icon="📈", layout="wide")
apply_metric_css()

logger = logging.getLogger(__name__)
BUNDLE_CACHE_VERSION = "2026-12-05"


def _run_screening_pool(items: list, worker, label: str) -> tuple[list[dict], int]:
    """Run screening fetchers in a thread pool, logging and counting failures."""

    def _safe(item):
        try:
            return worker(item), False
        except Exception as exc:
            logger.warning("%s screening fetch failed: %s", label, exc)
            return None, True

    with ThreadPoolExecutor(max_workers=4) as pool:
        mapped = list(pool.map(_safe, items))
    results = [res for res, failed in mapped if not failed and res]
    failed_count = sum(1 for _, failed in mapped if failed)
    return results, failed_count


# ---------------------------------------------------------------------------
# Cached data loaders
# ---------------------------------------------------------------------------
@st.cache_data(ttl=3600, show_spinner=False)
def load_listing(region: str = "KR") -> pd.DataFrame:
    if str(region).upper() == "US":
        return ds.get_us_listing()
    return ds.get_krx_listing()



@st.cache_data(ttl=86400, show_spinner=False)
def load_nominal_gdp(region: str) -> tuple[float, int]:
    return ds.fetch_nominal_gdp(region)



@st.cache_data(ttl=86400, show_spinner=False)
def load_buffett_history(region: str) -> pd.DataFrame:
    return ds.fetch_buffett_history(region)



@st.cache_data(ttl=3600, show_spinner="재무 데이터를 불러오는 중입니다...")
def load_bundle(
    code: str,
    name: str,
    market: str,
    price: float,
    market_cap: float,
    shares: float,
    peers: tuple[str, ...] = (),
    industry: str = "",
    reuters_code: str = "",
    cache_version: str = BUNDLE_CACHE_VERSION,
) -> ds.StockBundle:
    return ds.build_bundle(
        code,
        name,
        market,
        price,
        market_cap,
        shares,
        peers=peers,
        industry=industry,
        reuters_code=reuters_code,
    )



@st.cache_data(ttl=3600, show_spinner="미국 상위 종목 시세를 불러오는 중입니다...")
def load_us_screening_basics(size: int = 150) -> pd.DataFrame:
    listing = load_listing("US").copy()
    if listing.empty:
        return pd.DataFrame()
    listing["Marcap"] = pd.to_numeric(listing["Marcap"], errors="coerce")
    listing = (
        listing.dropna(subset=["Marcap"])
        .sort_values("Marcap", ascending=False)
        .head(size)
    )
    rows = [row for _, row in listing.iterrows()]
    results, failed_count = _run_screening_pool(rows, _screen_us_basic, "US basic")
    frame = pd.DataFrame(results)
    frame.attrs["failed_count"] = failed_count
    for column in ("MarketCap", "PER", "PBR", "DividendYield", "Shares"):
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame



@st.cache_data(ttl=86400, show_spinner=False)
def load_us_screening_details(
    entries: tuple[tuple[str, float, float], ...]
) -> pd.DataFrame:
    results, failed_count = _run_screening_pool(
        list(entries),
        lambda entry: _screen_us_detail(entry[0], entry[1], entry[2]),
        "US detail",
    )
    frame = pd.DataFrame(results)
    frame.attrs["failed_count"] = failed_count
    for column in ("ROE", "OpMargin", "DebtRatio", "PEG", "EPSGrowth"):
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame



@st.cache_data(ttl=3600, show_spinner="상위 종목 지표를 불러오는 중입니다...")
def load_screening_data(region: str, universe_size: int) -> pd.DataFrame:
    listing = load_listing(region).copy()
    if listing.empty:
        return pd.DataFrame()
    listing["Marcap"] = pd.to_numeric(listing["Marcap"], errors="coerce")
    listing = (
        listing.dropna(subset=["Marcap"])
        .sort_values("Marcap", ascending=False)
        .head(universe_size)
    )
    rows = [row for _, row in listing.iterrows()]
    fetch = _screen_us_row if region == "US" else _screen_kr_row
    results, failed_count = _run_screening_pool(rows, fetch, f"{region} screening")
    frame = pd.DataFrame(results)
    frame.attrs["failed_count"] = failed_count
    for column in (
        "MarketCap",
        "PER",
        "PBR",
        "ROE",
        "OpMargin",
        "DebtRatio",
        "DividendYield",
        "PEG",
    ):
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame



@st.cache_data(ttl=3600, show_spinner=False)
def load_investor_flow(code: str) -> pd.DataFrame:
    return ds.fetch_naver_investor_flow(code)



@st.cache_data(ttl=3600, show_spinner=False)
def load_company_overview(region: str, reuters_code: str) -> dict:
    if region == "US" and reuters_code:
        return ds.fetch_naver_us_overview(reuters_code)
    if region == "KR" and reuters_code:
        return ds.fetch_naver_kr_overview(reuters_code)
    return {}



@st.cache_data(ttl=3600, show_spinner=False)
def load_company_consensus(region: str, code: str, reuters_code: str) -> dict:
    if region == "US" and reuters_code:
        return ds.fetch_naver_us_consensus(reuters_code)
    return ds.fetch_naver_domestic_consensus(code)


@st.cache_data(ttl=1800, show_spinner=False)
def load_fx_rates() -> list[dict[str, float | str]]:
    return ds.fetch_fx_rates()


@st.cache_data(ttl=3600, show_spinner=False)
def load_market_multiples(region: str) -> list[dict[str, float | str]]:
    return ds.fetch_market_valuation_multiples(region)


# ---------------------------------------------------------------------------
# Main routing
# ---------------------------------------------------------------------------
def main() -> None:
    loaders = Loaders(
        listing=load_listing,
        bundle=load_bundle,
        nominal_gdp=load_nominal_gdp,
        buffett_history=load_buffett_history,
        investor_flow=load_investor_flow,
        company_overview=load_company_overview,
        company_consensus=load_company_consensus,
        screening_data=load_screening_data,
        us_screening_basics=load_us_screening_basics,
        us_screening_details=load_us_screening_details,
        fx_rates=load_fx_rates,
        market_multiples=load_market_multiples,
    )
    selection = render_sidebar(loaders)
    if selection is None:
        st.title("Stock Valuation")
        st.info("왼쪽 사이드바에서 종목명(예: 삼성전자) 또는 종목코드를 검색하고 **조회**를 눌러주세요.")
        st.markdown(
            """
            **제공 기능**
            - **대시보드**: 현재가, 시가총액, PER/PBR, 주가 추이, 실적·컨센서스
            - **기술적 분석**: 5·20·60·120일선, 골든/데드크로스, RSI, 볼린저 밴드
            - **종목 스크리닝**: PER/PBR/ROE/마진/부채비율/배당/PEG 필터
            - **세부 재무 정보**: 손익계산서, 재무상태표, 현금흐름표, 주요 재무비율
            - **밸류에이션**: DCF(FCFF), RIM, EV/EBITDA와 민감도 분석
            - **AI 시나리오**: 구글/Gemini 추천 조건 붙여넣기 및 보수·중립·낙관·민감도 분석
            - **계산기준**: 모델별 계산식, 입력 항목 설명, 데이터 출처
            """
        )
        _render_footer()
        return

    page, code, market = selection
    if page == "종목 스크리닝":
        render_screener(loaders)
        _render_footer()
        return

    if page == "계산기준":
        render_methodology()
        _render_footer()
        return

    bundle = get_bundle(loaders, code, market)
    if bundle is None:
        return

    if page == "대시보드":
        render_dashboard(bundle, loaders)
    elif page == "기술적 분석":
        render_chart_analysis(bundle, loaders)
    elif page == "기업 개요":
        render_company_overview(bundle, loaders)
    elif page == "세부 재무 정보":
        render_financials(bundle)
    elif page == "밸류에이션":
        render_valuation(bundle)
    elif page == "AI 시나리오":
        render_ai_scenario(bundle)
    _render_footer()



if __name__ == "__main__":
    main()
