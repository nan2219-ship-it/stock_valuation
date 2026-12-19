"""한국 주식 재무정보 + 밸류에이션 대시보드.

실행:
    streamlit run main.py

데이터: FinanceDataReader(주가/종목), Naver Finance(투자지표/컨센서스),
        Yahoo Finance(상세 재무제표)
"""

from __future__ import annotations

from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
import html
import re

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.offline import get_plotlyjs
import streamlit as st
from ui.pages.valuation import render_valuation
from ui.pages.technical_analysis import render_chart_analysis
from ui.pages.dashboard import render_dashboard
from ui.pages.screener import (
    _screen_kr_row,
    _screen_us_basic,
    _screen_us_detail,
    _screen_us_row,
    render_screener,
)
from ui.pages.financials import render_financials
from ui.pages.company_overview import render_company_overview
from ui.pages.methodology import render_methodology
from ui.components import (
    Loaders,
    _buffett_region,
    _render_footer,
    get_bundle,
    render_buffett_indicator,
    render_sidebar,
)
from ui.defaults import (
    CURRENT_YEAR,
    ALTERNATIVE_HELP,
    BIOTECH_KEYWORDS,
    CYCLICAL_KEYWORDS,
    EV_ALT_REASONS,
    FINANCIAL_KEYWORDS,
    PBR_ALT_REASONS,
    PER_ALT_REASONS,
    REIT_KEYWORDS,
    SECTOR_EBITDA_BANDS,
    _annual_growth_points,
    _clip,
    _ebitda_series,
    _latest,
    _latest_any,
    _naver_actual,
    _naver_consensus_value,
    _series,
    _status_multiple,
    alternative_multiples,
    classify_industry,
    compute_defaults,
    compute_pegr,
    ddm_reference,
    default_dcf_inputs,
    default_ev_inputs,
    default_rim_inputs,
    ebitda_cycle_default,
    ebitda_volatility,
    forward_metrics,
    tangible_equity,
)
from ui.report_builder import (
    _report_table,
    _report_metrics,
    _chart_cache,
    _report_cache,
    _show_chart,
    _cached_chart,
    _report_chart,
    _report_caption,
    _report_note,
    _report_sensitivity,
    _report_document,
    _render_report_ui,
)
from ui.technical import (
    _rsi,
    _obv,
    _mfi,
    _mfi_zone,
    _fmt_shares,
    _net_buy_streak,
    _last_cross,
    _ma_alignment,
    _rsi_zone,
    _band_zone,
    _atr,
    _pivot_points,
    _cluster_zones,
    _best_trendline,
    _trendline_value,
    _technical_buy_zone,
    _technical_level_data,
    _render_buy_zone,
)
from ui.formatting import (
    _currency,
    _set_currency,
    _usd,
    unit_label,
    unit_scale,
    fmt_eok,
    fmt_won,
    fmt_price,
    price_number_format,
    fmt_market_cap,
    fmt_pct,
    fmt_multiple,
    _upside_color,
    _recommendation_color,
    metric_color_style,
    _heat_color,
    render_metric_card,
)

import data_sources as ds
import valuation as val

st.set_page_config(page_title="Stock Valuation", page_icon="📈", layout="wide")

# Match native metric typography to the custom Buffett/PEGR cards and let long
# values wrap instead of being clipped in narrow columns.
st.markdown(
    """
    <style>
    [data-testid="stMetricValue"] {
        font-size: 1.75rem;
        line-height: 1.25;
        overflow: visible;
        white-space: normal;
        overflow-wrap: anywhere;
    }
    [data-testid="stMetricValue"] > div {
        overflow: visible !important;
        white-space: normal !important;
        text-overflow: clip !important;
        overflow-wrap: anywhere;
    }
    [data-testid="stMetricValue"] p {
        white-space: normal !important;
        overflow-wrap: anywhere;
    }
    [data-testid="stMetricLabel"] {
        font-size: 0.82rem;
    }
    </style>
    """,
    unsafe_allow_html=True,
)



# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------


































# Charts rendered on the current page are kept in session state so the report
# builder can reuse the exact same figures instead of re-implementing charts.


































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
    cache_version: str = "2026-12-05",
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


# ---------------------------------------------------------------------------
# Data extraction helpers
# ---------------------------------------------------------------------------
































# ---------------------------------------------------------------------------
# Statement tables
# ---------------------------------------------------------------------------


















# ---------------------------------------------------------------------------
# UI components
# ---------------------------------------------------------------------------






















































# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------





















# ---------------------------------------------------------------------------
# Methodology
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------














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

    def _safe(row: pd.Series):
        try:
            return _screen_us_basic(row)
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_safe, rows))
    frame = pd.DataFrame([item for item in results if item])
    for column in ("MarketCap", "PER", "PBR", "DividendYield", "Shares"):
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame


@st.cache_data(ttl=86400, show_spinner=False)
def load_us_screening_details(
    entries: tuple[tuple[str, float, float], ...]
) -> pd.DataFrame:
    def _safe(entry: tuple[str, float, float]):
        code, shares, per = entry
        try:
            return _screen_us_detail(code, shares, per)
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_safe, entries))
    frame = pd.DataFrame([item for item in results if item])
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

    def _safe(row: pd.Series):
        try:
            return fetch(row)
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_safe, rows))
    frame = pd.DataFrame([item for item in results if item])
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
    _render_footer()


if __name__ == "__main__":
    main()
