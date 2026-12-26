"""Shared sidebar, bundle resolution, Buffett indicator, and footer components."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import data_sources as ds
from .formatting import _heat_color, fmt_market_cap, render_metric_card
from .report_builder import _report_cache, _show_chart


@dataclass(frozen=True)
class Loaders:
    """Cached loader callables supplied by main.py (keeps Streamlit caching in main)."""

    listing: Callable[..., Any]
    bundle: Callable[..., Any]
    nominal_gdp: Callable[..., Any]
    buffett_history: Callable[..., Any]
    investor_flow: Callable[..., Any]
    company_overview: Callable[..., Any]
    company_consensus: Callable[..., Any]
    screening_data: Callable[..., Any]
    us_screening_basics: Callable[..., Any]
    us_screening_details: Callable[..., Any]
    fx_rates: Callable[..., Any] | None = None
    market_multiples: Callable[..., Any] | None = None


def _clear_selection() -> None:
    for key in ("selected_code", "selected_name", "selected_market"):
        st.session_state.pop(key, None)


def _open_company_overview() -> None:
    """Navigate to the company overview page."""
    st.session_state["page"] = "기업 개요"



def render_sidebar(loaders: Loaders) -> tuple[str, str, str] | None:
    st.sidebar.title("📈 Stock Valuation")
    page = st.sidebar.radio(
        "페이지",
        ["대시보드", "기술적 분석", "기업 개요", "종목 스크리닝", "세부 재무 정보", "밸류에이션", "AI 시나리오", "계산기준"],
        key="page",
    )

    if page == "계산기준":
        st.sidebar.divider()
        st.sidebar.caption("데이터: FinanceDataReader · Naver Finance · Yahoo Finance")
        return page, "", ""

    if page == "종목 스크리닝":
        st.sidebar.divider()
        st.sidebar.caption("시가총액 상위 종목을 필터링합니다.")
        return page, "", ""

    st.sidebar.divider()
    market_group = st.sidebar.radio(
        "시장",
        ["한국", "미국"],
        horizontal=True,
        key="market_group",
        on_change=_clear_selection,
    )
    region = "US" if market_group == "미국" else "KR"

    st.sidebar.subheader("종목 검색")

    try:
        listing = loaders.listing(region)
    except Exception as exc:
        st.sidebar.error(f"종목 목록을 불러오지 못했습니다: {exc}")
        return None

    if listing.empty:
        st.sidebar.error("종목 목록이 비어 있습니다.")
        return None

    listing_source = str(listing.attrs.get("listing_source", "live"))
    if listing_source == "snapshot":
        st.sidebar.warning(
            "실시간 종목 목록을 불러오지 못해 내장 스냅샷을 사용 중입니다."
        )
    elif listing_source == "mixed":
        failed = ", ".join(listing.attrs.get("listing_failed_markets", []) or [])
        st.sidebar.warning(
            f"일부 시장 목록을 불러오지 못해 스냅샷으로 보완했습니다: {failed}"
        )

    query = st.sidebar.text_input(
        "종목명 또는 코드",
        placeholder=(
            "예: Apple, AAPL" if region == "US" else "예: 삼성전자, 005930"
        ),
        key="stock_query",
    )

    if query.strip():
        matches = ds.search_stocks(listing, query)
        if matches.empty:
            st.sidebar.warning("검색 결과가 없습니다.")
        else:
            labels = [f"{row.Name} ({row.Code}) · {row.Market}" for row in matches.itertuples()]
            selected_index = st.sidebar.selectbox(
                "검색 결과",
                options=range(len(labels)),
                format_func=lambda index: labels[index],
                key=f"search_result_{query}",
            )
            if st.sidebar.button("조회", type="primary", width="stretch"):
                row = matches.iloc[selected_index]
                st.session_state["selected_code"] = str(row["Code"])
                st.session_state["selected_name"] = str(row["Name"])
                st.session_state["selected_market"] = str(row["Market"])

    if "selected_code" not in st.session_state:
        st.sidebar.caption("종목을 검색한 뒤 조회 버튼을 눌러주세요.")
        st.sidebar.divider()
        st.sidebar.caption("데이터: FinanceDataReader · Naver Finance · Yahoo Finance")
        return None

    code = st.session_state["selected_code"]
    name = st.session_state.get("selected_name", code)
    market = st.session_state.get("selected_market", "")

    st.sidebar.success(f"선택됨: {name} ({code})")
    if st.sidebar.button("선택 해제", width="stretch"):
        for key in ("selected_code", "selected_name", "selected_market"):
            st.session_state.pop(key, None)
        st.rerun()

    st.sidebar.divider()
    st.sidebar.caption("데이터: FinanceDataReader · Naver Finance · Yahoo Finance")
    return page, code, market



def get_bundle(loaders: Loaders, code: str, market: str) -> ds.StockBundle | None:
    region = "US" if str(market).upper() == "US" else "KR"
    try:
        listing = loaders.listing(region)
    except Exception as exc:
        st.error(f"종목 목록을 불러오지 못했습니다: {exc}")
        return None

    rows = listing[listing["Code"] == code]
    if rows.empty:
        st.error(f"종목 코드 {code}를 찾을 수 없습니다.")
        return None
    row = rows.iloc[0]
    industry = str(row.get("Industry", "") or "")
    peers: tuple[str, ...] = ()
    if region == "US" and "Industry" in listing.columns and industry:
        peer_rows = listing[
            (listing["Industry"] == industry) & (listing["Code"] != code)
        ]
        peers = tuple(peer_rows["Code"].head(6).tolist())

    try:
        return loaders.bundle(
            code,
            str(row["Name"]),
            str(row["Market"]),
            float(row["Close"]) if pd.notna(row["Close"]) else 0.0,
            float(row["Marcap"]) if pd.notna(row["Marcap"]) else 0.0,
            float(row["Stocks"]) if pd.notna(row["Stocks"]) else 0.0,
            peers=peers,
            industry=industry,
            reuters_code=str(row.get("ReutersCode", "") or ""),
            cache_version="2026-12-05",
        )
    except Exception as exc:
        st.error(f"데이터를 불러오는 중 오류가 발생했습니다: {type(exc).__name__} - {exc}")
        return None



_BUFFETT_GDP_FALLBACK: dict[str, tuple[float, int]] = {
    "US": (30_769_700_000_000.0, 2025),
    "KR": (2_663_342_600_000_000.0, 2025),
}



def _buffett_region(value: str) -> str:
    text = str(value or "").strip().upper()
    if text in {"KR", "KOR", "KOSPI", "KOSDAQ", "KONEX"}:
        return "KR"
    if text in {"US", "USA", "NASDAQ", "NYSE", "AMEX", "S&P500", "SP500"}:
        return "US"
    return "US" if "US" in text else "KR"



def render_buffett_indicator(loaders: Loaders, region: str) -> None:
    """Market-cap to GDP ratio for the selected market (Buffett Indicator)."""
    region = _buffett_region(region)
    listing = None
    try:
        listing = loaders.listing(region)
    except Exception:
        listing = None

    market_cap = float("nan")
    cap_source = ""
    if (
        listing is not None
        and not listing.empty
        and "Marcap" in listing.columns
    ):
        market_cap = float(
            pd.to_numeric(listing["Marcap"], errors="coerce").sum()
        )
        cap_source = "live"

    if pd.isna(market_cap) or market_cap <= 0:
        fallback_cap = ds.snapshot_market_cap(region)
        if pd.notna(fallback_cap) and fallback_cap > 0:
            market_cap = fallback_cap
            cap_source = "snapshot"

    gdp, gdp_year = loaders.nominal_gdp(region)
    gdp_source = "World Bank 연간"
    if pd.isna(gdp) or gdp <= 0:
        fallback_gdp = _BUFFETT_GDP_FALLBACK.get(region)
        if fallback_gdp is not None:
            gdp, gdp_year = fallback_gdp
            gdp_source = "World Bank 연간 · 내장 스냅샷"

    ratio = market_cap / gdp if pd.notna(gdp) and gdp > 0 else float("nan")
    history = loaders.buffett_history(region)
    recent_average = (
        float(history["ratio"].tail(10).mean())
        if history is not None and not history.empty
        else float("nan")
    )
    market_label = "미국 3대 거래소" if region == "US" else "KOSPI·KOSDAQ·KONEX"
    ratio_color = _heat_color(
        ratio * 100 if pd.notna(ratio) else float("nan"),
        recent_average,
        max(abs(recent_average) * 0.5, 20) if pd.notna(recent_average) else 50,
    )
    ratio_note = (
        f"최근 10년 평균 {recent_average:.0f}% 대비"
        if pd.notna(recent_average)
        else "장기 평균 데이터 없음"
    )
    warning = ""
    if pd.isna(market_cap) or market_cap <= 0:
        warning = (
            "시장 시가총액 데이터를 불러오지 못해 버핏 지수를 계산할 수 없습니다. "
            "잠시 후 새로고침하거나 네트워크 연결을 확인하세요."
        )
    _report_cache()["buffett"] = {
        "market_cap": market_cap,
        "gdp": gdp,
        "gdp_year": gdp_year,
        "ratio": ratio,
        "recent_average": recent_average,
        "market_label": market_label,
        "cap_source": cap_source,
        "gdp_source": gdp_source,
        "warning": warning,
    }

    st.subheader("시장 전체 밸류에이션 — 버핏 지수")
    if warning:
        st.warning(warning)
        return

    cap_label = market_label
    if cap_source == "snapshot":
        cap_label = f"{market_label} · 내장 스냅샷"
        st.info(
            "실시간 시가총액을 불러오지 못해 내장 스냅샷의 시가총액 합계를 "
            "사용했습니다."
        )
    columns = st.columns(3)
    with columns[0]:
        render_metric_card(
            "시장 시가총액", fmt_market_cap(market_cap), note=cap_label
        )
    with columns[1]:
        render_metric_card(
            f"명목 GDP ({gdp_year})" if gdp_year else "명목 GDP",
            fmt_market_cap(gdp),
            note=gdp_source,
        )
    with columns[2]:
        render_metric_card(
            "버핏 지수",
            f"{ratio * 100:,.1f}%" if pd.notna(ratio) else "-",
            color=ratio_color,
            note=ratio_note,
            accent=pd.notna(ratio),
        )
    st.caption("색상: 최근 10년 평균 대비 낮음(파랑) → 평균(검정) → 높음(빨강)")
    st.caption(
        f"{market_label} 시가총액 ÷ 명목 GDP. 100%를 넘으면 시장 규모가 GDP보다 큽니다. "
        "국가별 이익 구조·금리·상장 구조에 따라 적정 수준이 달라 절대 기준으로 쓰지 마세요. "
        f"GDP: World Bank {gdp_year or '-'} 연간 명목 GDP(현지 통화). "
        "자세한 계산 기준은 '계산기준 > 버핏 지수'를 참고하세요."
    )

    try:
        multiples = (
            loaders.market_multiples(region)
            if loaders.market_multiples
            else ds.fetch_market_valuation_multiples(region)
        )
    except Exception:
        multiples = []

    if multiples:
        title_suffix = "KOSPI · KOSDAQ" if region == "KR" else "S&P 500 · NASDAQ 100 · Dow 30 · Russell 2000"
        st.markdown(f"**시장별 PER · PBR ({title_suffix})**")
        cards: list[tuple[str, str, str]] = []
        for item in multiples:
            market_name = str(item.get("market", ""))
            per_v = item.get("per", float("nan"))
            pbr_v = item.get("pbr", float("nan"))
            per_str = f"{per_v:,.2f}배" if pd.notna(per_v) else "-"
            pbr_str = f"{pbr_v:,.2f}배" if pd.notna(pbr_v) else "-"
            if region == "KR":
                div_v = item.get("div_yield", float("nan"))
                div_str = f" · 배당 {div_v:,.2f}%" if pd.notna(div_v) else ""
                note = f"KRX {item.get('as_of', '')}{div_str}".strip()
            else:
                note = str(item.get("source", "Yahoo"))
            cards.append((f"{market_name} PER", per_str, note))
            cards.append((f"{market_name} PBR", pbr_str, note))

        for start in range(0, len(cards), 4):
            row_cards = cards[start : start + 4]
            m_cols = st.columns(4)
            for col, (label, val_str, note) in zip(m_cols, row_cards):
                with col:
                    render_metric_card(label, val_str, note=note)
        _report_cache()["buffett"]["market_multiples"] = multiples

    if history is not None and not history.empty:
        st.markdown("**장기 추이 (연간, World Bank)**")
        figure = go.Figure()
        figure.add_trace(
            go.Scatter(
                x=history["year"],
                y=history["ratio"],
                mode="lines+markers",
                name="World Bank 연간",
                line=dict(color="#8b1e2d", width=2.4),
                marker=dict(size=4, color="#8b1e2d"),
                hovertemplate="%{x}년 · %{y:.1f}%<extra></extra>",
            )
        )
        if pd.notna(ratio):
            current_year = pd.Timestamp.today().year
            last_year = int(history["year"].max())
            if current_year <= last_year:
                current_year = last_year + 1
            figure.add_trace(
                go.Scatter(
                    x=[current_year],
                    y=[ratio * 100],
                    mode="markers",
                    name="현재(앱 산식)",
                    marker=dict(
                        size=13,
                        symbol="diamond",
                        color="#d97706",
                        line=dict(width=1, color="#92400e"),
                    ),
                    hovertemplate="현재(앱 산식) · %{y:.1f}%<extra></extra>",
                )
            )
        figure.add_hline(
            y=recent_average,
            line_dash="dot",
            line_color="#6b7280",
            annotation_text=f"최근 10년 평균 {recent_average:.0f}%",
            annotation_position="top left",
            annotation_font_size=10,
        )
        figure.add_hline(
            y=100,
            line_dash="dash",
            line_color="#d1d5db",
            annotation_text="100%",
            annotation_position="bottom right",
            annotation_font_size=10,
        )
        figure.update_layout(
            height=330,
            margin=dict(l=8, r=8, t=30, b=8),
            hovermode="x unified",
            legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0),
        )
        figure.update_xaxes(dtick=5, tickformat="d")
        figure.update_yaxes(ticksuffix="%")
        _show_chart(
            figure,
            width="stretch",
            config={"displayModeBar": False},
            key=f"buffett_history_{region}",
        )
        st.caption(
            "World Bank의 상장기업 시가총액/GDP 연간 시계열입니다. "
            "주황 다이아몬드는 현재 앱 산식(거래소 합계 ÷ GDP)으로, World Bank의 자국 상장기업 기준과 "
            "범위가 달라 같은 선상에서 직접 비교할 때는 차이를 감안하세요."
        )


def render_fx_rates(loaders: Loaders) -> None:
    """Render 4 KRW-based exchange rate cards (USD, EUR, JPY, CNY)."""
    st.subheader("환율 정보 (원화 기준)")
    try:
        rows = loaders.fx_rates() if loaders.fx_rates else ds.fetch_fx_rates()
    except Exception:
        rows = []

    if not rows:
        st.warning("환율 정보를 불러오지 못했습니다.")
        return

    cols = st.columns(len(rows))
    traded_at = ""
    for col, item in zip(cols, rows):
        rate = float(item["rate"])
        change = item.get("change", float("nan"))
        change_pct = item.get("change_pct", float("nan"))
        if pd.notna(change) and pd.notna(change_pct):
            delta_text: str | None = f"{float(change):+,.2f}원 ({float(change_pct):+.2f}%)"
        elif pd.notna(change):
            delta_text = f"{float(change):+,.2f}원"
        else:
            delta_text = None
        col.metric(
            str(item["label"]),
            f"{rate:,.2f}원",
            delta=delta_text,
            border=True,
        )
        if not traded_at and item.get("traded_at"):
            traded_at = str(item["traded_at"])

    if traded_at:
        st.caption(f"기준: 하나은행 매매기준율 · {traded_at[:16].replace('T', ' ')}")


def _render_footer() -> None:
    st.markdown(
        "<div style='text-align:center; color:#888; padding:2rem 0 1rem;'>"
        "Programmed by changhoon"
        "</div>",
        unsafe_allow_html=True,
    )

