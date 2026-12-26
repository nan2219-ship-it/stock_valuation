"""Formatting, currency/unit conversion, colors, and metric cards."""
from __future__ import annotations

import html

import pandas as pd
import streamlit as st


def apply_metric_css() -> None:
    """Match native metric typography to the custom metric cards and allow wrapping."""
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
        [data-testid="stHorizontalBlock"]:has(.sv-metric-card, [data-testid="stMetric"]) {
            align-items: stretch !important;
        }
        [data-testid="stHorizontalBlock"]:has(.sv-metric-card, [data-testid="stMetric"]) > [data-testid="stColumn"] {
            display: flex !important;
            flex-direction: column !important;
            align-self: stretch !important;
        }
        [data-testid="stHorizontalBlock"]:has(.sv-metric-card, [data-testid="stMetric"]) > [data-testid="stColumn"] > div,
        [data-testid="stHorizontalBlock"]:has(.sv-metric-card, [data-testid="stMetric"]) > [data-testid="stColumn"] [data-testid="stVerticalBlock"]:has(.sv-metric-card, [data-testid="stMetric"]),
        [data-testid="stHorizontalBlock"] [data-testid="stLayoutWrapper"]:has(.sv-metric-card, [data-testid="stMetric"]),
        [data-testid="stHorizontalBlock"] [data-testid="stElementContainer"]:has(.sv-metric-card, [data-testid="stMetric"]),
        [data-testid="stHorizontalBlock"] [data-testid="stMarkdown"]:has(.sv-metric-card),
        [data-testid="stHorizontalBlock"] [data-testid="stMarkdownContainer"]:has(.sv-metric-card) {
            flex: 1 1 auto !important;
            height: 100% !important;
            display: flex !important;
            flex-direction: column !important;
        }
        .sv-metric-card {
            flex: 1 1 auto !important;
            height: 100% !important;
            display: flex !important;
            flex-direction: column !important;
            box-sizing: border-box !important;
        }
        .sv-metric-note {
            margin-top: auto !important;
            padding-top: 0.45rem !important;
        }
        [data-testid="stHorizontalBlock"] [data-testid="stMetric"] {
            flex: 1 1 auto !important;
            height: 100% !important;
            box-sizing: border-box !important;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def _currency() -> str:
    return st.session_state.get("_currency", "KRW")



def _set_currency(currency: str | None) -> None:
    st.session_state["_currency"] = (
        "USD" if str(currency or "").upper() == "USD" else "KRW"
    )



def _usd() -> bool:
    return _currency() == "USD"



def unit_label() -> str:
    return "백만 달러" if _usd() else "억원"



def unit_scale() -> float:
    return 1e6 if _usd() else 1e8



def fmt_eok(value: float, digits: int = 0) -> str:
    if value is None or pd.isna(value):
        return "-"
    if _usd():
        if abs(value) >= 1e12:
            return f"${value / 1e12:,.2f}T"
        if abs(value) >= 1e9:
            return f"${value / 1e9:,.2f}B"
        return f"${value / 1e6:,.1f}M"
    return f"{value / 1e8:,.{digits}f}억원"



def fmt_won(value: float) -> str:
    if value is None or pd.isna(value):
        return "-"
    if _usd():
        return f"${value:,.2f}"
    return f"{value:,.0f}원"



def fmt_price(value: float) -> str:
    return fmt_won(value)



def price_number_format() -> str:
    return "{:,.2f}" if _usd() else "{:,.0f}"



def fmt_market_cap(value: float) -> str:
    if value is None or pd.isna(value):
        return "-"
    if _usd():
        if abs(value) >= 1e12:
            return f"${value / 1e12:,.2f}T"
        if abs(value) >= 1e9:
            return f"${value / 1e9:,.1f}B"
        return f"${value / 1e6:,.1f}M"
    if abs(value) >= 1e12:
        return f"{value / 1e12:,.1f}조원"
    return f"{value / 1e8:,.0f}억원"



def fmt_pct(value: float, digits: int = 1, signed: bool = False) -> str:
    if value is None or pd.isna(value):
        return "-"
    sign = "+" if signed else ""
    return f"{value * 100:{sign}.{digits}f}%"



def fmt_multiple(value: float, digits: int = 1) -> str:
    if value is None or pd.isna(value):
        return "-"
    return f"{value:,.{digits}f}배"



def _upside_color(value: float) -> str:
    """Red for downside, gray for 0-10%, green for 10%+ upside."""
    if value is None or pd.isna(value):
        return "#6B7280"
    if value < 0:
        return "#DC2626"
    if value < 0.10:
        return "#6B7280"
    if value < 0.20:
        return "#16A34A"
    return "#15803D"



def _recommendation_color(score: float) -> str:
    """Color a 1-5 recommendation score from sell (red) to buy (green)."""
    if score is None or pd.isna(score):
        return "#6B7280"
    if score <= 2.5:
        return "#DC2626"
    if score <= 3.5:
        return "#6B7280"
    if score <= 4.5:
        return "#16A34A"
    return "#15803D"



def metric_color_style(key: str, color: str) -> str:
    return (
        f"<style>.st-key-{key} [data-testid='stMetricValue'] "
        f"{{ color: {color} !important; }}</style>"
    )



def _heat_color(value: float, baseline: float, span: float) -> str:
    """Blue below the baseline, black at it, red above it."""
    if (
        value is None
        or baseline is None
        or pd.isna(value)
        or pd.isna(baseline)
        or not span
        or span <= 0
    ):
        return "#111827"
    offset = max(-1.0, min(1.0, (float(value) - float(baseline)) / float(span)))
    if offset < 0:
        start, end, weight = (17, 24, 39), (29, 78, 216), -offset
    else:
        start, end, weight = (17, 24, 39), (185, 28, 28), offset
    red, green, blue = (
        round(start[i] + (end[i] - start[i]) * weight) for i in range(3)
    )
    return f"#{red:02x}{green:02x}{blue:02x}"



def render_metric_card(
    label: str,
    value: str,
    color: str = "#111827",
    note: str = "",
    accent: bool = False,
) -> None:
    """Metric-style card whose value can be tinted by a valuation heat color."""
    border = color if accent else "#e5e7eb"
    width = "2px" if accent else "1px"
    st.markdown(
        f"""
        <div class="sv-metric-card" style="border:{width} solid {border}; border-radius:0.65rem;
                    padding:0.85rem 1rem 1.15rem 1rem; background:#ffffff; min-height:96px;">
          <div style="font-size:0.82rem; color:#6b7280;">{html.escape(label)}</div>
          <div style="font-size:1.75rem; font-weight:700; color:{color};
                      line-height:1.25; margin-top:0.2rem;">{html.escape(value)}</div>
          <div class="sv-metric-note" style="font-size:0.72rem; color:#9ca3af; margin-top:0.25rem;">
            {html.escape(note)}
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


NAVER_UNITS = {
    "매출액": "매출액(억원)",
    "영업이익": "영업이익(억원)",
    "당기순이익": "당기순이익(억원)",
    "지배주주순이익": "지배주주순이익(억원)",
    "비지배주주순이익": "비지배주주순이익(억원)",
}

NAVER_PERCENT = {"영업이익률", "순이익률", "ROE", "부채비율", "당좌비율", "유보율"}

NAVER_MULTIPLE = {"PER", "PBR"}

NAVER_WON = {"EPS", "BPS", "주당배당금"}


def naver_display(df: pd.DataFrame, consensus: set[str]) -> pd.DataFrame:
    """Format Naver summary financial table with units and consensus markers."""
    if df is None or df.empty:
        return pd.DataFrame()
    labels = [NAVER_UNITS.get(item, item) for item in df.index]
    columns = [f"{column}{' (E)' if column in consensus else ''}" for column in df.columns]
    display = pd.DataFrame(index=labels, columns=columns, dtype=object)
    for item, label in zip(df.index, labels):
        for column, display_column in zip(df.columns, columns):
            value = df.loc[item, column]
            if pd.isna(value):
                text = "-"
            elif item in NAVER_PERCENT:
                text = f"{value:.2f}%"
            elif item in NAVER_MULTIPLE:
                text = f"{value:.2f}배"
            elif item in NAVER_WON:
                text = f"{value:,.0f}원"
            else:
                text = f"{value:,.0f}"
            display.loc[label, display_column] = text
    return display

