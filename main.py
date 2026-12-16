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

CURRENT_YEAR = pd.Timestamp.today().year


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------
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


def _report_table(frame: pd.DataFrame | None) -> str:
    if frame is None or frame.empty:
        return "<p class='meta'>데이터 없음</p>"
    return frame.to_html(index=False, border=0, classes="rpt", escape=True)


def _report_metrics(items: list[tuple[str, str]]) -> str:
    cells = "".join(
        "<div class='metric'>"
        f"<div class='l'>{html.escape(str(label))}</div>"
        f"<div class='v'>{html.escape(str(value))}</div>"
        "</div>"
        for label, value in items
    )
    return f"<div class='metrics'>{cells}</div>"


# Charts rendered on the current page are kept in session state so the report
# builder can reuse the exact same figures instead of re-implementing charts.
def _chart_cache() -> dict[str, go.Figure]:
    cache = st.session_state.get("_report_chart_cache")
    if not isinstance(cache, dict):
        cache = {}
        st.session_state["_report_chart_cache"] = cache
    return cache


def _report_cache() -> dict[str, object]:
    cache = st.session_state.get("_report_data_cache")
    if not isinstance(cache, dict):
        cache = {}
        st.session_state["_report_data_cache"] = cache
    return cache


def _show_chart(figure: go.Figure, key: str | None = None, **kwargs) -> None:
    if key:
        _chart_cache()[key] = figure
    st.plotly_chart(figure, **kwargs)


def _cached_chart(key: str) -> go.Figure | None:
    figure = _chart_cache().get(key)
    return figure if isinstance(figure, go.Figure) else None


def _report_chart(
    figure: go.Figure | None,
    caption: str | None = None,
) -> str:
    if figure is None:
        return ""
    try:
        chart_html = figure.to_html(
            full_html=False,
            include_plotlyjs=False,
            config={"displayModeBar": False, "responsive": True},
            default_width="100%",
        )
    except Exception:
        return ""
    note = (
        f"<p class='note'>{html.escape(str(caption))}</p>"
        if caption
        else ""
    )
    return f"<div class='chart'>{chart_html}</div>{note}"


def _report_caption(text: str) -> str:
    return f"<p class='note'>{html.escape(str(text))}</p>"


def _report_note(title: str, lines: list[str]) -> str:
    items = "".join(f"<li>{html.escape(str(line))}</li>" for line in lines)
    return (
        f"<div class='note-box'><b>{html.escape(title)}</b>"
        f"<ul>{items}</ul></div>"
    )


def _report_sensitivity(frame: pd.DataFrame, index_label: str = "") -> str:
    if frame is None or frame.empty:
        return "<p class='meta'>민감도 분석 결과가 없습니다.</p>"
    display = frame.copy()
    for column in display.columns:
        display[column] = display[column].map(
            lambda value: fmt_price(value) if pd.notna(value) else "-"
        )
    display.insert(0, index_label or "구분", display.index)
    return _report_table(display.reset_index(drop=True))


def _report_document(
    title: str,
    subtitle: str,
    sections: list[tuple[str, str]],
) -> str:
    stamp = pd.Timestamp.now().strftime("%Y-%m-%d %H:%M")
    body = "".join(
        f"<section><h2>{html.escape(name)}</h2>{content}</section>"
        for name, content in sections
    )
    plotly_script = (
        f"<script>{get_plotlyjs()}</script>"
        if "plotly-graph-div" in body
        else ""
    )
    return f"""<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8">
<title>{html.escape(title)}</title>
<style>
body{{font-family:'Malgun Gothic','Apple SD Gothic Neo',sans-serif;max-width:1100px;margin:24px auto;padding:0 18px;color:#111827;line-height:1.55;}}
h1{{font-size:26px;margin:0 0 4px;border-bottom:3px solid #8b1e2d;padding-bottom:10px;}}
h2{{font-size:19px;color:#8b1e2d;margin:30px 0 10px;border-bottom:1px solid #e5e7eb;padding-bottom:6px;}}
h3{{font-size:14px;color:#374151;margin:18px 0 6px;}}
.meta{{color:#6b7280;font-size:12px;}}
.metrics{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin:12px 0 18px;}}
.metric{{border:1px solid #e5e7eb;border-radius:6px;padding:10px 12px;background:#fafafa;}}
.metric .l{{font-size:11px;color:#6b7280;margin-bottom:4px;}}
.metric .v{{font-size:17px;font-weight:700;}}
table.rpt{{width:100%;border-collapse:collapse;font-size:12px;margin:8px 0 18px;}}
table.rpt th{{background:#f3f4f6;border:1px solid #d1d5db;padding:6px 8px;text-align:left;}}
table.rpt td{{border:1px solid #e5e7eb;padding:6px 8px;vertical-align:top;}}
table.rpt tr:nth-child(even) td{{background:#fafafa;}}
.chart{{width:100%;margin:10px 0 4px;}}
.note{{color:#4b5563;font-size:12px;line-height:1.55;margin:4px 0 14px;}}
.note-box{{background:#f9fafb;border-left:3px solid #8b1e2d;padding:10px 14px;margin:10px 0 16px;font-size:12.5px;}}
.note-box ul{{margin:6px 0 0 18px;padding:0;}}
.note-box li{{margin:2px 0;}}
@media print{{body{{margin:0;max-width:none;padding:0;}} h2{{page-break-after:avoid;}} table.rpt{{page-break-inside:avoid;}} .chart{{page-break-inside:avoid;}}}}
</style>{plotly_script}</head><body>
<h1>{html.escape(title)}</h1>
<div class="meta">{html.escape(subtitle)} · 생성 {stamp}</div>
{body}
</body></html>"""


def _render_report_ui(
    prefix: str,
    title: str,
    subtitle: str,
    specs: list[dict[str, object]],
) -> None:
    st.divider()
    with st.expander("📄 결과 문서로 저장 (HTML)"):
        st.caption(
            "저장할 항목을 선택하세요. 기본값은 전체 선택입니다. "
            "차트와 설명 주석이 함께 포함되며, 내려받은 HTML을 브라우저에서 열고 "
            "인쇄 → PDF 저장을 선택하면 PDF로도 보관할 수 있습니다."
        )
        selected: list[dict[str, object]] = []
        columns = st.columns(3)
        for index, spec in enumerate(specs):
            with columns[index % 3]:
                if st.checkbox(
                    str(spec["label"]),
                    value=True,
                    key=f"report_{prefix}_{spec['key']}",
                ):
                    selected.append(spec)
        if not selected:
            st.info("저장할 항목을 하나 이상 선택하세요.")
            return
        sections: list[tuple[str, str]] = []
        for spec in selected:
            try:
                content = spec["builder"]()  # type: ignore[operator]
            except Exception as exc:
                content = f"<p class='meta'>생성 오류: {html.escape(str(exc))}</p>"
            sections.append((str(spec["label"]), str(content)))
        document = _report_document(title, subtitle, sections)
        st.download_button(
            "HTML 다운로드",
            document.encode("utf-8"),
            file_name=f"{prefix}_report_{pd.Timestamp.now():%Y%m%d_%H%M}.html",
            mime="text/html",
            key=f"download_{prefix}",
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
        <div style="border:{width} solid {border}; border-radius:0.65rem;
                    padding:0.85rem 1rem; background:#ffffff; min-height:96px;">
          <div style="font-size:0.82rem; color:#6b7280;">{html.escape(label)}</div>
          <div style="font-size:1.75rem; font-weight:700; color:{color};
                      line-height:1.25; margin-top:0.2rem;">{html.escape(value)}</div>
          <div style="font-size:0.72rem; color:#9ca3af; margin-top:0.25rem;">
            {html.escape(note)}
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_scenario_chart(
    names: list[str],
    prices: list[float],
    current_price: float,
    key: str,
) -> None:
    if not names or not prices:
        return
    colors = {"Bear": "#ef4444", "Base": "#3b82f6", "Bull": "#10b981"}
    figure = go.Figure(
        go.Bar(
            x=prices,
            y=names,
            orientation="h",
            marker_color=[colors.get(name, "#6b7280") for name in names],
            text=[fmt_price(price) for price in prices],
            textposition="outside",
        )
    )
    figure.add_vline(
        x=current_price,
        line_dash="dash",
        line_color="#111827",
        annotation_text="현재가",
        annotation_position="top",
    )
    figure.update_layout(
        height=320,
        margin=dict(l=10, r=30, t=30, b=10),
        xaxis_title=f"적정주가 ({'달러' if _usd() else '원'})",
        yaxis=dict(categoryorder="array", categoryarray=list(reversed(names))),
        showlegend=False,
    )
    _show_chart(figure, width="stretch", key=key)


SECTOR_EBITDA_BANDS = [
    (("semiconductor",), 0.30, "반도체"),
    (("technology hardware", "computer hardware", "storage"), 0.22, "IT 하드웨어"),
    (("software", "internet", "information technology services"), 0.18, "소프트웨어·인터넷"),
    (("auto manufacturers", "auto parts"), 0.22, "자동차"),
    (("chemical",), 0.30, "화학·소재"),
    (("steel", "metals"), 0.30, "철강·금속"),
    (("oil & gas", "refining"), 0.35, "에너지·정유"),
    (("marine shipping", "shipping", "airlines"), 0.35, "해운·운송"),
    (("utilities",), 0.10, "유틸리티"),
    (("telecom",), 0.10, "통신"),
    (("packaged foods", "beverages", "household"), 0.10, "필수소비재"),
    (("drug manufacturers", "biotechnology", "medical"), 0.22, "제약·바이오"),
    (("retail", "discount stores"), 0.15, "유통"),
]


def ebitda_cycle_default(bundle: ds.StockBundle) -> tuple[float, str]:
    """Return a heuristic +/- EBITDA cycle band and its label."""
    industry = str(getattr(bundle.profile, "industry", "") or "").lower()
    for keywords, band, label in SECTOR_EBITDA_BANDS:
        if any(keyword in industry for keyword in keywords):
            return band, f"{label} · ±{band * 100:.0f}%"
    market = str(bundle.profile.market).upper()
    if market == "KOSDAQ":
        return 0.20, "KOSDAQ 시장 기본 (업종 정보 없음) · ±20%"
    if market == "KOSPI":
        return 0.15, "KOSPI 시장 기본 (업종 정보 없음) · ±15%"
    if industry:
        return 0.15, f"{bundle.profile.industry} · 기본 ±15%"
    return 0.15, "업종 정보 없음 · 기본 ±15%"


def ebitda_volatility(bundle: ds.StockBundle) -> tuple[float, list[float]]:
    """Return sample stdev of recent YoY EBITDA changes and the changes."""
    annual = bundle.annual
    if annual is None or annual.empty or "EBITDA" not in annual.columns:
        return float("nan"), []
    series = pd.to_numeric(annual["EBITDA"], errors="coerce").dropna().sort_index()
    series = series[series > 0].tail(6)
    changes = series.pct_change().dropna()
    if len(changes) < 2:
        return float("nan"), changes.tolist()
    return float(np.std(changes, ddof=1)), changes.tolist()


def _clip(value: float, low: float, high: float, fallback: float) -> float:
    if value is None or pd.isna(value):
        return fallback
    return float(min(max(value, low), high))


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
def _latest(df: pd.DataFrame | None, column: str) -> float:
    if df is None or df.empty or column not in df.columns:
        return float("nan")
    series = pd.to_numeric(df[column], errors="coerce").dropna()
    if series.empty:
        return float("nan")
    return float(series.sort_index().iloc[-1])


def _latest_any(frames: list[pd.DataFrame], column: str) -> float:
    for frame in frames:
        value = _latest(frame, column)
        if not pd.isna(value):
            return value
    return float("nan")


def _status_multiple(value: float, reason: str) -> tuple[str, str]:
    """Format a multiple, or N/M with the reason it is unavailable."""
    if value is None or pd.isna(value):
        return "N/M", reason
    return fmt_multiple(value), ""


FINANCIAL_KEYWORDS = (
    "은행", "보험", "증권", "금융", "bank", "insurance", "financial",
    "capital markets", "asset management",
)
REIT_KEYWORDS = ("리츠", "부동산", "reit", "real estate")
BIOTECH_KEYWORDS = (
    "바이오", "제약", "biotech", "biotechnology", "pharmaceutical", "drug",
)
CYCLICAL_KEYWORDS = (
    "반도체", "화학", "철강", "조선", "해운", "정유", "semiconductor",
    "chemical", "steel", "shipbuilding", "shipping", "oil", "gas", "materials",
)


def classify_industry(industry: str) -> str:
    """Map a free-text industry label to a broad valuation regime."""
    text = str(industry or "").lower()
    if any(keyword in text for keyword in FINANCIAL_KEYWORDS):
        return "financial"
    if any(keyword in text for keyword in REIT_KEYWORDS):
        return "reit"
    if any(keyword in text for keyword in BIOTECH_KEYWORDS):
        return "biotech"
    if any(keyword in text for keyword in CYCLICAL_KEYWORDS):
        return "cyclical"
    return "other"


def tangible_equity(
    bundle: ds.StockBundle, defaults: dict[str, float]
) -> float:
    """Book equity excluding goodwill and other intangibles."""
    equity = defaults.get("equity", float("nan"))
    if pd.isna(equity):
        return float("nan")
    intangibles = _latest_any(
        [bundle.quarterly, bundle.annual], "GoodwillAndOtherIntangibleAssets"
    )
    if pd.isna(intangibles):
        parts = [
            value
            for value in (
                _latest_any([bundle.quarterly, bundle.annual], "Goodwill"),
                _latest_any([bundle.quarterly, bundle.annual], "IntangibleAssets"),
            )
            if pd.notna(value)
        ]
        intangibles = sum(parts) if parts else 0.0
    return float(equity) - float(intangibles)


def ddm_reference(
    bundle: ds.StockBundle, defaults: dict[str, float]
) -> tuple[float, str]:
    """Simple Gordon DDM value for dividend-paying financials."""
    dividend = bundle.metrics.get("dividend", float("nan"))
    ke = defaults.get("ke", float("nan"))
    growth = defaults.get("terminal_growth", float("nan"))
    if (
        pd.notna(dividend)
        and dividend > 0
        and pd.notna(ke)
        and pd.notna(growth)
        and ke > growth
    ):
        value = float(dividend) * (1 + growth) / (ke - growth)
        return value, f"Ke {ke * 100:.1f}% · g {growth * 100:.1f}%"
    return float("nan"), ""


def forward_metrics(
    bundle: ds.StockBundle, defaults: dict[str, float], price: float
) -> tuple[int, list[tuple[str, float]]]:
    """Forward PER/PBR/EV-EBITDA using the current-year consensus."""
    year = int(defaults.get("base_year", CURRENT_YEAR))
    eps = defaults.get("consensus_eps", float("nan"))
    bps = defaults.get("consensus_bps", float("nan"))
    ebitda = defaults.get("consensus_ebitda", float("nan"))
    net_debt = defaults.get("net_debt", float("nan"))
    market_cap = bundle.profile.market_cap
    rows: list[tuple[str, float]] = []
    if pd.notna(price) and price > 0 and pd.notna(eps) and eps > 0:
        rows.append(("PER", price / eps))
    if pd.notna(price) and price > 0 and pd.notna(bps) and bps > 0:
        rows.append(("PBR", price / bps))
    if (
        pd.notna(market_cap)
        and market_cap > 0
        and pd.notna(net_debt)
        and pd.notna(ebitda)
        and ebitda > 0
    ):
        rows.append(("EV/EBITDA", (market_cap + net_debt) / ebitda))
    return year, rows


def alternative_multiples(
    bundle: ds.StockBundle, defaults: dict[str, float]
) -> list[tuple[str, str]]:
    """Fallback multiples used when PER/PBR/EV/EBITDA are unavailable."""
    market_cap = bundle.profile.market_cap
    if pd.isna(market_cap) or market_cap <= 0:
        return []
    revenue = defaults.get("revenue", float("nan"))
    ebit = defaults.get("ebit", float("nan"))
    net_debt = defaults.get("net_debt", float("nan"))
    total_assets = _latest_any([bundle.quarterly, bundle.annual], "TotalAssets")
    values: list[tuple[str, str]] = []
    if pd.notna(revenue) and revenue > 0:
        values.append(("P/S", fmt_multiple(market_cap / revenue)))
        if pd.notna(net_debt):
            values.append(
                ("EV/Sales", fmt_multiple((market_cap + net_debt) / revenue))
            )
    if pd.notna(total_assets) and total_assets > 0:
        values.append(("P/A", fmt_multiple(market_cap / total_assets)))
    if pd.notna(ebit) and ebit > 0 and pd.notna(net_debt):
        values.append(("EV/EBIT", fmt_multiple((market_cap + net_debt) / ebit)))
    tangible = tangible_equity(bundle, defaults)
    if pd.notna(tangible) and tangible > 0:
        values.append(("P/TBV", fmt_multiple(market_cap / tangible)))
    return values


ALTERNATIVE_HELP = {
    "P/S": "시가총액 ÷ 매출. 적자·저마진 기업의 상대가치 참고 지표",
    "EV/Sales": "(시가총액 + 순차입금) ÷ 매출. EBITDA가 음수일 때 유용",
    "P/A": "시가총액 ÷ 총자산. 자본잠식 기업의 자산 대비 평가",
    "EV/EBIT": "(시가총액 + 순차입금) ÷ 영업이익. EBITDA 대신 EBIT 기준",
    "P/TBV": "시가총액 ÷ 유형자본(자기자본 − 무형자산). 무형자산이 큰 기업 보조",
}
PER_ALT_REASONS = {
    "P/S": "EPS 적자 → PER 대신 매출 기준",
    "EV/Sales": "이익 적자 → PER 대신 기업가치/매출 기준",
}
PBR_ALT_REASONS = {
    "P/S": "자본잠식 → PBR 대신 매출 기준",
    "P/A": "자본잠식 → PBR 대신 총자산 기준",
    "P/TBV": "무형자산 제외 유형자본 기준",
}
EV_ALT_REASONS = {
    "P/S": "EBITDA 적자 → EV/EBITDA 대신 매출 기준",
    "EV/Sales": "EBITDA 적자 → 기업가치/매출 기준",
    "EV/EBIT": "EBITDA 음수 → EBIT 기준",
}


def render_alternative_metrics(
    values: list[tuple[str, str]],
    title: str,
    reasons: dict[str, str] | None = None,
) -> None:
    """Show fallback multiples with the reason they replace the primary metric."""
    if not values:
        return
    reasons = reasons or {}
    st.caption(title)
    columns = st.columns(len(values))
    for column, (label, value) in zip(columns, values):
        reason = reasons.get(label, "대체 밸류에이션 지표")
        column.metric(
            label,
            value,
            help=f"{reason} · {ALTERNATIVE_HELP.get(label, '')}",
            border=True,
        )
        column.caption(reason)
    with st.expander("대체 지표 계산식 보기"):
        rows = [
            f"| {label} | {reasons.get(label, '-')} | "
            f"{ALTERNATIVE_HELP.get(label, '-')} |"
            for label, _ in values
        ]
        st.markdown(
            "| 지표 | 대체 이유 | 계산식 |\n| --- | --- | --- |\n"
            + "\n".join(rows)
        )


def _series(df: pd.DataFrame | None, column: str) -> pd.Series:
    if df is None or df.empty or column not in df.columns:
        return pd.Series(dtype=float)
    return pd.to_numeric(df[column], errors="coerce")


def _ebitda_series(frame: pd.DataFrame | None) -> pd.Series:
    """EBITDA series, falling back to OperatingIncome + D&A when Yahoo omits it."""
    if frame is None or frame.empty:
        return pd.Series(dtype=float)
    index = frame.index
    ebitda = (
        pd.to_numeric(frame["EBITDA"], errors="coerce")
        if "EBITDA" in frame.columns
        else pd.Series(float("nan"), index=index, dtype=float)
    )
    ebit = (
        pd.to_numeric(frame["OperatingIncome"], errors="coerce")
        if "OperatingIncome" in frame.columns
        else pd.Series(float("nan"), index=index, dtype=float)
    )
    depreciation = (
        pd.to_numeric(frame["ReconciledDepreciation"], errors="coerce")
        if "ReconciledDepreciation" in frame.columns
        else pd.Series(float("nan"), index=index, dtype=float)
    )
    derived = ebit + depreciation
    return ebitda.fillna(derived).dropna().sort_index()


def _naver_actual(bundle: ds.StockBundle, item: str) -> float:
    df = bundle.naver_annual
    if df is None or df.empty or item not in df.index:
        return float("nan")
    columns = [c for c in df.columns if c not in bundle.naver_consensus]
    if not columns:
        return float("nan")
    series = pd.to_numeric(df.loc[item, columns], errors="coerce").dropna()
    return float(series.iloc[-1]) if not series.empty else float("nan")


def _naver_consensus_value(bundle: ds.StockBundle, item: str, year: int) -> float:
    """Return a consensus value for a fiscal year (Naver units: 억원)."""
    df = bundle.naver_annual
    if df is None or df.empty or item not in df.index:
        return float("nan")
    for column in df.columns:
        if column not in bundle.naver_consensus:
            continue
        try:
            column_year = int(str(column).split(".")[0])
        except (TypeError, ValueError):
            continue
        if column_year == year:
            value = df.loc[item, column]
            return float(value) if pd.notna(value) else float("nan")
    return float("nan")


def compute_defaults(bundle: ds.StockBundle) -> dict[str, float]:
    """Derive sensible valuation defaults from the latest statements."""
    annual, quarterly = bundle.annual, bundle.quarterly
    profile, metrics = bundle.profile, bundle.metrics
    naver_us = getattr(bundle, "naver_us_financials", {}) or {}

    def naver_us_value(key: str) -> float:
        value = naver_us.get(key, float("nan"))
        return float(value) if pd.notna(value) else float("nan")

    shares = profile.shares
    if pd.isna(shares) or shares <= 0:
        shares = _latest(annual, "DilutedAverageShares")
    if (pd.isna(shares) or shares <= 0) and pd.notna(profile.market_cap) and pd.notna(profile.price) and profile.price > 0:
        shares = profile.market_cap / profile.price
    if pd.isna(shares) or shares <= 0:
        shares = naver_us_value("BasicAverageShares")

    revenue = _latest(annual, "TotalRevenue")
    if pd.isna(revenue):
        revenue = _latest(annual, "OperatingRevenue")
    if pd.isna(revenue):
        gross_profit = _latest(annual, "GrossProfit")
        cost_of_revenue = _latest(annual, "CostOfRevenue")
        if pd.notna(gross_profit) and pd.notna(cost_of_revenue):
            revenue = gross_profit + cost_of_revenue
    if pd.isna(revenue):
        revenue = _naver_actual(bundle, "매출액") * 1e8
    if pd.isna(revenue):
        revenue = naver_us_value("TotalRevenue")

    ebit = _latest(annual, "OperatingIncome")
    if pd.isna(ebit):
        ebit = _naver_actual(bundle, "영업이익") * 1e8
    if pd.isna(ebit):
        ebit = naver_us_value("OperatingIncome")

    net_income = _latest(annual, "NetIncome")
    if pd.isna(net_income):
        net_income = _naver_actual(bundle, "당기순이익") * 1e8
    if pd.isna(net_income):
        net_income = naver_us_value("NetIncome")

    depreciation = _latest(annual, "ReconciledDepreciation")
    if pd.isna(depreciation):
        depreciation = naver_us_value("ReconciledDepreciation")
    if pd.isna(depreciation):
        depreciation = 0.0

    capex = _latest(annual, "CapitalExpenditure")
    if pd.isna(capex):
        capex = naver_us_value("CapitalExpenditure")
    capex = abs(capex) if pd.notna(capex) else 0.0

    annual_ebitda_series = _ebitda_series(annual)
    ebitda = (
        float(annual_ebitda_series.iloc[-1])
        if not annual_ebitda_series.empty
        else ebit + depreciation
    )
    if pd.isna(ebitda):
        ebitda = naver_us_value("EBITDA")

    equity = _latest_any([quarterly, annual], "StockholdersEquity")
    if pd.isna(equity):
        total_assets = _latest_any([quarterly, annual], "TotalAssets")
        total_liabilities = _latest_any(
            [quarterly, annual], "TotalLiabilitiesNetMinorityInterest"
        )
        if pd.isna(total_liabilities):
            total_liabilities = _latest_any([quarterly, annual], "TotalLiabilities")
        if pd.notna(total_assets) and pd.notna(total_liabilities):
            equity = total_assets - total_liabilities
    if pd.isna(equity):
        bps = metrics.get("bps", float("nan"))
        if pd.notna(bps) and pd.notna(shares):
            equity = bps * shares
    if pd.isna(equity):
        equity = naver_us_value("StockholdersEquity")

    debt = _latest_any([quarterly, annual], "TotalDebt")
    if pd.isna(debt):
        debt_ratio = _naver_actual(bundle, "부채비율")
        if pd.notna(debt_ratio) and pd.notna(equity):
            debt = equity * debt_ratio / 100
    if pd.isna(debt):
        debt = naver_us_value("TotalDebt")

    cash = _latest_any([quarterly, annual], "CashCashEquivalentsAndShortTermInvestments")
    if pd.isna(cash):
        cash = _latest_any([quarterly, annual], "CashAndCashEquivalents")
    if pd.isna(cash):
        cash = naver_us_value("CashCashEquivalentsAndShortTermInvestments")
    if pd.isna(cash):
        cash = 0.0

    net_debt = (debt if pd.notna(debt) else 0.0) - cash

    # --- margins ---------------------------------------------------------
    ebit_margin = ebit / revenue if pd.notna(revenue) and revenue > 0 and pd.notna(ebit) else 0.10
    normalized_margins: list[float] = []
    if annual is not None and not annual.empty:
        for _, row in annual.tail(3).iterrows():
            past_revenue = row.get("TotalRevenue")
            past_ebit = row.get("OperatingIncome")
            if (
                pd.notna(past_revenue)
                and past_revenue > 0
                and pd.notna(past_ebit)
            ):
                normalized_margins.append(past_ebit / past_revenue)
    normalized_margin = (
        float(np.mean(normalized_margins))
        if normalized_margins
        else ebit_margin
    )
    normalized_margin = float(np.clip(normalized_margin, -1.0, 1.0))
    da_pct = depreciation / revenue if pd.notna(revenue) and revenue > 0 else 0.0
    capex_pct_latest = capex / revenue if pd.notna(revenue) and revenue > 0 else 0.0
    capex_ratios: list[float] = []
    if annual is not None and not annual.empty:
        for _, row in annual.tail(3).iterrows():
            past_revenue = row.get("TotalRevenue")
            past_capex = row.get("CapitalExpenditure")
            if (
                pd.notna(past_revenue)
                and past_revenue > 0
                and pd.notna(past_capex)
            ):
                capex_ratios.append(abs(float(past_capex)) / float(past_revenue))
    capex_pct = (
        float(np.mean(capex_ratios)) if len(capex_ratios) >= 2 else capex_pct_latest
    )

    nwc_ratios: list[float] = []
    for _, row in annual.tail(3).iterrows():
        row_revenue = row.get("TotalRevenue")
        current_assets = row.get("CurrentAssets")
        current_liabilities = row.get("CurrentLiabilities")
        if (
            pd.notna(row_revenue)
            and row_revenue > 0
            and pd.notna(current_assets)
            and pd.notna(current_liabilities)
        ):
            nwc_ratios.append((current_assets - current_liabilities) / row_revenue)
    nwc_pct = float(np.mean(nwc_ratios)) if nwc_ratios else 0.0
    nwc_pct = _clip(nwc_pct, -0.5, 0.5, 0.0)

    # --- growth ----------------------------------------------------------
    revenue_series = _series(annual, "TotalRevenue").dropna().sort_index()
    if len(revenue_series) >= 2:
        first, last = revenue_series.iloc[0], revenue_series.iloc[-1]
        span_years = (revenue_series.index[-1] - revenue_series.index[0]).days / 365.25
        if first > 0 and span_years > 0:
            growth = (last / first) ** (1 / span_years) - 1
        else:
            growth = 0.03
    else:
        growth = 0.03
    growth = _clip(growth, -0.10, 0.30, 0.03)

    # --- current-year consensus ------------------------------------------
    us_consensus = getattr(bundle, "consensus", {}) or {}
    forecast_year = (
        int(pd.Timestamp(annual.index[-1]).year) + 1
        if annual is not None and not annual.empty
        else CURRENT_YEAR
    )
    if us_consensus:
        try:
            forecast_year = int(us_consensus.get("year") or forecast_year)
        except (TypeError, ValueError):
            pass
        consensus_revenue = float(us_consensus.get("revenue", float("nan")))
        consensus_ebit = float(us_consensus.get("ebit", float("nan")))
        consensus_growth = float(us_consensus.get("growth", float("nan")))
        consensus_margin = float(us_consensus.get("margin", float("nan")))
        consensus_source = str(us_consensus.get("source", "Yahoo"))
    else:
        consensus_revenue = _naver_consensus_value(bundle, "매출액", forecast_year) * 1e8
        consensus_ebit = _naver_consensus_value(bundle, "영업이익", forecast_year) * 1e8
        consensus_growth = (
            consensus_revenue / revenue - 1
            if pd.notna(revenue) and revenue > 0 and pd.notna(consensus_revenue) and consensus_revenue > 0
            else float("nan")
        )
        consensus_margin = (
            consensus_ebit / consensus_revenue
            if pd.notna(consensus_revenue) and consensus_revenue > 0 and pd.notna(consensus_ebit)
            else float("nan")
        )
        consensus_source = "Naver"
    # Ignore obviously broken consensus rows and fall back to historical data.
    has_consensus = (
        pd.notna(consensus_revenue)
        and consensus_revenue > 0
        and pd.notna(consensus_ebit)
        and pd.notna(consensus_growth)
        and -0.5 <= consensus_growth <= 3.0
        and pd.notna(consensus_margin)
        and -0.5 <= consensus_margin <= 0.8
    )
    if not has_consensus:
        consensus_revenue = consensus_ebit = consensus_growth = consensus_margin = float("nan")

    # --- tax rate --------------------------------------------------------
    tax_rates: list[float] = []
    for _, row in annual.tail(5).iterrows():
        pretax = row.get("PretaxIncome")
        tax = row.get("TaxProvision")
        if pd.notna(pretax) and pd.notna(tax) and pretax > 0:
            tax_rates.append(tax / pretax)
    average_tax = float(np.mean(tax_rates[-3:])) if tax_rates else float("nan")
    # 세액공제 등으로 유효세율이 비정상적으로 낮으면 법인세율 22%를 기본값으로 사용
    tax_rate = average_tax if pd.notna(average_tax) and 0.10 <= average_tax <= 0.40 else 0.22

    # --- LTM / 정상화 EBITDA ---------------------------------------------
    ebitda_ltm = ebitda
    quarterly_ebitda = _ebitda_series(quarterly)
    if len(quarterly_ebitda) >= 4:
        ebitda_ltm = float(quarterly_ebitda.tail(4).sum())

    ebitda_3y = (
        float(annual_ebitda_series.tail(3).mean())
        if len(annual_ebitda_series) >= 2
        else ebitda
    )

    # 5-year mid-cycle EBITDA: average margin applied to current revenue.
    ebitda_margins: list[float] = []
    if annual is not None and not annual.empty and "TotalRevenue" in annual.columns:
        for date, past_ebitda in annual_ebitda_series.tail(5).items():
            past_revenue = annual.loc[date, "TotalRevenue"]
            if (
                pd.notna(past_revenue)
                and past_revenue > 0
                and pd.notna(past_ebitda)
            ):
                ebitda_margins.append((past_ebitda / past_revenue, past_ebitda))
    if len(ebitda_margins) >= 2:
        midcycle_margin = float(np.mean([item[0] for item in ebitda_margins]))
        ebitda_midcycle = midcycle_margin * revenue if pd.notna(revenue) else ebitda_3y
    else:
        ebitda_midcycle = ebitda_3y

    # --- ROE / payout ----------------------------------------------------
    equity_series = _series(annual, "StockholdersEquity").dropna().sort_index()
    if len(equity_series) >= 2:
        average_equity = float((equity_series.iloc[-1] + equity_series.iloc[-2]) / 2)
    else:
        average_equity = equity
    roe = (
        net_income / average_equity
        if pd.notna(average_equity) and average_equity > 0 and pd.notna(net_income)
        else float("nan")
    )
    if pd.isna(roe):
        roe = _naver_actual(bundle, "ROE") / 100
    if pd.isna(roe):
        roe = naver_us_value("ROE")
    roe = _clip(roe, -0.20, 0.60, 0.10)

    dps = metrics.get("dividend", float("nan"))
    eps = _naver_actual(bundle, "EPS")
    if pd.isna(eps):
        eps = metrics.get("eps", float("nan"))
    if pd.isna(eps):
        eps = naver_us_value("BasicEPS")
    payout = dps / eps if pd.notna(dps) and pd.notna(eps) and eps > 0 else 0.20
    payout = _clip(payout, 0.0, 1.0, 0.20)

    # --- consensus anchors for RIM / EV/EBITDA ---------------------------
    equity_annual = _latest(annual, "StockholdersEquity")
    if pd.isna(equity_annual) or equity_annual <= 0:
        equity_annual = equity
    if us_consensus:
        consensus_net_income = float(
            us_consensus.get("net_income", float("nan"))
        )
        consensus_eps = float(us_consensus.get("eps", float("nan")))
        consensus_bps = float(us_consensus.get("bps", float("nan")))
        consensus_dps = float(us_consensus.get("dps", float("nan")))
        consensus_payout = float(us_consensus.get("payout", float("nan")))
    else:
        consensus_net_income = _naver_consensus_value(bundle, "당기순이익", forecast_year) * 1e8
        consensus_eps = _naver_consensus_value(bundle, "EPS", forecast_year)
        consensus_bps = _naver_consensus_value(bundle, "BPS", forecast_year)
        consensus_dps = _naver_consensus_value(bundle, "주당배당금", forecast_year)
        consensus_payout = (
            consensus_dps / consensus_eps
            if pd.notna(consensus_dps)
            and pd.notna(consensus_eps)
            and consensus_eps > 0
            and consensus_dps >= 0
            else float("nan")
        )
    has_consensus_rim = (
        pd.notna(consensus_net_income)
        and consensus_net_income > 0
        and pd.notna(equity_annual)
        and equity_annual > 0
    )
    rim_book_value = equity_annual if has_consensus_rim else equity
    rim_roe_start = (
        consensus_net_income / rim_book_value if has_consensus_rim else roe
    )
    rim_roe_start_average = roe
    if has_consensus_rim:
        average_payout = (
            consensus_payout
            if pd.notna(consensus_payout) and 0 <= consensus_payout <= 1
            else payout
        )
        projected_equity = rim_book_value + consensus_net_income * (
            1 - average_payout
        )
        average_equity = (rim_book_value + projected_equity) / 2
        if average_equity > 0:
            rim_roe_start_average = consensus_net_income / average_equity
    rim_payout = (
        consensus_payout
        if has_consensus_rim
        and pd.notna(consensus_payout)
        and 0.0 <= consensus_payout <= 1.0
        else payout
    )
    consensus_ebitda = (
        consensus_ebit + da_pct * consensus_revenue
        if has_consensus
        and pd.notna(consensus_ebit)
        and pd.notna(consensus_revenue)
        and consensus_revenue > 0
        else float("nan")
    )

    # --- multi-year consensus -------------------------------------------
    consensus_years: dict[int, dict[str, float]] = {}
    if has_consensus:
        consensus_years[forecast_year] = {
            "source": consensus_source,
            "revenue": consensus_revenue,
            "ebit": consensus_ebit,
            "margin": consensus_margin,
            "eps": consensus_eps,
            "net_income": consensus_net_income,
            "dps": consensus_dps,
            "payout": consensus_payout,
            "bps": consensus_bps,
        }
    rolling_bps = (
        consensus_bps
        if pd.notna(consensus_bps)
        else (
            equity / shares
            if pd.notna(equity) and pd.notna(shares) and shares > 0
            else float("nan")
        )
    )
    current_dps = metrics.get("dividend", float("nan"))
    base_margin = consensus_margin if pd.notna(consensus_margin) else ebit_margin
    for estimate in getattr(bundle, "consensus_estimates", []) or []:
        try:
            year = int(estimate.get("year"))
        except (TypeError, ValueError):
            continue
        if year < forecast_year or year in consensus_years:
            continue
        est_revenue_raw = estimate.get("revenue")
        has_revenue = (
            est_revenue_raw is not None
            and pd.notna(est_revenue_raw)
            and float(est_revenue_raw) > 0
        )
        est_revenue = float(est_revenue_raw) if has_revenue else float("nan")
        is_fnguide = str(estimate.get("source", "")).lower() == "fnguide"
        explicit_ebit = estimate.get("ebit")
        explicit_net = estimate.get("net_income")
        explicit_bps = estimate.get("bps")
        est_eps = estimate.get("eps")
        if est_eps is None or pd.isna(est_eps):
            if (
                is_fnguide
                and explicit_net is not None
                and pd.notna(explicit_net)
                and pd.notna(shares)
                and shares > 0
            ):
                est_eps = float(explicit_net) / shares
            else:
                est_eps = float("nan")
        else:
            est_eps = float(est_eps)
        if (
            not has_revenue
            and explicit_ebit is None
            and explicit_net is None
            and pd.isna(est_eps)
        ):
            continue
        if has_revenue:
            if explicit_ebit is not None and pd.notna(explicit_ebit):
                est_ebit = float(explicit_ebit)
                est_margin = est_ebit / est_revenue
            else:
                if not is_fnguide and pd.notna(est_eps) and est_eps <= 0:
                    continue
                est_margin = (
                    base_margin if pd.notna(base_margin) else ebit_margin
                )
                est_ebit = (
                    est_revenue * est_margin
                    if pd.notna(est_margin)
                    else float("nan")
                )
        else:
            est_ebit = (
                float(explicit_ebit)
                if explicit_ebit is not None and pd.notna(explicit_ebit)
                else float("nan")
            )
            est_margin = float("nan")
        if not is_fnguide and pd.notna(est_eps) and est_eps <= 0:
            continue
        est_net = (
            est_eps * shares
            if pd.notna(est_eps) and pd.notna(shares)
            else (
                float(explicit_net)
                if explicit_net is not None and pd.notna(explicit_net)
                else float("nan")
            )
        )
        if pd.notna(est_eps) and est_eps > 0:
            est_payout = (
                consensus_payout
                if pd.notna(consensus_payout)
                and 0 <= consensus_payout <= 1
                else (current_dps / est_eps if pd.notna(current_dps) else payout)
            )
        else:
            est_payout = 0.0
        if pd.isna(est_payout) or not 0 <= est_payout <= 1:
            est_payout = payout
        if pd.notna(rolling_bps) and pd.notna(est_eps):
            est_bps = rolling_bps + est_eps * (1 - est_payout)
        elif explicit_bps is not None and pd.notna(explicit_bps):
            est_bps = float(explicit_bps)
        else:
            est_bps = float("nan")
        consensus_years[year] = {
            "source": "FnGuide" if is_fnguide else "Yahoo",
            "revenue": float(est_revenue),
            "ebit": float(est_ebit) if pd.notna(est_ebit) else float("nan"),
            "margin": float(est_margin) if pd.notna(est_margin) else float("nan"),
            "eps": est_eps,
            "net_income": float(est_net) if pd.notna(est_net) else float("nan"),
            "dps": (
                float(consensus_dps)
                if pd.notna(consensus_dps)
                else (float(current_dps) if pd.notna(current_dps) else float("nan"))
            ),
            "payout": float(est_payout),
            "bps": float(est_bps) if pd.notna(est_bps) else float("nan"),
        }
        if pd.notna(est_bps):
            rolling_bps = est_bps

    # --- discount rates --------------------------------------------------
    market_key = str(profile.market).upper()
    if market_key == "KOSPI":
        ke = 0.09
    elif market_key == "US":
        ke = 0.085
    else:
        ke = 0.11
    equity_mv = profile.market_cap if pd.notna(profile.market_cap) and profile.market_cap > 0 else equity
    debt_value = debt if pd.notna(debt) and debt > 0 else 0.0
    if pd.notna(equity_mv) and equity_mv > 0:
        total_capital = equity_mv + debt_value
        wacc = (equity_mv / total_capital) * ke + (debt_value / total_capital) * 0.045 * (1 - tax_rate)
    else:
        wacc = ke
    wacc = _clip(wacc, 0.05, 0.20, ke)

    roe_terminal = max(ke, min(roe * 0.7, ke + 0.03))
    roe_terminal = _clip(roe_terminal, -0.10, 0.50, ke)

    # 현재 시장 배수를 그대로 쓰면 적정주가가 현재가와 같아지므로,
    # 기본 목표배수는 시장 구분에 따른 관행값을 사용하고 현재 배수는 별도로 보여준다.
    if market_key == "KOSPI":
        ev_multiple = 7.0
    elif market_key == "US":
        ev_multiple = 20.0
    else:
        ev_multiple = 9.0
    terminal_growth = 0.03 if market_key == "US" else 0.02

    return {
        "revenue": revenue,
        "ebit": ebit,
        "net_income": net_income,
        "ebitda": ebitda,
        "ebitda_ltm": ebitda_ltm,
        "ebitda_3y": ebitda_3y,
        "ebitda_midcycle": ebitda_midcycle,
        "depreciation": depreciation,
        "capex": capex,
        "equity": equity,
        "debt": debt,
        "cash": cash,
        "net_debt": net_debt,
        "shares": shares,
        "tax_rate": tax_rate,
        "growth": growth,
        "ebit_margin": ebit_margin,
        "da_pct": da_pct,
        "capex_pct": capex_pct,
        "capex_pct_latest": capex_pct_latest,
        "capex_pct_years": len(capex_ratios),
        "nwc_pct": nwc_pct,
        "roe": roe,
        "roe_terminal": roe_terminal,
        "payout": payout,
        "wacc": wacc,
        "ke": ke,
        "terminal_growth": terminal_growth,
        "ev_multiple": ev_multiple,
        "base_year": forecast_year,
        "consensus_revenue": consensus_revenue,
        "consensus_ebit": consensus_ebit,
        "consensus_growth": consensus_growth,
        "consensus_margin": consensus_margin,
        "consensus_source": consensus_source,
        "consensus_net_income": consensus_net_income,
        "consensus_eps": consensus_eps,
        "consensus_bps": consensus_bps,
        "consensus_dps": consensus_dps,
        "consensus_payout": consensus_payout,
        "consensus_years": consensus_years,
        "consensus_ebitda": consensus_ebitda,
        "normalized_margin": normalized_margin,
        "equity_annual": equity_annual,
        "rim_book_value": rim_book_value,
        "rim_roe_start": rim_roe_start,
        "rim_roe_start_average": rim_roe_start_average,
        "rim_payout": rim_payout,
        "has_consensus_rim": has_consensus_rim,
    }


# ---------------------------------------------------------------------------
# Statement tables
# ---------------------------------------------------------------------------
INCOME_ROWS = [
    ("TotalRevenue", "매출액"),
    ("GrossProfit", "매출총이익"),
    ("OperatingIncome", "영업이익"),
    ("EBITDA", "EBITDA"),
    ("ReconciledDepreciation", "감가상각비"),
    ("PretaxIncome", "세전이익"),
    ("TaxProvision", "법인세비용"),
    ("NetIncome", "당기순이익"),
    ("NetIncomeCommonStockholders", "지배주주순이익"),
]

BALANCE_ROWS = [
    ("TotalAssets", "자산총계"),
    ("CurrentAssets", "유동자산"),
    ("CashAndCashEquivalents", "현금성자산"),
    ("AccountsReceivable", "매출채권"),
    ("Inventory", "재고자산"),
    ("NetPPE", "유형자산"),
    ("TotalLiabilities", "부채총계(추정)"),
    ("TotalDebt", "이자부부채"),
    ("CurrentLiabilities", "유동부채"),
    ("LongTermDebt", "장기차입금"),
    ("StockholdersEquity", "자본총계"),
]

CASHFLOW_ROWS = [
    ("OperatingCashFlow", "영업활동현금흐름"),
    ("CapitalExpenditure", "설비투자(Capex)"),
    ("FreeCashFlow", "잉여현금흐름(FCF)"),
]


def _format_period(index_value, quarterly: bool) -> str:
    timestamp = pd.Timestamp(index_value)
    if quarterly:
        return f"{timestamp.year}.{(timestamp.month - 1) // 3 + 1}Q"
    if timestamp.month == 12:
        return f"{timestamp.year}.12"
    return f"{timestamp.year}.{timestamp.month:02d}"


def statement_table(
    df: pd.DataFrame | None,
    row_defs: list[tuple[str, str]],
    periods: int,
    quarterly: bool,
) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()

    work = df.copy()
    if "TotalAssets" in work.columns and "StockholdersEquity" in work.columns:
        work["TotalLiabilities"] = work["TotalAssets"] - work["StockholdersEquity"]
    if "EBITDA" not in work.columns and {"OperatingIncome", "ReconciledDepreciation"} <= set(work.columns):
        work["EBITDA"] = work["OperatingIncome"] + work["ReconciledDepreciation"]

    series: dict[str, pd.Series] = {}
    for field, label in row_defs:
        if field in work.columns:
            values = pd.to_numeric(work[field], errors="coerce").dropna()
            if not values.empty:
                series[label] = values

    if not series:
        return pd.DataFrame()

    table = pd.DataFrame(series).T
    table = table.sort_index(axis=1).iloc[:, -periods:]
    table.columns = [_format_period(column, quarterly) for column in table.columns]
    return table / unit_scale()


def ratio_table(df: pd.DataFrame | None, quarterly: bool) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()

    revenue = _series(df, "TotalRevenue")
    ebit = _series(df, "OperatingIncome")
    net_income = _series(df, "NetIncome")
    ebitda = _series(df, "EBITDA")
    if ebitda.empty:
        ebitda = ebit + _series(df, "ReconciledDepreciation")
    assets = _series(df, "TotalAssets")
    equity = _series(df, "StockholdersEquity")
    current_assets = _series(df, "CurrentAssets")
    current_liabilities = _series(df, "CurrentLiabilities")
    free_cash_flow = _series(df, "FreeCashFlow")
    interest = _series(df, "InterestExpense")

    metrics = {
        "매출 성장률(YoY)": revenue.pct_change(fill_method=None),
        "영업이익률": ebit / revenue,
        "순이익률": net_income / revenue,
        "EBITDA 마진": ebitda / revenue,
        "ROE": net_income / equity,
        "ROA": net_income / assets,
        "부채비율": (assets - equity) / equity,
        "유동비율": current_assets / current_liabilities,
        "FCF 마진": free_cash_flow / revenue,
        "이자보상배율": ebit / interest,
    }
    table = pd.DataFrame(metrics).T.sort_index(axis=1)
    table = table.replace([np.inf, -np.inf], np.nan)
    table.columns = [_format_period(column, quarterly) for column in table.columns]
    return table


def format_ratio_table(table: pd.DataFrame) -> pd.DataFrame:
    display = pd.DataFrame(index=table.index, columns=table.columns, dtype=object)
    for label in table.index:
        for column in table.columns:
            value = table.loc[label, column]
            if pd.isna(value):
                display.loc[label, column] = "-"
            elif label in {"유동비율", "이자보상배율"}:
                display.loc[label, column] = f"{value:.2f}배"
            else:
                display.loc[label, column] = f"{value * 100:.2f}%"
    return display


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


def yoy(df: pd.DataFrame | None, column: str) -> float:
    series = _series(df, column).dropna().sort_index()
    if len(series) < 2 or series.iloc[-2] == 0:
        return float("nan")
    return float(series.iloc[-1] / series.iloc[-2] - 1)


# ---------------------------------------------------------------------------
# UI components
# ---------------------------------------------------------------------------
def render_price_chart(
    prices: pd.DataFrame,
    height: int = 360,
    key: str | None = None,
) -> None:
    if prices is None or prices.empty or "Close" not in prices.columns:
        st.info("주가 데이터를 불러오지 못했습니다.")
        return

    ranges = {"1년": 1, "3년": 3, "5년": 5}
    choice = st.radio("조회 기간", list(ranges), index=1, horizontal=True, key="price_range")
    start = prices.index.max() - pd.DateOffset(years=ranges[choice])
    subset = prices[prices.index >= start]

    figure = go.Figure()
    figure.add_trace(
        go.Scatter(
            x=subset.index,
            y=subset["Close"],
            mode="lines",
            name="종가",
            line=dict(color="#2E86DE", width=2),
        )
    )
    figure.update_layout(
        height=height,
        margin=dict(l=10, r=10, t=10, b=10),
        hovermode="x unified",
        yaxis_title=f"주가({'달러' if _usd() else '원'})",
        xaxis_title=None,
        showlegend=False,
    )
    _show_chart(figure, width="stretch", key=key)


def _rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """Wilder's RSI."""
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100 - 100 / (1 + rs)
    rsi = rsi.mask((avg_loss == 0) & (avg_gain > 0), 100.0)
    rsi = rsi.mask((avg_loss == 0) & (avg_gain == 0), 50.0)
    return rsi


def _obv(prices: pd.DataFrame) -> pd.Series:
    close = pd.to_numeric(prices["Close"], errors="coerce")
    volume = (
        pd.to_numeric(prices["Volume"], errors="coerce")
        if "Volume" in prices.columns
        else pd.Series(0.0, index=prices.index)
    )
    direction = np.sign(close.diff().fillna(0.0))
    return (direction * volume.fillna(0.0)).cumsum()


def _mfi(prices: pd.DataFrame, period: int = 14) -> pd.Series:
    close = pd.to_numeric(prices["Close"], errors="coerce")
    high = (
        pd.to_numeric(prices["High"], errors="coerce")
        if "High" in prices.columns
        else close
    )
    low = (
        pd.to_numeric(prices["Low"], errors="coerce")
        if "Low" in prices.columns
        else close
    )
    volume = (
        pd.to_numeric(prices["Volume"], errors="coerce")
        if "Volume" in prices.columns
        else pd.Series(0.0, index=prices.index)
    )
    typical = (high + low + close) / 3
    raw = typical * volume.fillna(0.0)
    positive = raw.where(typical > typical.shift(1), 0.0)
    negative = raw.where(typical < typical.shift(1), 0.0)
    pos_sum = positive.rolling(period, min_periods=period).sum()
    neg_sum = negative.rolling(period, min_periods=period).sum()
    ratio = pos_sum / neg_sum.replace(0.0, np.nan)
    mfi = 100 - 100 / (1 + ratio)
    mfi = mfi.mask((neg_sum == 0) & (pos_sum > 0), 100.0)
    mfi = mfi.mask((neg_sum == 0) & (pos_sum == 0), 50.0)
    return mfi


def _mfi_zone(value: float) -> tuple[str, str]:
    if value is None or pd.isna(value):
        return "-", "#6B7280"
    if value >= 80:
        return "과매수", "#DC2626"
    if value <= 20:
        return "과매도", "#1D4ED8"
    if value >= 50:
        return "상승 우위", "#16A34A"
    return "하락 우위", "#B45309"


def _fmt_shares(value: float) -> str:
    if value is None or pd.isna(value):
        return "-"
    if abs(value) >= 1e8:
        return f"{value / 1e8:+,.1f}억주"
    if abs(value) >= 1e4:
        return f"{value / 1e4:+,.0f}만주"
    return f"{value:+,.0f}주"


def _net_buy_streak(series: pd.Series) -> int:
    values = pd.to_numeric(series, errors="coerce").dropna()
    if values.empty:
        return 0
    last = float(values.iloc[-1])
    if last == 0:
        return 0
    sign = 1 if last > 0 else -1
    count = 0
    for value in reversed(values.tolist()):
        if (value > 0 and sign > 0) or (value < 0 and sign < 0):
            count += 1
        else:
            break
    return sign * count


def _last_cross(
    fast: pd.Series, slow: pd.Series
) -> tuple[pd.Timestamp | None, pd.Timestamp | None]:
    """Last golden/dead cross between two moving averages."""
    valid = fast.notna() & slow.notna()
    up = valid & (fast > slow) & (fast.shift(1) <= slow.shift(1))
    down = valid & (fast < slow) & (fast.shift(1) >= slow.shift(1))
    up_dates = up[up].index
    down_dates = down[down].index
    return (
        up_dates.max() if len(up_dates) else None,
        down_dates.max() if len(down_dates) else None,
    )


def _ma_alignment(mas: dict[int, pd.Series]) -> tuple[str, str]:
    values = [mas[period].iloc[-1] for period in (5, 20, 60, 120)]
    if any(pd.isna(value) for value in values):
        return "데이터 부족", "#6B7280"
    if values[0] > values[1] > values[2] > values[3]:
        return "정배열", "#15803D"
    if values[0] < values[1] < values[2] < values[3]:
        return "역배열", "#DC2626"
    return "혼조", "#6B7280"


def _rsi_zone(value: float) -> tuple[str, str]:
    if value is None or pd.isna(value):
        return "-", "#6B7280"
    if value >= 70:
        return "과매수", "#DC2626"
    if value >= 50:
        return "상승 우위", "#16A34A"
    if value >= 30:
        return "하락 우위", "#B45309"
    return "과매도", "#1D4ED8"


def _band_zone(pct_b: float) -> tuple[str, str]:
    if pct_b is None or pd.isna(pct_b):
        return "-", "#6B7280"
    if pct_b >= 1:
        return "상단 밴드 이탈", "#DC2626"
    if pct_b >= 0.8:
        return "상단 밴드 근접", "#F59E0B"
    if pct_b >= 0.5:
        return "중간~상단", "#16A34A"
    if pct_b >= 0.2:
        return "중간~하단", "#6B7280"
    if pct_b >= 0:
        return "하단 밴드 근접", "#2563EB"
    return "하단 밴드 이탈", "#1D4ED8"


def _atr(prices: pd.DataFrame, period: int = 14) -> float:
    close = pd.to_numeric(prices["Close"], errors="coerce")
    high = (
        pd.to_numeric(prices["High"], errors="coerce")
        if "High" in prices.columns
        else close
    )
    low = (
        pd.to_numeric(prices["Low"], errors="coerce")
        if "Low" in prices.columns
        else close
    )
    previous = close.shift(1)
    true_range = pd.concat(
        [(high - low).abs(), (high - previous).abs(), (low - previous).abs()],
        axis=1,
    ).max(axis=1)
    atr = true_range.rolling(period, min_periods=5).mean()
    if not atr.empty and pd.notna(atr.iloc[-1]):
        return float(atr.iloc[-1])
    fallback = float(close.std()) if len(close) > 1 else float("nan")
    return fallback if pd.notna(fallback) else 0.0


def _pivot_points(
    prices: pd.DataFrame, order: int = 5
) -> tuple[list[tuple[pd.Timestamp, float]], list[tuple[pd.Timestamp, float]]]:
    """Major swing highs/lows using candle tails when OHLC is available."""
    close = pd.to_numeric(prices["Close"], errors="coerce")
    high = (
        pd.to_numeric(prices["High"], errors="coerce")
        if "High" in prices.columns
        else close
    )
    low = (
        pd.to_numeric(prices["Low"], errors="coerce")
        if "Low" in prices.columns
        else close
    )
    window = order * 2 + 1
    is_high = high.eq(high.rolling(window, center=True).max()).fillna(False)
    is_low = low.eq(low.rolling(window, center=True).min()).fillna(False)
    highs = [
        (pd.Timestamp(index), float(high.loc[index]))
        for index in prices.index[is_high]
    ]
    lows = [
        (pd.Timestamp(index), float(low.loc[index]))
        for index in prices.index[is_low]
    ]
    return highs, lows


def _cluster_zones(
    points: list[tuple[pd.Timestamp, float]],
    atr_value: float,
    tolerance_pct: float = 0.015,
) -> list[dict[str, object]]:
    """Group pivot prices into support/resistance bands (two touches minimum)."""
    if not points:
        return []
    tolerance = max(atr_value * 0.9, 0.0)
    clusters: list[dict[str, object]] = []
    for date, price in sorted(points, key=lambda item: item[1]):
        placed = False
        for cluster in clusters:
            mid = float(cluster["mid"])
            if abs(price - mid) <= max(mid * tolerance_pct, tolerance):
                cluster["points"].append((date, price))
                prices = [value for _, value in cluster["points"]]
                cluster["mid"] = float(np.mean(prices))
                placed = True
                break
        if not placed:
            clusters.append({"mid": price, "points": [(date, price)]})
    zones: list[dict[str, object]] = []
    for cluster in clusters:
        cluster_points = cluster["points"]
        if len(cluster_points) < 2:
            continue
        prices = [value for _, value in cluster_points]
        mid = float(np.mean(prices))
        half = max(mid * 0.005, atr_value * 0.35)
        zones.append(
            {
                "low": min(min(prices), mid - half),
                "high": max(max(prices), mid + half),
                "mid": mid,
                "touches": len(cluster_points),
                "last": max(date for date, _ in cluster_points),
            }
        )
    return zones


def _best_trendline(
    points: list[tuple[pd.Timestamp, float]],
    atr_value: float,
    ascending: bool,
) -> dict[str, object] | None:
    """Best line through pivots that respects price and has 2+ touches."""
    if len(points) < 2 or atr_value <= 0:
        return None
    points = sorted(points)
    best: dict[str, object] | None = None
    best_score = float("-inf")
    for first in range(len(points) - 1):
        start, start_price = points[first]
        for second in range(first + 1, len(points)):
            end, end_price = points[second]
            days = (end - start).days
            if days <= 0:
                continue
            slope = (end_price - start_price) / days
            if ascending and slope <= 0:
                continue
            if not ascending and slope >= 0:
                continue

            def line_value(date: pd.Timestamp) -> float:
                return start_price + slope * (date - start).days

            later = [item for item in points if item[0] >= start]
            if ascending:
                violations = [
                    price
                    for date, price in later
                    if price < line_value(date) - atr_value * 0.8
                ]
            else:
                violations = [
                    price
                    for date, price in later
                    if price > line_value(date) + atr_value * 0.8
                ]
            if violations:
                continue
            touches = sum(
                1
                for date, price in later
                if abs(price - line_value(date)) <= atr_value * 0.7
            )
            if touches < 2:
                continue
            score = (
                touches * 3
                + days / 180
                + (1.5 if second >= len(points) - 2 else 0)
                - len(violations) * 3
            )
            if score > best_score:
                best_score = score
                best = {
                    "start": start,
                    "start_price": start_price,
                    "slope": slope,
                    "touches": touches,
                }
    return best


def _trendline_value(info: dict[str, object], date: pd.Timestamp) -> float:
    return float(info["start_price"]) + float(info["slope"]) * (
        date - pd.Timestamp(info["start"])
    ).days


def _technical_buy_zone(
    current: float,
    atr_value: float,
    supports: list[dict[str, object]],
    mas: dict[int, pd.Series],
    lower_band: float,
    trend_support: float,
    rsi_value: float,
    pct_b: float,
    alignment: str,
) -> dict[str, object] | None:
    """Cluster technical support levels into a reference buy zone."""
    if atr_value <= 0 or pd.isna(current) or current <= 0:
        return None
    candidates: list[dict[str, object]] = []
    for zone in supports:
        mid = (float(zone["low"]) + float(zone["high"])) / 2
        weight = 2.5 + min(2, int(zone["touches"])) * 0.5
        if mid >= current:
            weight = 1.0
        candidates.append(
            {
                "label": "지지 구간" if mid < current else "저항 구간",
                "low": float(zone["low"]),
                "high": float(zone["high"]),
                "weight": weight,
            }
        )
    for period, weight in ((20, 1.5), (60, 2.0), (120, 2.5)):
        value = mas[period].iloc[-1]
        if pd.notna(value) and float(value) < current:
            candidates.append(
                {
                    "label": f"MA{period}",
                    "low": float(value) - atr_value * 0.25,
                    "high": float(value) + atr_value * 0.25,
                    "weight": weight,
                }
            )
    if pd.notna(lower_band) and lower_band < current:
        candidates.append(
            {
                "label": "볼린저 하단",
                "low": float(lower_band) - atr_value * 0.2,
                "high": float(lower_band) + atr_value * 0.2,
                "weight": 2.0,
            }
        )
    if pd.notna(trend_support) and trend_support < current:
        candidates.append(
            {
                "label": "상승 추세선",
                "low": float(trend_support) - atr_value * 0.25,
                "high": float(trend_support) + atr_value * 0.25,
                "weight": 3.0,
            }
        )
    if not candidates:
        return None

    clusters: list[dict[str, object]] = []
    for candidate in sorted(candidates, key=lambda item: (float(item["low"]) + float(item["high"])) / 2):
        mid = (float(candidate["low"]) + float(candidate["high"])) / 2
        placed = False
        for cluster in clusters:
            cluster_mid = float(cluster["mid"])
            if abs(mid - cluster_mid) <= max(atr_value * 0.8, cluster_mid * 0.012):
                cluster["items"].append(candidate)
                cluster["low"] = min(float(cluster["low"]), float(candidate["low"]))
                cluster["high"] = max(float(cluster["high"]), float(candidate["high"]))
                cluster["mid"] = (
                    float(cluster["low"]) + float(cluster["high"])
                ) / 2
                cluster["weight"] = float(cluster["weight"]) + float(
                    candidate["weight"]
                )
                placed = True
                break
        if not placed:
            clusters.append(
                {
                    "items": [candidate],
                    "low": float(candidate["low"]),
                    "high": float(candidate["high"]),
                    "mid": mid,
                    "weight": float(candidate["weight"]),
                }
            )

    clusters = [cluster for cluster in clusters if float(cluster["weight"]) > 0]
    if not clusters:
        return None

    def cluster_distance(cluster: dict[str, object]) -> float:
        return abs(float(cluster["mid"]) / current - 1)

    inside = [
        cluster
        for cluster in clusters
        if float(cluster["low"]) <= current <= float(cluster["high"])
    ]
    below = [cluster for cluster in clusters if float(cluster["high"]) < current]
    above = [cluster for cluster in clusters if float(cluster["low"]) > current]
    if inside:
        strong_inside = [
            cluster for cluster in inside if float(cluster["weight"]) >= 3.0
        ]
    else:
        strong_inside = []
    if strong_inside:
        zone = max(strong_inside, key=lambda cluster: float(cluster["weight"]))
    elif below:
        zone = max(
            below,
            key=lambda cluster: (
                float(cluster["weight"]),
                -cluster_distance(cluster),
            ),
        )
    elif inside:
        zone = max(inside, key=lambda cluster: float(cluster["weight"]))
    elif above:
        zone = min(above, key=cluster_distance)
    else:
        return None
    low = float(zone["low"])
    high = float(zone["high"])
    if high - low < atr_value * 0.5:
        center = (low + high) / 2
        low, high = center - atr_value * 0.25, center + atr_value * 0.25
    center = (low + high) / 2
    labels = [str(item["label"]) for item in zone["items"]]

    if current < low:
        position = "구간 아래"
    elif current > high:
        position = "구간 위"
    else:
        position = "구간 내"
    distance = current / center - 1
    score = min(45.0, float(zone["weight"]) * 7.0)
    if 30 <= rsi_value < 50:
        score += 20
    elif 50 <= rsi_value < 60:
        score += 10
    elif rsi_value < 30:
        score += 10
    if pd.notna(pct_b):
        if pct_b < 0.2:
            score += 15
        elif pct_b < 0.4:
            score += 10
        elif pct_b < 0.6:
            score += 5
    if alignment == "정배열":
        score += 15
    elif alignment == "혼조":
        score += 5
    elif alignment == "역배열":
        score -= 10
    if abs(distance) <= 0.05:
        score += 5
    score = max(0.0, min(100.0, score))
    return {
        "low": low,
        "high": high,
        "center": center,
        "position": position,
        "distance": distance,
        "score": score,
        "labels": labels,
        "touches": len(zone["items"]),
    }


def _technical_level_data(
    prices: pd.DataFrame, close: pd.Series, choice: str
) -> dict[str, object]:
    """Pivot-based support/resistance zones and trendlines for one range."""
    ranges = {"6개월": 126, "1년": 252, "2년": 504, "5년": 1260}
    orders = {"6개월": 4, "1년": 5, "2년": 7, "5년": 10}
    subset = close.tail(ranges.get(choice, 252))
    subset_prices = prices.loc[subset.index]
    atr_value = _atr(subset_prices)
    pivot_highs, pivot_lows = _pivot_points(
        subset_prices, orders.get(choice, 5)
    )

    raw_zones = _cluster_zones(pivot_highs, atr_value) + _cluster_zones(
        pivot_lows, atr_value
    )
    zones: list[dict[str, object]] = []
    for zone in raw_zones:
        for existing in zones:
            if not (
                float(zone["high"]) < float(existing["low"])
                or float(zone["low"]) > float(existing["high"])
            ):
                existing["low"] = min(float(existing["low"]), float(zone["low"]))
                existing["high"] = max(
                    float(existing["high"]), float(zone["high"])
                )
                existing["mid"] = (
                    float(existing["low"]) + float(existing["high"])
                ) / 2
                existing["touches"] = int(existing["touches"]) + int(
                    zone["touches"]
                )
                break
        else:
            zones.append(dict(zone))

    last_close = float(close.iloc[-1])
    supports = sorted(
        [zone for zone in zones if float(zone["high"]) < last_close],
        key=lambda zone: last_close - float(zone["high"]),
    )[:2]
    resistances = sorted(
        [zone for zone in zones if float(zone["low"]) > last_close],
        key=lambda zone: float(zone["low"]) - last_close,
    )[:2]
    inside_zones = [
        zone
        for zone in zones
        if float(zone["low"]) <= last_close <= float(zone["high"])
    ]

    uptrend = _best_trendline(pivot_lows, atr_value, ascending=True)
    if uptrend is not None and last_close < _trendline_value(
        uptrend, subset.index[-1]
    ) - atr_value * 0.5:
        uptrend = None
    downtrend = _best_trendline(pivot_highs, atr_value, ascending=False)
    if downtrend is not None and last_close > _trendline_value(
        downtrend, subset.index[-1]
    ) + atr_value * 0.5:
        downtrend = None
    return {
        "subset": subset,
        "subset_prices": subset_prices,
        "atr_value": atr_value,
        "pivot_highs": pivot_highs,
        "pivot_lows": pivot_lows,
        "zones": zones,
        "supports": supports,
        "resistances": resistances,
        "inside_zones": inside_zones,
        "uptrend": uptrend,
        "downtrend": downtrend,
    }


def _render_buy_zone(
    profile: ds.StockProfile, buy_zone: dict[str, object] | None
) -> None:
    st.subheader("기술적 매수 참고 구간")
    if buy_zone is None:
        st.info(
            "현재가 아래에서 지지 후보를 찾지 못했습니다. 조회 기간을 늘리거나 "
            "다른 종목으로 확인해 보세요."
        )
        return
    position = str(buy_zone["position"])
    position_color = {
        "구간 내": "#15803D",
        "구간 위": "#B45309",
        "구간 아래": "#DC2626",
    }.get(position, "#6B7280")
    score = float(buy_zone["score"])
    score_color = (
        "#15803D" if score >= 70 else ("#B45309" if score >= 50 else "#6B7280")
    )
    position_key = f"buy_position_{profile.code}"
    score_key = f"buy_score_{profile.code}"
    st.markdown(
        metric_color_style(position_key, position_color)
        + metric_color_style(score_key, score_color),
        unsafe_allow_html=True,
    )
    zone_columns = st.columns(4)
    with zone_columns[0]:
        with st.container(border=True):
            st.markdown(
                f"<div style='font-size:0.875rem;color:var(--text-color);opacity:0.65;margin-bottom:0.35rem;'>"
                "매수 참고 구간</div>"
                f"<div style='font-size:1.75rem;font-weight:600;line-height:1.25;color:var(--text-color);'>"
                f"{fmt_price(float(buy_zone['low']))} "
                "<span style='font-size:0.8rem;font-weight:400;opacity:0.7;'>하단</span><br>"
                f"{fmt_price(float(buy_zone['high']))} "
                "<span style='font-size:0.8rem;font-weight:400;opacity:0.7;'>상단</span>"
                "</div>",
                unsafe_allow_html=True,
            )
    with zone_columns[1]:
        with st.container(key=position_key):
            st.metric("현재가 위치", position, border=True)
    zone_columns[2].metric(
        "구간 중심 대비",
        fmt_pct(float(buy_zone["distance"]), signed=True),
        border=True,
    )
    with zone_columns[3]:
        with st.container(key=score_key):
            st.metric(
                "매수 매력도",
                f"{score:.0f}/100",
                border=True,
            )
    labels = ", ".join(str(label) for label in buy_zone["labels"])
    distance_text = fmt_pct(float(buy_zone["distance"]), signed=True)
    if position == "구간 위":
        guidance = (
            f"현재가가 참고 구간 중심보다 {distance_text} 높습니다. "
            "조정 시 구간 접근 여부와 지지 반응을 확인하세요."
        )
    elif position == "구간 내":
        guidance = (
            "현재가가 참고 구간 안에 있습니다. 지지 여부와 거래량을 함께 확인하세요."
        )
    else:
        guidance = (
            f"현재가가 참고 구간 중심보다 {distance_text} 낮습니다. "
            "지지선 이탈인지 속임수인지 확인이 필요합니다."
        )
    st.caption(guidance)
    st.caption(f"구성: {labels} · 겹친 지지 {int(buy_zone['touches'])}개")
    with st.expander("기술적 매수 구간 계산 기준"):
        st.markdown(
            """
- **후보 수집**: 지지 구간, MA20·MA60·MA120, 볼린저 하단, 상승 추세선을 현재가 아래에서 모읍니다.
- **구간 묶기**: 후보 간격이 ATR의 0.8배 이내로 겹치면 하나의 가격대로 합칩니다.
- **구간 선택**: 겹친 후보의 가중치 합이 가장 큰 구간을 사용합니다.
  - 지지 구간: 터치가 많을수록 높은 가중치
  - MA120·MA60: 장기 지지일수록 높은 가중치
  - 볼린저 하단, 상승 추세선: 보조 가중치
- **매수 매력도(0~100)**: 겹친 지지 가중치(최대 45) + RSI 위치(최대 20) + 볼린저 %B(최대 15) + 이동평균 배열(최대 15) + 현재가 근접(5). 역배열이면 감점합니다.
- **현재가 위치**: 현재가가 구간 안이면 `구간 내`, 위면 `구간 위`, 아래면 `구간 아래`입니다.

이 구간은 과거 지지와 지표를 조합한 **기술적 참고값**입니다. 실적·밸류에이션·거래량과 함께 확인하고, 단독으로 매매하지 마세요.
"""
        )


def render_chart_analysis(bundle: ds.StockBundle) -> None:
    _chart_cache().clear()
    _report_cache().clear()
    profile = bundle.profile
    _set_currency(profile.currency)
    st.title("📈 기술적 분석")
    st.caption(
        f"{profile.name} ({profile.code}) · {profile.market} · 일봉 종가 기준"
    )

    prices = bundle.prices
    if prices is None or prices.empty or "Close" not in prices.columns:
        st.info("주가 데이터를 불러오지 못해 기술적 분석을 할 수 없습니다.")
        return
    close = pd.to_numeric(prices["Close"], errors="coerce").dropna()
    if close.empty:
        st.info("유효한 종가 데이터가 없습니다.")
        return
    close.index = pd.to_datetime(close.index)
    close = close.sort_index()
    if len(close) < 25:
        st.info("기술적 분석에 필요한 일별 주가가 부족합니다.")
        return

    mas = {period: close.rolling(period).mean() for period in (5, 20, 60, 120)}
    rsi = _rsi(close)
    mid = close.rolling(20).mean()
    std = close.rolling(20).std(ddof=0)
    upper = mid + 2 * std
    lower = mid - 2 * std
    bandwidth = (upper - lower) / mid
    denominator = (upper - lower).replace(0.0, np.nan)
    pct_b = (close - lower) / denominator

    last_close = float(close.iloc[-1])
    previous_close = float(close.iloc[-2]) if len(close) > 1 else float("nan")
    day_change = (
        last_close / previous_close - 1
        if pd.notna(previous_close) and previous_close > 0
        else float("nan")
    )
    rsi_last = float(rsi.iloc[-1]) if pd.notna(rsi.iloc[-1]) else float("nan")
    pct_b_last = float(pct_b.iloc[-1]) if pd.notna(pct_b.iloc[-1]) else float("nan")
    bandwidth_last = (
        float(bandwidth.iloc[-1]) if pd.notna(bandwidth.iloc[-1]) else float("nan")
    )

    alignment, align_color = _ma_alignment(mas)
    last_golden, last_dead = _last_cross(mas[5], mas[20])
    mid_golden, mid_dead = _last_cross(mas[20], mas[60])
    if last_golden is None and last_dead is None:
        cross_label, cross_date, cross_color = "없음", None, "#6B7280"
    elif last_dead is None or (
        last_golden is not None and last_golden > last_dead
    ):
        cross_label, cross_date, cross_color = "골든크로스", last_golden, "#15803D"
    else:
        cross_label, cross_date, cross_color = "데드크로스", last_dead, "#DC2626"

    rsi_label, rsi_color = _rsi_zone(rsi_last)
    band_label, band_color = _band_zone(pct_b_last)

    st.markdown(
        metric_color_style(f"ma_align_{profile.code}", align_color)
        + metric_color_style(f"ma_cross_{profile.code}", cross_color)
        + metric_color_style(f"rsi_value_{profile.code}", rsi_color)
        + metric_color_style(f"band_value_{profile.code}", band_color),
        unsafe_allow_html=True,
    )
    cards = st.columns(5)
    cards[0].metric(
        "종가",
        fmt_price(last_close),
        fmt_pct(day_change, signed=True) if pd.notna(day_change) else None,
        border=True,
    )
    with cards[1]:
        with st.container(key=f"ma_align_{profile.code}"):
            st.metric("이동평균 배열", alignment, border=True)
    with cards[2]:
        with st.container(key=f"ma_cross_{profile.code}"):
            st.metric("최근 크로스 (5·20)", cross_label, border=True)
    with cards[3]:
        with st.container(key=f"rsi_value_{profile.code}"):
            st.metric(
                "RSI (14)",
                f"{rsi_last:.1f}  \n{rsi_label}" if pd.notna(rsi_last) else "-",
                border=True,
            )
    with cards[4]:
        with st.container(key=f"band_value_{profile.code}"):
            st.metric(
                "볼린저 위치",
                f"{pct_b_last * 100:.0f}%  \n{band_label}"
                if pd.notna(pct_b_last)
                else "-",
                border=True,
            )

    cross_note = ""
    if cross_date is not None:
        days_ago = (close.index[-1] - pd.Timestamp(cross_date)).days
        cross_note = f" · {pd.Timestamp(cross_date).strftime('%Y-%m-%d')} ({days_ago}일 전)"
    mid_note = ""
    if mid_golden is not None or mid_dead is not None:
        if mid_dead is None or (
            mid_golden is not None and mid_golden > mid_dead
        ):
            mid_date, mid_label = mid_golden, "골든"
        else:
            mid_date, mid_label = mid_dead, "데드"
        mid_note = (
            f" · 20·60 교차: {mid_label}크로스 "
            f"{pd.Timestamp(mid_date).strftime('%Y-%m-%d')}"
        )
    st.caption(
        f"MA5·MA20 기준{cross_note}{mid_note} · RSI {rsi_label} · "
        f"볼린저 {band_label}"
    )

    range_key = f"chart_range_{profile.code}"
    zone_choice = st.session_state.get(range_key, "1년")
    if zone_choice not in ("6개월", "1년", "2년", "5년"):
        zone_choice = "1년"
    zone_levels = _technical_level_data(prices, close, zone_choice)
    zone_trend_support = (
        _trendline_value(zone_levels["uptrend"], zone_levels["subset"].index[-1])
        if zone_levels["uptrend"] is not None
        else float("nan")
    )
    buy_zone = _technical_buy_zone(
        last_close,
        float(zone_levels["atr_value"]),
        zone_levels["zones"],
        mas,
        float(lower.iloc[-1]) if pd.notna(lower.iloc[-1]) else float("nan"),
        zone_trend_support,
        rsi_last,
        pct_b_last,
        alignment,
    )
    _render_buy_zone(profile, buy_zone)

    ranges = {"6개월": 126, "1년": 252, "2년": 504, "5년": 1260}
    choice = st.radio(
        "조회 기간",
        list(ranges),
        index=1,
        horizontal=True,
        key=f"chart_range_{profile.code}",
    )
    subset = close.tail(ranges[choice])

    st.subheader("주가와 이동평균선")
    ma_colors = {5: "#F39C12", 20: "#E74C3C", 60: "#27AE60", 120: "#8E44AD"}
    figure = go.Figure()
    figure.add_trace(
        go.Scatter(
            x=subset.index,
            y=subset.values,
            mode="lines",
            name="종가",
            line=dict(color="#2E86DE", width=2),
        )
    )
    for period, color in ma_colors.items():
        series = mas[period].reindex(subset.index)
        figure.add_trace(
            go.Scatter(
                x=series.index,
                y=series.values,
                mode="lines",
                name=f"MA{period}",
                line=dict(color=color, width=1.4),
            )
        )
    if cross_date is not None and cross_date >= subset.index.min():
        figure.add_vline(
            x=cross_date,
            line_width=1,
            line_dash="dot",
            line_color=cross_color,
        )
    figure.update_layout(
        height=440,
        margin=dict(l=10, r=10, t=20, b=10),
        hovermode="x unified",
        yaxis_title=f"주가({'달러' if _usd() else '원'})",
        legend=dict(orientation="h", y=-0.18),
    )
    _show_chart(figure, width="stretch", key=f"ma_chart_{profile.code}")

    st.subheader("추세선 · 지지·저항 구간")
    show_levels = st.checkbox(
        "자동 추세선·지지/저항 표시",
        value=True,
        key=f"show_levels_{profile.code}",
        help="주요 고점·저점(꼬리 기준)을 연결해 지지·저항 구간과 추세선을 자동으로 계산합니다.",
    )
    if show_levels:
        levels = _technical_level_data(prices, close, choice)
        subset = levels["subset"]
        subset_prices = levels["subset_prices"]
        atr_value = float(levels["atr_value"])
        pivot_highs = levels["pivot_highs"]
        pivot_lows = levels["pivot_lows"]
        zones = levels["zones"]
        supports = levels["supports"]
        resistances = levels["resistances"]
        inside_zones = levels["inside_zones"]
        uptrend = levels["uptrend"]
        downtrend = levels["downtrend"]

        level_figure = go.Figure()
        has_ohlc = all(
            column in subset_prices.columns for column in ("Open", "High", "Low")
        )
        if has_ohlc:
            level_figure.add_trace(
                go.Candlestick(
                    x=subset_prices.index,
                    open=subset_prices["Open"],
                    high=subset_prices["High"],
                    low=subset_prices["Low"],
                    close=subset_prices["Close"],
                    name="캔들",
                    increasing_line_color="#E74C3C",
                    decreasing_line_color="#2E86DE",
                    increasing_fillcolor="#E74C3C",
                    decreasing_fillcolor="#2E86DE",
                )
            )
        else:
            level_figure.add_trace(
                go.Scatter(
                    x=subset.index,
                    y=subset.values,
                    mode="lines",
                    name="종가",
                    line=dict(color="#2E86DE", width=2),
                )
            )

        for index, zone in enumerate(supports, start=1):
            level_figure.add_hrect(
                y0=float(zone["low"]),
                y1=float(zone["high"]),
                fillcolor="rgba(39, 174, 96, 0.20)",
                line_width=0,
                layer="below",
            )
            level_figure.add_annotation(
                x=subset.index[-1],
                y=float(zone["mid"]),
                text=f"지지 {index}",
                showarrow=False,
                xanchor="right",
                font=dict(size=10, color="#15803D"),
            )
        for index, zone in enumerate(resistances, start=1):
            level_figure.add_hrect(
                y0=float(zone["low"]),
                y1=float(zone["high"]),
                fillcolor="rgba(220, 38, 38, 0.16)",
                line_width=0,
                layer="below",
            )
            level_figure.add_annotation(
                x=subset.index[-1],
                y=float(zone["mid"]),
                text=f"저항 {index}",
                showarrow=False,
                xanchor="right",
                font=dict(size=10, color="#B91C1C"),
            )
        for zone in inside_zones:
            level_figure.add_hrect(
                y0=float(zone["low"]),
                y1=float(zone["high"]),
                fillcolor="rgba(245, 158, 11, 0.18)",
                line_width=0,
                layer="below",
            )
            level_figure.add_annotation(
                x=subset.index[-1],
                y=float(zone["mid"]),
                text="현재 가격대",
                showarrow=False,
                xanchor="right",
                font=dict(size=10, color="#B45309"),
            )

        def add_trendline(info: dict[str, object], ascending: bool) -> None:
            end = subset.index[-1]
            start = pd.Timestamp(info["start"])
            y_start = _trendline_value(info, start)
            y_end = _trendline_value(info, end)
            offset = atr_value * 0.45
            color = "#16A34A" if ascending else "#DC2626"
            fill = (
                "rgba(22, 163, 74, 0.14)"
                if ascending
                else "rgba(220, 38, 38, 0.12)"
            )
            level_figure.add_trace(
                go.Scatter(
                    x=[start, end],
                    y=[y_start + offset, y_end + offset],
                    mode="lines",
                    line=dict(width=0),
                    hoverinfo="skip",
                    showlegend=False,
                )
            )
            level_figure.add_trace(
                go.Scatter(
                    x=[start, end],
                    y=[y_start - offset, y_end - offset],
                    mode="lines",
                    line=dict(width=0),
                    fill="tonexty",
                    fillcolor=fill,
                    hoverinfo="skip",
                    showlegend=False,
                )
            )
            level_figure.add_trace(
                go.Scatter(
                    x=[start, end],
                    y=[y_start, y_end],
                    mode="lines",
                    name="상승 추세선" if ascending else "하락 추세선",
                    line=dict(color=color, width=2),
                )
            )

        if uptrend is not None:
            add_trendline(uptrend, ascending=True)
        if downtrend is not None:
            add_trendline(downtrend, ascending=False)

        level_figure.update_layout(
            height=480,
            margin=dict(l=10, r=10, t=20, b=10),
            hovermode="x unified",
            yaxis_title=f"주가({'달러' if _usd() else '원'})",
            xaxis_rangeslider_visible=False,
            legend=dict(orientation="h", y=-0.16),
        )
        _show_chart(
            level_figure, width="stretch", key=f"levels_chart_{profile.code}"
        )

        rows: list[dict[str, str]] = []
        for index, zone in enumerate(supports, start=1):
            rows.append(
                {
                    "구분": f"지지 {index}",
                    "가격 구간": (
                        f"{fmt_price(float(zone['low']))} ~ "
                        f"{fmt_price(float(zone['high']))}"
                    ),
                    "터치": f"{int(zone['touches'])}회",
                    "현재가 대비": fmt_pct(
                        float(zone["mid"]) / last_close - 1, signed=True
                    ),
                }
            )
        for index, zone in enumerate(resistances, start=1):
            rows.append(
                {
                    "구분": f"저항 {index}",
                    "가격 구간": (
                        f"{fmt_price(float(zone['low']))} ~ "
                        f"{fmt_price(float(zone['high']))}"
                    ),
                    "터치": f"{int(zone['touches'])}회",
                    "현재가 대비": fmt_pct(
                        float(zone["mid"]) / last_close - 1, signed=True
                    ),
                }
            )
        for label, info in (("상승 추세선", uptrend), ("하락 추세선", downtrend)):
            if info is None:
                continue
            end_value = _trendline_value(info, subset.index[-1])
            rows.append(
                {
                    "구분": label,
                    "가격 구간": (
                        f"{pd.Timestamp(info['start']).strftime('%Y-%m-%d')} "
                        f"{fmt_price(float(info['start_price']))} → 현재 "
                        f"{fmt_price(end_value)}"
                    ),
                    "터치": f"{int(info['touches'])}회",
                    "현재가 대비": fmt_pct(
                        end_value / last_close - 1, signed=True
                    ),
                }
            )
        if rows:
            st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        else:
            st.info(
                "선택한 기간에서 두 번 이상 터치한 지지·저항 구간을 찾지 못했습니다. "
                "조회 기간을 늘려 보세요."
            )

        if inside_zones:
            st.caption(
                "현재 가격이 지지·저항 구간 안에 있습니다. 돌파 방향과 거래량을 함께 확인하세요."
            )
        st.caption(
            f"주요 변곡점 {len(pivot_highs)}개 고점 · {len(pivot_lows)}개 저점 기준 · "
            f"ATR {fmt_price(atr_value)}"
        )

    with st.expander("지지·저항 구간과 추세선 그리는 법"):
        st.markdown(
            """
**지지선**은 가격이 하락하다 반등한 주요 저점 2곳 이상을, **저항선**은 상승하다 막힌 주요 고점 2곳 이상을 연결합니다.

- 한 가격에 딱 맞추기보다 **캔들 꼬리와 몸통이 밀집된 범위를 하나의 띠(존)** 로 보는 것이 핵심입니다.
- **상승 추세선**은 높아지는 저점 2개 이상을, **하락 추세선**은 낮아지는 고점 2개 이상을 잇습니다.
- 상위 타임프레임(일봉·주봉)에서 큰 구간을 먼저 확인하면 단기 노이즈를 줄일 수 있습니다.
- **역할 전환**: 지지선이 무너지면 저항선으로, 저항선을 강하게 돌파하면 지지선으로 바뀌는 경우가 많습니다.
- 선을 살짝 넘었다 되돌아오는 **속임수 돌파**에 주의하고, 거래량·이동평균선·RSI 등과 함께 확인하세요.

이 페이지의 구간과 추세선은 주요 변곡점을 자동으로 탐지한 **참고용**입니다. 실제 매매에서는 캔들 모양과 거래량을 함께 보세요.
"""
        )

    left, right = st.columns(2)
    with left:
        st.subheader("RSI (14)")
        rsi_subset = rsi.reindex(subset.index)
        rsi_figure = go.Figure()
        rsi_figure.add_hrect(
            y0=30,
            y1=70,
            fillcolor="rgba(148, 163, 184, 0.10)",
            line_width=0,
        )
        rsi_figure.add_hline(
            y=70, line_dash="dash", line_color="#DC2626", line_width=1
        )
        rsi_figure.add_hline(
            y=30, line_dash="dash", line_color="#2563EB", line_width=1
        )
        rsi_figure.add_trace(
            go.Scatter(
                x=rsi_subset.index,
                y=rsi_subset.values,
                mode="lines",
                name="RSI(14)",
                line=dict(color="#8E44AD", width=1.8),
            )
        )
        rsi_figure.update_layout(
            height=300,
            margin=dict(l=10, r=10, t=10, b=10),
            hovermode="x unified",
            showlegend=False,
        )
        rsi_figure.update_yaxes(range=[0, 100], title="RSI")
        _show_chart(
            rsi_figure, width="stretch", key=f"rsi_chart_{profile.code}"
        )

    with right:
        st.subheader("볼린저 밴드 (20, ±2σ)")
        upper_subset = upper.reindex(subset.index)
        lower_subset = lower.reindex(subset.index)
        mid_subset = mid.reindex(subset.index)
        band_figure = go.Figure()
        band_figure.add_trace(
            go.Scatter(
                x=upper_subset.index,
                y=upper_subset.values,
                mode="lines",
                name="상단 밴드",
                line=dict(color="#9CA3AF", width=1),
            )
        )
        band_figure.add_trace(
            go.Scatter(
                x=lower_subset.index,
                y=lower_subset.values,
                mode="lines",
                name="하단 밴드",
                line=dict(color="#9CA3AF", width=1),
                fill="tonexty",
                fillcolor="rgba(46, 134, 222, 0.12)",
            )
        )
        band_figure.add_trace(
            go.Scatter(
                x=mid_subset.index,
                y=mid_subset.values,
                mode="lines",
                name="중심선(20일)",
                line=dict(color="#F59E0B", width=1.2, dash="dash"),
            )
        )
        band_figure.add_trace(
            go.Scatter(
                x=subset.index,
                y=subset.values,
                mode="lines",
                name="종가",
                line=dict(color="#2E86DE", width=2),
            )
        )
        band_figure.update_layout(
            height=300,
            margin=dict(l=10, r=10, t=10, b=10),
            hovermode="x unified",
            legend=dict(orientation="h", y=-0.25, font=dict(size=8)),
        )
        band_figure.update_yaxes(title=f"주가({'달러' if _usd() else '원'})")
        _show_chart(
            band_figure, width="stretch", key=f"band_chart_{profile.code}"
        )

    st.divider()
    st.subheader("수급 · 거래량")
    volume = (
        pd.to_numeric(prices["Volume"], errors="coerce").reindex(close.index)
        if "Volume" in prices.columns
        else pd.Series(float("nan"), index=close.index)
    )
    volume_ma5 = volume.rolling(5).mean()
    volume_ma20 = volume.rolling(20).mean()
    volume_ma60 = volume.rolling(60).mean()
    volume_last = (
        float(volume.iloc[-1]) if pd.notna(volume.iloc[-1]) else float("nan")
    )
    volume_avg20 = (
        float(volume_ma20.iloc[-1])
        if pd.notna(volume_ma20.iloc[-1])
        else float("nan")
    )
    volume_ratio = (
        volume_last / volume_avg20
        if pd.notna(volume_last)
        and pd.notna(volume_avg20)
        and volume_avg20 > 0
        else float("nan")
    )
    if pd.isna(volume_ratio):
        volume_label, volume_color = "-", "#6B7280"
    elif volume_ratio >= 2:
        volume_label, volume_color = "급증", "#DC2626"
    elif volume_ratio >= 1.5:
        volume_label, volume_color = "증가", "#B45309"
    elif volume_ratio <= 0.5:
        volume_label, volume_color = "감소", "#2563EB"
    else:
        volume_label, volume_color = "보통", "#6B7280"

    obv = _obv(prices).reindex(close.index)
    obv_last = float(obv.iloc[-1]) if pd.notna(obv.iloc[-1]) else float("nan")
    obv_base = (
        float(obv.iloc[-21])
        if len(obv) >= 21 and pd.notna(obv.iloc[-21])
        else float("nan")
    )
    if pd.notna(obv_last) and pd.notna(obv_base):
        obv_label = "상승" if obv_last > obv_base else "하락"
        obv_color = "#16A34A" if obv_last > obv_base else "#DC2626"
    else:
        obv_label, obv_color = "-", "#6B7280"

    mfi = _mfi(prices).reindex(close.index)
    mfi_last = float(mfi.iloc[-1]) if pd.notna(mfi.iloc[-1]) else float("nan")
    mfi_label, mfi_color = _mfi_zone(mfi_last)

    is_us = str(profile.market).upper() == "US"
    flow = load_investor_flow(profile.code) if not is_us else pd.DataFrame()
    has_flow = flow is not None and not flow.empty

    volume_key = f"volume_ratio_{profile.code}"
    obv_key = f"obv_trend_{profile.code}"
    mfi_key = f"mfi_value_{profile.code}"
    st.markdown(
        metric_color_style(volume_key, volume_color)
        + metric_color_style(obv_key, obv_color)
        + metric_color_style(mfi_key, mfi_color)
        + (
            f"<style>.st-key-{volume_key} [data-testid='stMetricValue'], "
            f".st-key-{mfi_key} [data-testid='stMetricValue'] "
            "{ white-space: pre-line; line-height: 1.2; }</style>"
        ),
        unsafe_allow_html=True,
    )
    card_columns = st.columns(5 if has_flow else 4)
    with card_columns[0]:
        with st.container(key=volume_key):
            st.metric(
                "거래량 배율",
                (
                    f"{volume_ratio:.2f}배  \n{volume_label}"
                    if pd.notna(volume_ratio)
                    else "-"
                ),
                border=True,
            )
    with card_columns[1]:
        with st.container(key=obv_key):
            st.metric(
                "OBV 추세",
                obv_label,
                help="20거래일 전 대비 OBV 방향입니다.",
                border=True,
            )
    with card_columns[2]:
        with st.container(key=mfi_key):
            st.metric(
                "MFI (14)",
                f"{mfi_last:.1f}  \n{mfi_label}" if pd.notna(mfi_last) else "-",
                border=True,
            )
    if has_flow:
        foreign_5 = float(flow["foreign"].tail(5).sum())
        institution_5 = float(flow["institution"].tail(5).sum())
        foreign_20 = float(flow["foreign"].tail(20).sum())
        institution_20 = float(flow["institution"].tail(20).sum())
        foreign_color = "#DC2626" if foreign_5 > 0 else "#2563EB"
        institution_color = "#DC2626" if institution_5 > 0 else "#2563EB"
        foreign_key = f"foreign_flow_{profile.code}"
        institution_key = f"institution_flow_{profile.code}"
        st.markdown(
            metric_color_style(foreign_key, foreign_color)
            + metric_color_style(institution_key, institution_color),
            unsafe_allow_html=True,
        )
        with card_columns[3]:
            with st.container(key=foreign_key):
                st.metric(
                    "외국인 5일",
                    _fmt_shares(foreign_5),
                    help=f"20일 누적 {_fmt_shares(foreign_20)}",
                    border=True,
                )
        with card_columns[4]:
            with st.container(key=institution_key):
                st.metric(
                    "기관 5일",
                    _fmt_shares(institution_5),
                    help=f"20일 누적 {_fmt_shares(institution_20)}",
                    border=True,
                )
        holding_change = float("nan")
        if "foreign_hold" in flow.columns and len(flow) >= 6:
            holding_change = float(
                flow["foreign_hold"].iloc[-1] - flow["foreign_hold"].iloc[-6]
            )
        st.caption(
            f"5일 누적 — 외국인 {_fmt_shares(foreign_5)} · 기관 "
            f"{_fmt_shares(institution_5)} · 개인 {_fmt_shares(flow['individual'].tail(5).sum())}"
            + (
                f" · 외국인 보유율 {holding_change:+.2f}%p"
                if pd.notna(holding_change)
                else ""
            )
        )
        combined_5 = foreign_5 + institution_5
        combined_20 = foreign_20 + institution_20
        individual_5 = float(flow["individual"].tail(5).sum())
        foreign_streak = _net_buy_streak(flow["foreign"])
        if foreign_5 > 0 and institution_5 > 0:
            combo_label, combo_color = "동반 순매수", "#15803D"
        elif foreign_5 < 0 and institution_5 < 0:
            combo_label, combo_color = "동반 순매도", "#DC2626"
        elif foreign_5 > 0:
            combo_label, combo_color = "외국인 순매수", "#16A34A"
        elif institution_5 > 0:
            combo_label, combo_color = "기관 순매수", "#B45309"
        else:
            combo_label, combo_color = "혼조", "#6B7280"

        if foreign_streak > 0:
            streak_label = f"{foreign_streak}일 순매수"
            streak_color = "#15803D"
        elif foreign_streak < 0:
            streak_label = f"{abs(foreign_streak)}일 순매도"
            streak_color = "#DC2626"
        else:
            streak_label, streak_color = "보합", "#6B7280"

        if combined_20 > 0:
            trend_label, trend_color = "순매수 우위", "#15803D"
        elif combined_20 < 0:
            trend_label, trend_color = "순매도 우위", "#DC2626"
        else:
            trend_label, trend_color = "혼조", "#6B7280"

        if pd.notna(holding_change) and holding_change > 0:
            holding_color = "#15803D"
        elif pd.notna(holding_change) and holding_change < 0:
            holding_color = "#DC2626"
        else:
            holding_color = "#6B7280"

        if individual_5 > 0 and combined_5 < 0:
            individual_label, individual_color = "개인만 매수", "#B45309"
        elif individual_5 < 0 and combined_5 > 0:
            individual_label, individual_color = "개인만 매도", "#2563EB"
        elif individual_5 > 0:
            individual_label, individual_color = "동반 매수", "#15803D"
        elif individual_5 < 0:
            individual_label, individual_color = "동반 매도", "#DC2626"
        else:
            individual_label, individual_color = "혼조", "#6B7280"

        combo_key = f"flow_combo_{profile.code}"
        streak_key = f"flow_streak_{profile.code}"
        trend_key = f"flow_trend_{profile.code}"
        holding_key = f"flow_holding_{profile.code}"
        individual_key = f"flow_individual_{profile.code}"
        st.markdown("**수급 해석**")
        st.markdown(
            metric_color_style(combo_key, combo_color)
            + metric_color_style(streak_key, streak_color)
            + metric_color_style(trend_key, trend_color)
            + metric_color_style(holding_key, holding_color)
            + metric_color_style(individual_key, individual_color),
            unsafe_allow_html=True,
        )
        insight_columns = st.columns(5)
        with insight_columns[0]:
            with st.container(key=combo_key):
                st.metric(
                    "수급 조합",
                    combo_label,
                    help="외국인·기관 5일 누적 부호 조합입니다.",
                    border=True,
                )
        with insight_columns[1]:
            with st.container(key=streak_key):
                st.metric(
                    "외국인 연속",
                    streak_label,
                    help="외국인 최근 연속 순매수·순매도 일수입니다.",
                    border=True,
                )
        with insight_columns[2]:
            with st.container(key=trend_key):
                st.metric(
                    "20일 수급",
                    trend_label,
                    help="외국인+기관 20일 누적 순매수 방향입니다.",
                    border=True,
                )
        with insight_columns[3]:
            with st.container(key=holding_key):
                st.metric(
                    "외국인 보유율",
                    (
                        f"{holding_change:+.2f}%p"
                        if pd.notna(holding_change)
                        else "-"
                    ),
                    help="외국인 보유율의 5거래일 변화입니다.",
                    border=True,
                )
        with insight_columns[4]:
            with st.container(key=individual_key):
                st.metric(
                    "개인 수급",
                    individual_label,
                    help="개인 5일 누적과 외국인+기관 방향을 비교합니다.",
                    border=True,
                )

        foreign_prev_5 = (
            float(flow["foreign"].iloc[-10:-5].sum())
            if len(flow) >= 10
            else float("nan")
        )
        price_5d = (
            float(close.iloc[-1] / close.iloc[-6] - 1)
            if len(close) >= 6 and pd.notna(close.iloc[-6]) and close.iloc[-6] > 0
            else float("nan")
        )
        mixed_sign = (foreign_5 > 0 > institution_5) or (
            foreign_5 < 0 < institution_5
        )
        near_zero = (
            abs(combined_5) <= (abs(foreign_5) + abs(institution_5)) * 0.2
            if (abs(foreign_5) + abs(institution_5)) > 0
            else True
        )
        scenario_exit = (
            pd.notna(holding_change)
            and holding_change < 0
            and institution_5 < 0
        )
        scenario_weaken = (
            pd.notna(price_5d) and price_5d > 0 and foreign_5 < 0
        )
        scenario_turn = (
            pd.notna(foreign_prev_5)
            and foreign_prev_5 < 0
            and foreign_5 > 0
            and pd.notna(volume_ratio)
            and volume_ratio >= 1.5
        )

        if scenario_exit:
            scenario_label = "수급 이탈"
            scenario_color = "#DC2626"
            scenario_reason = (
                f"외국인 보유율 5일 {holding_change:+.2f}%p · "
                f"기관 5일 {_fmt_shares(institution_5)}"
            )
        elif scenario_weaken:
            scenario_label = "상승 약화"
            scenario_color = "#B45309"
            scenario_reason = (
                f"주가 5일 {price_5d * 100:+.1f}% · "
                f"외국인 5일 {_fmt_shares(foreign_5)}"
            )
        elif foreign_5 < 0 and institution_5 < 0:
            scenario_label = "동반 순매도"
            scenario_color = "#DC2626"
            scenario_reason = (
                f"외국인 {_fmt_shares(foreign_5)} · "
                f"기관 {_fmt_shares(institution_5)}"
            )
        elif scenario_turn:
            scenario_label = "추세 전환"
            scenario_color = "#16A34A"
            scenario_reason = (
                f"외국인 5일 {_fmt_shares(foreign_5)} "
                f"(직전 5일 {_fmt_shares(foreign_prev_5)}) · "
                f"거래량 {volume_ratio:.2f}배"
            )
        elif foreign_5 > 0 and institution_5 > 0:
            scenario_label = "수급 개선"
            scenario_color = "#15803D"
            scenario_reason = (
                f"외국인 {_fmt_shares(foreign_5)} · "
                f"기관 {_fmt_shares(institution_5)}"
            )
        elif individual_5 > 0 and combined_5 < 0:
            scenario_label = "개인 역행"
            scenario_color = "#B45309"
            scenario_reason = (
                f"개인 {_fmt_shares(individual_5)} · "
                f"외국인+기관 {_fmt_shares(combined_5)}"
            )
        elif mixed_sign or near_zero:
            scenario_label = "수급 균형"
            scenario_color = "#2563EB"
            scenario_reason = (
                f"외국인 {_fmt_shares(foreign_5)} · "
                f"기관 {_fmt_shares(institution_5)} (혼조)"
            )
        else:
            scenario_label = "관망"
            scenario_color = "#6B7280"
            scenario_reason = "5일 수급 신호가 뚜렷하지 않음"

        scenario_key = f"flow_scenario_{profile.code}"
        st.markdown("**수급 시나리오**")
        st.markdown(
            metric_color_style(scenario_key, scenario_color)
            + (
                f"<style>.st-key-{scenario_key} [data-testid='stMetricValue'] "
                "{ font-size: 2rem; }</style>"
            ),
            unsafe_allow_html=True,
        )
        with st.container(key=scenario_key):
            st.metric(
                "수급 시나리오",
                scenario_label,
                help=scenario_reason,
                border=True,
            )
        st.caption(f"판단 근거: {scenario_reason}")

    else:
        card_columns[3].metric(
            "20일 평균 거래량",
            f"{volume_avg20:,.0f}주" if pd.notna(volume_avg20) else "-",
            border=True,
        )

    st.markdown("**거래량과 이동평균**")
    volume_tail = volume.tail(120)
    up_days = close.diff().reindex(volume_tail.index) >= 0
    volume_figure = go.Figure()
    volume_figure.add_trace(
        go.Bar(
            x=volume_tail.index,
            y=volume_tail.values,
            name="거래량",
            marker_color=[
                "#DC2626" if flag else "#2563EB" for flag in up_days
            ],
            opacity=0.7,
        )
    )
    for period, color in ((5, "#F39C12"), (20, "#2E86DE"), (60, "#27AE60")):
        ma = {"5": volume_ma5, "20": volume_ma20, "60": volume_ma60}[str(period)]
        volume_figure.add_trace(
            go.Scatter(
                x=volume_tail.index,
                y=ma.reindex(volume_tail.index),
                mode="lines",
                name=f"거래량 MA{period}",
                line=dict(color=color, width=1.2),
            )
        )
    volume_figure.update_layout(
        height=300,
        margin=dict(l=10, r=10, t=10, b=10),
        hovermode="x unified",
        yaxis_title="거래량(주)",
        legend=dict(orientation="h", y=-0.2),
    )
    _show_chart(
        volume_figure, width="stretch", key=f"volume_chart_{profile.code}"
    )

    if has_flow:
        st.markdown("**투자자별 순매수 (최근 40거래일)**")
        flow_tail = flow.tail(40)
        flow_figure = go.Figure()
        for column, label, color in (
            ("foreign", "외국인", "#DC2626"),
            ("institution", "기관", "#F39C12"),
            ("individual", "개인", "#2563EB"),
        ):
            flow_figure.add_trace(
                go.Bar(
                    x=flow_tail.index,
                    y=flow_tail[column],
                    name=label,
                    marker_color=color,
                )
            )
        flow_figure.update_layout(
            height=300,
            margin=dict(l=10, r=10, t=10, b=10),
            barmode="group",
            hovermode="x unified",
            yaxis_title="순매수(주)",
            legend=dict(orientation="h", y=-0.2),
        )
        _show_chart(
            flow_figure, width="stretch", key=f"flow_chart_{profile.code}"
        )

    obv_column, mfi_column = st.columns(2)
    with obv_column:
        st.markdown("**OBV**")
        obv_tail = obv.tail(120)
        obv_figure = go.Figure(
            go.Scatter(
                x=obv_tail.index,
                y=obv_tail.values,
                mode="lines",
                name="OBV",
                line=dict(color="#8E44AD", width=1.8),
            )
        )
        obv_figure.update_layout(
            height=260,
            margin=dict(l=10, r=10, t=10, b=10),
            hovermode="x unified",
            showlegend=False,
        )
        _show_chart(
            obv_figure, width="stretch", key=f"obv_chart_{profile.code}"
        )
    with mfi_column:
        st.markdown("**MFI (14)**")
        mfi_tail = mfi.tail(120)
        mfi_figure = go.Figure()
        mfi_figure.add_hrect(
            y0=20,
            y1=80,
            fillcolor="rgba(148, 163, 184, 0.10)",
            line_width=0,
        )
        mfi_figure.add_hline(
            y=80, line_dash="dash", line_color="#DC2626", line_width=1
        )
        mfi_figure.add_hline(
            y=20, line_dash="dash", line_color="#2563EB", line_width=1
        )
        mfi_figure.add_trace(
            go.Scatter(
                x=mfi_tail.index,
                y=mfi_tail.values,
                mode="lines",
                name="MFI(14)",
                line=dict(color="#8E44AD", width=1.8),
            )
        )
        mfi_figure.update_layout(
            height=260,
            margin=dict(l=10, r=10, t=10, b=10),
            hovermode="x unified",
            showlegend=False,
        )
        mfi_figure.update_yaxes(range=[0, 100], title="MFI")
        _show_chart(
            mfi_figure, width="stretch", key=f"mfi_chart_{profile.code}"
        )

    st.divider()
    st.subheader("현재 지표 요약")
    bandwidth_window = bandwidth.tail(252).dropna()
    bandwidth_percentile = (
        float((bandwidth_window <= bandwidth_last).mean() * 100)
        if not bandwidth_window.empty and pd.notna(bandwidth_last)
        else float("nan")
    )
    summary = pd.DataFrame(
        [
            {"지표": "MA5", "값": fmt_price(mas[5].iloc[-1])},
            {"지표": "MA20", "값": fmt_price(mas[20].iloc[-1])},
            {"지표": "MA60", "값": fmt_price(mas[60].iloc[-1])},
            {"지표": "MA120", "값": fmt_price(mas[120].iloc[-1])},
            {"지표": "이동평균 배열", "값": alignment},
            {"지표": "최근 크로스", "값": f"{cross_label}{cross_note}"},
            {
                "지표": "RSI (14)",
                "값": f"{rsi_last:.1f} · {rsi_label}"
                if pd.notna(rsi_last)
                else "-",
            },
            {
                "지표": "볼린저 %B",
                "값": f"{pct_b_last * 100:.1f}% · {band_label}"
                if pd.notna(pct_b_last)
                else "-",
            },
            {
                "지표": "밴드 폭",
                "값": (
                    f"{bandwidth_last * 100:.1f}% · 최근 1년 "
                    f"{bandwidth_percentile:.0f}% 분위"
                    if pd.notna(bandwidth_last)
                    and pd.notna(bandwidth_percentile)
                    else "-"
                ),
            },
            {
                "지표": "거래량 배율",
                "값": (
                    f"{volume_ratio:.2f}배 · {volume_label}"
                    if pd.notna(volume_ratio)
                    else "-"
                ),
            },
            {"지표": "OBV 추세", "값": obv_label},
            {
                "지표": "MFI (14)",
                "값": (
                    f"{mfi_last:.1f} · {mfi_label}"
                    if pd.notna(mfi_last)
                    else "-"
                ),
            },
            *(
                [
                    {"지표": "외국인 5일", "값": _fmt_shares(foreign_5)},
                    {"지표": "기관 5일", "값": _fmt_shares(institution_5)},
                ]
                if has_flow
                else []
            ),
        ]
    )
    st.dataframe(summary, hide_index=True, width="stretch")

    st.divider()
    st.subheader("지표 설명")
    with st.expander("이동평균선 · 골든크로스 · 정배열/역배열"):
        st.markdown(
            """
- **5일선**: 최근 1주일 평균입니다. 단기 매매 흐름을 가장 민감하게 반영합니다.
- **20일선**: 약 1개월 평균입니다. 단기 추세의 기준선으로 많이 사용합니다.
- **60일선**: 약 3개월 평균입니다. 중기 추세를 판단합니다.
- **120일선**: 약 6개월 평균입니다. 장기 추세의 방향을 보여줍니다.
- **골든크로스**: 단기선(5일)이 장기선(20일)을 아래에서 위로 돌파한 상태입니다. 추세 전환의 참고 신호입니다.
- **데드크로스**: 단기선이 장기선을 위에서 아래로 이탈한 상태입니다. 추세 약화의 참고 신호입니다.
- **정배열**: 5일 > 20일 > 60일 > 120일 순으로 정렬된 상태입니다. 기간별 상승 추세가 일치합니다.
- **역배열**: 5일 < 20일 < 60일 < 120일 순으로 정렬된 상태입니다. 기간별 하락 추세가 일치합니다.
- **혼조**: 정배열도 역배열도 아닌 상태입니다. 추세 전환기이거나 횡보 구간일 수 있습니다.
"""
        )
    with st.expander("RSI (상대강도지수)"):
        st.markdown(
            """
RSI는 최근 14일간 **상승폭과 하락폭의 비율**을 0~100으로 나타낸 지표입니다.

- **70 이상**: 과매수 구간. 단기 상승이 과열되었을 수 있습니다.
- **50~70**: 상승 우위. 매수세가 조금 더 강한 구간입니다.
- **30~50**: 하락 우위. 매도세가 조금 더 강한 구간입니다.
- **30 이하**: 과매도 구간. 단기 하락이 과도했을 수 있습니다.

RSI가 70을 넘어도 추세가 계속 강할 수 있고, 30 아래에서도 추가 하락할 수 있습니다.
주가와 RSI가 반대로 움직이는 **다이버전스**는 추세 전환의 참고 신호로만 사용하세요.
"""
        )
    with st.expander("볼린저 밴드"):
        st.markdown(
            """
볼린저 밴드는 **20일 이동평균선**과 그 주변의 **표준편차 ±2배**로 만든 밴드입니다.

- **중심선**: 20일 이동평균입니다.
- **상단 밴드**: 중심선 + 2 × 표준편차입니다.
- **하단 밴드**: 중심선 − 2 × 표준편차입니다.
- **%B**: 현재 주가가 밴드 안에서 어디에 있는지 나타냅니다. 0%는 하단, 100%는 상단입니다.
  - 100% 이상: 상단 밴드 이탈 (과열 가능)
  - 80~100%: 상단 밴드 근접
  - 20~80%: 밴드 내부
  - 0~20%: 하단 밴드 근접
  - 0% 이하: 하단 밴드 이탈 (과매도 가능)
- **밴드 폭**: 밴드가 좁아지면 변동성 축소(스퀴즈), 넓어지면 변동성 확대입니다.

밴드 이탈은 추세 지속의 신호일 수도 있고, 평균 회귀의 신호일 수도 있습니다.
거래량과 추세를 함께 확인하세요.
"""
        )

    with st.expander("수급 (투자자별 순매수)"):
        st.markdown(
            """
**순매수 = 매수량 − 매도량**입니다. 양수면 그 투자자 집단이 순매수, 음수면 순매도입니다.

- **외국인**: 글로벌 자금 흐름과 장기 수급을 보여줍니다. 보유율 변화와 함께 보세요.
- **기관**: 연기금·자산운용·보험·증권사 등을 합산합니다. ETF 설정·환매와 프로그램 매매의 영향을 받습니다.
- **개인**: 외국인·기관과 반대 방향으로 움직이는 경우가 많습니다.

**5일·20일 누적**은 하루치 노이즈를 줄이고 수급 방향을 보기 위한 값입니다.

| 상황 | 해석 |
|---|---|
| 외국인 + 기관 동반 순매수 | 수급 개선, 추세 지속에 우호적 |
| 외국인 순매수 전환 + 거래량 증가 | 추세 전환 참고 신호 |
| 주가 상승 + 외국인 순매도 | 상승 지속성 약화 가능 |
| 외국인 보유율 하락 + 기관 순매도 | 수급 이탈 주의 |

**수급 시나리오**는 아래 조건을 우선순위대로 판정해 현재 상태 **1개**를 카드로 표시합니다.

- **수급 이탈**: 외국인 보유율 5일 하락 + 기관 5일 순매도
- **상승 약화**: 주가 5일 상승 + 외국인 5일 순매도
- **동반 순매도**: 외국인·기관 5일 동반 순매도
- **추세 전환**: 직전 5일 외국인 순매도 → 최근 5일 순매수 + 거래량 1.5배 이상
- **수급 개선**: 외국인+기관 5일 동반 순매수
- **개인 역행**: 개인만 순매수, 외국인·기관은 순매도
- **수급 균형**: 외국인·기관 방향이 엇갈리거나 규모가 작음
- **관망**: 뚜렷한 신호 없음

**한계**: 연기금·ETF·프로그램 매매, 공매도·대차 거래, 장외 거래는 순매수에 그대로 반영되지 않습니다. 하루치 수급은 이벤트성 매매로 왜곡될 수 있으므로 5일·20일 누적과 함께 보세요.
"""
        )
    with st.expander("거래량 · OBV · MFI"):
        st.markdown(
            """
**거래량 배율 = 당일 거래량 ÷ 20일 평균 거래량**

| 배율 | 표시 | 의미 |
|---|---|---|
| 2.0배 이상 | 급증 | 강한 관심·이벤트 가능 |
| 1.5~2.0배 | 증가 | 관심 증가 |
| 0.5~1.5배 | 보통 | 평균 수준 |
| 0.5배 이하 | 감소 | 관심 저하·휴식 |

**가격-거래량 조합**

| 가격 | 거래량 | 해석 |
|---|---|---|
| 상승 | 증가 | 추세 신뢰도 높음 |
| 상승 | 감소 | 상승 동력 약화 |
| 하락 | 증가 | 매도 압력 강함 |
| 하락 | 감소 | 매도 소강 |

**OBV (On-Balance Volume)** 는 상승일 거래량을 더하고 하락일 거래량을 빼서 누적한 값입니다. 주가와 OBV가 같이 상승하면 매수세 유입으로 보고, 주가는 오르는데 OBV가 하락하면 **다이버전스**로 추세 약화를 의심합니다.

**MFI (Money Flow Index, 14일)** 는 거래량을 반영한 RSI입니다.

- **80 이상**: 과매수
- **20 이하**: 과매도
- **50 이상**: 상승 우위, **50 미만**: 하락 우위

MFI는 가격만 보는 RSI보다 거래량을 반영하지만, 급등락·블록딜이 있으면 왜곡될 수 있습니다. 거래량 배율·이동평균과 함께 확인하세요.
"""
        )

    def _tech_buy_zone() -> str:
        if buy_zone is None:
            return (
                "<p class='meta'>현재가 아래에서 지지 후보를 찾지 못했습니다. "
                "조회 기간을 늘리거나 다른 종목으로 확인해 보세요.</p>"
            )
        position = str(buy_zone["position"])
        score = float(buy_zone["score"])
        distance_text = fmt_pct(float(buy_zone["distance"]), signed=True)
        metrics = _report_metrics(
            [
                (
                    "매수 참고 구간",
                    f"{fmt_price(float(buy_zone['low']))} (하단) / "
                    f"{fmt_price(float(buy_zone['high']))} (상단)",
                ),
                ("현재가 위치", position),
                ("구간 중심 대비", distance_text),
                ("매수 매력도", f"{score:.0f}/100"),
                ("겹친 지지", f"{int(buy_zone['touches'])}개"),
            ]
        )
        if position == "구간 위":
            guidance = (
                f"현재가가 참고 구간 중심보다 {distance_text} 높습니다. "
                "조정 시 구간 접근 여부와 지지 반응을 확인하세요."
            )
        elif position == "구간 내":
            guidance = (
                "현재가가 참고 구간 안에 있습니다. 지지 여부와 거래량을 함께 확인하세요."
            )
        else:
            guidance = (
                f"현재가가 참고 구간 중심보다 {distance_text} 낮습니다. "
                "지지선 이탈인지 속임수인지 확인이 필요합니다."
            )
        labels = ", ".join(str(label) for label in buy_zone["labels"])
        note = _report_note(
            "기술적 매수 구간 계산 기준",
            [
                "지지 구간, MA20·MA60·MA120, 볼린저 하단, 상승 추세선을 현재가 아래에서 모읍니다.",
                "후보 간격이 ATR의 0.8배 이내로 겹치면 하나의 가격대로 합칩니다.",
                "겹친 후보의 가중치 합이 가장 큰 구간을 사용합니다.",
                "매수 매력도는 겹친 지지, RSI, 볼린저 %B, 이동평균 배열, 현재가 근접도를 합산합니다.",
                "기술적 참고값이므로 실적·밸류에이션·거래량과 함께 확인하세요.",
            ],
        )
        return (
            metrics
            + _report_caption(guidance)
            + _report_caption(f"구성: {labels} · 겹친 지지 {int(buy_zone['touches'])}개")
            + note
        )

    def _tech_summary() -> str:
        metrics = _report_metrics(
            [
                ("종가", fmt_price(last_close)),
                ("이동평균 배열", alignment),
                ("최근 크로스", cross_label),
                (
                    "RSI (14)",
                    f"{rsi_last:.1f} · {rsi_label}" if pd.notna(rsi_last) else "-",
                ),
                (
                    "볼린저 위치",
                    f"{pct_b_last * 100:.0f}% · {band_label}"
                    if pd.notna(pct_b_last)
                    else "-",
                ),
                (
                    "거래량 배율",
                    f"{volume_ratio:.2f}배 · {volume_label}"
                    if pd.notna(volume_ratio)
                    else "-",
                ),
                ("OBV 추세", obv_label),
                (
                    "MFI (14)",
                    f"{mfi_last:.1f} · {mfi_label}" if pd.notna(mfi_last) else "-",
                ),
            ]
        )
        note = _report_caption(
            f"MA5·MA20 기준{cross_note}{mid_note} · RSI {rsi_label} · "
            f"볼린저 {band_label}"
        )
        return metrics + note

    def _tech_ma() -> str:
        rows = [
            {
                "지표": f"MA{period}",
                "값": fmt_price(mas[period].iloc[-1]),
            }
            for period in (5, 20, 60, 120)
        ]
        rows.append({"지표": "이동평균 배열", "값": alignment})
        rows.append({"지표": "최근 크로스 (5·20)", "값": cross_label})
        chart = _report_chart(
            _cached_chart(f"ma_chart_{profile.code}"),
            "종가와 5·20·60·120일 이동평균선 · 점선은 최근 5·20 크로스 시점",
        )
        note = _report_note(
            "이동평균선 해석",
            [
                "5일선은 단기, 20일선은 약 1개월, 60일선은 중기, 120일선은 장기 추세를 봅니다.",
                "정배열(5>20>60>120)은 기간별 상승 추세가 일치하는 상태입니다.",
                "역배열(5<20<60<120)은 기간별 하락 추세가 일치하는 상태입니다.",
                "골든크로스는 단기선이 장기선을 위로 돌파, 데드크로스는 아래로 이탈한 상태입니다.",
            ],
        )
        return _report_table(pd.DataFrame(rows)) + chart + note

    def _tech_oscillators() -> str:
        table = _report_table(
            pd.DataFrame(
                [
                    {
                        "지표": "RSI (14)",
                        "값": f"{rsi_last:.1f}" if pd.notna(rsi_last) else "-",
                        "판단": rsi_label,
                    },
                    {
                        "지표": "볼린저 %B",
                        "값": f"{pct_b_last * 100:.1f}%"
                        if pd.notna(pct_b_last)
                        else "-",
                        "판단": band_label,
                    },
                    {
                        "지표": "MFI (14)",
                        "값": f"{mfi_last:.1f}" if pd.notna(mfi_last) else "-",
                        "판단": mfi_label,
                    },
                ]
            )
        )
        charts = (
            _report_chart(
                _cached_chart(f"rsi_chart_{profile.code}"),
                "RSI 70 이상은 과매수, 30 이하는 과매도 참고 구간입니다.",
            )
            + _report_chart(
                _cached_chart(f"band_chart_{profile.code}"),
                "볼린저 밴드 20일 ±2σ · %B가 100%에 가까우면 상단, 0%에 가까우면 하단입니다.",
            )
        )
        note = _report_note(
            "RSI · 볼린저 해석",
            [
                "RSI 70 이상은 단기 과열, 30 이하는 단기 과매도 참고 구간입니다.",
                "추세가 강하면 RSI가 오래 과매수·과매도에 머물 수 있습니다.",
                "볼린저 %B 100% 이상은 상단 밴드 이탈, 0% 이하는 하단 밴드 이탈입니다.",
                "밴드 폭이 좁아지면 변동성 축소(스퀴즈), 넓어지면 변동성 확대입니다.",
            ],
        )
        return table + charts + note

    def _tech_levels() -> str:
        data = _technical_level_data(prices, close, choice)
        rows = []
        for index, zone in enumerate(data["supports"], start=1):
            rows.append(
                {
                    "구분": f"지지 {index}",
                    "가격 구간": (
                        f"{fmt_price(float(zone['low']))} ~ "
                        f"{fmt_price(float(zone['high']))}"
                    ),
                    "터치": f"{int(zone['touches'])}회",
                }
            )
        for index, zone in enumerate(data["resistances"], start=1):
            rows.append(
                {
                    "구분": f"저항 {index}",
                    "가격 구간": (
                        f"{fmt_price(float(zone['low']))} ~ "
                        f"{fmt_price(float(zone['high']))}"
                    ),
                    "터치": f"{int(zone['touches'])}회",
                }
            )
        for label, info in (
            ("상승 추세선", data["uptrend"]),
            ("하락 추세선", data["downtrend"]),
        ):
            if info is None:
                continue
            end_value = _trendline_value(info, data["subset"].index[-1])
            rows.append(
                {
                    "구분": label,
                    "가격 구간": (
                        f"{pd.Timestamp(info['start']).strftime('%Y-%m-%d')} "
                        f"{fmt_price(float(info['start_price']))} → "
                        f"{fmt_price(end_value)}"
                    ),
                    "터치": f"{int(info['touches'])}회",
                }
            )
        chart = _report_chart(
            _cached_chart(f"levels_chart_{profile.code}"),
            "캔들·지지/저항 구간·자동 추세선 · 조회 기간 "
            f"{choice}",
        )
        note = _report_caption(
            f"주요 변곡점 {len(data['pivot_highs'])}개 고점 · "
            f"{len(data['pivot_lows'])}개 저점 기준 · "
            f"ATR {fmt_price(float(data['atr_value']))}. "
            "구간과 추세선은 자동 탐지한 참고용이며, 실제 매매에서는 "
            "캔들 모양과 거래량을 함께 보세요."
        )
        return _report_table(pd.DataFrame(rows)) + chart + note

    def _tech_flow() -> str:
        blocks: list[str] = []
        metrics = _report_metrics(
            [
                (
                    "거래량 배율",
                    f"{volume_ratio:.2f}배 · {volume_label}"
                    if pd.notna(volume_ratio)
                    else "-",
                ),
                ("OBV 추세", obv_label),
                (
                    "MFI (14)",
                    f"{mfi_last:.1f} · {mfi_label}" if pd.notna(mfi_last) else "-",
                ),
            ]
        )
        blocks.append(metrics)
        blocks.append(
            _report_chart(
                _cached_chart(f"volume_chart_{profile.code}"),
                "거래량과 5·20·60일 거래량 이동평균 · 빨강은 상승일, 파랑은 하락일",
            )
        )

        if flow is not None and not flow.empty:
            foreign_5 = float(flow["foreign"].tail(5).sum())
            institution_5 = float(flow["institution"].tail(5).sum())
            individual_5 = float(flow["individual"].tail(5).sum())
            foreign_20 = float(flow["foreign"].tail(20).sum())
            institution_20 = float(flow["institution"].tail(20).sum())
            holding_change = float("nan")
            if "foreign_hold" in flow.columns and len(flow) >= 6:
                holding_change = float(
                    flow["foreign_hold"].iloc[-1] - flow["foreign_hold"].iloc[-6]
                )
            blocks.append(
                _report_metrics(
                    [
                        ("외국인 5일", _fmt_shares(foreign_5)),
                        ("기관 5일", _fmt_shares(institution_5)),
                        ("개인 5일", _fmt_shares(individual_5)),
                        ("외국인 20일", _fmt_shares(foreign_20)),
                        ("기관 20일", _fmt_shares(institution_20)),
                        ("수급 시나리오", scenario_label),
                    ]
                )
            )
            blocks.append(
                _report_chart(
                    _cached_chart(f"flow_chart_{profile.code}"),
                    "투자자별 순매수 (최근 40거래일)",
                )
            )
            blocks.append(
                _report_note(
                    f"수급 시나리오 · {scenario_label}",
                    [
                        f"판단 근거: {scenario_reason}",
                        "수급 시나리오는 우선순위 조건을 판정해 현재 상태 1개만 표시합니다.",
                        "하루치 수급은 이벤트성 매매로 왜곡될 수 있으므로 5일·20일 누적과 함께 보세요.",
                    ],
                )
            )
            recent = flow.tail(10).copy()
            recent.index = [
                pd.Timestamp(index).strftime("%Y-%m-%d") for index in recent.index
            ]
            display = pd.DataFrame(
                {
                    "날짜": recent.index,
                    "외국인": recent["foreign"].map(_fmt_shares),
                    "기관": recent["institution"].map(_fmt_shares),
                    "개인": recent["individual"].map(_fmt_shares),
                    "외국인 보유율": recent["foreign_hold"].map(
                        lambda value: f"{value:.2f}%" if pd.notna(value) else "-"
                    ),
                }
            )
            blocks.append("<h3>최근 10거래일</h3>" + _report_table(display))
        else:
            blocks.append(
                _report_caption(
                    "미국 종목은 투자자별 수급 데이터를 제공하지 않아 "
                    "거래량·OBV·MFI만 표시합니다."
                )
            )

        blocks.append(
            _report_note(
                "거래량 · OBV · MFI 해석",
                [
                    "거래량 배율 = 당일 거래량 ÷ 20일 평균 거래량입니다.",
                    "2배 이상은 급증, 1.5~2배는 증가, 0.5~1.5배는 보통, 0.5배 이하는 감소입니다.",
                    "OBV는 상승일 거래량을 더하고 하락일 거래량을 빼서 누적한 값입니다.",
                    "MFI는 거래량을 반영한 RSI로, 80 이상은 과매수, 20 이하는 과매도 참고 구간입니다.",
                ],
            )
        )
        blocks.append(
            _report_chart(
                _cached_chart(f"obv_chart_{profile.code}"),
                "OBV (최근 120거래일)",
            )
        )
        blocks.append(
            _report_chart(
                _cached_chart(f"mfi_chart_{profile.code}"),
                "MFI 14 (최근 120거래일) · 80/20 기준선",
            )
        )
        return "".join(blocks)

    def _tech_indicator_table() -> str:
        rows = [
            {"지표": "MA5", "값": fmt_price(mas[5].iloc[-1])},
            {"지표": "MA20", "값": fmt_price(mas[20].iloc[-1])},
            {"지표": "MA60", "값": fmt_price(mas[60].iloc[-1])},
            {"지표": "MA120", "값": fmt_price(mas[120].iloc[-1])},
            {"지표": "이동평균 배열", "값": alignment},
            {"지표": "최근 크로스", "값": cross_label},
            {
                "지표": "RSI (14)",
                "값": f"{rsi_last:.1f} · {rsi_label}"
                if pd.notna(rsi_last)
                else "-",
            },
            {
                "지표": "볼린저 %B",
                "값": f"{pct_b_last * 100:.1f}% · {band_label}"
                if pd.notna(pct_b_last)
                else "-",
            },
            {
                "지표": "거래량 배율",
                "값": f"{volume_ratio:.2f}배 · {volume_label}"
                if pd.notna(volume_ratio)
                else "-",
            },
            {"지표": "OBV 추세", "값": obv_label},
            {
                "지표": "MFI (14)",
                "값": f"{mfi_last:.1f} · {mfi_label}"
                if pd.notna(mfi_last)
                else "-",
            },
        ]
        note = _report_note(
            "지표 요약 해석",
            [
                "이동평균 배열과 최근 크로스로 추세 방향을 먼저 확인합니다.",
                "RSI·볼린저 %B로 단기 과열·과매도와 변동성 위치를 봅니다.",
                "거래량 배율·OBV·MFI로 가격 움직임의 신뢰도를 보조 판단합니다.",
                "기술적 지표는 과거 가격 기반 참고 자료이며 투자 판단과 책임은 사용자에게 있습니다.",
            ],
        )
        return _report_table(pd.DataFrame(rows)) + note

    _render_report_ui(
        f"technical_{profile.code}",
        f"{profile.name} ({profile.code}) 기술적 분석 리포트",
        f"{profile.market} · 현재가 {fmt_price(profile.price)}",
        [
            {"key": "summary", "label": "요약 카드", "builder": _tech_summary},
            {
                "key": "buy_zone",
                "label": "매수 참고 구간",
                "builder": _tech_buy_zone,
            },
            {"key": "ma", "label": "이동평균선", "builder": _tech_ma},
            {
                "key": "oscillators",
                "label": "RSI·볼린저",
                "builder": _tech_oscillators,
            },
            {
                "key": "levels",
                "label": "추세선·지지/저항",
                "builder": _tech_levels,
            },
            {
                "key": "flow",
                "label": "수급·거래량",
                "builder": _tech_flow,
            },
            {
                "key": "indicator_table",
                "label": "현재 지표 요약",
                "builder": _tech_indicator_table,
            },
        ],
    )

    st.caption(
        "이 페이지의 지표는 과거 가격 데이터를 기반으로 한 참고 자료이며, "
        "투자 판단과 책임은 사용자에게 있습니다."
    )


def _valuation_axis_upper(series: pd.Series, quantile: float = 0.97) -> float:
    """Readable y-axis cap that keeps one-off multiple spikes from flattening the line."""
    values = series.replace([np.inf, -np.inf], np.nan).dropna()
    if values.empty:
        return 1.0
    upper = float(values.quantile(quantile))
    if not np.isfinite(upper) or upper <= 0:
        upper = float(values.max())
    # Keep the true maximum when it is close to the quantile (avoids clipping
    # normal ranges); only trim genuinely extreme one-off spikes.
    if float(values.max()) <= upper * 1.35:
        upper = float(values.max())
    return max(upper * 1.05, float(values.median()) * 1.4, 0.1)


def render_valuation_history(bundle: ds.StockBundle, years: int = 5) -> None:
    history = ds.build_valuation_history(bundle, years=years)
    if history is None or history.empty:
        if bundle.prices is None or bundle.prices.empty:
            st.info(
                "주가 데이터를 불러오지 못해 밸류에이션 이력을 계산할 수 없습니다. "
                "새로고침 후 다시 조회하세요."
            )
        elif bundle.annual is None or bundle.annual.empty:
            st.info(
                "재무제표 데이터를 불러오지 못해 밸류에이션 이력을 계산할 수 없습니다. "
                "새로고침 후 다시 조회하세요."
            )
        else:
            st.info("PER/PBR 이력 데이터를 계산할 수 없습니다.")
        return

    st.subheader(f"밸류에이션 추이 (최근 {years}년)")
    st.caption(
        "PER = 주가 ÷ 최근 4개 분기 EPS, PBR = 주가 ÷ 최근 분기 BPS, "
        "P/S = 주가 ÷ 주당 매출입니다. 실적 발표 시점(연간 90일, 분기 45일 후)에 "
        "계단식으로 반영합니다."
    )
    if history.attrs.get("fallback"):
        st.warning(
            "과거 재무 시계열을 불러오지 못해 현재 EPS/BPS 기준으로 표시합니다. "
            "새로고침 후 다시 조회하면 과거 이력이 복구될 수 있습니다."
        )

    per_available = "PER" in history.columns and history["PER"].notna().any()
    if per_available:
        specs = [("PER", "#2E86DE"), ("PBR", "#27AE60")]
    else:
        eps = bundle.metrics.get("eps", float("nan"))
        st.info(
            f"PER 이력 없음 — 최근 {years}년 EPS가 모두 0 이하(적자)입니다. "
            f"현재 EPS {fmt_price(eps)} · 적자 기업은 PBR·P/S를 참고하세요."
        )
        specs = [("PBR", "#27AE60"), ("PS", "#8E44AD")]

    columns = st.columns(2)
    for column, (key, color) in zip(columns, specs):
        with column:
            label = "P/S" if key == "PS" else key
            series = (
                history[key].dropna()
                if key in history.columns
                else pd.Series(dtype=float)
            )
            if series.empty:
                st.info(f"{label} 이력을 계산할 수 없습니다.")
                continue

            average = float(series.mean())
            latest = float(series.iloc[-1])
            figure = go.Figure()
            figure.add_trace(
                go.Scatter(
                    x=series.index,
                    y=series.values,
                    mode="lines",
                    name=label,
                    line=dict(color=color, width=1.8),
                )
            )
            figure.add_hline(
                y=average,
                line_dash="dash",
                line_color="#E74C3C",
                annotation_text=f"평균 {average:.2f}배",
                annotation_position="top left",
            )
            figure.update_layout(
                height=300,
                margin=dict(l=10, r=10, t=30, b=10),
                hovermode="x unified",
                yaxis_title=f"{label}(배)",
                showlegend=False,
            )
            if key == "PS":
                figure.update_yaxes(type="log")
            else:
                figure.update_yaxes(range=[0, _valuation_axis_upper(series)])
            _show_chart(
                figure,
                width="stretch",
                key=f"{key.lower()}_history_{bundle.profile.code}",
            )
            st.caption(
                f"현재 {latest:.2f}배 · {years}년 평균 {average:.2f}배 · "
                f"최고 {series.max():.2f}배 · 최저 {series.min():.2f}배"
            )


_BAND_COLORS = ("#27AE60", "#E74C3C", "#F39C12", "#8E44AD")


def render_valuation_bands(bundle: ds.StockBundle, years: int = 5) -> None:
    st.subheader("PER · PBR 밴드")
    st.caption(
        "한국 종목은 네이버(에프앤가이드) 밴드차트를 그대로 사용하고, 미국 종목은 "
        "과거 배수의 10·30·70·90% 구간에 컨센서스 EPS·BPS를 적용해 계산합니다. "
        "점선 이후는 컨센서스 기반 예상 구간입니다."
    )
    columns = st.columns(2)
    for column, metric in zip(columns, ("PER", "PBR")):
        with column:
            frame = ds.build_valuation_bands(bundle, metric, years)
            if frame is None or frame.empty:
                st.info(f"{metric} 밴드를 계산할 수 없습니다.")
                continue
            labels = list(frame.attrs.get("labels") or [])
            figure = go.Figure()
            figure.add_trace(
                go.Scatter(
                    x=frame.index,
                    y=frame["price"],
                    mode="lines",
                    name="주가",
                    line=dict(color="#2E86DE", width=2),
                )
            )
            for position, color in enumerate(_BAND_COLORS, start=1):
                label = (
                    labels[position - 1]
                    if position <= len(labels)
                    else f"밴드 {position}"
                )
                figure.add_trace(
                    go.Scatter(
                        x=frame.index,
                        y=frame[f"band{position}"],
                        mode="lines",
                        name=label,
                        line=dict(color=color, width=1.2),
                    )
                )
            last_price_date = frame.attrs.get("last_price_date")
            if last_price_date is not None and pd.notna(last_price_date):
                figure.add_vline(
                    x=last_price_date,
                    line_width=1,
                    line_dash="dot",
                    line_color="#9CA3AF",
                )
            figure.update_layout(
                height=320,
                margin=dict(l=10, r=10, t=30, b=10),
                hovermode="x unified",
                yaxis_title=f"{metric} 밴드(주가)",
                legend=dict(orientation="h", y=-0.22, font=dict(size=9)),
            )
            _show_chart(
                figure,
                width="stretch",
                key=f"{metric.lower()}_band_{bundle.profile.code}",
            )
            current = bundle.metrics.get(
                "per" if metric == "PER" else "pbr", float("nan")
            )
            band_labels = list(frame.attrs.get("labels") or [])
            source = frame.attrs.get("source") or "자체 계산"
            band_text = " · ".join(band_labels)
            caption = (
                f"현재 {fmt_multiple(current)} · " if pd.notna(current) else ""
            ) + f"{band_text} · 밴드 {source}"
            st.caption(caption)


def _clear_selection() -> None:
    for key in ("selected_code", "selected_name", "selected_market"):
        st.session_state.pop(key, None)


def render_sidebar() -> tuple[str, str, str] | None:
    st.sidebar.title("📈 Stock Valuation")
    page = st.sidebar.radio(
        "페이지",
        ["대시보드", "기술적 분석", "기업 개요", "종목 스크리닝", "세부 재무 정보", "밸류에이션", "계산기준"],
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
        listing = load_listing(region)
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


def get_bundle(code: str, market: str) -> ds.StockBundle | None:
    region = "US" if str(market).upper() == "US" else "KR"
    try:
        listing = load_listing(region)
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
        return load_bundle(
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


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------
def _annual_growth_points(
    annual: pd.DataFrame | None, columns: tuple[str, ...]
) -> list[tuple[int, float]]:
    """Annual values keyed by fiscal year, de-duplicated and sorted."""
    if annual is None or annual.empty:
        return []
    column = next((name for name in columns if name in annual.columns), None)
    if column is None:
        return []
    series = pd.to_numeric(annual[column], errors="coerce").dropna()
    points: dict[int, float] = {}
    for index, value in series.items():
        try:
            year = pd.Timestamp(index).year
        except (TypeError, ValueError):
            continue
        if pd.notna(value):
            points[year] = float(value)
    return sorted(points.items())


def compute_pegr(
    bundle: ds.StockBundle, per: float
) -> tuple[float, float, str]:
    """Return (PEGR, EPS growth rate, basis).

    Forward estimates are preferred: forward PER ÷ expected EPS growth. When
    consensus EPS is unavailable, fall back to 3-year EPS CAGR and then to the
    latest year-over-year growth. Non-positive growth makes PEGR meaningless.
    """
    price = float(getattr(bundle.profile, "price", float("nan")))
    estimates: dict[int, float] = {}
    for item in getattr(bundle, "consensus_estimates", []) or []:
        try:
            year = int(item.get("year"))
            value = item.get("eps")
            if value is None:
                continue
            eps = float(value)
        except (TypeError, ValueError):
            continue
        if pd.notna(eps) and eps > 0:
            estimates[year] = eps
    points = sorted(estimates.items())

    if len(points) >= 2:
        (year0, eps0), (year1, eps1) = points[0], points[1]
        growth = eps1 / eps0 - 1
        forward_per = price / eps0 if pd.notna(price) and price > 0 else per
        if growth > 0 and pd.notna(forward_per) and forward_per > 0:
            return (
                forward_per / (growth * 100),
                growth,
                f"{year0}E→{year1}E 컨센서스 EPS",
            )
        if growth <= 0:
            return (
                float("nan"),
                growth,
                f"{year0}E→{year1}E 컨센서스 EPS",
            )

    history: list[tuple[int, float]] = []
    growth_label = "EPS"
    for columns, label in ((("DilutedEPS", "BasicEPS"), "EPS"), (("NetIncome",), "순이익")):
        history = _annual_growth_points(bundle.annual, columns)
        if len(history) >= 2:
            growth_label = label
            break
    else:
        history = []

    if len(points) == 1 and history:
        year, eps = points[0]
        last_year, last_value = history[-1]
        if year > last_year and last_value > 0:
            growth = eps / last_value - 1
            if growth > 0 and pd.notna(per) and per > 0:
                return (
                    per / (growth * 100),
                    growth,
                    f"{last_year}→{year}E 컨센서스 EPS",
                )
            if growth <= 0:
                return (
                    float("nan"),
                    growth,
                    f"{last_year}→{year}E 컨센서스 EPS",
                )

    if len(history) >= 2:
        (year0, value0), (year1, value1) = history[0], history[-1]
        years = max(year1 - year0, 1)
        if value0 > 0 and value1 > 0:
            growth = (value1 / value0) ** (1 / years) - 1
            if growth > 0 and pd.notna(per) and per > 0:
                return per / (growth * 100), growth, f"최근 {years}년 {growth_label} CAGR"
            if growth <= 0:
                return float("nan"), growth, f"최근 {years}년 {growth_label} CAGR"
        (prev_year, prev_value), (last_year, last_value) = history[-2], history[-1]
        if (
            prev_value > 0
            and last_value > 0
            and last_year > prev_year
            and pd.notna(per)
            and per > 0
        ):
            growth = last_value / prev_value - 1
            if growth > 0:
                return per / (growth * 100), growth, f"최근 1년 {growth_label} 성장률"
            if growth <= 0:
                return float("nan"), growth, f"최근 1년 {growth_label} 성장률"

    return float("nan"), float("nan"), ""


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


def render_buffett_indicator(region: str) -> None:
    """Market-cap to GDP ratio for the selected market (Buffett Indicator)."""
    region = _buffett_region(region)
    listing = None
    try:
        listing = load_listing(region)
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

    gdp, gdp_year = load_nominal_gdp(region)
    gdp_source = "World Bank 연간"
    if pd.isna(gdp) or gdp <= 0:
        fallback_gdp = _BUFFETT_GDP_FALLBACK.get(region)
        if fallback_gdp is not None:
            gdp, gdp_year = fallback_gdp
            gdp_source = "World Bank 연간 · 내장 스냅샷"

    ratio = market_cap / gdp if pd.notna(gdp) and gdp > 0 else float("nan")
    history = load_buffett_history(region)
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


def render_dashboard(bundle: ds.StockBundle) -> None:
    _chart_cache().clear()
    _report_cache().clear()
    profile = bundle.profile
    _set_currency(profile.currency)
    defaults = compute_defaults(bundle)

    st.title("Financial Reporting and Valuation")
    st.caption(f"{profile.name} ({profile.code}) · {profile.market}")
    st.button(
        "🏢 기업 개요 · 컨센서스 보기",
        on_click=_open_company_overview,
        key=f"overview_button_{profile.code}",
    )

    prices = bundle.prices
    if prices is not None and not prices.empty and "Close" in prices.columns and len(prices) >= 2:
        change = prices["Close"].iloc[-1] - prices["Close"].iloc[-2]
        change_pct = change / prices["Close"].iloc[-2] if prices["Close"].iloc[-2] else float("nan")
        price_date = pd.Timestamp(prices.index[-1]).strftime("%Y-%m-%d")
    else:
        change = float("nan")
        change_pct = float("nan")
        price_date = "-"

    per = float("nan")
    pbr = float("nan")
    if pd.notna(profile.price):
        eps = bundle.metrics.get("eps", float("nan"))
        bps = bundle.metrics.get("bps", float("nan"))
        if pd.notna(eps) and eps > 0:
            per = profile.price / eps
        if pd.notna(bps) and bps > 0:
            pbr = profile.price / bps

    pegr, pegr_growth, pegr_basis = compute_pegr(bundle, per)

    eps = bundle.metrics.get("eps", float("nan"))
    bps = bundle.metrics.get("bps", float("nan"))
    per_reason = (
        "EPS가 0 이하(적자)라 PER을 계산할 수 없습니다."
        if pd.notna(eps) and eps <= 0
        else (
            "현재가 데이터가 없어 PER을 계산할 수 없습니다."
            if pd.isna(profile.price) or profile.price <= 0
            else "EPS 데이터가 없어 PER을 계산할 수 없습니다."
        )
    )
    pbr_reason = (
        "자기자본이 0 이하(자본잠식)라 PBR을 계산할 수 없습니다."
        if pd.notna(bps) and bps <= 0
        else (
            "현재가 데이터가 없어 PBR을 계산할 수 없습니다."
            if pd.isna(profile.price) or profile.price <= 0
            else "BPS 데이터가 없어 PBR을 계산할 수 없습니다."
        )
    )
    per_text, per_help = _status_multiple(per, per_reason)
    pbr_text, pbr_help = _status_multiple(pbr, pbr_reason)

    columns = st.columns(6)
    columns[0].metric("현재가", fmt_price(profile.price), delta=fmt_pct(change_pct, signed=True), border=True)
    columns[1].metric("시가총액", fmt_market_cap(profile.market_cap), border=True)
    columns[2].metric("PER", per_text, help=per_help or None, border=True)
    columns[3].metric("PBR", pbr_text, help=pbr_help or None, border=True)
    columns[4].metric("ROE", fmt_pct(defaults["roe"]), border=True)
    columns[5].metric("배당수익률", fmt_pct(bundle.metrics.get("dividend_yield", float("nan"))), border=True)
    st.caption(f"주가 기준일: {price_date} · PER/PBR은 최근 EPS/BPS 기준으로 재계산")

    needed = set()
    reasons: dict[str, str] = {}
    if pd.isna(per):
        needed.update({"P/S", "EV/Sales"})
        reasons.update(PER_ALT_REASONS)
    if pd.isna(pbr):
        needed.update({"P/S", "P/A"})
        reasons.update(PBR_ALT_REASONS)
    if needed:
        fallbacks = [
            (label, value)
            for label, value in alternative_multiples(bundle, defaults)
            if label in needed
        ]
        if fallbacks:
            render_alternative_metrics(
                fallbacks, "PER/PBR 대체 지표", reasons
            )

    forward_year, forward_rows = forward_metrics(bundle, defaults, profile.price)
    if forward_rows:
        st.caption(
            f"{forward_year}E 포워드: "
            + " · ".join(
                f"{label} {fmt_multiple(value)}" for label, value in forward_rows
            )
        )

    st.divider()
    render_buffett_indicator(profile.market)
    st.divider()
    st.subheader("주가 추이")
    render_price_chart(prices, key=f"price_chart_{profile.code}")

    st.divider()
    st.subheader("투자 지표")
    range_text = (
        f"{fmt_price(profile.low_52w)} ~ {fmt_price(profile.high_52w)}"
        if pd.notna(profile.low_52w) and pd.notna(profile.high_52w)
        else "-"
    )
    first_row = st.columns([1.3, 0.78, 0.78, 0.78, 1.36], gap="small")
    first_row[0].metric("52주 범위", range_text, border=True)
    first_row[1].metric(
        "EPS", fmt_price(bundle.metrics.get("eps", float("nan"))), border=True
    )
    first_row[2].metric(
        "BPS", fmt_price(bundle.metrics.get("bps", float("nan"))), border=True
    )
    first_row[3].metric(
        "주당배당금",
        fmt_price(bundle.metrics.get("dividend", float("nan"))),
        border=True,
    )
    first_row[4].metric(
        "발행주식수",
        f"{profile.shares / 1e6:,.1f}백만주" if pd.notna(profile.shares) else "-",
        border=True,
    )

    industry_per = getattr(bundle, "industry_per", float("nan"))
    industry_pbr = getattr(bundle, "industry_pbr", float("nan"))
    second_row = st.columns(3)
    second_row[0].metric(
        "동일 업종 PER", fmt_multiple(industry_per), border=True
    )
    second_row[1].metric(
        "동일 업종 PBR", fmt_multiple(industry_pbr), border=True
    )
    if pd.notna(pegr) and pd.notna(pegr_growth) and pegr_basis:
        pegr_note = (
            f"기준 1.0 · 성장률 {pegr_growth * 100:.1f}% · {pegr_basis}"
        )
    elif pd.notna(pegr_growth) and pegr_growth <= 0 and pegr_basis:
        pegr_note = (
            f"N/M · EPS 성장률 {pegr_growth * 100:.1f}% (0 이하) · {pegr_basis}"
        )
    elif pd.isna(per) or per <= 0:
        pegr_note = "N/M · PER 없음"
    else:
        pegr_note = "N/M · EPS 성장률 데이터 부족"
    with second_row[2]:
        render_metric_card(
            "PEGR",
            f"{pegr:,.2f}" if pd.notna(pegr) else "N/M",
            color=_heat_color(pegr, 1.0, 1.0),
            note=pegr_note,
            accent=pd.notna(pegr),
        )
    st.caption("색상: 파랑 = 1 미만 · 검정 = 1 부근 · 빨강 = 1 초과")

    references: list[str] = []
    if pd.notna(industry_per) and pd.notna(eps) and eps > 0:
        references.append(f"PER {fmt_price(industry_per * eps)}")
    if pd.notna(industry_pbr) and pd.notna(bps) and bps > 0:
        references.append(f"PBR {fmt_price(industry_pbr * bps)}")
    if references:
        st.caption("피어 상대가치 참고: " + " · ".join(references))
    st.caption(
        "동일 업종 피어 PER·PBR 중앙값"
        + (
            f" · {profile.industry}"
            if getattr(profile, "industry", "")
            else ""
        )
    )

    with st.expander("정상화 BPS로 PBR 보기"):
        base_bps = float(bps) if pd.notna(bps) and bps > 0 else 0.0
        normalized_bps = st.number_input(
            "정상화 BPS",
            min_value=0.0,
            value=base_bps,
            step=0.1 if _usd() else 100.0,
            key=f"normalized_bps_{profile.code}",
            help="일회성 이익·손실이나 자본 변동을 제거한 '정상 상태'의 주당순자산입니다.",
        )
        st.caption(
            "정상화 BPS는 일회성 이익·손실, 유상증자·자사주 매입 등으로 왜곡된 "
            "주당순자산을 정상 상태로 조정한 값입니다. 현재 BPS가 실제 수익창출력과 "
            "다르다고 판단될 때 직접 입력하세요."
        )
        if pd.notna(bps) and bps > 0:
            st.caption(
                f"현재 BPS {fmt_price(bps)} → 정상화 BPS {fmt_price(normalized_bps)}"
            )
        if normalized_bps > 0 and pd.notna(profile.price):
            st.metric(
                "정상화 PBR",
                fmt_multiple(profile.price / normalized_bps),
                help="현재가를 정상화 BPS로 나눈 PBR입니다. 1배 미만이면 정상화 자본 대비 저평가로 참고합니다.",
            )
            st.caption(
                "정상화 PBR = 현재가 ÷ 정상화 BPS. 1배 미만은 정상화 자본 대비 "
                "저평가, 1배 초과는 프리미엄으로 해석합니다. 업종·ROE·성장률과 "
                "함께 비교하세요."
            )

    st.divider()
    render_valuation_history(bundle)
    render_valuation_bands(bundle)

    st.divider()
    st.subheader("최근 연간 실적")
    metric_columns = st.columns(5)
    items = [
        ("매출액", "TotalRevenue"),
        ("영업이익", "OperatingIncome"),
        ("당기순이익", "NetIncome"),
        ("EBITDA", "EBITDA"),
        ("잉여현금흐름", "FreeCashFlow"),
    ]
    for column, (label, field) in zip(metric_columns, items):
        value = _latest(bundle.annual, field)
        if label == "EBITDA" and pd.isna(value):
            value = defaults["ebitda"]
        column.metric(label, fmt_eok(value), delta=fmt_pct(yoy(bundle.annual, field), signed=True), border=True)

    st.divider()
    st.subheader("실적 및 컨센서스")
    if bundle.naver_annual is not None and not bundle.naver_annual.empty:
        st.dataframe(naver_display(bundle.naver_annual, bundle.naver_consensus), width="stretch")
        st.caption("(E)는 컨센서스 추정치입니다. 재무 항목은 억원, EPS/BPS/주당배당금은 원, 비율은 %입니다.")
    elif str(profile.market).upper() == "US":
        us_consensus = getattr(bundle, "consensus", {}) or {}
        if us_consensus:
            consensus_year = int(defaults.get("base_year") or 0)
            st.markdown(f"**{consensus_year}E Yahoo 컨센서스**")
            consensus_columns = st.columns(3)
            consensus_columns[0].metric(
                "매출액",
                fmt_eok(us_consensus.get("revenue", float("nan"))),
                border=True,
            )
            consensus_columns[1].metric(
                "영업이익(추정)",
                fmt_eok(us_consensus.get("ebit", float("nan"))),
                border=True,
            )
            consensus_columns[2].metric(
                "EPS",
                fmt_price(us_consensus.get("eps", float("nan"))),
                border=True,
            )
            st.caption(
                "Yahoo 매출·EPS 추정치를 사용하며, 영업이익은 최근 영업이익률로 추정했습니다."
            )
        else:
            st.info(
                "미국 주식은 네이버 요약 대신 Yahoo Finance 재무제표를 사용합니다. "
                "'세부 재무 정보' 페이지를 확인하세요."
            )
    else:
        st.info("네이버 금융 요약 데이터를 불러오지 못했습니다.")

    st.divider()
    st.subheader("기본 가정 밸류에이션")
    st.caption(
        "아래 값은 최근 재무제표와 컨센서스 기반 기본 가정입니다. "
        "세부 조정은 '밸류에이션' 페이지에서 할 수 있습니다."
    )

    dcf_result = rim_result = ev_result = None
    try:
        dcf_result = val.run_dcf(default_dcf_inputs(defaults))
    except ValueError:
        pass
    try:
        rim_result = val.run_rim(default_rim_inputs(defaults))
    except ValueError:
        pass
    try:
        ev_result = val.run_ev_ebitda(default_ev_inputs(defaults))
    except ValueError:
        pass

    forecast_year = int(defaults["base_year"])
    base_note = (
        f"WACC {defaults['wacc'] * 100:.1f}% · "
        f"g {defaults['terminal_growth'] * 100:.1f}% · "
        f"CapEx 3년 평균 {defaults['capex_pct'] * 100:.1f}%"
    )
    consensus_source = defaults.get("consensus_source", "Naver")
    consensus_years_map = defaults.get("consensus_years", {}) or {}
    consensus_span = (
        f"{min(consensus_years_map)}E~{max(consensus_years_map)}E"
        if len(consensus_years_map) > 1
        else f"{forecast_year}E"
    )
    if pd.notna(defaults.get("consensus_revenue", float("nan"))):
        dcf_note = (
            f"{consensus_span} {consensus_source} 컨센서스 · " + base_note
        )
    else:
        dcf_note = base_note

    rim_note = f"Ke {defaults['ke'] * 100:.1f}% · 영구 ROE {defaults['roe_terminal'] * 100:.1f}%"
    if defaults.get("has_consensus_rim", False):
        rim_note = (
            f"{consensus_span} {consensus_source} 컨센서스 ROE "
            f"{defaults['rim_roe_start'] * 100:.1f}% · " + rim_note
        )

    if pd.notna(defaults.get("consensus_ebitda", float("nan"))):
        ev_note = (
            f"{forecast_year}E {consensus_source} 컨센서스 EBITDA "
            f"{fmt_eok(defaults['consensus_ebitda'])} · "
            f"{defaults['ev_multiple']:.1f}배"
        )
    else:
        ev_note = f"LTM EBITDA {fmt_eok(defaults['ebitda_ltm'])} · {defaults['ev_multiple']:.1f}배"

    columns = st.columns(3)
    cards = [
        ("DCF (FCFF)", dcf_result, dcf_note),
        ("RIM", rim_result, rim_note),
        ("EV/EBITDA", ev_result, ev_note),
    ]
    rim_book_value = defaults.get("rim_book_value", float("nan"))
    rim_unavailable = pd.notna(rim_book_value) and rim_book_value <= 0
    ev_ebitda_base = defaults.get("consensus_ebitda", float("nan"))
    if pd.isna(ev_ebitda_base) or ev_ebitda_base <= 0:
        ev_ebitda_base = defaults.get("ebitda_ltm", float("nan"))

    for column, (label, result, note) in zip(columns, cards):
        result_value = (
            getattr(result, "value_per_share", float("nan"))
            if result is not None
            else float("nan")
        )
        dcf_invalid = (
            label == "DCF (FCFF)"
            and result is not None
            and (
                result_value <= 0
                or getattr(result, "terminal_value", 0.0) <= 0
            )
        )
        if dcf_invalid:
            column.metric(
                label,
                "N/M",
                help=(
                    "FCFF 또는 계속가치가 음수라 DCF 적정가를 신뢰하기 어렵습니다. "
                    "CapEx 정상화, 매뉴얼 모드, EV/EBITDA를 함께 확인하세요."
                ),
                border=True,
            )
            continue
        if result is None or pd.isna(result_value):
            if label == "RIM" and rim_unavailable:
                help_text = (
                    "자기자본이 음수여서 RIM을 계산할 수 없습니다. "
                    "DCF 또는 EV/EBITDA를 사용하세요."
                )
            elif label == "EV/EBITDA":
                if pd.isna(ev_ebitda_base):
                    help_text = (
                        "EBITDA 데이터가 없어 EV/EBITDA를 계산할 수 없습니다. "
                        "EV/Sales·P/S를 참고하세요."
                    )
                elif ev_ebitda_base <= 0:
                    help_text = (
                        "EBITDA가 0 이하(적자)라 EV/EBITDA를 계산할 수 없습니다. "
                        "EV/Sales·P/S를 참고하세요."
                    )
                elif pd.isna(defaults.get("shares")) or defaults["shares"] <= 0:
                    help_text = "발행주식수 데이터가 없어 주당 가치를 계산할 수 없습니다."
                else:
                    help_text = "기초 데이터가 부족합니다."
            else:
                help_text = "기초 데이터가 부족합니다."
            column.metric(label, "N/M", help=help_text, border=True)
        else:
            column.metric(
                label,
                fmt_price(result_value),
                delta=fmt_pct(val.upside(result_value, profile.price), signed=True),
                help=note,
                border=True,
            )

    if dcf_result is not None and (
        dcf_result.value_per_share <= 0 or dcf_result.terminal_value <= 0
    ):
        st.warning(
            "DCF의 FCFF 또는 계속가치가 음수입니다. 최근 CapEx 급증이 반영된 결과일 수 있으므로 "
            "3년 평균 CapEx, 정상화 마진, 매뉴얼 모드를 함께 확인하세요."
        )

    if ev_result is None:
        fallbacks = [
            (fallback_label, fallback_value)
            for fallback_label, fallback_value in alternative_multiples(bundle, defaults)
            if fallback_label in {"EV/Sales", "P/S"}
        ]
        if fallbacks:
            render_alternative_metrics(
                fallbacks, "EV/EBITDA 대체 지표", EV_ALT_REASONS
            )

    sector = classify_industry(profile.industry)
    if sector == "financial":
        st.warning(
            "금융업은 EV/EBITDA보다 PBR·RIM·DDM이 적합합니다. "
            "EV/EBITDA는 참고용으로만 보세요."
        )
        ddm_value, ddm_note = ddm_reference(bundle, defaults)
        if pd.notna(ddm_value):
            st.metric(
                "DDM 참고가",
                fmt_price(ddm_value),
                help=f"Gordon DDM · {ddm_note}",
            )
    elif sector == "biotech":
        st.caption(
            "바이오·초기 성장주는 PER·EV/EBITDA보다 EV/Sales·시나리오 DCF가 적합합니다."
        )
    elif sector == "cyclical":
        st.caption(
            "경기민감 업종은 정점 EBITDA 대신 3년 평균·5년 mid-cycle EBITDA를 사용하세요."
        )

    if bundle.annual is None or bundle.annual.empty:
        st.warning("Yahoo Finance 상세 재무제표를 불러오지 못했습니다. 네이버 요약값과 직접 입력으로 계산합니다.")


    def _dashboard_metrics() -> str:
        items = [
            ("현재가", fmt_price(profile.price)),
            ("시가총액", fmt_market_cap(profile.market_cap)),
            ("PER", fmt_multiple(bundle.metrics.get("per", float("nan")))),
            ("PBR", fmt_multiple(bundle.metrics.get("pbr", float("nan")))),
            ("ROE", fmt_pct(defaults["roe"])),
            (
                "배당수익률",
                fmt_pct(bundle.metrics.get("dividend_yield", float("nan"))),
            ),
            ("EPS", fmt_price(bundle.metrics.get("eps", float("nan")))),
            ("BPS", fmt_price(bundle.metrics.get("bps", float("nan")))),
            ("주당배당금", fmt_price(bundle.metrics.get("dividend", float("nan")))),
            (
                "52주 최고",
                fmt_price(bundle.metrics.get("high_52w", float("nan"))),
            ),
            (
                "52주 최저",
                fmt_price(bundle.metrics.get("low_52w", float("nan"))),
            ),
            ("발행주식수", f"{profile.shares / 1e6:,.1f}백만주" if pd.notna(profile.shares) else "-"),
        ]
        note = _report_caption(
            f"주가 기준일: {price_date} · PER/PBR은 최근 EPS/BPS 기준으로 재계산"
        )
        return _report_metrics(items) + note

    def _dashboard_price_chart() -> str:
        period = str(st.session_state.get("price_range", "3년"))
        return _report_chart(
            _cached_chart(f"price_chart_{profile.code}"),
            f"주가 추이 · 조회 기간 {period} · 일별 종가 기준",
        ) or "<p class='meta'>주가 차트가 없습니다.</p>"

    def _dashboard_buffett() -> str:
        data = _report_cache().get("buffett") or {}
        if not data:
            return "<p class='meta'>버핏 지수 데이터를 불러오지 못했습니다.</p>"
        if data.get("warning"):
            return (
                f"<p class='meta'>{html.escape(str(data.get('warning')))}</p>"
            )
        ratio = float(data.get("ratio", float("nan")))
        recent_average = float(data.get("recent_average", float("nan")))
        metrics = _report_metrics(
            [
                (
                    "시장 시가총액",
                    fmt_market_cap(float(data.get("market_cap", float("nan")))),
                ),
                (
                    f"명목 GDP ({data.get('gdp_year')})"
                    if data.get("gdp_year")
                    else "명목 GDP",
                    fmt_market_cap(float(data.get("gdp", float("nan")))),
                ),
                (
                    "버핏 지수",
                    f"{ratio * 100:,.1f}%" if pd.notna(ratio) else "-",
                ),
                (
                    "최근 10년 평균",
                    f"{recent_average:.1f}%" if pd.notna(recent_average) else "-",
                ),
            ]
        )
        region = _buffett_region(profile.market)
        chart = _report_chart(
            _cached_chart(f"buffett_history_{region}"),
            "World Bank 연간 시계열 · 주황 다이아몬드는 현재 앱 산식",
        )
        notes = [
            f"{data.get('market_label', '')} 시가총액 ÷ 명목 GDP. "
            "100%를 넘으면 시장 규모가 GDP보다 큽니다. "
            "국가별 이익 구조·금리·상장 구조에 따라 적정 수준이 달라 "
            "절대 기준으로 쓰지 마세요."
        ]
        if data.get("cap_source") == "snapshot":
            notes.append(
                "실시간 시가총액을 불러오지 못해 내장 스냅샷의 시가총액 합계를 사용했습니다."
            )
        if "스냅샷" in str(data.get("gdp_source", "")):
            notes.append(
                "명목 GDP는 World Bank 조회 실패로 내장 스냅샷 값을 사용했습니다."
            )
        note = "".join(_report_caption(text) for text in notes)
        return metrics + chart + note

    def _dashboard_pegr() -> str:
        items = [
            ("PEGR", fmt_multiple(pegr) if pd.notna(pegr) else "N/M"),
            ("성장률", fmt_pct(pegr_growth) if pd.notna(pegr_growth) else "-"),
            ("산출 기준", pegr_basis or "-"),
            (
                "동일 업종 PER",
                fmt_multiple(getattr(bundle, "industry_per", float("nan"))),
            ),
            (
                "동일 업종 PBR",
                fmt_multiple(getattr(bundle, "industry_pbr", float("nan"))),
            ),
        ]
        note = _report_caption(pegr_note)
        color_note = _report_caption(
            "색상 기준: 파랑 = 1 미만 · 검정 = 1 부근 · 빨강 = 1 초과"
        )
        reference_text = (
            "피어 상대가치 참고: " + " · ".join(references)
            if references
            else ""
        )
        reference_note = (
            _report_caption(reference_text) if reference_text else ""
        )
        return _report_metrics(items) + note + color_note + reference_note

    def _dashboard_history() -> str:
        history = ds.build_valuation_history(bundle, years=5)
        if history is None or history.empty:
            return "<p class='meta'>밸류에이션 이력이 없습니다.</p>"
        blocks = [
            _report_caption(
                "PER = 주가 ÷ 최근 4개 분기 EPS, PBR = 주가 ÷ 최근 분기 BPS, "
                "P/S = 주가 ÷ 주당 매출입니다. 실적 발표 시점(연간 90일, 분기 45일 후)에 "
                "계단식으로 반영합니다."
            )
        ]
        for metric, label in (("PER", "PER"), ("PBR", "PBR"), ("PS", "P/S")):
            if metric not in history.columns:
                continue
            series = pd.to_numeric(history[metric], errors="coerce").dropna()
            if series.empty:
                continue
            blocks.append(
                f"<h3>{label}</h3>"
                + _report_metrics(
                    [
                        ("현재", fmt_multiple(series.iloc[-1])),
                        ("5년 평균", fmt_multiple(series.mean())),
                        ("최고", fmt_multiple(series.max())),
                        ("최저", fmt_multiple(series.min())),
                    ]
                )
            )
            chart_key = f"{metric.lower()}_history_{profile.code}"
            blocks.append(
                _report_chart(
                    _cached_chart(chart_key),
                    f"현재 {series.iloc[-1]:.2f}배 · 5년 평균 {series.mean():.2f}배 · "
                    f"최고 {series.max():.2f}배 · 최저 {series.min():.2f}배",
                )
            )
        return "".join(blocks) or "<p class='meta'>이력이 없습니다.</p>"

    def _dashboard_bands() -> str:
        blocks = [
            _report_caption(
                "한국 종목은 네이버(에프앤가이드) 밴드차트를 그대로 사용하고, "
                "미국 종목은 과거 배수의 10·30·70·90% 구간에 컨센서스 EPS·BPS를 "
                "적용해 계산합니다. 점선 이후는 컨센서스 기반 예상 구간입니다."
            )
        ]
        for metric in ("PER", "PBR"):
            frame = ds.build_valuation_bands(bundle, metric, 5)
            if frame is None or frame.empty:
                continue
            labels = list(frame.attrs.get("labels") or [])
            rows = []
            for index, label in enumerate(labels, start=1):
                column = f"band{index}"
                if column in frame.columns:
                    rows.append(
                        {
                            "밴드": label,
                            "최근값": fmt_price(float(frame[column].iloc[-1])),
                        }
                    )
            current = bundle.metrics.get(
                "per" if metric == "PER" else "pbr", float("nan")
            )
            source = frame.attrs.get("source") or "자체 계산"
            blocks.append(
                f"<h3>{metric}</h3>"
                + _report_metrics([("현재 배수", fmt_multiple(current))])
                + _report_chart(
                    _cached_chart(f"{metric.lower()}_band_{profile.code}"),
                    f"{' · '.join(labels)} · 밴드 {source}",
                )
                + _report_table(pd.DataFrame(rows))
            )
        return "".join(blocks) or "<p class='meta'>밴드 데이터가 없습니다.</p>"

    def _dashboard_financials() -> str:
        annual = bundle.annual
        if annual is None or annual.empty:
            return "<p class='meta'>연간 재무제표가 없습니다.</p>"
        fields = [
            ("TotalRevenue", "매출액"),
            ("OperatingIncome", "영업이익"),
            ("NetIncome", "당기순이익"),
            ("EBITDA", "EBITDA"),
            ("FreeCashFlow", "잉여현금흐름"),
        ]
        tail = annual.tail(5)
        display = pd.DataFrame(
            {
                "연도": [
                    pd.Timestamp(index).strftime("%Y") for index in tail.index
                ]
            }
        )
        # Build each column as a list: assigning a Series with a DatetimeIndex
        # into a RangeIndex frame silently produced NaN cells.
        for field, label in fields:
            if field == "EBITDA":
                ebitda_values: list[str] = []
                for index in tail.index:
                    value = (
                        tail.at[index, "EBITDA"]
                        if "EBITDA" in tail.columns
                        else float("nan")
                    )
                    if pd.isna(value):
                        operating = (
                            tail.at[index, "OperatingIncome"]
                            if "OperatingIncome" in tail.columns
                            else float("nan")
                        )
                        depreciation = (
                            tail.at[index, "ReconciledDepreciation"]
                            if "ReconciledDepreciation" in tail.columns
                            else float("nan")
                        )
                        if pd.notna(operating) and pd.notna(depreciation):
                            value = operating + depreciation
                    ebitda_values.append(fmt_eok(value))
                display[label] = ebitda_values
            elif field in tail.columns:
                display[label] = [fmt_eok(value) for value in tail[field]]
            else:
                display[label] = ["-"] * len(tail)
        latest_items: list[tuple[str, str]] = []
        for field, label in fields:
            value = _latest(annual, field)
            if label == "EBITDA" and pd.isna(value):
                value = defaults["ebitda"]
            change = yoy(annual, field)
            latest_items.append(
                (
                    label,
                    f"{fmt_eok(value)}"
                    + (
                        f" ({fmt_pct(change, signed=True)})"
                        if pd.notna(change)
                        else ""
                    ),
                )
            )
        unit = "달러" if _usd() else "억원"
        note = _report_caption(
            f"상단 카드는 최신 사업연도 값과 전년 대비 증감률입니다. "
            f"아래 표는 최근 {len(tail)}개 사업연도 · 단위: {unit} · "
            "출처: Yahoo Finance 상세 재무제표"
        )
        return _report_metrics(latest_items) + _report_table(display) + note

    def _dashboard_consensus() -> str:
        years = defaults.get("consensus_years", {}) or {}
        if not years:
            return "<p class='meta'>연도별 컨센서스가 없습니다.</p>"
        rows = []
        for year, data in sorted(years.items()):
            rows.append(
                {
                    "연도": f"{year}E",
                    "매출": fmt_eok(data.get("revenue", float("nan"))),
                    "영업이익": fmt_eok(data.get("ebit", float("nan"))),
                    "순이익": fmt_eok(data.get("net_income", float("nan"))),
                    "EPS": fmt_price(data.get("eps", float("nan"))),
                    "BPS": fmt_price(data.get("bps", float("nan"))),
                    "출처": data.get("source", ""),
                }
            )
        note = _report_caption(
            "(E)는 컨센서스 추정치입니다. 재무 항목은 억원, "
            "EPS/BPS는 원, 비율은 %입니다."
        )
        return _report_table(pd.DataFrame(rows)) + note

    def _dashboard_default_valuation() -> str:
        rows = []
        try:
            dcf = val.run_dcf(default_dcf_inputs(defaults))
            rows.append(
                (
                    "DCF",
                    fmt_price(dcf.value_per_share),
                    fmt_pct(val.upside(dcf.value_per_share, profile.price), signed=True),
                )
            )
        except Exception:
            pass
        try:
            rim = val.run_rim(default_rim_inputs(defaults))
            rows.append(
                (
                    "RIM",
                    fmt_price(rim.value_per_share),
                    fmt_pct(val.upside(rim.value_per_share, profile.price), signed=True),
                )
            )
        except Exception:
            pass
        try:
            ev = val.run_ev_ebitda(default_ev_inputs(defaults))
            rows.append(
                (
                    "EV/EBITDA",
                    fmt_price(ev.value_per_share),
                    fmt_pct(val.upside(ev.value_per_share, profile.price), signed=True),
                )
            )
        except Exception:
            pass
        if not rows:
            return "<p class='meta'>기본 가정 밸류에이션을 계산할 수 없습니다.</p>"
        note = _report_caption(
            "최근 재무제표와 컨센서스 기반 기본 가정입니다. "
            "세부 조정은 '밸류에이션' 페이지에서 할 수 있습니다. "
            f"DCF: {dcf_note} · RIM: {rim_note} · EV/EBITDA: {ev_note}"
        )
        return (
            _report_table(
                pd.DataFrame(rows, columns=["모델", "적정주가", "상승여력"])
            )
            + note
        )

    _render_report_ui(
        f"dashboard_{profile.code}",
        f"{profile.name} ({profile.code}) 대시보드 리포트",
        f"{profile.market} · 현재가 {fmt_price(profile.price)}",
        [
            {"key": "metrics", "label": "핵심 지표", "builder": _dashboard_metrics},
            {
                "key": "price_chart",
                "label": "주가 추이",
                "builder": _dashboard_price_chart,
            },
            {"key": "buffett", "label": "버핏 지수", "builder": _dashboard_buffett},
            {"key": "pegr", "label": "PEGR·업종 배수", "builder": _dashboard_pegr},
            {
                "key": "history",
                "label": "밸류에이션 추이",
                "builder": _dashboard_history,
            },
            {"key": "bands", "label": "PER·PBR 밴드", "builder": _dashboard_bands},
            {
                "key": "financials",
                "label": "최근 연간 실적",
                "builder": _dashboard_financials,
            },
            {
                "key": "consensus",
                "label": "연도별 컨센서스",
                "builder": _dashboard_consensus,
            },
            {
                "key": "default_valuation",
                "label": "기본 가정 밸류에이션",
                "builder": _dashboard_default_valuation,
            },
        ],
    )

def default_dcf_inputs(
    defaults: dict[str, float], consensus_mode: bool = True
) -> val.DCFInputs:
    consensus_revenue = defaults.get("consensus_revenue", float("nan"))
    consensus_ebit = defaults.get("consensus_ebit", float("nan"))
    first_revenue = None
    first_ebit = None
    if pd.notna(consensus_revenue) and consensus_revenue > 0:
        first_revenue = float(consensus_revenue)
        first_ebit = (
            float(consensus_ebit)
            if pd.notna(consensus_ebit)
            else first_revenue * defaults["ebit_margin"]
        )
    elif pd.notna(defaults["revenue"]):
        first_revenue = defaults["revenue"] * (1 + defaults["growth"])
        first_ebit = first_revenue * defaults["ebit_margin"]

    consensus_years = defaults.get("consensus_years", {}) if consensus_mode else {}
    consensus_revenues = {}
    consensus_ebits = {}
    for year, data in (consensus_years or {}).items():
        revenue = data.get("revenue")
        ebit = data.get("ebit")
        if pd.notna(revenue):
            consensus_revenues[int(year)] = float(revenue)
            if pd.notna(ebit):
                consensus_ebits[int(year)] = float(ebit)

    return val.DCFInputs(
        base_revenue=defaults["revenue"],
        ebit_margin=defaults["ebit_margin"],
        tax_rate=defaults["tax_rate"],
        da_pct=defaults["da_pct"],
        capex_pct=defaults["capex_pct"],
        nwc_pct=defaults["nwc_pct"],
        growth_start=defaults["growth"],
        years=5,
        wacc=defaults["wacc"],
        terminal_growth=defaults["terminal_growth"],
        net_debt=defaults["net_debt"],
        shares=defaults["shares"],
        base_year=defaults["base_year"],
        first_year_revenue=first_revenue,
        first_year_ebit=first_ebit,
        normalized_margin=defaults["normalized_margin"],
        consensus_revenues=consensus_revenues or None,
        consensus_ebits=consensus_ebits or None,
    )


def default_rim_inputs(
    defaults: dict[str, float], consensus_mode: bool = True
) -> val.RIMInputs:
    consensus_years = defaults.get("consensus_years", {}) if consensus_mode else {}
    consensus_net_incomes = {}
    consensus_payouts = {}
    for year, data in (consensus_years or {}).items():
        net_income = data.get("net_income")
        payout = data.get("payout")
        if pd.notna(net_income):
            consensus_net_incomes[int(year)] = float(net_income)
        if pd.notna(payout):
            consensus_payouts[int(year)] = float(payout)

    return val.RIMInputs(
        book_value=defaults["rim_book_value"],
        shares=defaults["shares"],
        roe_start=defaults["rim_roe_start"],
        roe_terminal=defaults["roe_terminal"],
        payout_ratio=defaults["rim_payout"],
        years=5,
        cost_of_equity=defaults["ke"],
        terminal_growth=defaults["terminal_growth"],
        base_year=defaults["base_year"],
        consensus_net_incomes=consensus_net_incomes or None,
        consensus_payout_ratios=consensus_payouts or None,
        roe_basis="beginning",
    )


def default_ev_inputs(
    defaults: dict[str, float], year: int | None = None
) -> val.EVEBITDAInputs:
    consensus_years = defaults.get("consensus_years", {}) or {}
    if year is not None and year in consensus_years:
        data = consensus_years[year]
        ebitda = data.get("ebit", float("nan")) + defaults["da_pct"] * data.get(
            "revenue", float("nan")
        )
    else:
        ebitda = defaults.get("consensus_ebitda", float("nan"))
    if pd.isna(ebitda) or ebitda <= 0:
        ebitda = defaults["ebitda_ltm"]
    return val.EVEBITDAInputs(
        ebitda=ebitda,
        multiple=defaults["ev_multiple"],
        net_debt=defaults["net_debt"],
        shares=defaults["shares"],
    )


def render_financials(bundle: ds.StockBundle) -> None:
    profile = bundle.profile
    _set_currency(profile.currency)
    defaults = compute_defaults(bundle)

    st.title("📑 세부 재무 정보")
    st.caption(f"{profile.name} ({profile.code}) · 단위: {unit_label()}")

    if bundle.annual is None or bundle.annual.empty:
        st.warning("Yahoo Finance 상세 재무제표를 불러오지 못했습니다.")
    elif int(pd.Timestamp(bundle.annual.index[-1]).year) < CURRENT_YEAR - 1:
        st.warning("최근 회계연도 재무제표가 없습니다. 데이터가 오래되었을 수 있습니다.")

    st.subheader("최근 연간 주요 지표")
    first_row = st.columns(5)
    first_row[0].metric("매출액", fmt_eok(defaults["revenue"]), border=True)
    first_row[1].metric("영업이익", fmt_eok(defaults["ebit"]), border=True)
    first_row[2].metric("당기순이익", fmt_eok(defaults["net_income"]), border=True)
    first_row[3].metric("EBITDA", fmt_eok(defaults["ebitda"]), border=True)
    first_row[4].metric("FCF", fmt_eok(_latest(bundle.annual, "FreeCashFlow")), border=True)

    total_assets = _latest_any([bundle.quarterly, bundle.annual], "TotalAssets")
    if pd.notna(total_assets) and pd.notna(defaults["equity"]) and defaults["equity"] > 0:
        debt_ratio = (total_assets - defaults["equity"]) / defaults["equity"]
    else:
        debt_ratio = float("nan")

    second_row = st.columns(5)
    second_row[0].metric("자산총계", fmt_eok(total_assets), border=True)
    second_row[1].metric("자본총계", fmt_eok(defaults["equity"]), border=True)
    second_row[2].metric("현금성자산", fmt_eok(defaults["cash"]), border=True)
    second_row[3].metric("순차입금", fmt_eok(defaults["net_debt"]), border=True)
    second_row[4].metric("부채비율", fmt_pct(debt_ratio), border=True)

    st.divider()
    period = st.radio("기간", ["연간", "분기"], horizontal=True, key="financial_period")
    quarterly = period == "분기"
    raw = bundle.quarterly if quarterly else bundle.annual
    periods = 8 if quarterly else 6

    tabs = st.tabs(["손익계산서", "재무상태표", "현금흐름표", "주요 재무비율", "네이버 요약"])

    with tabs[0]:
        table = statement_table(raw, INCOME_ROWS, periods, quarterly)
        if table.empty:
            st.info("손익계산서 데이터가 없습니다.")
        else:
            st.dataframe(table.style.format("{:,.0f}", na_rep="-"), width="stretch")
            st.download_button(
                "CSV 다운로드",
                table.to_csv().encode("utf-8-sig"),
                file_name=f"{profile.code}_income_{period}.csv",
                mime="text/csv",
            )

    with tabs[1]:
        table = statement_table(raw, BALANCE_ROWS, periods, quarterly)
        if table.empty:
            st.info("재무상태표 데이터가 없습니다.")
        else:
            st.dataframe(table.style.format("{:,.0f}", na_rep="-"), width="stretch")
            st.caption("부채총계(추정) = 자산총계 - 자본총계, 이자부부채 = TotalDebt")
            st.download_button(
                "CSV 다운로드",
                table.to_csv().encode("utf-8-sig"),
                file_name=f"{profile.code}_balance_{period}.csv",
                mime="text/csv",
            )

    with tabs[2]:
        table = statement_table(raw, CASHFLOW_ROWS, periods, quarterly)
        if table.empty:
            st.info("현금흐름표 데이터가 없습니다.")
        else:
            st.dataframe(table.style.format("{:,.0f}", na_rep="-"), width="stretch")
            st.caption("설비투자(Capex)는 현금 유출이므로 음수로 표시됩니다.")
            st.download_button(
                "CSV 다운로드",
                table.to_csv().encode("utf-8-sig"),
                file_name=f"{profile.code}_cashflow_{period}.csv",
                mime="text/csv",
            )

    with tabs[3]:
        ratios = ratio_table(raw, quarterly)
        if ratios.empty:
            st.info("재무비율을 계산할 데이터가 없습니다.")
        else:
            st.dataframe(format_ratio_table(ratios), width="stretch")
            st.caption("ROE/ROA는 기말 잔액 기준, 매출 성장률은 전기 대비입니다.")

    with tabs[4]:
        if str(profile.market).upper() == "US":
            st.info(
                "미국 주식은 네이버 요약/컨센서스 대신 Yahoo Finance 재무제표를 "
                "사용합니다. 위의 손익·재무상태·현금흐름 표를 확인하세요."
            )
        else:
            naver_df = bundle.naver_quarterly if quarterly else bundle.naver_annual
            naver_consensus = (
                bundle.naver_quarterly_consensus
                if quarterly
                else bundle.naver_consensus
            )
            if naver_df is None or naver_df.empty:
                st.info("네이버 요약 데이터가 없습니다.")
            else:
                st.dataframe(naver_display(naver_df, naver_consensus), width="stretch")
                st.caption("(E)는 컨센서스 추정치입니다.")

    with st.expander("원본 데이터 확인"):
        st.caption("Yahoo Finance 원본 통화 기준입니다. (미국: USD, 한국: KRW)")
        st.write("연간 재무제표 (Yahoo Finance)")
        st.dataframe(bundle.annual.tail(6), width="stretch")
        st.write("분기 재무제표 (Yahoo Finance)")
        st.dataframe(bundle.quarterly.tail(8), width="stretch")


def render_valuation(bundle: ds.StockBundle) -> None:
    _chart_cache().clear()
    _report_cache().clear()
    profile = bundle.profile
    _set_currency(profile.currency)
    defaults = compute_defaults(bundle)
    code = profile.code

    st.title("🧮 밸류에이션")
    st.caption(f"{profile.name} ({profile.code}) · 현재가 {fmt_price(profile.price)}")

    if defaults["shares"] is None or pd.isna(defaults["shares"]) or defaults["shares"] <= 0:
        st.error("발행주식수를 확인할 수 없어 밸류에이션을 계산할 수 없습니다.")
        return

    dcf_result: val.DCFResult | None = None
    rim_result: val.RIMResult | None = None
    ev_result: val.EVEBITDAResult | None = None
    dcf_inputs: val.DCFInputs | None = None
    rim_inputs: val.RIMInputs | None = None
    ev_inputs: val.EVEBITDAInputs | None = None

    tab_dcf, tab_rim, tab_ev, tab_scenario, tab_summary = st.tabs(
        ["DCF (FCFF)", "RIM", "EV/EBITDA", "시나리오", "종합 비교"]
    )

    # ------------------------------------------------------------------
    # DCF
    # ------------------------------------------------------------------
    with tab_dcf:
        st.subheader("DCF (FCFF) — 기업가치 평가")
        st.caption("FCFF = NOPAT + 감가상각비 - 설비투자 - 순운전자본 증가")

        forecast_year = int(defaults["base_year"])
        dcf_consensus_years = defaults.get("consensus_years", {}) or {}
        dcf_mode_options = ["기본 모드 (자동 추정)", "매뉴얼 모드 (직접 입력)"]
        if dcf_consensus_years:
            dcf_mode_options.insert(1, "컨센서스 모드 (연도별 반영)")
        mode = st.radio(
            "DCF 입력 모드",
            dcf_mode_options,
            horizontal=True,
            key=f"dcf_mode_{code}",
            help="컨센서스 모드는 연도별 컨센서스가 있는 해는 해당 값을 사용하고, "
            "이후 해는 성장률·마진 정상화로 계산합니다. "
            f"기본 모드는 {forecast_year}E 컨센서스와 가정으로 자동 추정하며, "
            "컨센서스 연도(2026E~2028E)가 있으면 아래 체크박스로 자동 반영할 수 있습니다. "
            f"매뉴얼 모드는 {forecast_year + 1}E 이후 매출액·영업이익·감가상각비·"
            "설비투자·순운전자본을 직접 입력합니다.",
        )
        manual_mode = mode.startswith("매뉴얼")
        consensus_mode = mode.startswith("컨센서스")
        apply_consensus = consensus_mode
        if mode.startswith("기본") and len(dcf_consensus_years) > 1:
            apply_consensus = st.checkbox(
                "컨센서스 연도 자동 반영",
                value=True,
                key=f"dcf_apply_consensus_{code}",
                help="컨센서스가 있는 연도(예: 2026E~2028E)의 매출·영업이익을 "
                "예측 초기연도에 반영하고, 이후 해는 성장률·마진 정상화로 계산합니다.",
            )

        left, right = st.columns(2)
        with left:
            st.markdown("**기초 데이터**")
            revenue_eok = st.number_input(
                f"기초 매출액 ({unit_label()})",
                min_value=0.0,
                value=max(0.0, defaults["revenue"] / unit_scale()) if pd.notna(defaults["revenue"]) else 0.0,
                step=100.0,
                key=f"dcf_revenue_{code}",
                help="최근 확정 연간 매출입니다.",
            )

            consensus_revenue = defaults.get("consensus_revenue", float("nan"))
            consensus_margin = defaults.get("consensus_margin", float("nan"))
            first_revenue_default = (
                float(consensus_revenue / unit_scale())
                if pd.notna(consensus_revenue)
                else float(
                    defaults["revenue"] * (1 + defaults["growth"]) / unit_scale()
                )
            )
            first_revenue_eok = st.number_input(
                f"{forecast_year}E 매출액 ({unit_label()})",
                min_value=0.0,
                value=max(0.0, first_revenue_default),
                step=100.0,
                key=f"dcf_first_revenue_{code}",
                help="첫 예측연도 매출입니다. 당해년도 컨센서스가 기본값입니다.",
            )
            if not manual_mode:
                ebit_margin_pct = st.number_input(
                    "정상화 영업이익률 (%)",
                    min_value=-100.0,
                    max_value=100.0,
                    value=float(
                        np.clip(defaults["normalized_margin"] * 100, -100, 100)
                    ),
                    step=0.5,
                    key=f"dcf_margin_{code}",
                    help="예측 기간 말에 수렴할 장기 영업이익률입니다. 기본값은 최근 3년 "
                    "평균 영업이익률이며, 주식 유형별 가이드는 '정상화 마진' 탭을 참고하세요.",
                )
            else:
                ebit_margin_pct = float(
                    np.clip(defaults["normalized_margin"] * 100, -100, 100)
                )
            first_margin_default = (
                float(consensus_margin * 100)
                if pd.notna(consensus_margin)
                else float(np.clip(defaults["ebit_margin"] * 100, -100, 100))
            )
            first_margin_pct = st.number_input(
                f"{forecast_year}E 영업이익률 (%)",
                min_value=-100.0,
                max_value=100.0,
                value=first_margin_default,
                step=0.5,
                key=f"dcf_first_margin_{code}",
                help="첫 예측연도 마진입니다. 기본 모드에서 이후 마진 정상화의 출발점이 됩니다.",
            )
            tax_pct = st.number_input(
                "유효법인세율 (%)",
                min_value=0.0,
                max_value=60.0,
                value=float(np.clip(defaults["tax_rate"] * 100, 0, 60)),
                step=0.5,
                key=f"dcf_tax_{code}",
            )
            da_pct = st.number_input(
                "감가상각비 / 매출 (%)",
                min_value=0.0,
                max_value=50.0,
                value=float(np.clip(defaults["da_pct"] * 100, 0, 50)),
                step=0.5,
                key=f"dcf_da_{code}",
            )
            capex_pct = st.number_input(
                "설비투자 / 매출 (%)",
                min_value=0.0,
                max_value=50.0,
                value=float(np.clip(defaults["capex_pct"] * 100, 0, 50)),
                step=0.5,
                key=f"dcf_capex_{code}",
            )
            nwc_pct = st.number_input(
                "순운전자본 / 매출 (%)",
                min_value=-50.0,
                max_value=50.0,
                value=float(np.clip(defaults["nwc_pct"] * 100, -50, 50)),
                step=0.5,
                key=f"dcf_nwc_{code}",
            )
            net_debt_eok = st.number_input(
                f"순차입금 ({unit_label()})",
                value=float(defaults["net_debt"] / unit_scale()) if pd.notna(defaults["net_debt"]) else 0.0,
                step=100.0,
                key=f"dcf_netdebt_{code}",
                help="이자부부채 - 현금성자산. 순현금이면 음수로 입력하세요.",
            )
            shares_m = st.number_input(
                "발행주식수 (백만주)",
                min_value=0.01,
                value=float(defaults["shares"] / 1e6),
                step=1.0,
                format="%.2f",
                key=f"dcf_shares_{code}",
            )

        with right:
            st.markdown("**주요 가정**")
            if not manual_mode:
                growth_pct = st.number_input(
                    f"{forecast_year + 1}년 이후 성장률 (%)",
                    min_value=-20.0,
                    max_value=50.0,
                    value=float(np.clip(defaults["growth"] * 100, -20, 50)),
                    step=0.5,
                    key=f"dcf_growth_{code}",
                    help="첫 예측연도 성장률에서 영구성장률까지 선형으로 감소합니다.",
                )
            else:
                growth_pct = float(np.clip(defaults["growth"] * 100, -20, 50))
            years = st.number_input(
                "예측 기간 (년)",
                min_value=1,
                max_value=15,
                value=5,
                step=1,
                key=f"dcf_years_{code}",
            )
            wacc_pct = st.number_input(
                "WACC (%)",
                min_value=1.0,
                max_value=40.0,
                value=float(np.clip(defaults["wacc"] * 100, 1, 40)),
                step=0.1,
                key=f"dcf_wacc_{code}",
            )
            terminal_growth_pct = st.number_input(
                "영구성장률 (%)",
                min_value=-5.0,
                max_value=10.0,
                value=float(np.clip(defaults["terminal_growth"] * 100, -5, 10)),
                step=0.1,
                key=f"dcf_tg_{code}",
            )
            st.info(
                f"참고: 현재 시가총액 {fmt_market_cap(profile.market_cap)}, "
                f"순차입금 {fmt_eok(defaults['net_debt'])}"
            )

        consensus_revenue = defaults.get("consensus_revenue", float("nan"))
        consensus_source = defaults.get("consensus_source", "Naver")
        if pd.notna(consensus_revenue):
            st.caption(
                f"{forecast_year}E {consensus_source} 컨센서스: "
                f"매출 {fmt_eok(consensus_revenue)} · "
                f"영업이익률 {fmt_pct(defaults['consensus_margin'])} · "
                f"{forecast_year + 1}E부터 자동 추정 또는 매뉴얼 입력"
            )
            if consensus_source == "Yahoo":
                st.caption(
                    "Yahoo 매출·EPS 추정치를 사용하며, 영업이익은 최근 영업이익률로 추정했습니다."
                )
        if apply_consensus and len(dcf_consensus_years) > 1:
            st.caption(
                "다년도 컨센서스 반영: "
                + ", ".join(
                    f"{year}E {dcf_consensus_years[year].get('source', '')}".strip()
                    for year in sorted(dcf_consensus_years)
                )
            )

        base_kwargs = dict(
            base_revenue=revenue_eok * unit_scale(),
            ebit_margin=ebit_margin_pct / 100,
            tax_rate=tax_pct / 100,
            da_pct=da_pct / 100,
            capex_pct=capex_pct / 100,
            nwc_pct=nwc_pct / 100,
            growth_start=growth_pct / 100,
            years=int(years),
            wacc=wacc_pct / 100,
            terminal_growth=terminal_growth_pct / 100,
            net_debt=net_debt_eok * unit_scale(),
            shares=shares_m * 1e6,
            base_year=defaults["base_year"],
            first_year_revenue=(
                first_revenue_eok * unit_scale() if first_revenue_eok > 0 else None
            ),
            first_year_ebit=(
                first_revenue_eok * first_margin_pct / 100 * unit_scale()
                if first_revenue_eok > 0
                else None
            ),
            normalized_margin=ebit_margin_pct / 100,
            consensus_revenues=(
                {
                    int(year): float(data["revenue"])
                    for year, data in dcf_consensus_years.items()
                    if pd.notna(data.get("revenue"))
                }
                if apply_consensus
                else None
            ),
            consensus_ebits=(
                {
                    int(year): float(data["ebit"])
                    for year, data in dcf_consensus_years.items()
                    if pd.notna(data.get("ebit"))
                }
                if apply_consensus
                else None
            ),
        )

        # Basic projection is also used to prefill the manual editor.
        basic_result = None
        try:
            basic_result = val.run_dcf(val.DCFInputs(**base_kwargs))
        except ValueError as exc:
            if not manual_mode:
                st.error(str(exc))

        manual_revenue = None
        manual_ebit = None
        manual_da = None
        manual_capex = None
        manual_nwc = None
        manual_ready = True
        if manual_mode:
            st.subheader("연도별 매뉴얼 입력")
            st.caption(
                f"{forecast_year}E는 컨센서스 기준으로 두고, "
                f"{forecast_year + 1}E부터 매출액·영업이익·감가상각비·설비투자·"
                "순운전자본을 직접 입력합니다."
            )
            manual_years = max(int(years) - 1, 0)
            if manual_years == 0:
                st.info(
                    "예측 기간이 1년이면 첫 예측연도만 계산되어 "
                    "매뉴얼 입력 대상이 없습니다."
                )
                manual_revenue = []
                manual_ebit = []
                manual_da = []
                manual_capex = []
                manual_nwc = []
            else:
                amount_unit = unit_label()
                revenue_column = f"매출액({amount_unit})"
                ebit_column = f"영업이익({amount_unit})"
                da_column = f"감가상각비({amount_unit})"
                capex_column = f"설비투자({amount_unit})"
                nwc_column = f"순운전자본({amount_unit})"
                if basic_result is not None:
                    default_revenue = (
                        basic_result.projection["매출액"] / unit_scale()
                    ).tolist()[1:]
                    default_ebit = (
                        basic_result.projection["영업이익"] / unit_scale()
                    ).tolist()[1:]
                    default_da = (
                        basic_result.projection["감가상각비"] / unit_scale()
                    ).tolist()[1:]
                    default_capex = (
                        basic_result.projection["설비투자"] / unit_scale()
                    ).tolist()[1:]
                    default_nwc = (
                        basic_result.projection["순운전자본"] / unit_scale()
                    ).tolist()[1:]
                else:
                    default_revenue = [
                        first_revenue_eok
                        * (1 + growth_pct / 100) ** (index + 1)
                        for index in range(manual_years)
                    ]
                    default_ebit = [
                        value * first_margin_pct / 100
                        for value in default_revenue
                    ]
                    default_da = [
                        value * da_pct / 100 for value in default_revenue
                    ]
                    default_capex = [
                        value * capex_pct / 100 for value in default_revenue
                    ]
                    default_nwc = [
                        value * nwc_pct / 100 for value in default_revenue
                    ]

                manual_df = pd.DataFrame(
                    {
                        "연도": [
                            f"{forecast_year + 1 + index}E"
                            for index in range(manual_years)
                        ],
                        revenue_column: default_revenue,
                        ebit_column: default_ebit,
                        da_column: default_da,
                        capex_column: default_capex,
                        nwc_column: default_nwc,
                    }
                )
                edited = st.data_editor(
                    manual_df,
                    hide_index=True,
                    width="stretch",
                    num_rows="fixed",
                    key=f"dcf_manual_{code}_{int(years)}",
                    column_config={
                        "연도": st.column_config.TextColumn("연도", disabled=True),
                        revenue_column: st.column_config.NumberColumn(
                            revenue_column,
                            format="%.0f",
                            min_value=0.0,
                            step=100.0,
                        ),
                        ebit_column: st.column_config.NumberColumn(
                            ebit_column, format="%.0f", step=100.0
                        ),
                        da_column: st.column_config.NumberColumn(
                            da_column,
                            format="%.0f",
                            min_value=0.0,
                            step=100.0,
                            help="FCFF에 더해지는 비현금 비용입니다.",
                        ),
                        capex_column: st.column_config.NumberColumn(
                            capex_column,
                            format="%.0f",
                            min_value=0.0,
                            step=100.0,
                            help="FCFF에서 차감되는 유형·무형자산 투자입니다.",
                        ),
                        nwc_column: st.column_config.NumberColumn(
                            nwc_column,
                            format="%.0f",
                            step=100.0,
                            help="유동자산 − 유동부채. 음수도 입력할 수 있으며, "
                            "전년 대비 증가분이 FCFF에서 차감됩니다.",
                        ),
                    },
                )
                st.caption(
                    "순운전자본 = 유동자산 − 유동부채. 음수도 입력할 수 있으며, "
                    "전년 대비 증가분이 FCFF에서 차감됩니다."
                )
                revenue_values = pd.to_numeric(
                    edited[revenue_column], errors="coerce"
                )
                ebit_values = pd.to_numeric(
                    edited[ebit_column], errors="coerce"
                )
                da_values = pd.to_numeric(edited[da_column], errors="coerce")
                capex_values = pd.to_numeric(
                    edited[capex_column], errors="coerce"
                )
                nwc_values = pd.to_numeric(edited[nwc_column], errors="coerce")
                if (
                    revenue_values.isna().any()
                    or ebit_values.isna().any()
                    or da_values.isna().any()
                    or capex_values.isna().any()
                    or nwc_values.isna().any()
                ):
                    st.error(
                        "매뉴얼 매출액·영업이익·감가상각비·설비투자·순운전자본을 모두 입력하세요."
                    )
                    manual_ready = False
                else:
                    manual_revenue = (
                        revenue_values * unit_scale()
                    ).tolist()
                    manual_ebit = (ebit_values * unit_scale()).tolist()
                    manual_da = (da_values * unit_scale()).tolist()
                    manual_capex = (capex_values * unit_scale()).tolist()
                    manual_nwc = (nwc_values * unit_scale()).tolist()

        if not manual_mode:
            dcf_inputs = val.DCFInputs(**base_kwargs)
            dcf_result = basic_result
        elif manual_ready:
            try:
                dcf_inputs = val.DCFInputs(
                    **base_kwargs,
                    manual_revenue=manual_revenue,
                    manual_ebit=manual_ebit,
                    manual_da=manual_da,
                    manual_capex=manual_capex,
                    manual_nwc=manual_nwc,
                )
                dcf_result = val.run_dcf(dcf_inputs)
            except ValueError as exc:
                st.error(str(exc))

        if dcf_result is not None:
            st.divider()
            metric_columns = st.columns(5)
            metric_columns[0].metric("기업가치(EV)", fmt_market_cap(dcf_result.enterprise_value), border=True)
            metric_columns[1].metric("자기자본가치", fmt_market_cap(dcf_result.equity_value), border=True)
            metric_columns[2].metric(
                "적정주가",
                fmt_price(dcf_result.value_per_share),
                delta=fmt_pct(val.upside(dcf_result.value_per_share, profile.price), signed=True),
                border=True,
            )
            metric_columns[3].metric("PV(FCFF)", fmt_market_cap(dcf_result.pv_fcff), border=True)
            metric_columns[4].metric("계속가치 비중", fmt_pct(dcf_result.terminal_share), border=True)

            for warning in dcf_result.warnings:
                st.warning(warning)

            st.subheader("예측 재무제표")
            projection = dcf_result.projection.copy()
            amount_columns = ["매출액", "영업이익", "NOPAT", "감가상각비", "설비투자", "순운전자본", "순운전자본 증가", "FCFF", "현재가치"]
            for column in amount_columns:
                projection[column] = projection[column] / unit_scale()
            formats = {column: "{:,.0f}" for column in amount_columns}
            formats["할인계수"] = "{:.3f}"
            formats["매출성장률"] = "{:.1%}"
            formats["영업이익률"] = "{:.1%}"
            st.dataframe(
                projection.style.format(formats),
                width="stretch",
                hide_index=True,
                column_config={
                    "NOPAT": st.column_config.NumberColumn(
                        "NOPAT",
                        help="영업이익 × (1 − 유효법인세율). 세후 영업이익입니다.",
                    ),
                    "할인계수": st.column_config.NumberColumn(
                        "할인계수",
                        help="1 ÷ (1 + WACC)^t. t년 뒤 현금의 현재가치 환산계수입니다.",
                    ),
                    "현재가치": st.column_config.NumberColumn(
                        "현재가치",
                        help="FCFF × 할인계수. 연도별 합계가 PV(FCFF)입니다.",
                    ),
                    "순운전자본": st.column_config.NumberColumn(
                        "순운전자본",
                        help="유동자산 − 유동부채. 전년 대비 증가분이 FCFF에서 차감됩니다.",
                    ),
                },
            )
            if manual_mode:
                basis_note = (
                    f"{forecast_year}E 컨센서스 · "
                    f"{forecast_year + 1}E부터 매뉴얼 입력"
                )
            elif consensus_mode and len(dcf_consensus_years) > 1:
                last_consensus_year = max(dcf_consensus_years)
                basis_note = (
                    f"{forecast_year}E–{last_consensus_year}E 컨센서스 · "
                    f"{last_consensus_year + 1}E부터 정상화 가정"
                )
            elif pd.notna(defaults.get("consensus_revenue", float("nan"))):
                basis_note = (
                    f"{forecast_year}E 컨센서스 · "
                    f"{forecast_year + 1}E부터 정상화 가정"
                )
            else:
                basis_note = (
                    f"{forecast_year}E 첫 예측연도 · "
                    f"{forecast_year + 1}E부터 과거 성장률·마진 가정"
                )
            st.caption(
                f"단위: {unit_label()} (할인계수·성장률·마진 제외) · {basis_note}"
            )
            st.markdown(
                """
**표 읽는 법**
- **NOPAT** = 영업이익 × (1 − 유효법인세율). 세후 영업이익으로 FCFF 계산의 출발점입니다.
- **할인계수** = 1 ÷ (1 + WACC)^t. t년 뒤 현금 1원(달러)의 현재가치입니다.
- **현재가치** = FCFF × 할인계수. 연도별 FCFF를 현재 시점으로 할인한 값이며,
  합계가 위의 **PV(FCFF)** 입니다.
- **FCFF** = NOPAT + 감가상각비 − 설비투자 − 순운전자본 증가.
"""
            )

            st.subheader(
                f"민감도 분석 (적정주가, {'달러' if _usd() else '원'})"
            )
            wacc_values = [dcf_inputs.wacc + step for step in np.arange(-0.02, 0.0201, 0.005)]
            growth_values = [dcf_inputs.terminal_growth + step for step in np.arange(-0.01, 0.0101, 0.005)]
            sensitivity = val.dcf_sensitivity(dcf_inputs, wacc_values, growth_values)
            sensitivity.columns = [f"{value * 100:.2f}%" for value in sensitivity.columns]
            sensitivity.index = [f"{value * 100:.2f}%" for value in sensitivity.index]
            st.dataframe(sensitivity.style.format(price_number_format(), na_rep="-"), width="stretch")

    # ------------------------------------------------------------------
    # RIM
    # ------------------------------------------------------------------
    with tab_rim:
        st.subheader("RIM — 잔여이익 모델")
        st.caption("적정주가 = 기초 BPS + PV(잔여이익) + PV(계속가치), 잔여이익 = (ROE - Ke) × 기초 BPS")

        forecast_year = int(defaults["base_year"])
        rim_consensus_years = defaults.get("consensus_years", {}) or {}
        rim_mode_options = ["기본 모드 (자동 추정)", "매뉴얼 모드 (ROE 직접 입력)"]
        if rim_consensus_years:
            rim_mode_options.insert(1, "컨센서스 모드 (연도별 반영)")
        rim_mode = st.radio(
            "RIM 입력 모드",
            rim_mode_options,
            horizontal=True,
            key=f"rim_mode_{code}",
            help="컨센서스 모드는 연도별 컨센서스 순이익을 반영하고, "
            "이후 해는 ROE 정상화로 계산합니다. "
            f"기본 모드는 {forecast_year}E 초기 ROE에서 영구 ROE까지 자동 감속하며, "
            "컨센서스 연도가 있으면 아래 체크박스로 자동 반영할 수 있습니다. "
            f"매뉴얼 모드는 {forecast_year + 1}E 이후 ROE를 직접 입력합니다.",
        )
        rim_manual_mode = rim_mode.startswith("매뉴얼")
        rim_consensus_mode = rim_mode.startswith("컨센서스")
        rim_apply_consensus = rim_consensus_mode
        if rim_mode.startswith("기본") and len(rim_consensus_years) > 1:
            rim_apply_consensus = st.checkbox(
                "컨센서스 연도 자동 반영",
                value=True,
                key=f"rim_apply_consensus_{code}",
                help="컨센서스가 있는 연도(예: 2026E~2028E)의 순이익으로 ROE를 "
                "계산하고, 이후 해는 영구 ROE까지 감속합니다.",
            )

        left, right = st.columns(2)
        with left:
            st.markdown("**기초 데이터**")
            book_value_eok = st.number_input(
                f"기초 자기자본 ({unit_label()})",
                value=float(defaults["rim_book_value"] / unit_scale())
                if pd.notna(defaults["rim_book_value"])
                else 0.0,
                step=100.0,
                key=f"rim_equity_{code}",
                help="기초 자기자본은 직전 회계연도 말 자기자본입니다. "
                "음수이면 RIM을 계산할 수 없으며, 정상화 자기자본을 직접 입력할 수 있습니다.",
            )
            negative_book_value = book_value_eok <= 0
            if negative_book_value:
                st.warning(
                    "기초 자기자본이 0 이하입니다. RIM은 기초 자기자본이 양수일 때만 "
                    "계산할 수 있습니다. DCF 또는 EV/EBITDA를 사용하거나, "
                    "정상화 자기자본을 직접 입력하세요."
                )
                st.caption(
                    "자기자본을 양수로 바꾸면 RIM 계산이 다시 활성화됩니다."
                )
            shares_m_rim = st.number_input(
                "발행주식수 (백만주)",
                min_value=0.01,
                value=float(defaults["shares"] / 1e6),
                step=1.0,
                format="%.2f",
                key=f"rim_shares_{code}",
            )
            roe_basis_label = st.selectbox(
                "초기 ROE 계산 기준",
                ["기초자본 기준 (현재)", "평균자본 기준 (네이버 방식)"],
                key=f"rim_roe_basis_{code}",
                disabled=negative_book_value,
                help="기초자본은 직전 회계연도 말 자기자본, 평균자본은 기초·기말 자기자본의 "
                "평균입니다. 평균자본 기준은 네이버·FnGuide ROE와 유사합니다.",
            )
            roe_basis = (
                "average"
                if roe_basis_label.startswith("평균")
                else "beginning"
            )
            roe_default = defaults["rim_roe_start"]
            if roe_basis == "average":
                average_default = defaults.get(
                    "rim_roe_start_average", float("nan")
                )
                if pd.notna(average_default):
                    roe_default = average_default
            roe_start_pct = st.number_input(
                "초기 ROE (%)",
                min_value=-50.0,
                max_value=1000.0,
                value=float(np.clip(roe_default * 100, -50, 1000)),
                step=0.5,
                key=f"rim_roe_{code}_{roe_basis}",
                disabled=negative_book_value,
                help="선택한 기준으로 계산한 1년차 ROE입니다. "
                "기초자본은 직전 연도 말, 평균자본은 기초·기말 평균을 사용합니다.",
            )
            st.caption(
                "평균자본 기준: 순이익 ÷ 기초·기말 자기자본 평균"
                if roe_basis == "average"
                else "기초자본 기준: 순이익 ÷ 직전 회계연도 말 자기자본"
            )
            roe_terminal_pct = st.number_input(
                "영구 ROE (%)",
                min_value=-20.0,
                max_value=100.0,
                value=float(np.clip(defaults["roe_terminal"] * 100, -20, 100)),
                step=0.5,
                key=f"rim_roe_t_{code}",
                disabled=negative_book_value,
                help=(
                    "기본 모드에서는 초기 ROE에서, 컨센서스 모드에서는 마지막 컨센서스 "
                    "ROE에서 이 값까지 변합니다."
                    if not rim_manual_mode
                    else "매뉴얼 예측 이후 계속가치에 적용되는 ROE입니다."
                ),
            )
            payout_pct = st.number_input(
                "배당성향 (%)",
                min_value=0.0,
                max_value=100.0,
                value=float(np.clip(defaults["rim_payout"] * 100, 0, 100)),
                step=1.0,
                key=f"rim_payout_{code}",
                disabled=negative_book_value,
                help="컨센서스 DPS/EPS가 있으면 이를 기본값으로 사용합니다.",
            )

        with right:
            st.markdown("**주요 가정**")
            years_rim = st.number_input(
                "예측 기간 (년)",
                min_value=1,
                max_value=15,
                value=5,
                step=1,
                key=f"rim_years_{code}",
                disabled=negative_book_value,
            )
            ke_pct = st.number_input(
                "자기자본비용 (%)",
                min_value=1.0,
                max_value=40.0,
                value=float(np.clip(defaults["ke"] * 100, 1, 40)),
                step=0.1,
                key=f"rim_ke_{code}",
                disabled=negative_book_value,
            )
            terminal_growth_pct_rim = st.number_input(
                "영구성장률 (%)",
                min_value=-5.0,
                max_value=10.0,
                value=float(np.clip(defaults["terminal_growth"] * 100, -5, 10)),
                step=0.1,
                key=f"rim_tg_{code}",
                disabled=negative_book_value,
            )
            st.info(
                f"참고: 기초 BPS {fmt_price(defaults['rim_book_value'] / defaults['shares']) if pd.notna(defaults['rim_book_value']) and pd.notna(defaults['shares']) and defaults['shares'] > 0 else '-'} · "
                f"최근 BPS {fmt_price(bundle.metrics.get('bps', float('nan')))} · "
                f"배당수익률 {fmt_pct(bundle.metrics.get('dividend_yield', float('nan')))}"
            )

        consensus_net_income = defaults.get("consensus_net_income", float("nan"))
        consensus_source = defaults.get("consensus_source", "Naver")
        if defaults.get("has_consensus_rim", False) and pd.notna(consensus_net_income):
            st.caption(
                f"{forecast_year}E {consensus_source} 컨센서스 순이익 "
                f"{fmt_eok(consensus_net_income)} · "
                f"기초 자기자본(FY{forecast_year - 1}) {fmt_eok(defaults['rim_book_value'])} "
                f"→ 초기 ROE({'평균자본' if roe_basis == 'average' else '기초자본'} 기준) "
                f"{fmt_pct(roe_start_pct / 100)}"
            )
            if rim_manual_mode:
                st.caption(
                    f"{forecast_year + 1}E부터는 ROE를 매뉴얼로 입력합니다."
                )
            naver_roe = _naver_consensus_value(bundle, "ROE", forecast_year)
            if pd.notna(naver_roe):
                st.caption(
                    f"참고: 네이버 컨센서스 ROE는 {naver_roe:.2f}% (평균자본 기준)입니다. "
                    f"현재 초기 ROE 기준은 "
                    f"{'평균자본' if roe_basis == 'average' else '기초자본'}이며, "
                    "기초·기말자본 추정에 따라 값이 다를 수 있습니다."
                )
        if rim_apply_consensus and len(rim_consensus_years) > 1 and not negative_book_value:
            st.caption(
                "다년도 컨센서스 반영: "
                + ", ".join(
                    f"{year}E {rim_consensus_years[year].get('source', '')}".strip()
                    for year in sorted(rim_consensus_years)
                )
            )
            st.caption(
                "컨센서스 연도는 순이익으로 ROE를 재계산하고, 마지막 컨센서스 ROE에서 "
                "영구 ROE로 감속합니다."
            )

        rim_base_kwargs = dict(
            book_value=book_value_eok * unit_scale(),
            shares=shares_m_rim * 1e6,
            roe_start=roe_start_pct / 100,
            roe_terminal=roe_terminal_pct / 100,
            payout_ratio=payout_pct / 100,
            years=int(years_rim),
            cost_of_equity=ke_pct / 100,
            terminal_growth=terminal_growth_pct_rim / 100,
            base_year=defaults["base_year"],
            roe_basis=roe_basis,
            consensus_net_incomes=(
                {
                    int(year): float(data["net_income"])
                    for year, data in rim_consensus_years.items()
                    if pd.notna(data.get("net_income"))
                }
                if rim_apply_consensus
                else None
            ),
            consensus_payout_ratios=(
                {
                    int(year): float(data["payout"])
                    for year, data in rim_consensus_years.items()
                    if pd.notna(data.get("payout"))
                }
                if rim_apply_consensus
                else None
            ),
        )

        rim_basic_result = None
        if not negative_book_value:
            try:
                rim_basic_result = val.run_rim(val.RIMInputs(**rim_base_kwargs))
            except ValueError as exc:
                if not rim_manual_mode:
                    st.error(str(exc))

        manual_roe = None
        manual_ready = True
        if rim_manual_mode:
            st.subheader("연도별 매뉴얼 ROE")
            st.caption(
                f"{forecast_year}E ROE는 그대로 두고, "
                f"{forecast_year + 1}E부터 ROE를 직접 입력합니다."
            )
            manual_years_rim = max(int(years_rim) - 1, 0)
            if manual_years_rim == 0:
                st.info(
                    "예측 기간이 1년이면 첫 예측연도만 계산되어 "
                    "매뉴얼 입력 대상이 없습니다."
                )
                manual_roe = []
            else:
                if rim_basic_result is not None:
                    default_roe = (
                        rim_basic_result.projection["ROE"] * 100
                    ).tolist()[1:]
                else:
                    default_roe = [
                        roe_start_pct
                        + (roe_terminal_pct - roe_start_pct)
                        * (index + 1)
                        / max(int(years_rim) - 1, 1)
                        for index in range(manual_years_rim)
                    ]
                manual_df = pd.DataFrame(
                    {
                        "연도": [
                            f"{forecast_year + 1 + index}E"
                            for index in range(manual_years_rim)
                        ],
                        "ROE(%)": default_roe,
                    }
                )
                edited = st.data_editor(
                    manual_df,
                    hide_index=True,
                    width="stretch",
                    num_rows="fixed",
                    key=f"rim_manual_{code}_{int(years_rim)}",
                    disabled=negative_book_value,
                    column_config={
                        "연도": st.column_config.TextColumn("연도", disabled=True),
                        "ROE(%)": st.column_config.NumberColumn(
                            "ROE(%)",
                            format="%.2f",
                            min_value=-50.0,
                            max_value=200.0,
                            step=0.5,
                        ),
                    },
                )
                roe_values = pd.to_numeric(
                    edited["ROE(%)"], errors="coerce"
                )
                if roe_values.isna().any():
                    st.error("매뉴얼 ROE를 모두 입력하세요.")
                    manual_ready = False
                else:
                    manual_roe = (roe_values / 100).tolist()

        if not rim_manual_mode:
            rim_inputs = val.RIMInputs(**rim_base_kwargs)
            rim_result = rim_basic_result
        elif manual_ready and not negative_book_value:
            try:
                rim_inputs = val.RIMInputs(
                    **rim_base_kwargs,
                    manual_roe=manual_roe,
                )
                rim_result = val.run_rim(rim_inputs)
            except ValueError as exc:
                st.error(str(exc))

        if rim_result is not None:
            st.divider()
            metric_columns = st.columns(5)
            metric_columns[0].metric("자기자본가치", fmt_market_cap(rim_result.equity_value), border=True)
            metric_columns[1].metric(
                "적정주가",
                fmt_price(rim_result.value_per_share),
                delta=fmt_pct(val.upside(rim_result.value_per_share, profile.price), signed=True),
                border=True,
            )
            metric_columns[2].metric("PV(잔여이익)", fmt_market_cap(rim_result.pv_residual_income), border=True)
            metric_columns[3].metric("PV(계속가치)", fmt_eok(rim_result.pv_terminal), border=True)
            metric_columns[4].metric("계속가치 비중", fmt_pct(rim_result.terminal_share), border=True)

            for warning in rim_result.warnings:
                st.warning(warning)

            st.subheader("예측 잔여이익")
            amount_unit = unit_label()
            price_unit = "달러" if _usd() else "원"
            price_format = "{:,.2f}" if _usd() else "{:,.0f}"
            ri_column = f"잔여이익({amount_unit})"
            pv_column = f"현재가치({amount_unit})"
            base_bps_column = f"기초 BPS({price_unit})"
            eps_column = f"EPS({price_unit})"
            dps_column = f"DPS({price_unit})"
            end_bps_column = f"기말 BPS({price_unit})"
            projection = rim_result.projection.copy()
            projection["잔여이익(RI)"] = projection["잔여이익(RI)"] / unit_scale()
            projection["현재가치"] = projection["현재가치"] / unit_scale()
            projection = projection.rename(
                columns={
                    "기초 BPS": base_bps_column,
                    "EPS": eps_column,
                    "DPS": dps_column,
                    "기말 BPS": end_bps_column,
                    "잔여이익(RI)": ri_column,
                    "현재가치": pv_column,
                }
            )
            st.dataframe(
                projection.style.format(
                    {
                        base_bps_column: price_format,
                        "ROE": "{:.2%}",
                        eps_column: price_format,
                        dps_column: price_format,
                        ri_column: "{:,.0f}",
                        "할인계수": "{:.3f}",
                        pv_column: "{:,.0f}",
                        end_bps_column: price_format,
                    }
                ),
                width="stretch",
                hide_index=True,
            )

            consensus_bps = defaults.get("consensus_bps", float("nan"))
            if pd.notna(consensus_bps) and not rim_result.projection.empty:
                source_label = (
                    "Yahoo 추정 BPS"
                    if consensus_source == "Yahoo"
                    else "네이버 컨센서스 BPS"
                )
                st.caption(
                    f"기초 BPS는 FY{int(defaults['base_year']) - 1} 말 장부가치 기준입니다. "
                    f"{int(defaults['base_year'])}E 기말 BPS 예측 "
                    f"{fmt_price(rim_result.projection['기말 BPS'].iloc[0])}은 "
                    f"{source_label} {fmt_price(consensus_bps)}와 비교하세요. "
                    "컨센서스 BPS는 자체 주식수 기준이라 본 도구와 소폭 다를 수 있습니다."
                )

            st.subheader(
                f"민감도 분석 (적정주가, {'달러' if _usd() else '원'})"
            )
            ke_values = [rim_inputs.cost_of_equity + step for step in np.arange(-0.02, 0.0201, 0.005)]
            growth_values_rim = [rim_inputs.terminal_growth + step for step in np.arange(-0.01, 0.0101, 0.005)]
            sensitivity = val.rim_sensitivity(rim_inputs, ke_values, growth_values_rim)
            sensitivity.columns = [f"{value * 100:.2f}%" for value in sensitivity.columns]
            sensitivity.index = [f"{value * 100:.2f}%" for value in sensitivity.index]
            st.dataframe(sensitivity.style.format(price_number_format(), na_rep="-"), width="stretch")

    # ------------------------------------------------------------------
    # EV/EBITDA
    # ------------------------------------------------------------------
    with tab_ev:
        st.subheader("EV/EBITDA — 상대가치 평가")
        st.caption("적정주가 = (EBITDA × 목표배수 - 순차입금) ÷ 발행주식수")
        sector = classify_industry(profile.industry)
        if sector == "financial":
            st.warning(
                "금융업은 EV/EBITDA가 구조적으로 적합하지 않습니다. "
                "PBR·RIM·DDM을 우선 사용하고, 이 화면은 참고용으로만 보세요."
            )

        forecast_year = int(defaults["base_year"])
        consensus_years = defaults.get("consensus_years", {}) or {}
        consensus_basis: dict[str, float] = {}
        for year, data in sorted(consensus_years.items()):
            revenue = data.get("revenue", float("nan"))
            ebit = data.get("ebit", float("nan"))
            if pd.notna(revenue) and pd.notna(ebit):
                value = ebit + defaults["da_pct"] * revenue
                if pd.notna(value) and value > 0:
                    consensus_basis[f"{year}E 컨센서스"] = float(value)
        basis_options = list(consensus_basis) + [
            "LTM (최근 4개 분기)",
            "최근 연간",
            "3년 평균 (정상화)",
            "5년 mid-cycle (정상화)",
        ]
        basis = st.radio(
            "EBITDA 기준",
            basis_options,
            horizontal=True,
            key=f"ev_basis_{code}",
            help="컨센서스 EBITDA는 연도별 컨센서스 영업이익 + 추정 감가상각비입니다. "
            "경기민감 업종은 3년 평균(정상화) EBITDA도 함께 확인하세요.",
        )
        if basis in consensus_basis:
            ebitda_default = consensus_basis[basis]
        elif basis.startswith("LTM"):
            ebitda_default = defaults["ebitda_ltm"]
        elif basis.startswith("최근"):
            ebitda_default = defaults["ebitda"]
        elif basis.startswith("3년"):
            ebitda_default = defaults["ebitda_3y"]
        else:
            ebitda_default = defaults["ebitda_midcycle"]

        left, right = st.columns(2)
        with left:
            ebitda_eok = st.number_input(
                f"EBITDA ({unit_label()})",
                value=float(ebitda_default / unit_scale()) if pd.notna(ebitda_default) else 0.0,
                step=100.0,
                key=f"ev_ebitda_{code}_{basis}",
                help="EBITDA가 0 이하이면 EV/EBITDA를 계산할 수 없습니다. 정상화 EBITDA를 직접 입력할 수도 있습니다.",
            )
            multiple = st.number_input(
                "목표 EV/EBITDA (배)",
                min_value=0.1,
                max_value=50.0,
                value=float(np.clip(defaults["ev_multiple"], 0.1, 50)),
                step=0.5,
                key=f"ev_multiple_{code}",
            )
            net_debt_eok_ev = st.number_input(
                f"순차입금 ({unit_label()})",
                value=float(defaults["net_debt"] / unit_scale()) if pd.notna(defaults["net_debt"]) else 0.0,
                step=100.0,
                key=f"ev_netdebt_{code}",
            )
            shares_m_ev = st.number_input(
                "발행주식수 (백만주)",
                min_value=0.01,
                value=float(defaults["shares"] / 1e6),
                step=1.0,
                format="%.2f",
                key=f"ev_shares_{code}",
            )
        with right:
            current_implied = val.implied_ev_ebitda(profile.market_cap, defaults["net_debt"], ebitda_default)
            st.metric("현재 시장 배수", fmt_multiple(current_implied))
            st.metric("현재 EV", fmt_market_cap(profile.market_cap + defaults["net_debt"]))
            st.metric("EBITDA", fmt_eok(ebitda_default))
            st.caption(
                "현재 시장 배수는 (시가총액 + 순차입금) ÷ EBITDA로 계산했습니다. "
                "동종업계 비교는 목표 배수를 직접 조정해 반영하세요."
            )

        if basis in consensus_basis:
            selected_year = int(basis.split("E")[0])
            selected = consensus_years.get(selected_year, {})
            selected_revenue = selected.get("revenue", float("nan"))
            selected_ebit = selected.get("ebit", float("nan"))
            consensus_source = selected.get(
                "source", defaults.get("consensus_source", "Naver")
            )
            estimated_da = defaults["da_pct"] * selected_revenue
            st.caption(
                f"{selected_year}E {consensus_source} 컨센서스 EBITDA = "
                f"영업이익 {fmt_eok(selected_ebit)} + "
                f"추정 감가상각비 {fmt_eok(estimated_da)} (매출의 {fmt_pct(defaults['da_pct'])}) · "
                "업황 정점 EBITDA에 높은 배수를 적용하면 과대평가될 수 있습니다."
            )
            if consensus_source == "Yahoo":
                st.caption(
                    "Yahoo 매출 컨센서스 × 최근 영업이익률로 영업이익을 추정했습니다."
                )

        if ebitda_eok <= 0:
            st.warning(
                "EBITDA가 0 이하이므로 EV/EBITDA를 계산할 수 없습니다. "
                "다른 모델을 사용하거나 정상화 EBITDA를 직접 입력하세요."
            )
        else:
            try:
                ev_inputs = val.EVEBITDAInputs(
                    ebitda=ebitda_eok * unit_scale(),
                    multiple=multiple,
                    net_debt=net_debt_eok_ev * unit_scale(),
                    shares=shares_m_ev * 1e6,
                )
                ev_result = val.run_ev_ebitda(ev_inputs)
            except ValueError as exc:
                st.error(str(exc))

        if ev_result is not None:
            st.divider()
            metric_columns = st.columns(4)
            metric_columns[0].metric("기업가치(EV)", fmt_market_cap(ev_result.enterprise_value), border=True)
            metric_columns[1].metric("자기자본가치", fmt_market_cap(ev_result.equity_value), border=True)
            metric_columns[2].metric(
                "적정주가",
                fmt_price(ev_result.value_per_share),
                delta=fmt_pct(val.upside(ev_result.value_per_share, profile.price), signed=True),
                border=True,
            )
            metric_columns[3].metric("현재가", fmt_price(profile.price), border=True)

            for warning in ev_result.warnings:
                st.warning(warning)

            st.subheader(
                f"민감도 분석 (적정주가, {'달러' if _usd() else '원'})"
            )
            multiple_values = [ev_inputs.multiple + step for step in np.arange(-2.0, 2.01, 0.5)]
            multiple_values = [value for value in multiple_values if value > 0]
            ebitda_values = [ev_inputs.ebitda * factor for factor in (0.8, 0.9, 1.0, 1.1, 1.2)]
            sensitivity = val.ev_ebitda_sensitivity(ev_inputs, multiple_values, ebitda_values)
            if _usd():
                sensitivity.columns = [
                    f"${value / 1e6:,.1f}M" for value in sensitivity.columns
                ]
            else:
                sensitivity.columns = [
                    f"{value / 1e8:,.1f}억" for value in sensitivity.columns
                ]
            sensitivity.index = [f"{value:.1f}배" for value in sensitivity.index]
            st.dataframe(sensitivity.style.format(price_number_format(), na_rep="-"), width="stretch")

    # ------------------------------------------------------------------
    # Scenario analysis (DCF stage 1)
    # ------------------------------------------------------------------
    with tab_scenario:
        st.subheader("시나리오 분석 — Bear / Base / Bull")
        st.caption(
            "DCF·RIM·EV/EBITDA를 각각 Bear/Base/Bull로 계산합니다. "
            "Base는 각 모델 탭의 현재 입력값을 사용합니다."
        )

        dcf_scenario_results: list[dict[str, object]] = []
        rim_scenario_results: list[dict[str, object]] = []
        ev_scenario_results: list[dict[str, object]] = []

        st.markdown("**DCF 시나리오**")
        if dcf_inputs is None:
            st.info("DCF 탭에서 유효한 입력값을 먼저 확인하세요.")
        elif dcf_inputs.manual_revenue is not None:
            st.warning(
                "DCF 시나리오는 기본 모드·컨센서스 모드에서 사용할 수 있습니다. "
                "매뉴얼 모드에서는 연도별 입력을 직접 바꿔 3회 계산하세요."
            )
        else:
            base = dcf_inputs
            st.caption(
                f"Base: 성장률 {fmt_pct(base.growth_start)} · "
                f"정상화 마진 {fmt_pct(base.normalized_margin)} · "
                f"WACC {fmt_pct(base.wacc)} · 영구성장률 {fmt_pct(base.terminal_growth)}"
            )

            reset_col, _ = st.columns([1, 4])
            if reset_col.button(
                "시나리오 초기화",
                key=f"dcf_scenario_reset_{code}",
            ):
                st.session_state.pop(f"dcf_scenario_{code}", None)
                st.rerun()

            scenario_defaults = pd.DataFrame(
                {
                    "구분": ["Bear", "Base", "Bull"],
                    "확률(%)": [25.0, 50.0, 25.0],
                    "성장률 조정(%p)": [-5.0, 0.0, 5.0],
                    "정상화 마진 조정(%p)": [-3.0, 0.0, 3.0],
                    "WACC 조정(%p)": [1.0, 0.0, -1.0],
                    "영구성장률 조정(%p)": [-0.5, 0.0, 0.5],
                }
            )
            edited = st.data_editor(
                scenario_defaults,
                hide_index=True,
                width="stretch",
                num_rows="fixed",
                key=f"dcf_scenario_{code}",
                column_config={
                    "구분": st.column_config.TextColumn("구분", disabled=True),
                    "확률(%)": st.column_config.NumberColumn(
                        "확률(%)",
                        min_value=0.0,
                        max_value=100.0,
                        step=5.0,
                        format="%.0f",
                    ),
                    "성장률 조정(%p)": st.column_config.NumberColumn(
                        "성장률 조정(%p)",
                        min_value=-30.0,
                        max_value=30.0,
                        step=0.5,
                        format="%.1f",
                    ),
                    "정상화 마진 조정(%p)": st.column_config.NumberColumn(
                        "정상화 마진 조정(%p)",
                        min_value=-30.0,
                        max_value=30.0,
                        step=0.5,
                        format="%.1f",
                    ),
                    "WACC 조정(%p)": st.column_config.NumberColumn(
                        "WACC 조정(%p)",
                        min_value=-10.0,
                        max_value=10.0,
                        step=0.25,
                        format="%.2f",
                    ),
                    "영구성장률 조정(%p)": st.column_config.NumberColumn(
                        "영구성장률 조정(%p)",
                        min_value=-3.0,
                        max_value=3.0,
                        step=0.25,
                        format="%.2f",
                    ),
                },
            )
            st.caption(
                "Base 행의 조정값을 0으로 두면 DCF 탭의 현재 입력값과 같습니다. "
                "조정값은 퍼센트포인트(%p) 기준입니다."
            )

            scenario_results: list[dict[str, object]] = []
            scenario_errors: list[str] = []
            for _, row in edited.iterrows():
                name = str(row["구분"])
                probability = (
                    float(row["확률(%)"])
                    if pd.notna(row["확률(%)"])
                    else 0.0
                )
                growth_delta = float(row["성장률 조정(%p)"]) / 100
                margin_delta = float(row["정상화 마진 조정(%p)"]) / 100
                wacc_delta = float(row["WACC 조정(%p)"]) / 100
                terminal_delta = float(row["영구성장률 조정(%p)"]) / 100

                growth = float(base.growth_start + growth_delta)
                margin = float(
                    np.clip(base.normalized_margin + margin_delta, -1.0, 1.0)
                )
                wacc = float(base.wacc + wacc_delta)
                terminal_growth = float(
                    base.terminal_growth + terminal_delta
                )

                result = None
                if wacc <= terminal_growth:
                    scenario_errors.append(
                        f"{name}: WACC가 영구성장률보다 커야 합니다."
                    )
                else:
                    try:
                        scenario_input = replace(
                            base,
                            growth_start=growth,
                            normalized_margin=margin,
                            wacc=wacc,
                            terminal_growth=terminal_growth,
                        )
                        result = val.run_dcf(scenario_input)
                    except ValueError as exc:
                        scenario_errors.append(f"{name}: {exc}")

                scenario_results.append(
                    {
                        "name": name,
                        "probability": probability,
                        "growth": growth,
                        "margin": margin,
                        "wacc": wacc,
                        "terminal_growth": terminal_growth,
                        "result": result,
                    }
                )

            dcf_scenario_results = scenario_results
            probability_sum = sum(
                max(0.0, float(item["probability"]))
                for item in scenario_results
            )
            weights = []
            for item in scenario_results:
                if probability_sum > 0:
                    weights.append(max(0.0, float(item["probability"])) / probability_sum)
                else:
                    weights.append(1 / len(scenario_results))

            valid_pairs = [
                (weight, item["result"].value_per_share)
                for weight, item in zip(weights, scenario_results)
                if item["result"] is not None
            ]
            weighted_price = (
                sum(weight * price for weight, price in valid_pairs)
                / sum(weight for weight, _ in valid_pairs)
                if valid_pairs
                else float("nan")
            )

            metric_columns = st.columns(4)
            for column, item in zip(metric_columns[:3], scenario_results):
                result = item["result"]
                column.metric(
                    str(item["name"]),
                    fmt_price(result.value_per_share) if result else "-",
                    delta=(
                        fmt_pct(
                            val.upside(result.value_per_share, profile.price),
                            signed=True,
                        )
                        if result
                        else None
                    ),
                    border=True,
                )
            metric_columns[3].metric(
                "확률가중 참고값",
                fmt_price(weighted_price) if pd.notna(weighted_price) else "-",
                delta=(
                    fmt_pct(val.upside(weighted_price, profile.price), signed=True)
                    if pd.notna(weighted_price)
                    else None
                ),
                border=True,
            )

            table_rows: list[dict[str, str]] = []
            for item, weight in zip(scenario_results, weights):
                result = item["result"]
                table_rows.append(
                    {
                        "시나리오": str(item["name"]),
                        "확률": f"{float(item['probability']):.0f}%",
                        "가중치": f"{weight * 100:.0f}%",
                        "성장률": fmt_pct(float(item["growth"])),
                        "정상화 마진": fmt_pct(float(item["margin"])),
                        "WACC": fmt_pct(float(item["wacc"])),
                        "영구성장률": fmt_pct(float(item["terminal_growth"])),
                        "적정주가": (
                            fmt_price(result.value_per_share) if result else "-"
                        ),
                        "현재가 대비": (
                            fmt_pct(
                                val.upside(result.value_per_share, profile.price),
                                signed=True,
                            )
                            if result
                            else "-"
                        ),
                        "계속가치 비중": (
                            fmt_pct(result.terminal_share) if result else "-"
                        ),
                    }
                )
            if pd.notna(weighted_price):
                table_rows.append(
                    {
                        "시나리오": "확률가중 참고값",
                        "확률": "100%",
                        "가중치": "100%",
                        "성장률": "-",
                        "정상화 마진": "-",
                        "WACC": "-",
                        "영구성장률": "-",
                        "적정주가": fmt_price(weighted_price),
                        "현재가 대비": fmt_pct(
                            val.upside(weighted_price, profile.price), signed=True
                        ),
                        "계속가치 비중": "-",
                    }
                )
            st.dataframe(
                pd.DataFrame(table_rows),
                hide_index=True,
                width="stretch",
            )

            chart_items = [
                (str(item["name"]), item["result"].value_per_share)
                for item in scenario_results
                if item["result"] is not None
            ]
            if chart_items:
                colors = {
                    "Bear": "#ef4444",
                    "Base": "#3b82f6",
                    "Bull": "#10b981",
                }
                figure = go.Figure(
                    go.Bar(
                        x=[price for _, price in chart_items],
                        y=[name for name, _ in chart_items],
                        orientation="h",
                        marker_color=[
                            colors.get(name, "#6b7280")
                            for name, _ in chart_items
                        ],
                        text=[
                            fmt_price(price) for _, price in chart_items
                        ],
                        textposition="outside",
                    )
                )
                figure.add_vline(
                    x=profile.price,
                    line_dash="dash",
                    line_color="#111827",
                    annotation_text="현재가",
                    annotation_position="top",
                )
                figure.update_layout(
                    height=320,
                    margin=dict(l=10, r=30, t=30, b=10),
                    xaxis_title=f"적정주가 ({'달러' if _usd() else '원'})",
                    yaxis=dict(
                        categoryorder="array",
                        categoryarray=[name for name, _ in reversed(chart_items)],
                    ),
                    showlegend=False,
                )
                _show_chart(
                    figure,
                    width="stretch",
                    key=f"dcf_scenario_chart_{code}",
                )

            for message in scenario_errors:
                st.warning(message)
            if probability_sum <= 0:
                st.caption(
                    "확률이 모두 0이어서 3개 시나리오를 동일 가중치로 계산했습니다."
                )
            elif abs(probability_sum - 100) > 0.5:
                st.caption(
                    "확률 합계가 100%가 아니어서 확률가중 값은 정규화해 계산했습니다."
                )
            st.caption(
                "확률은 주관적 입력이며 확률가중 값은 참고용입니다. "
                "아래에서 RIM·EV/EBITDA 시나리오도 각각 설정할 수 있습니다."
            )

        st.divider()
        st.markdown("**RIM 시나리오**")
        if rim_inputs is None:
            st.info("RIM 탭에서 유효한 입력값을 먼저 확인하세요.")
        elif rim_inputs.manual_roe is not None:
            st.warning(
                "RIM 시나리오는 기본 모드·컨센서스 모드에서 사용할 수 있습니다. "
                "매뉴얼 모드에서는 연도별 ROE를 직접 바꿔 3회 계산하세요."
            )
        else:
            base_rim = rim_inputs
            st.caption(
                f"Base: 초기 ROE {fmt_pct(base_rim.roe_start)} · "
                f"영구 ROE {fmt_pct(base_rim.roe_terminal)} · "
                f"Ke {fmt_pct(base_rim.cost_of_equity)} · "
                f"영구성장률 {fmt_pct(base_rim.terminal_growth)}"
            )

            reset_col, _ = st.columns([1, 4])
            if reset_col.button(
                "RIM 시나리오 초기화",
                key=f"rim_scenario_reset_{code}",
            ):
                st.session_state.pop(f"rim_scenario_{code}", None)
                st.rerun()

            rim_defaults = pd.DataFrame(
                {
                    "구분": ["Bear", "Base", "Bull"],
                    "확률(%)": [25.0, 50.0, 25.0],
                    "초기 ROE 조정(%p)": [-5.0, 0.0, 5.0],
                    "영구 ROE 조정(%p)": [-2.0, 0.0, 2.0],
                    "Ke 조정(%p)": [1.0, 0.0, -1.0],
                    "영구성장률 조정(%p)": [-0.5, 0.0, 0.5],
                }
            )
            rim_edited = st.data_editor(
                rim_defaults,
                hide_index=True,
                width="stretch",
                num_rows="fixed",
                key=f"rim_scenario_{code}",
                column_config={
                    "구분": st.column_config.TextColumn("구분", disabled=True),
                    "확률(%)": st.column_config.NumberColumn(
                        "확률(%)", min_value=0.0, max_value=100.0, step=5.0, format="%.0f"
                    ),
                    "초기 ROE 조정(%p)": st.column_config.NumberColumn(
                        "초기 ROE 조정(%p)", min_value=-30.0, max_value=30.0, step=0.5, format="%.1f"
                    ),
                    "영구 ROE 조정(%p)": st.column_config.NumberColumn(
                        "영구 ROE 조정(%p)", min_value=-20.0, max_value=20.0, step=0.5, format="%.1f"
                    ),
                    "Ke 조정(%p)": st.column_config.NumberColumn(
                        "Ke 조정(%p)", min_value=-10.0, max_value=10.0, step=0.25, format="%.2f"
                    ),
                    "영구성장률 조정(%p)": st.column_config.NumberColumn(
                        "영구성장률 조정(%p)", min_value=-3.0, max_value=3.0, step=0.25, format="%.2f"
                    ),
                },
            )

            rim_results: list[dict[str, object]] = []
            rim_errors: list[str] = []
            for _, row in rim_edited.iterrows():
                name = str(row["구분"])
                probability = (
                    float(row["확률(%)"]) if pd.notna(row["확률(%)"]) else 0.0
                )
                roe_start = float(
                    np.clip(
                        base_rim.roe_start + float(row["초기 ROE 조정(%p)"]) / 100,
                        -1.0,
                        10.0,
                    )
                )
                roe_terminal = float(
                    np.clip(
                        base_rim.roe_terminal + float(row["영구 ROE 조정(%p)"]) / 100,
                        -1.0,
                        10.0,
                    )
                )
                ke = float(base_rim.cost_of_equity + float(row["Ke 조정(%p)"]) / 100)
                terminal_growth = float(
                    base_rim.terminal_growth
                    + float(row["영구성장률 조정(%p)"]) / 100
                )

                result = None
                if ke <= terminal_growth:
                    rim_errors.append(
                        f"{name}: Ke가 영구성장률보다 커야 합니다."
                    )
                else:
                    try:
                        result = val.run_rim(
                            replace(
                                base_rim,
                                roe_start=roe_start,
                                roe_terminal=roe_terminal,
                                cost_of_equity=ke,
                                terminal_growth=terminal_growth,
                            )
                        )
                    except ValueError as exc:
                        rim_errors.append(f"{name}: {exc}")

                rim_results.append(
                    {
                        "name": name,
                        "probability": probability,
                        "roe_start": roe_start,
                        "roe_terminal": roe_terminal,
                        "ke": ke,
                        "terminal_growth": terminal_growth,
                        "result": result,
                    }
                )
            rim_scenario_results = rim_results

            rim_probability_sum = sum(
                max(0.0, float(item["probability"])) for item in rim_results
            )
            rim_weights = []
            for item in rim_results:
                if rim_probability_sum > 0:
                    rim_weights.append(
                        max(0.0, float(item["probability"])) / rim_probability_sum
                    )
                else:
                    rim_weights.append(1 / len(rim_results))
            rim_valid = [
                (weight, item["result"].value_per_share)
                for weight, item in zip(rim_weights, rim_results)
                if item["result"] is not None
            ]
            rim_weighted = (
                sum(weight * price for weight, price in rim_valid)
                / sum(weight for weight, _ in rim_valid)
                if rim_valid
                else float("nan")
            )

            rim_metric_columns = st.columns(4)
            for column, item in zip(rim_metric_columns[:3], rim_results):
                result = item["result"]
                column.metric(
                    str(item["name"]),
                    fmt_price(result.value_per_share) if result else "-",
                    delta=(
                        fmt_pct(
                            val.upside(result.value_per_share, profile.price),
                            signed=True,
                        )
                        if result
                        else None
                    ),
                    border=True,
                )
            rim_metric_columns[3].metric(
                "확률가중 참고값",
                fmt_price(rim_weighted) if pd.notna(rim_weighted) else "-",
                delta=(
                    fmt_pct(val.upside(rim_weighted, profile.price), signed=True)
                    if pd.notna(rim_weighted)
                    else None
                ),
                border=True,
            )

            rim_table_rows: list[dict[str, str]] = []
            for item, weight in zip(rim_results, rim_weights):
                result = item["result"]
                rim_table_rows.append(
                    {
                        "시나리오": str(item["name"]),
                        "확률": f"{float(item['probability']):.0f}%",
                        "가중치": f"{weight * 100:.0f}%",
                        "초기 ROE": fmt_pct(float(item["roe_start"])),
                        "영구 ROE": fmt_pct(float(item["roe_terminal"])),
                        "Ke": fmt_pct(float(item["ke"])),
                        "영구성장률": fmt_pct(float(item["terminal_growth"])),
                        "적정주가": (
                            fmt_price(result.value_per_share) if result else "-"
                        ),
                        "현재가 대비": (
                            fmt_pct(
                                val.upside(result.value_per_share, profile.price),
                                signed=True,
                            )
                            if result
                            else "-"
                        ),
                        "계속가치 비중": (
                            fmt_pct(result.terminal_share) if result else "-"
                        ),
                    }
                )
            if pd.notna(rim_weighted):
                rim_table_rows.append(
                    {
                        "시나리오": "확률가중 참고값",
                        "확률": "100%",
                        "가중치": "100%",
                        "초기 ROE": "-",
                        "영구 ROE": "-",
                        "Ke": "-",
                        "영구성장률": "-",
                        "적정주가": fmt_price(rim_weighted),
                        "현재가 대비": fmt_pct(
                            val.upside(rim_weighted, profile.price), signed=True
                        ),
                        "계속가치 비중": "-",
                    }
                )
            st.dataframe(
                pd.DataFrame(rim_table_rows),
                hide_index=True,
                width="stretch",
            )
            render_scenario_chart(
                [str(item["name"]) for item in rim_results if item["result"]],
                [
                    item["result"].value_per_share
                    for item in rim_results
                    if item["result"]
                ],
                profile.price,
                f"rim_scenario_chart_{code}",
            )
            for message in rim_errors:
                st.warning(message)
            st.caption(
                "RIM 시나리오는 각 모델의 확률을 독립적으로 사용합니다. "
                "확률가중 값은 참고용입니다."
            )

        st.divider()
        st.markdown("**EV/EBITDA 시나리오**")
        if ev_inputs is None:
            st.info("EV/EBITDA 탭에서 유효한 입력값을 먼저 확인하세요.")
        else:
            base_ev = ev_inputs
            st.caption(
                f"Base: EBITDA {fmt_eok(base_ev.ebitda)} · "
                f"목표배수 {base_ev.multiple:.1f}배"
            )

            ev_method = st.radio(
                "EBITDA 조정 기본값",
                [
                    "단순 기본값 (±10%)",
                    "최근 EBITDA 변동성 (±1σ)",
                    "업종별 사이클 범위",
                ],
                horizontal=True,
                key=f"ev_scenario_method_{code}",
                help="Bear/Bull의 EBITDA 조정 기본값을 선택합니다. "
                "선택 후에도 표에서 직접 수정할 수 있습니다.",
            )
            if ev_method.startswith("단순"):
                band = 0.10
                method_key = "fixed"
                method_note = "Bear/Bull ±10% 기본값"
            elif ev_method.startswith("최근"):
                sigma, changes = ebitda_volatility(bundle)
                if pd.isna(sigma):
                    band = 0.10
                    method_note = (
                        "EBITDA 이력이 부족해 ±10% 기본값을 사용합니다."
                    )
                else:
                    band = float(np.clip(sigma, 0.05, 0.80))
                    method_note = (
                        f"최근 {len(changes) + 1}개년 YoY EBITDA 변동성 "
                        f"σ {sigma * 100:.1f}% → ±{band * 100:.1f}%"
                    )
                    if sigma < 0.05:
                        method_note += " (최소 5% 적용)"
                    if sigma > 0.80:
                        method_note += " (80%로 제한)"
                method_key = "volatility"
            else:
                band, sector_label = ebitda_cycle_default(bundle)
                method_key = "sector"
                method_note = f"{sector_label} 사이클 범위"
            st.caption(
                method_note + " · 기본값은 표에서 직접 수정할 수 있습니다."
            )

            reset_col, _ = st.columns([1, 4])
            if reset_col.button(
                "EV/EBITDA 시나리오 초기화",
                key=f"ev_scenario_reset_{code}_{method_key}",
            ):
                st.session_state.pop(
                    f"ev_scenario_{code}_{method_key}", None
                )
                st.rerun()

            ev_defaults = pd.DataFrame(
                {
                    "구분": ["Bear", "Base", "Bull"],
                    "확률(%)": [25.0, 50.0, 25.0],
                    "EBITDA 조정(%)": [-band * 100, 0.0, band * 100],
                    "목표배수 조정(배)": [-2.0, 0.0, 2.0],
                }
            )
            ev_edited = st.data_editor(
                ev_defaults,
                hide_index=True,
                width="stretch",
                num_rows="fixed",
                key=f"ev_scenario_{code}_{method_key}",
                column_config={
                    "구분": st.column_config.TextColumn("구분", disabled=True),
                    "확률(%)": st.column_config.NumberColumn(
                        "확률(%)", min_value=0.0, max_value=100.0, step=5.0, format="%.0f"
                    ),
                    "EBITDA 조정(%)": st.column_config.NumberColumn(
                        "EBITDA 조정(%)",
                        min_value=-90.0,
                        max_value=300.0,
                        step=1.0,
                        format="%.1f",
                        help="입력 범위 -90% ~ +300%. ±50%를 넘으면 경고가 표시됩니다.",
                    ),
                    "목표배수 조정(배)": st.column_config.NumberColumn(
                        "목표배수 조정(배)", min_value=-10.0, max_value=10.0, step=0.5, format="%.1f"
                    ),
                },
            )
            st.caption(
                "EBITDA 조정 입력 범위는 -90% ~ +300%입니다. "
                "±50%를 넘는 값은 경고와 함께 표시됩니다."
            )

            ev_results: list[dict[str, object]] = []
            ev_errors: list[str] = []
            ev_warnings: list[str] = []
            for _, row in ev_edited.iterrows():
                name = str(row["구분"])
                probability = (
                    float(row["확률(%)"]) if pd.notna(row["확률(%)"]) else 0.0
                )
                adjustment = (
                    float(row["EBITDA 조정(%)"])
                    if pd.notna(row["EBITDA 조정(%)"])
                    else 0.0
                )
                if abs(adjustment) > 50:
                    ev_warnings.append(
                        f"{name}: EBITDA 조정이 ±50%를 넘습니다 "
                        f"({adjustment:+.1f}%). 결과 해석에 주의하세요."
                    )
                ebitda = float(base_ev.ebitda * (1 + adjustment / 100))
                multiple_adjustment = (
                    float(row["목표배수 조정(배)"])
                    if pd.notna(row["목표배수 조정(배)"])
                    else 0.0
                )
                multiple = float(base_ev.multiple + multiple_adjustment)
                result = None
                if ebitda <= 0 or multiple <= 0:
                    ev_errors.append(
                        f"{name}: EBITDA와 목표배수는 0보다 커야 합니다."
                    )
                else:
                    try:
                        result = val.run_ev_ebitda(
                            replace(
                                base_ev,
                                ebitda=ebitda,
                                multiple=multiple,
                            )
                        )
                    except ValueError as exc:
                        ev_errors.append(f"{name}: {exc}")

                ev_results.append(
                    {
                        "name": name,
                        "probability": probability,
                        "ebitda": ebitda,
                        "multiple": multiple,
                        "result": result,
                    }
                )
            ev_scenario_results = ev_results

            ev_probability_sum = sum(
                max(0.0, float(item["probability"])) for item in ev_results
            )
            ev_weights = []
            for item in ev_results:
                if ev_probability_sum > 0:
                    ev_weights.append(
                        max(0.0, float(item["probability"])) / ev_probability_sum
                    )
                else:
                    ev_weights.append(1 / len(ev_results))
            ev_valid = [
                (weight, item["result"].value_per_share)
                for weight, item in zip(ev_weights, ev_results)
                if item["result"] is not None
            ]
            ev_weighted = (
                sum(weight * price for weight, price in ev_valid)
                / sum(weight for weight, _ in ev_valid)
                if ev_valid
                else float("nan")
            )

            ev_metric_columns = st.columns(4)
            for column, item in zip(ev_metric_columns[:3], ev_results):
                result = item["result"]
                column.metric(
                    str(item["name"]),
                    fmt_price(result.value_per_share) if result else "-",
                    delta=(
                        fmt_pct(
                            val.upside(result.value_per_share, profile.price),
                            signed=True,
                        )
                        if result
                        else None
                    ),
                    border=True,
                )
            ev_metric_columns[3].metric(
                "확률가중 참고값",
                fmt_price(ev_weighted) if pd.notna(ev_weighted) else "-",
                delta=(
                    fmt_pct(val.upside(ev_weighted, profile.price), signed=True)
                    if pd.notna(ev_weighted)
                    else None
                ),
                border=True,
            )

            ev_table_rows: list[dict[str, str]] = []
            for item, weight in zip(ev_results, ev_weights):
                result = item["result"]
                ev_table_rows.append(
                    {
                        "시나리오": str(item["name"]),
                        "확률": f"{float(item['probability']):.0f}%",
                        "가중치": f"{weight * 100:.0f}%",
                        "EBITDA": fmt_eok(float(item["ebitda"])),
                        "목표배수": f"{float(item['multiple']):.1f}배",
                        "적정주가": (
                            fmt_price(result.value_per_share) if result else "-"
                        ),
                        "현재가 대비": (
                            fmt_pct(
                                val.upside(result.value_per_share, profile.price),
                                signed=True,
                            )
                            if result
                            else "-"
                        ),
                    }
                )
            if pd.notna(ev_weighted):
                ev_table_rows.append(
                    {
                        "시나리오": "확률가중 참고값",
                        "확률": "100%",
                        "가중치": "100%",
                        "EBITDA": "-",
                        "목표배수": "-",
                        "적정주가": fmt_price(ev_weighted),
                        "현재가 대비": fmt_pct(
                            val.upside(ev_weighted, profile.price), signed=True
                        ),
                    }
                )
            st.dataframe(
                pd.DataFrame(ev_table_rows),
                hide_index=True,
                width="stretch",
            )
            render_scenario_chart(
                [str(item["name"]) for item in ev_results if item["result"]],
                [
                    item["result"].value_per_share
                    for item in ev_results
                    if item["result"]
                ],
                profile.price,
                f"ev_scenario_chart_{code}",
            )
            for message in ev_errors:
                st.warning(message)
            for message in ev_warnings:
                st.warning(message)
            st.caption(
                "EV/EBITDA 시나리오는 EBITDA와 목표배수를 각각 조정합니다. "
                "확률가중 값은 참고용입니다."
            )

        st.divider()
        st.markdown("**모델별 시나리오 비교**")
        if not (dcf_scenario_results or rim_scenario_results or ev_scenario_results):
            st.info("표시할 시나리오 결과가 없습니다.")
        else:
            def _scenario_cell(
                results: list[dict[str, object]], name: str
            ) -> str:
                item = next(
                    (row for row in results if row["name"] == name), None
                )
                if item is None or item["result"] is None:
                    return "-"
                return (
                    f"{fmt_price(item['result'].value_per_share)} "
                    f"({float(item['probability']):.0f}%)"
                )

            compare_rows = []
            for name in ["Bear", "Base", "Bull"]:
                compare_rows.append(
                    {
                        "시나리오": name,
                        "DCF": _scenario_cell(dcf_scenario_results, name),
                        "RIM": _scenario_cell(rim_scenario_results, name),
                        "EV/EBITDA": _scenario_cell(ev_scenario_results, name),
                    }
                )
            st.dataframe(
                pd.DataFrame(compare_rows),
                hide_index=True,
                width="stretch",
            )
            st.caption(
                "각 모델의 시나리오 조정값과 확률은 독립적으로 설정됩니다. "
                "괄호 안은 해당 모델의 확률입니다."
            )

    # ------------------------------------------------------------------
    # Summary
    # ------------------------------------------------------------------
    with tab_summary:
        st.subheader("모델별 적정주가 비교")
        rows: list[dict[str, object]] = []
        if dcf_result is not None and dcf_inputs is not None:
            dcf_assumption = (
                f"WACC {dcf_inputs.wacc * 100:.1f}% · g {dcf_inputs.terminal_growth * 100:.1f}%"
            )
            if dcf_inputs.first_year_revenue is not None:
                dcf_assumption = (
                    f"{int(defaults['base_year'])}E "
                    f"{defaults.get('consensus_source', 'Naver')} 컨센서스 · "
                    + dcf_assumption
                )
            rows.append(
                {
                    "모델": "DCF (FCFF)",
                    "적정주가": dcf_result.value_per_share,
                    "상승여력": val.upside(dcf_result.value_per_share, profile.price),
                    "핵심 가정": dcf_assumption,
                }
            )
        if rim_result is not None and rim_inputs is not None:
            rim_assumption = (
                f"Ke {rim_inputs.cost_of_equity * 100:.1f}% · "
                f"영구 ROE {rim_inputs.roe_terminal * 100:.1f}%"
            )
            consensus_roe = defaults.get("rim_roe_start", float("nan"))
            if (
                defaults.get("has_consensus_rim", False)
                and pd.notna(consensus_roe)
                and abs(rim_inputs.roe_start - consensus_roe) <= 0.005
            ):
                rim_assumption = (
                    f"{int(defaults['base_year'])}E "
                    f"{defaults.get('consensus_source', 'Naver')} 컨센서스 ROE · "
                    + rim_assumption
                )
            if rim_inputs.manual_roe is not None:
                rim_assumption += " · 매뉴얼 ROE"
            rows.append(
                {
                    "모델": "RIM",
                    "적정주가": rim_result.value_per_share,
                    "상승여력": val.upside(rim_result.value_per_share, profile.price),
                    "핵심 가정": rim_assumption,
                }
            )
        if ev_result is not None and ev_inputs is not None:
            ev_assumption = f"EBITDA {fmt_eok(ev_inputs.ebitda)} · {ev_inputs.multiple:.1f}배"
            consensus_ebitda = defaults.get("consensus_ebitda", float("nan"))
            if (
                pd.notna(consensus_ebitda)
                and consensus_ebitda > 0
                and abs(ev_inputs.ebitda - consensus_ebitda) <= consensus_ebitda * 0.005
            ):
                ev_assumption = (
                    f"{int(defaults['base_year'])}E "
                    f"{defaults.get('consensus_source', 'Naver')} 컨센서스 · "
                    + ev_assumption
                )
            rows.append(
                {
                    "모델": "EV/EBITDA",
                    "적정주가": ev_result.value_per_share,
                    "상승여력": val.upside(ev_result.value_per_share, profile.price),
                    "핵심 가정": ev_assumption,
                }
            )

        if not rows:
            st.info("왼쪽 탭에서 가정을 확인하면 비교 결과가 표시됩니다.")
        else:
            summary = pd.DataFrame(rows)
            display = summary.copy()
            display["적정주가"] = display["적정주가"].map(lambda value: fmt_price(value))
            display["상승여력"] = display["상승여력"].map(lambda value: fmt_pct(value, signed=True))
            st.dataframe(display, width="stretch", hide_index=True)

            values = [float(row["적정주가"]) for row in rows if pd.notna(row["적정주가"])]
            if values:
                average = float(np.mean(values))
                average_upside = val.upside(average, profile.price)
                upside_key = f"avg_upside_{profile.code}"
                st.markdown(
                    metric_color_style(
                        upside_key, _upside_color(average_upside)
                    ),
                    unsafe_allow_html=True,
                )
                columns = st.columns(3)
                columns[0].metric("평균 적정주가", fmt_price(average), border=True)
                with columns[1]:
                    with st.container(key=upside_key):
                        st.metric(
                            "평균 상승여력",
                            fmt_pct(average_upside, signed=True),
                            border=True,
                        )
                columns[2].metric("현재가", fmt_price(profile.price), border=True)
                st.caption(
                    "평균은 각 모델의 가정에 따라 달라지며, 특히 EV/EBITDA 목표 배수의 영향을 크게 받습니다."
                )

                figure = go.Figure(
                    go.Bar(
                        x=[row["모델"] for row in rows],
                        y=values,
                        text=[fmt_price(value) for value in values],
                        textposition="outside",
                        marker_color=["#2E86DE", "#27AE60", "#F39C12"][: len(rows)],
                    )
                )
                figure.add_hline(
                    y=profile.price,
                    line_dash="dash",
                    line_color="#E74C3C",
                    annotation_text=f"현재가 {fmt_price(profile.price)}",
                )
                figure.update_layout(
                    height=380,
                    margin=dict(l=10, r=10, t=30, b=10),
                    yaxis_title=f"적정주가({'달러' if _usd() else '원'})",
                    showlegend=False,
                )
                _show_chart(
                    figure,
                    width="stretch",
                    key=f"summary_chart_{profile.code}",
                )

            model_bases: list[str] = []
            if pd.notna(defaults.get("consensus_revenue", float("nan"))):
                model_bases.append("DCF(매출·영업이익)")
            if defaults.get("has_consensus_rim", False):
                model_bases.append("RIM(순이익·ROE)")
            if pd.notna(defaults.get("consensus_ebitda", float("nan"))):
                model_bases.append("EV/EBITDA(EBITDA)")
            if model_bases:
                basis_text = (
                    f"{int(defaults['base_year'])}E "
                    f"{defaults.get('consensus_source', 'Naver')} 컨센서스를 "
                    f"기본값으로 사용하는 모델: {', '.join(model_bases)}."
                )
            else:
                basis_text = (
                    "컨센서스가 없어 세 모델 모두 최근 확정 실적과 LTM EBITDA를 사용합니다."
                )
            st.info(
                f"{basis_text} 모델별 기준이 다르므로 세 가지 결과의 범위를 함께 보세요."
            )

    def _report_projection(frame: pd.DataFrame) -> pd.DataFrame:
        display = frame.copy()
        for column in display.columns:
            if str(column) == "연도":
                continue
            series = pd.to_numeric(display[column], errors="coerce")
            if "률" in str(column) or str(column) in ("ROE", "할인계수"):
                display[column] = series.map(
                    lambda value: fmt_pct(value) if pd.notna(value) else "-"
                )
            elif str(column) in ("EPS", "BPS", "기초 BPS", "기말 BPS"):
                display[column] = series.map(fmt_price)
            else:
                display[column] = series.map(fmt_eok)
        return display

    def _report_dcf() -> str:
        if dcf_result is None or dcf_inputs is None:
            return "<p class='meta'>DCF 계산 결과가 없습니다.</p>"
        metrics = _report_metrics(
            [
                ("적정주가", fmt_price(dcf_result.value_per_share)),
                (
                    "상승여력",
                    fmt_pct(
                        val.upside(dcf_result.value_per_share, profile.price),
                        signed=True,
                    ),
                ),
                ("기업가치(EV)", fmt_eok(dcf_result.enterprise_value)),
                ("자기자본가치", fmt_eok(dcf_result.equity_value)),
                ("PV(FCFF)", fmt_eok(dcf_result.pv_fcff)),
                ("계속가치 비중", fmt_pct(dcf_result.terminal_share)),
            ]
        )
        assumptions = pd.DataFrame(
            [
                ("WACC", fmt_pct(dcf_inputs.wacc)),
                ("초기 성장률", fmt_pct(dcf_inputs.growth_start)),
                ("영구성장률", fmt_pct(dcf_inputs.terminal_growth)),
                ("유효법인세율", fmt_pct(dcf_inputs.tax_rate)),
                ("감가상각비/매출", fmt_pct(dcf_inputs.da_pct)),
                ("설비투자/매출", fmt_pct(dcf_inputs.capex_pct)),
                ("순운전자본/매출", fmt_pct(dcf_inputs.nwc_pct)),
                ("정상화 영업이익률", fmt_pct(dcf_inputs.normalized_margin)),
                ("예측 기간", f"{dcf_inputs.years}년"),
                ("기준연도", str(dcf_inputs.base_year)),
                (
                    "첫 예측연도 매출",
                    fmt_eok(dcf_inputs.first_year_revenue)
                    if dcf_inputs.first_year_revenue is not None
                    else "-",
                ),
                (
                    "첫 예측연도 영업이익",
                    fmt_eok(dcf_inputs.first_year_ebit)
                    if dcf_inputs.first_year_ebit is not None
                    else "-",
                ),
            ],
            columns=["항목", "값"],
        )
        sensitivity_html = ""
        try:
            wacc_values = [
                dcf_inputs.wacc + step for step in np.arange(-0.02, 0.0201, 0.005)
            ]
            growth_values = [
                dcf_inputs.terminal_growth + step
                for step in np.arange(-0.01, 0.0101, 0.005)
            ]
            sensitivity = val.dcf_sensitivity(
                dcf_inputs, wacc_values, growth_values
            )
            sensitivity.columns = [
                f"{value * 100:.2f}%" for value in sensitivity.columns
            ]
            sensitivity.index = [
                f"{value * 100:.2f}%" for value in sensitivity.index
            ]
            sensitivity_html = (
                "<h3>민감도 분석 (적정주가)</h3>"
                + _report_sensitivity(sensitivity, "WACC / 영구성장률")
            )
        except Exception:
            sensitivity_html = ""
        note = _report_caption(
            "FCFF = NOPAT + 감가상각비 - 설비투자 - 순운전자본 증가. "
            "민감도 표의 행은 WACC, 열은 영구성장률입니다."
        )
        return (
            note
            + metrics
            + "<h3>주요 가정</h3>"
            + _report_table(assumptions)
            + "<h3>예측 재무제표</h3>"
            + _report_table(_report_projection(dcf_result.projection))
            + sensitivity_html
        )

    def _report_rim() -> str:
        if rim_result is None or rim_inputs is None:
            return "<p class='meta'>RIM 계산 결과가 없습니다.</p>"
        metrics = _report_metrics(
            [
                ("적정주가", fmt_price(rim_result.value_per_share)),
                (
                    "상승여력",
                    fmt_pct(
                        val.upside(rim_result.value_per_share, profile.price),
                        signed=True,
                    ),
                ),
                ("자기자본가치", fmt_eok(rim_result.equity_value)),
                ("PV(잔여이익)", fmt_eok(rim_result.pv_residual_income)),
                ("계속가치 비중", fmt_pct(rim_result.terminal_share)),
            ]
        )
        assumptions = pd.DataFrame(
            [
                ("자기자본비용(Ke)", fmt_pct(rim_inputs.cost_of_equity)),
                ("초기 ROE", fmt_pct(rim_inputs.roe_start)),
                ("영구 ROE", fmt_pct(rim_inputs.roe_terminal)),
                ("배당성향", fmt_pct(rim_inputs.payout_ratio)),
                ("기초 자기자본", fmt_eok(rim_inputs.book_value)),
                ("예측 기간", f"{rim_inputs.years}년"),
                ("기준연도", str(rim_inputs.base_year)),
                (
                    "ROE 기준",
                    "평균자본" if rim_inputs.roe_basis == "average" else "기초자본",
                ),
            ],
            columns=["항목", "값"],
        )
        sensitivity_html = ""
        try:
            ke_values = [
                rim_inputs.cost_of_equity + step
                for step in np.arange(-0.02, 0.0201, 0.005)
            ]
            growth_values = [
                rim_inputs.terminal_growth + step
                for step in np.arange(-0.01, 0.0101, 0.005)
            ]
            sensitivity = val.rim_sensitivity(
                rim_inputs, ke_values, growth_values
            )
            sensitivity.columns = [
                f"{value * 100:.2f}%" for value in sensitivity.columns
            ]
            sensitivity.index = [
                f"{value * 100:.2f}%" for value in sensitivity.index
            ]
            sensitivity_html = (
                "<h3>민감도 분석 (적정주가)</h3>"
                + _report_sensitivity(sensitivity, "Ke / 영구성장률")
            )
        except Exception:
            sensitivity_html = ""
        note = _report_caption(
            "적정주가 = 기초 BPS + PV(잔여이익) + PV(계속가치), "
            "잔여이익 = (ROE - Ke) × 기초 BPS. "
            "민감도 표의 행은 자기자본비용(Ke), 열은 영구성장률입니다."
        )
        return (
            note
            + metrics
            + "<h3>주요 가정</h3>"
            + _report_table(assumptions)
            + "<h3>예측 재무제표</h3>"
            + _report_table(_report_projection(rim_result.projection))
            + sensitivity_html
        )

    def _report_ev() -> str:
        if ev_result is None or ev_inputs is None:
            return "<p class='meta'>EV/EBITDA 계산 결과가 없습니다.</p>"
        metrics = _report_metrics(
            [
                ("적정주가", fmt_price(ev_result.value_per_share)),
                (
                    "상승여력",
                    fmt_pct(
                        val.upside(ev_result.value_per_share, profile.price),
                        signed=True,
                    ),
                ),
                ("기업가치(EV)", fmt_eok(ev_result.enterprise_value)),
                ("자기자본가치", fmt_eok(ev_result.equity_value)),
            ]
        )
        assumptions = pd.DataFrame(
            [
                ("EBITDA", fmt_eok(ev_inputs.ebitda)),
                ("목표 배수", fmt_multiple(ev_inputs.multiple)),
                ("순차입금", fmt_eok(ev_inputs.net_debt)),
                ("발행주식수", f"{ev_inputs.shares / 1e6:,.1f}백만주"),
            ],
            columns=["항목", "값"],
        )
        sensitivity_html = ""
        try:
            multiple_values = [
                ev_inputs.multiple + step
                for step in np.arange(-2.0, 2.01, 0.5)
            ]
            multiple_values = [value for value in multiple_values if value > 0]
            ebitda_values = [
                ev_inputs.ebitda * factor
                for factor in (0.8, 0.9, 1.0, 1.1, 1.2)
            ]
            sensitivity = val.ev_ebitda_sensitivity(
                ev_inputs, multiple_values, ebitda_values
            )
            if _usd():
                sensitivity.columns = [
                    f"${value / 1e6:,.1f}M" for value in sensitivity.columns
                ]
            else:
                sensitivity.columns = [
                    f"{value / 1e8:,.1f}억" for value in sensitivity.columns
                ]
            sensitivity.index = [
                f"{value:.1f}배" for value in sensitivity.index
            ]
            sensitivity_html = (
                "<h3>민감도 분석 (적정주가)</h3>"
                + _report_sensitivity(sensitivity, "목표배수 / EBITDA")
            )
        except Exception:
            sensitivity_html = ""
        note = _report_caption(
            "적정주가 = (EBITDA × 목표배수 - 순차입금) ÷ 발행주식수. "
            "민감도 표의 행은 목표배수, 열은 EBITDA 수준입니다."
        )
        return (
            note
            + metrics
            + "<h3>주요 가정</h3>"
            + _report_table(assumptions)
            + sensitivity_html
        )

    def _report_scenarios() -> str:
        blocks: list[str] = [
            _report_caption(
                "DCF·RIM·EV/EBITDA를 각각 Bear/Base/Bull로 계산합니다. "
                "Base는 각 모델 탭의 현재 입력값을 사용하며, "
                "확률은 주관적 입력이고 확률가중 값은 참고용입니다."
            )
        ]
        chart_keys = {
            "DCF": f"dcf_scenario_chart_{profile.code}",
            "RIM": f"rim_scenario_chart_{profile.code}",
            "EV/EBITDA": f"ev_scenario_chart_{profile.code}",
        }
        for model_name, items in (
            ("DCF", dcf_scenario_results),
            ("RIM", rim_scenario_results),
            ("EV/EBITDA", ev_scenario_results),
        ):
            if not items:
                continue
            table_rows = []
            for item in items:
                result = item.get("result")
                table_rows.append(
                    {
                        "시나리오": item.get("name"),
                        "확률": fmt_pct(item.get("probability")),
                        "적정주가": (
                            fmt_price(result.value_per_share) if result else "-"
                        ),
                        "상승여력": (
                            fmt_pct(
                                val.upside(result.value_per_share, profile.price),
                                signed=True,
                            )
                            if result
                            else "-"
                        ),
                    }
                )
            blocks.append(
                f"<h3>{model_name}</h3>"
                + _report_table(pd.DataFrame(table_rows))
                + _report_chart(
                    _cached_chart(chart_keys[model_name]),
                    f"{model_name} Bear/Base/Bull 적정주가 · 점선은 현재가",
                )
            )
        return "".join(blocks) or "<p class='meta'>시나리오 결과가 없습니다.</p>"

    def _report_summary() -> str:
        if not rows:
            return "<p class='meta'>종합 비교 결과가 없습니다.</p>"
        display = pd.DataFrame(rows)
        display["적정주가"] = display["적정주가"].map(fmt_price)
        display["상승여력"] = display["상승여력"].map(
            lambda value: fmt_pct(value, signed=True)
        )
        values = [
            float(row["적정주가"])
            for row in rows
            if pd.notna(row["적정주가"])
        ]
        extra = ""
        if values:
            average = float(np.mean(values))
            extra = _report_metrics(
                [
                    ("평균 적정주가", fmt_price(average)),
                    (
                        "평균 상승여력",
                        fmt_pct(val.upside(average, profile.price), signed=True),
                    ),
                    ("현재가", fmt_price(profile.price)),
                ]
            )
        chart = _report_chart(
            _cached_chart(f"summary_chart_{profile.code}"),
            "모델별 적정주가 · 빨간 점선은 현재가",
        )
        note = _report_caption(
            "평균은 각 모델의 가정에 따라 달라지며, 특히 EV/EBITDA 목표 배수의 "
            "영향을 크게 받습니다."
        )
        return extra + _report_table(display) + chart + note

    _render_report_ui(
        f"valuation_{profile.code}",
        f"{profile.name} ({profile.code}) 밸류에이션 리포트",
        f"{profile.market} · 현재가 {fmt_price(profile.price)}",
        [
            {"key": "dcf", "label": "DCF (FCFF)", "builder": _report_dcf},
            {"key": "rim", "label": "RIM", "builder": _report_rim},
            {"key": "ev", "label": "EV/EBITDA", "builder": _report_ev},
            {"key": "scenario", "label": "시나리오", "builder": _report_scenarios},
            {"key": "summary", "label": "종합 비교", "builder": _report_summary},
        ],
    )

    st.divider()
    st.caption(
        "본 도구는 교육·참고용이며 투자 권유가 아닙니다. "
        "데이터 오류와 가정에 따라 결과가 크게 달라질 수 있습니다."
    )


# ---------------------------------------------------------------------------
# Methodology
# ---------------------------------------------------------------------------
def render_methodology() -> None:
    _set_currency("KRW")
    st.title("🧮 계산기준")
    st.caption("밸류에이션 계산식, 입력 항목의 의미, 데이터 출처를 정리했습니다.")

    st.markdown(
        """
        이 도구는 **확정 실적과** **컨센서스(네이버·FnGuide·Yahoo)** 를 결합해 적정주가를 계산합니다.
        컨센서스가 있으면 당해년도(예: 2026E) 매출·영업이익·순이익을 기준값으로 사용하고,
        다음 연도 컨센서스가 있으면 그 값도 연도별로 반영합니다. 컨센서스가 끝난 이후 해는
        성장률·마진·ROE를 정상 수준으로 감속합니다. DCF는 당해년도를 첫 예측연도로 포함하며,
        **컨센서스 모드·기본 모드·매뉴얼 모드** 중에서 선택할 수 있습니다.
        """
    )

    tabs = st.tabs(
        [
            "데이터 출처",
            "DCF (FCFF)",
            "정상화 마진",
            "성장주 밸류에이션",
            "WACC 기준",
            "영구성장률 기준",
            "RIM",
            "EV/EBITDA",
            "버핏 지수",
            "PEGR",
            "N/M·대체 지표",
            "공통 지표",
            "가정과 한계",
        ]
    )

    # ------------------------------------------------------------------
    # Data sources
    # ------------------------------------------------------------------
    with tabs[0]:
        st.subheader("데이터 출처와 사용 항목")
        st.markdown(
            """
| 구분 | 출처 | 사용하는 데이터 |
| --- | --- | --- |
| 종목·시세 | **FinanceDataReader** (KRX) | 종목코드·종목명·시장, 현재가, 시가총액, 상장주식수 |
| 주가 | **FinanceDataReader** | 일별 시가·고가·저가·종가·거래량 (최근 5년) |
| 투자지표 | **네이버 금융 모바일 API** | PER, PBR, EPS, BPS, DPS, 배당수익률, 52주 최고·최저 |
| 실적·컨센서스 | **네이버 금융 모바일 API** | 연간·분기 매출·영업이익·순이익, EPS·BPS·DPS, 당해년도 컨센서스 |
| 다년도 컨센서스 | **FnGuide 위즈리포트** (네이버 증권 컨센서스 탭) | 2026E–2028E 매출·영업이익·순이익·EPS·BPS (한국) |
| 다년도 컨센서스 (미국) | **Yahoo Finance earningsTrend** | `0y`·`+1y` 매출·EPS 추정치 |
| 동일 업종 PER | **네이버 금융 + Yahoo Finance** | 같은 업종 피어의 PER 중앙값 (한국·미국) |
| 상세 재무제표 | **Yahoo Finance Fundamentals Timeseries** | 손익계산서, 재무상태표, 현금흐름표, TTM EPS |
| 미국 종목 목록 | **Wikipedia S&P500 + 네이버 금융(미국)** | S&P500·NASDAQ·NYSE 티커, 회사명, 업종, 시가총액 |
| 미국 시세·지표 | **Yahoo quoteSummary + 네이버 금융(미국)** | 현재가, 시가총액, 발행주식수, EPS/BPS, 52주 최고·최저 (Yahoo 실패 시 네이버 폴백) |
| 시장 GDP | **World Bank API** | 버핏 지수 계산용 명목 GDP (현지 통화, 연간) |
"""
        )
        st.caption(
            "모든 화면 값은 조회 시점의 API 응답을 사용하며, 데이터 제공처 사정에 따라 지연·누락될 수 있습니다."
        )

        st.markdown("**호출 경로**")
        st.code(
            """FinanceDataReader
  fdr.StockListing("KRX")                 # 종목 목록·현재가·시가총액·상장주식수
  fdr.DataReader(code, start)             # 일별 주가

네이버 금융 모바일 API
  GET https://m.stock.naver.com/api/stock/{code}/basic
  GET https://m.stock.naver.com/api/stock/{code}/integration
  GET https://m.stock.naver.com/api/stock/{code}/finance/annual
  GET https://m.stock.naver.com/api/stock/{code}/finance/quarter

FnGuide 위즈리포트 (네이버 증권 컨센서스 탭)
  GET https://navercomp.wisereport.co.kr/v3/company/ajax/c1050001_data.aspx
      ?flag=2&cmp_cd={code}&finGubun=MAIN&frq=0&sDT={YYYYMMDD}&chartType=svg

Yahoo Finance
  GET https://query1.finance.yahoo.com/v10/finance/quoteSummary/{symbol}
      ?modules=price,summaryDetail,defaultKeyStatistics,financialData,earningsTrend
      &crumb={crumb}                     # 쿠키 + crumb 인증
  GET https://query1.finance.yahoo.com/v7/finance/quote?symbols={peers}
  GET https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/{symbol}
      ?symbol={symbol}&type=annualTotalRevenue,annualOperatingIncome,...
      &period1=...&period2=...
  symbol: KOSPI=005930.KS, KOSDAQ=247540.KQ

네이버 금융 (미국 목록·시세 폴백)
  GET https://api.stock.naver.com/stock/exchange/{NASDAQ|NYSE}/marketValue
  GET https://api.stock.naver.com/stock/{reutersCode}/basic

World Bank (버핏 지수용 GDP)
  GET https://api.worldbank.org/v2/country/{KOR|USA}/indicator/NY.GDP.MKTP.CN""",
            language="text",
        )

        st.markdown(
            """
**단위와 변환**
- Yahoo Finance 재무제표: **원(KRW)** 단위
- 네이버 금융 요약: 매출·영업이익·순이익은 **억원**, EPS·BPS·DPS는 **원**, 비율은 **%**
- 화면 표시: 금액은 `억원` 또는 `조원`, 주가는 `원`, 비율은 `%`
- 미국 주식: **USD**, 화면 금액은 `$` 및 `백만 달러`, 주가는 `$`로 표시합니다.
- PER/PBR은 EPS·BPS와 현재가로 재계산합니다. (한국: 네이버, 미국: Yahoo → 실패 시 네이버)
- 동일 업종 PER은 네이버 `industryCompareInfo`(한국) 또는 미국 종목 업종 분류에서
  같은 업종 피어 최대 6개의 PER 중앙값으로 계산합니다.

**다년도 컨센서스**
- 한국은 당해년도 **네이버 컨센서스**, 2027E–2028E는 **FnGuide 위즈리포트**의
  매출·영업이익·순이익·EPS를 연도 기준으로 병합합니다. FnGuide가 없으면 Yahoo 추정치를 씁니다.
- 미국은 Yahoo `earningsTrend`의 `0y`(당해년도)·`+1y`(차년도) 매출·EPS 추정치를 사용합니다.
- 컨센서스 모드는 컨센서스가 있는 연도는 해당 값을, 이후 연도는 정상화 가정을 사용합니다.

**PER/PBR 추이**
- 일별 주가 ÷ 보고된 EPS(TTM)·BPS로 계산합니다.
- 연간 실적은 회계연도 종료 후 **90일**, 분기 실적은 **45일** 뒤에 반영합니다(국내 공시 시차 가정).
- 최근 구간은 Yahoo TTM EPS를 사용하고, Yahoo에 EPS가 없으면 네이버 월드스탁 분기 EPS(미국)나 최근 4개 분기 순이익(국내)으로 계산합니다.

**미국 주식**
- 사이드바에서 시장을 **미국**으로 선택하고 티커·회사명으로 검색합니다.
- 종목 목록은 **Wikipedia S&P500**과 **네이버 금융(미국)** 의 NASDAQ·NYSE 목록을 합칩니다.
- 시세·재무제표·PER/EPS는 Yahoo Finance에서 가져오며, `quoteSummary`가 차단되면
  네이버 `basic`의 시가총액·주식수·EPS·BPS·PER/PBR로 보완합니다.
- Yahoo 재무 시계열에 EPS·주식수가 없으면 네이버 월드스탁의 연간·분기 EPS, BPS,
  발행주식수로 보완하고, 최근 4개 분기 합으로 TTM EPS를 계산합니다.
- 컨센서스는 Yahoo의 **매출·EPS 추정치**를 사용하며, 영업이익은 최근 영업이익률로 추정합니다.
- 화면 금액은 **USD·백만 달러** 기준이며, DCF/RIM/EV에 컨센서스와 매뉴얼 입력을 함께 사용할 수 있습니다.
"""
        )

        with st.expander("데이터 연결 진단 (클라우드)"):
            st.caption(
                "NVIDIA(NVDA) 기준으로 각 데이터 소스의 응답을 확인합니다. "
                "Streamlit Cloud에서만 이력이 비어 있을 때 실행해 보세요."
            )
            if st.button("연결 테스트 실행", key="diagnose_nvda"):
                with st.spinner("데이터 소스를 확인하는 중입니다..."):
                    prices = ds.fetch_prices("NVDA")
                    chart = ds._fetch_yahoo_chart("NVDA")
                    annual, quarterly = ds.fetch_yahoo_fundamentals("NVDA")
                    naver = ds.fetch_naver_us_metrics("NVDA", "NVDA.O")
                    bundle = ds.build_bundle(
                        "NVDA",
                        "NVIDIA",
                        "US",
                        0.0,
                        0.0,
                        0.0,
                        peers=(),
                        industry="",
                        reuters_code="NVDA.O",
                    )
                    history = ds.build_valuation_history(bundle, 5)
                per_rows = (
                    int(history["PER"].notna().sum())
                    if not history.empty and "PER" in history.columns
                    else 0
                )

                def nonnull(frame, columns):
                    for name in columns:
                        if frame is not None and name in frame.columns:
                            series = pd.to_numeric(frame[name], errors="coerce")
                            return int(series.notna().sum())
                    return 0

                annual_eps_rows = nonnull(bundle.annual, ("BasicEPS", "DilutedEPS"))
                annual_equity_rows = nonnull(
                    bundle.annual, ("StockholdersEquity",)
                )
                annual_share_rows = nonnull(
                    bundle.annual, ("BasicAverageShares", "DilutedAverageShares")
                )
                annual_income_rows = nonnull(bundle.annual, ("NetIncome",))
                annual_revenue_rows = nonnull(bundle.annual, ("TotalRevenue",))
                quarterly_share_rows = nonnull(
                    bundle.quarterly, ("BasicAverageShares", "DilutedAverageShares")
                )
                price_tz = (
                    str(bundle.prices.index.tz)
                    if bundle.prices is not None
                    and not bundle.prices.empty
                    and bundle.prices.index.tz is not None
                    else (
                        "없음 (일 단위 종가)"
                        if bundle.prices is not None and not bundle.prices.empty
                        else "-"
                    )
                )
                profile_shares = bundle.profile.shares

                def shares_label(rows: int) -> str:
                    if rows:
                        return f"{rows}행"
                    if pd.notna(profile_shares) and profile_shares > 0:
                        return "대체 (현재 주식수)"
                    return "0행"
                diagnostic = pd.DataFrame(
                    [
                        {
                            "소스": "FinanceDataReader 주가",
                            "상태": f"{len(prices)}행" if not prices.empty else "실패",
                        },
                        {
                            "소스": "Yahoo Chart 폴백",
                            "상태": f"{len(chart)}행" if not chart.empty else "실패",
                        },
                        {
                            "소스": "Yahoo 연간 재무",
                            "상태": f"{len(annual)}행" if not annual.empty else "실패",
                        },
                        {
                            "소스": "Yahoo 분기 재무",
                            "상태": f"{len(quarterly)}행" if not quarterly.empty else "실패",
                        },
                        {
                            "소스": "네이버 미국 지표",
                            "상태": (
                                f"현재가 {naver.get('price')}"
                                if naver
                                else "실패"
                            ),
                        },
                        {
                            "소스": "번들 주가",
                            "상태": (
                                f"{len(bundle.prices)}행"
                                if bundle.prices is not None and not bundle.prices.empty
                                else "실패"
                            ),
                        },
                        {
                            "소스": "번들 연간 재무",
                            "상태": (
                                f"{len(bundle.annual)}행"
                                if bundle.annual is not None and not bundle.annual.empty
                                else "실패"
                            ),
                        },
                        {
                            "소스": "연간 EPS 유효",
                            "상태": f"{annual_eps_rows}행",
                        },
                        {
                            "소스": "연간 자본 유효",
                            "상태": f"{annual_equity_rows}행",
                        },
                        {
                            "소스": "연간 주식수 유효",
                            "상태": shares_label(annual_share_rows),
                        },
                        {
                            "소스": "연간 순이익 유효",
                            "상태": f"{annual_income_rows}행",
                        },
                        {
                            "소스": "연간 매출 유효",
                            "상태": f"{annual_revenue_rows}행",
                        },
                        {
                            "소스": "분기 주식수 유효",
                            "상태": shares_label(quarterly_share_rows),
                        },
                        {
                            "소스": "Trailing EPS",
                            "상태": f"{len(bundle.trailing_eps)}행",
                        },
                        {
                            "소스": "주가 시간대",
                            "상태": price_tz,
                        },
                        {
                            "소스": "PER/PBR 이력",
                            "상태": f"{len(history)}행" if not history.empty else "실패",
                        },
                        {
                            "소스": "PER 유효 행",
                            "상태": f"{per_rows}행",
                        },
                    ]
                )
                st.dataframe(diagnostic, hide_index=True, width="stretch")
                st.caption(
                    "EPS·주식수는 Yahoo 응답에서 빠지면 네이버 월드스탁(미국)과 "
                    "최근 4개 분기 순이익·현재 주식수(국내)로 보완합니다. "
                    "주가는 일 단위 종가여서 시간대가 없습니다."
                )

            if st.button("캐시 초기화 후 다시 조회", key="clear_bundle_cache"):
                st.cache_data.clear()
                st.rerun()

        st.markdown("**바로가기**")
        link_columns = st.columns(3)
        with link_columns[0]:
            st.link_button(
                "FinanceDataReader",
                "https://github.com/FinanceData/FinanceDataReader",
                width="stretch",
            )
        with link_columns[1]:
            st.link_button(
                "네이버 금융",
                "https://finance.naver.com/item/main.naver?code=005930",
                width="stretch",
            )
        with link_columns[2]:
            st.link_button(
                "Yahoo Finance",
                "https://finance.yahoo.com/quote/005930.KS",
                width="stretch",
            )

    # ------------------------------------------------------------------
    # DCF
    # ------------------------------------------------------------------
    with tabs[1]:
        st.subheader("DCF (FCFF) — 기업가치 평가")
        st.markdown(
            "기업이 창출하는 **잉여현금흐름(FCFF)** 을 WACC로 할인해 기업가치를 구합니다."
        )

        st.markdown("**1) FCFF**")
        st.latex(
            r"\text{FCFF}_t = \text{EBIT}_t(1-\tau) + D_t - \text{CapEx}_t - \Delta\text{NWC}_t"
        )
        st.markdown(
            "- `EBIT`: 영업이익, `τ`: 유효법인세율, `D`: 감가상각비, "
            "`CapEx`: 설비투자, `ΔNWC`: 순운전자본 증가"
        )

        st.markdown("**2) 매출·마진 경로**")
        st.latex(r"\text{Revenue}_{2026} = \text{Revenue}^{cons}_{2026}\quad(\text{첫 예측연도})")
        st.latex(r"g_t = g_{norm} + (g - g_{norm})\frac{t-2}{N-2}\quad(t=2,\ldots,N)")
        st.latex(r"\text{Margin}_t = m_{cons} + (m_{norm} - m_{cons})\frac{t-1}{N-1}")
        st.markdown(
            """
            - `t=1`은 첫 예측연도(예: 2026E), `N`은 예측 기간입니다.
            - 당해년도(2026E)는 **첫 예측연도로 포함**되어 할인됩니다.
            - 첫 예측연도 매출·영업이익은 **네이버·Yahoo 컨센서스**를 사용하며, 없으면 최근 확정 실적을 씁니다.
            - **컨센서스 모드**는 연도별 컨센서스가 있는 해(예: 2026E·2027E·2028E)는 해당
              매출·영업이익을 그대로 사용하고, 컨센서스가 끝난 이후 해는 **마지막 컨센서스
              마진에서 정상화 마진으로** 감속합니다. 한국 2027E 이후는 **FnGuide**,
              미국은 **Yahoo** 추정치를 씁니다.
            - **기본 모드**는 2027E부터 성장률을 `g_norm`에서 영구성장률 `g`까지, 마진을
              컨센서스 마진에서 정상화 마진까지 선형으로 감속합니다.
            - **매뉴얼 모드**는 2026E는 컨센서스로 두고, 2027E부터 매출액·영업이익·
              감가상각비·설비투자·순운전자본을 직접 입력합니다. 이때 성장률·마진 경로는 사용하지 않습니다.
            - **정상화 영업이익률**의 기본값은 최근 3년 평균 영업이익률이며, 주식 유형별
              설정 가이드는 **'정상화 마진' 탭**에 정리했습니다.
            """
        )

        st.markdown("**3) 기업가치·적정주가**")
        st.latex(
            r"\text{EV} = \sum_{t=1}^{N}\frac{\text{FCFF}_t}{(1+\text{WACC})^t} + \frac{\text{FCFF}_N(1+g)}{(\text{WACC}-g)(1+\text{WACC})^N}"
        )
        st.latex(r"P = \frac{\text{EV} - \text{Net Debt}}{\text{Shares}}")
        st.markdown(
            "- `NOPAT` = 영업이익 × (1 − τ): 세후 영업이익\n"
            "- `할인계수` = 1 ÷ (1 + WACC)^t: t년 뒤 현금의 현재가치 환산계수\n"
            "- `현재가치` = FCFF × 할인계수: 합계가 PV(FCFF), 여기에 PV(계속가치)를 더해 EV를 구합니다."
        )

        st.markdown("**4) 순운전자본(NWC)**")
        st.latex(r"\text{NWC} = \text{유동자산} - \text{유동부채}")
        st.markdown(
            """
- **유동자산**: 현금, 매출채권, 재고자산 등 1년 내 현금화 가능한 자산
- **유동부채**: 외상매입금, 단기차입금 등 1년 내 상환해야 하는 부채
- DCF에서는 **ΔNWC = NWC_t − NWC_{t−1}**를 FCFF에서 차감합니다.
"""
        )
        st.markdown(
            """
| 구분 | 의미 | 해석 |
| --- | --- | --- |
| 양수 | 유동자산 > 유동부채 | 단기 지급 능력이 양호하고 성장의 기초 체력이 튼튼함 |
| 음수 | 유동부채 > 유동자산 | 단기 유동성 위험이 있을 수 있음. 대형 유통업체처럼 현금 회전이 매우 빠르면 전략적으로 음수를 유지하기도 함 |
"""
        )
        st.warning(
            "순운전자본이 무조건 높다고 좋은 것은 아닙니다. 지나치게 높으면 재고자산이나 "
            "회수되지 않는 매출채권에 자금이 묶여 자산 운영 효율성이 떨어지고 있다는 신호일 수 있습니다."
        )
        st.markdown(
            "- **매뉴얼 모드**에서는 2027E 이후 NWC를 직접 입력할 수 있습니다. 음수도 가능하며, "
            "전년 대비 증가분이 FCFF에서 차감됩니다.\n"
            "- 첫 예측연도(2026E)의 NWC는 `순운전자본 / 매출` 비율로 계산합니다."
        )

        st.markdown("**입력 항목**")
        st.markdown(
            """
| 입력 | 의미 | 기본값 산정 |
| --- | --- | --- |
| 기초 매출액 | 최근 확정 연간 매출 | Yahoo 연간 매출 (없으면 네이버) |
| 2026E 매출액 | 첫 예측연도 매출 | 컨센서스 (한국: 네이버, 미국: Yahoo) |
| 2026E 영업이익률 | 첫 예측연도 마진 | 컨센서스 영업이익 ÷ 매출 (미국은 최근 마진) |
| 정상화 영업이익률 | 예측기간 말에 수렴할 마진 (기본 모드) | 최근 3년 평균 영업이익률 (유형별 가이드: '정상화 마진' 탭) |
| 매뉴얼 입력 | 2027E 이후 연도별 매출액·영업이익·감가상각비·설비투자·순운전자본 | 매뉴얼 모드에서 직접 입력 |
| 유효법인세율 | 법인세 부담 | 최근 3년 평균, 10–40% 밖이면 22% |
| 감가상각비 / 매출 | D&A 비율 (기본 모드·첫 예측연도) | 최근 연간 D&A ÷ 매출 |
| 설비투자 / 매출 | CapEx 비율 (기본 모드·첫 예측연도) | 최근 연간 CapEx ÷ 매출 |
| 순운전자본 / 매출 | (유동자산−유동부채) ÷ 매출 | 최근 3년 평균, 첫 예측연도 NWC |
| 순차입금 | 이자부부채 − 현금성자산 | 최근 분기 재무상태표 |
| 발행주식수 | 상장주식수 | FinanceDataReader |
| 2027년 이후 성장률 | 정상화 성장률 | FY2021–FY2025 매출 CAGR |
| 예측 기간 | 명시적 예측 연수 | 5년 |
| WACC | 가중평균자본비용 | 아래 공식 |
| 영구성장률 | 계속가치 성장률 | 2% |
"""
        )
        st.latex(
            r"\text{WACC} = \frac{E}{E+D}K_e + \frac{D}{E+D}K_d(1-\tau)"
        )
        st.markdown(
            "- `Ke`: KOSPI 9.0%, KOSDAQ 11.0% (시장 구분별 기본값)\n"
            "- `Kd`: 세전 4.5% 가정, `E`: 시가총액, `D`: 이자부부채"
        )

    # ------------------------------------------------------------------
    # Normalized operating margin
    # ------------------------------------------------------------------
    with tabs[2]:
        st.subheader("정상화 영업이익률 — Normalized Operating Margin")
        st.markdown(
            "정상화 영업이익률은 **예측기간이 끝난 뒤 기업이 장기적으로 유지한다고 보는 "
            "영업이익률**입니다. DCF에서 마지막 연도의 마진이 어디에 수렴하는지를 결정하며, "
            "계속가치를 통해 적정주가에 큰 영향을 줍니다."
        )

        st.markdown("**1) 이 앱의 기본값 결정 방식**")
        st.latex(
            r"m_{norm} = \frac{1}{3}\sum_{t=1}^{3}\frac{EBIT_t}{Revenue_t}"
        )
        st.markdown(
            """
- Yahoo Finance 연간 재무제표의 **최근 3개 회계연도** 영업이익률을 각각 계산해 **산술평균**합니다.
- 3개 연도가 없으면 있는 연도만 평균하고, Yahoo 데이터가 전혀 없으면 네이버 최근
  확정 실적의 1개년 마진을 사용합니다.
- **업종 평균·경기 조정은 하지 않습니다.** 3년 평균도 3년 모두 저점·정점이면 왜곡될 수 있어,
  DCF 화면에서 직접 수정할 수 있습니다.
- DCF 화면의 `정상화 영업이익률 (%)` 입력란 기본값입니다.
"""
        )
        st.caption(
            "예: 삼성전자 2023년 2.54% · 2024년 10.88% · 2025년 13.07% → 3년 평균 8.83%"
        )

        st.markdown("**2) DCF에서의 역할**")
        st.latex(
            r"m_t = m_{\text{2026E}} + (m_{norm} - m_{\text{2026E}})\frac{t-1}{N-1}"
        )
        st.caption("기본 모드의 마진 경로입니다. t=1은 2026E, N은 예측 기간입니다.")
        st.latex(
            r"m_t = m_K + (m_{norm} - m_K)\frac{t-K}{N-K}\quad(t>K)"
        )
        st.caption(
            "컨센서스 모드의 감속 경로입니다. K는 마지막 컨센서스 연도입니다."
        )
        st.markdown(
            """
- **기본 모드**: 2026E 컨센서스 마진에서 정상화 마진까지 예측기간(5년) 동안 선형으로 감속합니다.
- **컨센서스 모드**: 컨센서스가 있는 연도는 FnGuide·Yahoo의 실제 영업이익을 사용하고,
  **마지막 컨센서스 연도 마진**에서 정상화 마진까지 남은 기간 동안 선형으로 감속합니다.
- 정상화 마진을 낮게 잡으면 미래 FCFF와 적정주가가 낮아지고, 높게 잡으면 반대입니다.
"""
        )
        st.warning(
            "3년 평균을 기본값으로 사용하지만, 3년 모두 업황 저점이거나 정점이면 왜곡될 수 있습니다. "
            "삼성전자는 2023–2025년 평균이 8.83%이고 2026E 컨센서스는 53.2%입니다. "
            "경기민감주는 5년 평균이나 mid-cycle 마진을 함께 검토하세요."
        )
        st.info(
            "컨센서스 모드는 마지막 컨센서스 마진에서 정상화 마진으로 감속하므로, "
            "삼성전자 예시는 2028E 59.1% → 2029E 34.0% → 2030E 8.8%처럼 이어집니다. "
            "그래도 단차가 크면 **매뉴얼 모드**로 연도별 매출·영업이익을 직접 입력하는 편이 안전합니다."
        )

        st.markdown("**3) 주식 유형별 가이드**")
        st.markdown(
            """
| 유형 | 특징 | 정상화 마진 설정 가이드 | 주의점 |
| --- | --- | --- | --- |
| **대형 우량주** | 성숙·안정적 시장 지위, 긴 실적 이력 | 최근 3–5년 평균 또는 중앙값. 최근값과 비슷하면 최근값 사용 | 일회성 이익·비용을 제거하고, 브랜드·규모의 경제가 유지되는지 확인 |
| **저성장주** | 유틸리티·통신·필수소비재, 수요 정체 | 최근 3–5년 중앙값을 그대로 사용. 마진 확장 가정은 보수적으로 | 규제, 원가 전가 능력, 배당 지속성 확인 |
| **고성장주** | 소프트웨어·플랫폼·바이오, 초기 적자 가능 | 성숙기 업종 마진의 70–100%로 5–10년 내 수렴. 적자라면 피어 중앙값 참고 | 현재 마진의 영구 유지나 급격한 마진 확장을 가정하지 말 것 |
| **회생주** | 적자·구조조정·턴어라운드 진행 | 위기 전 3년 평균의 50–80% 또는 피어 중앙값의 70–90% | 회복 시점과 실행 리스크를 보수적으로 반영. 낮은 마진에서 시작 |
| **자산주** | 지주회사·부동산·리츠·자원 보유 | 임대·운영 마진은 최근 3년 평균. 영업외 자산가치는 별도 평가 | DCF보다 NAV·PBR·배당 모델을 보조로 사용. 영업이익률만으로 판단하지 말 것 |
| **경기민감주** | 반도체·화학·철강·해운·자동차 | 최근 3–5년 **mid-cycle 평균**(최고·최저 연도 제외) 또는 업종 장기 평균 | 정점·저점 1개년을 그대로 쓰지 말 것. 재고·가동률·CAPEX 사이클 확인 |
| **금융주** | 은행·보험·증권·카드 | EBIT·EBITDA 개념이 맞지 않아 DCF/EV 대신 **RIM·PBR** 사용 | ROE·ROA·자본비율·대손비용이 핵심. 정상화 마진은 참고하지 않음 |
"""
        )
        st.caption(
            "대형주라도 반도체·화학처럼 경기민감 업종이면 '경기민감주' 기준을 우선 적용합니다. "
            "위 가이드는 실무 휴리스틱이며, 같은 유형이라도 기업·산업·시점에 따라 달라집니다."
        )

        st.markdown("**4) 실무 적용 순서**")
        st.markdown(
            """
1. 최근 3–5년 영업이익률을 확인하고, 일회성 요인(구조조정·소송·자산매각)을 제거합니다.
2. 기업 유형을 판별해 위 표에서 출발점을 정합니다.
3. 앱의 기본값(최근 3년 평균)과 비교해 ±2–5%p 범위에서 조정합니다.
4. DCF 화면의 `정상화 영업이익률 (%)`에 직접 입력합니다.
5. 값을 2–3%p 바꿔 적정주가 변화를 확인하고, WACC·영구성장률 민감도와 함께 검토합니다.
"""
        )
        st.info(
            "정상화 마진은 계속가치에 직접 영향을 주므로, 확신이 낮을수록 보수적인(낮은) 마진을 "
            "적용하고 시나리오별 범위로 결과를 해석하세요."
        )

    # ------------------------------------------------------------------
    # Growth stock valuation
    # ------------------------------------------------------------------
    with tabs[3]:
        st.subheader("성장주 밸류에이션 — Growth Stock Valuation")
        st.markdown(
            "성장주 밸류에이션의 핵심은 **성장률이 얼마인가**가 아니라, "
            "**그 성장이 ROIC > WACC로 얼마나 오래 지속되는가**입니다. "
            "성장은 그 자체로 가치를 만들지 않으며, 성장을 위해 투자한 자본이 "
            "자본비용보다 많은 수익을 내야 가치가 커집니다."
        )

        st.markdown("**1) 성장이 가치를 만드는 조건**")
        st.latex(
            r"Value = \frac{NOPAT_1 \times (1 - g/ROIC)}{WACC - g}"
        )
        st.markdown(
            """
- `g`: 성장률
- `ROIC`: 투하자본이익률
- `g / ROIC`: 성장을 위해 재투자해야 하는 비율

| 상황 | 성장의 효과 |
| --- | --- |
| ROIC > WACC | 성장할수록 가치가 커짐 |
| ROIC = WACC | 성장해도 가치가 그대로 |
| ROIC < WACC | 성장할수록 가치가 훼손됨 |

따라서 매출이 빨리 크는 회사보다 **높은 ROIC를 오래 유지할 수 있는 회사**가
성장주 투자에서 중요합니다.
"""
        )

        st.markdown("**2) 성장주 유형별 적합한 모델**")
        st.markdown(
            """
| 유형 | 특징 | 추천 모델 | 주의점 |
| --- | --- | --- | --- |
| 초기 하이퍼성장 (SaaS·플랫폼·바이오) | 적자, FCF 마이너스, 매출 성장 중심 | 시나리오 DCF, EV/Sales | EV/EBITDA·PER은 의미 없을 수 있음 |
| 이익 전환 성장주 | 매출 성장 + 마진 확대 | DCF + forward EV/EBITDA | 마진 확대 경로가 핵심 |
| 안정 성장 대형주 | 높은 ROIC, 현금흐름 양호 | DCF, RIM, PER | 성숙기 마진·영구성장률 |
| 경기민감 성장주 (반도체·2차전지) | 업황 사이클과 성장이 혼재 | 정상화 DCF, 3년 평균 EV/EBITDA | 정점 이익을 그대로 쓰면 왜곡 |
| 금융·자산형 성장주 | 장부가치·ROE 중요 | RIM, PBR | 자기자본 음수 여부 확인 |

이 앱은 **DCF·RIM·EV/EBITDA**를 지원합니다. EV/Sales나 DDM은 없으므로,
초기 적자 성장주는 DCF 시나리오와 외부 EV/Sales를 병행하는 것이 좋습니다.
"""
        )

        st.markdown("**3) DCF로 성장주를 평가하는 방법**")
        st.markdown(
            """
**① 매출 성장 경로**
- TAM(전체 시장), 침투율, 고객 수, ARPU, 점유율로 하향식·상향식 추정을 합니다.
- 과거 성장률을 영구 연장하지 않습니다. 경쟁 심화·시장 성숙으로 성장률이 감속하는 경로를 넣습니다.
- 앱에서는 `2027년 이후 성장률`과 예측 기간을 조정해 감속 경로를 만듭니다.

**② 마진**
- 현재 마진이 투자 때문에 낮은지, 구조적으로 낮은지 구분합니다.
- 성장기에는 영업레버리지로 마진이 확대될 수 있지만, 경쟁·인건비·마케팅 비용으로 상쇄될 수 있습니다.
- 앱의 `정상화 영업이익률`은 기본적으로 최근 3년 평균입니다. 성장주의 현재 마진이 투자 단계라면
  **성숙기 마진을 직접 입력**해야 합니다.

**③ 재투자**
- 성장은 공짜가 아닙니다. 설비투자(CapEx), 순운전자본(NWC), R&D·마케팅·인수합병,
  주식보상비용(SBC)과 희석효과가 함께 증가해야 합니다.
- 앱의 **매뉴얼 모드**에서 매출액·영업이익·감가상각비·설비투자·순운전자본을 직접 입력하면,
  "매출만 성장하고 투자는 늘지 않는" 오류를 줄일 수 있습니다.

**④ 계속가치**
- 영구성장률은 장기 명목 GDP 성장률(대략 2–3%)을 넘지 않게 둡니다.
- 계속가치 비중이 70–80%를 넘으면 사실상 마지막 연도 가정이 기업가치의 대부분을 결정합니다.
- 앱의 `계속가치 비중`과 민감도 표를 반드시 확인하세요.

**⑤ WACC**
- 성장주는 불확실성이 크므로 WACC를 높게 잡습니다. 작은 기업·적자 기업·테마주는 10–15% 이상도 검토합니다.
- WACC를 낮게 잡으면 성장 프리미엄이 과대 반영됩니다.

**⑥ 시나리오와 역DCF**
- **Bear/Base/Bull** 세 가지로 성장률·마진·WACC를 바꿔 각각 계산합니다.
- **역DCF**로 현재 주가가 이미 어떤 성장률·마진을 반영하고 있는지 확인합니다.
  "이 가격이면 10년간 25% 성장을 가정해야 하는데, 그게 가능한가?"를 묻는 방식입니다.
"""
        )

        st.markdown("**4) RIM·EV/EBITDA·PER 보조지표**")
        st.markdown(
            """
**RIM**
- 성장주는 ROE가 높아도 장부가치가 작으면 RIM 가치가 왜곡될 수 있습니다.
- 초기 ROE는 **기초자본 기준**과 **평균자본 기준** 중 선택해 비교하세요.
- 높은 ROE가 영구히 지속된다고 가정하지 말고, 영구 ROE를 성숙 수준으로 낮춰야 합니다.
- 자기자본이 음수인 기업(AbbVie 등)은 RIM을 계산할 수 없습니다.

**EV/EBITDA**
- 이익이 양수인 성장주에 유용합니다.
- 현재 EBITDA가 투자·SBC로 눌려 있으면 **정상화 EBITDA** 또는 forward EBITDA를 사용합니다.
- 목표 배수는 성장률·마진·위험을 반영해 조정합니다. 단순히 동종 업종 평균을 쓰면 안 됩니다.

**PER·PEG**
- PEGR(=PEG) = PER ÷ EPS 성장률은 간편하지만 **위험·마진·ROIC·성장 지속기간**을 무시합니다.
- PEGR은 컨센서스가 있으면 Forward PER과 예상 성장률로 계산하고, 없으면 과거 CAGR을 사용합니다.
- 성장률이 둔화되는 기업에 높은 PEGR을 적용하면 과대평가됩니다.
- PER은 적자·일회성 이익에 취약하므로 DCF와 교차 검증합니다.
"""
        )

        st.markdown("**5) 이 앱에서 성장주를 평가하는 순서**")
        st.markdown(
            """
1. **대시보드·세부 재무 정보**에서 매출 성장률, 영업이익률, ROE, FCF, 부채비율을 확인합니다.
2. **DCF > 매뉴얼 모드**에서 향후 5년 매출·영업이익·D&A·CapEx·NWC를 직접 입력합니다.
3. `정상화 영업이익률`은 현재 마진이 아니라 **성숙기 마진**으로 조정합니다.
4. `2027년 이후 성장률`은 높게 시작하되, 예측 기간 안에 감속시키고 영구성장률은 2–3%로 둡니다.
5. WACC를 성장주 위험에 맞게 높이고, 민감도 표에서 WACC×g 범위를 확인합니다.
6. RIM은 ROE가 의미 있고 자기자본이 양수일 때만 보조로 사용합니다.
7. EV/EBITDA는 EBITDA가 양수이고 정상화된 경우에만 사용합니다.
8. Bear/Base/Bull 시나리오를 각각 계산하고, **계속가치 비중**과 **역DCF**로 시장 기대를 점검합니다.
"""
        )

        st.markdown("**6) 성장주 투자에서 자주 하는 실수**")
        st.markdown(
            """
- **성장률 영구 연장**: 경쟁과 시장 성숙을 무시합니다.
- **현재 마진을 성숙 마진으로 착각**: 투자 단계의 낮은 마진, 또는 일시적 고마진을 그대로 씁니다.
- **재투자 누락**: 매출은 늘리면서 CapEx·NWC를 늘리지 않습니다.
- **SBC·희석 무시**: 주식보상비용과 발행주식수 증가를 반영하지 않습니다.
- **TAM 환상**: 전체 시장이 커도 자사 점유율·단위경제성이 뒷받침되지 않으면 가치가 없습니다.
- **계속가치 과신**: 마지막 연도 가정이 전체 가치의 대부분을 차지합니다.
- **멀티플 단순 비교**: 성장률·마진·위험이 다른 기업을 같은 배수로 비교합니다.
"""
        )

        st.info(
            "성장주 밸류에이션은 성장률 × 지속기간 × 마진 × 재투자 효율(ROIC)의 함수입니다. "
            "성장이 ROIC > WACC를 유지하는지, 그 성장이 언제까지 지속되는지, "
            "현재 주가가 어떤 성장·마진을 이미 반영하고 있는지를 함께 확인하세요."
        )
        st.warning(
            "높은 성장률과 높은 마진을 동시에 영구히 가정하면 적정주가가 과대평가됩니다. "
            "Bear/Base/Bull 시나리오와 계속가치 비중을 반드시 확인하세요."
        )
        st.caption(
            "실제 계산은 `밸류에이션 > 시나리오` 탭에서 DCF·RIM·EV/EBITDA "
            "Bear/Base/Bull로 수행할 수 있습니다."
        )

    # ------------------------------------------------------------------
    # WACC reference
    # ------------------------------------------------------------------
    with tabs[4]:
        st.subheader("WACC 기준 — 할인율 참고 범위")
        st.markdown(
            "WACC는 DCF의 할인율로, 자기자본비용과 세후 타인자본비용을 "
            "자본구조 비중으로 가중평균한 값입니다. 아래 범위는 실무 참고치이며, "
            "실제 값은 기업의 베타·차입금리·자본구조에 따라 달라집니다."
        )

        st.markdown("**1) 기업 규모·성장 단계별 통상 범위**")
        st.markdown(
            """
| 구분 | 통상 WACC | 주요 특징 |
| --- | --- | --- |
| 안정적 상장 대기업 | 7–10% | 현금흐름이 예측 가능하고 신용등급이 높아 자본조달 비용이 낮습니다. |
| 비상장 중소·중견기업 | 10–13% | 유동성 위험과 규모 위험 프리미엄(Size Risk Premium)이 추가로 반영됩니다. |
| 초기 스타트업·벤처 | 15% 이상 | 미래 현금흐름의 불확실성과 사업 실패 리스크가 커 높은 요구수익률이 적용됩니다. |
"""
        )
        st.info(
            "본 도구의 기본 자기자본비용(Ke)은 KOSPI 9.0%, KOSDAQ 11.0%입니다. "
            "이는 각각 안정적 대기업과 중소·중견기업 범위에 대응하며, 실제 WACC는 "
            "여기에 타인자본 비중과 세후 차입비용을 가중해 계산됩니다."
        )

        st.markdown("**2) 주요 산업별 평균 범위 (국내 기준)**")
        st.markdown(
            """
| 산업군 | 통상 WACC 범위 | 주요 특징 |
| --- | --- | --- |
| 에너지 / 유틸리티 | 5–7% | 규제 산업으로 현금흐름 예측 가능성이 매우 높습니다. |
| 금융 서비스 | 5–8% | 규제 환경 및 안정적 수익 구조를 보유합니다. |
| 전통 제조업 | 6–9% | 설비 기반의 안정적인 현금흐름을 창출합니다. |
| IT / 기술 / 바이오 | 8–12% 이상 | 높은 성장 잠재력과 동시에 실적 변동성 및 불확실성이 큽니다. |
"""
        )
        st.caption(
            "위 구간은 국내 실무에서 자주 인용되는 참고 범위이며, "
            "개별 기업의 실제 WACC와는 차이가 있을 수 있습니다."
        )

        st.markdown("**3) 실무 산출 기준**")
        st.markdown("**(1) 자기자본비용 (Re)**")
        st.latex(r"R_e = R_f + \beta \times ERP")
        st.markdown(
            "- `Rf`: 국고채 10년물 금리(무위험수익률)\n"
            "- `β`: 동종업계 베타\n"
            "- `ERP`: 시장위험프리미엄(통상 5–7%)"
        )

        st.markdown("**(2) 세후 타인자본비용**")
        st.latex(r"R_d(1-T)")
        st.markdown(
            "- `Rd`: 기업의 실제 차입금리 또는 회사채 수익률\n"
            "- `T`: 법인세율(감세 효과 반영)"
        )

        st.markdown("**(3) 자본구조 비중**")
        st.markdown(
            "- 장부가치가 아닌 **자기자본의 시장가치(시가총액)와** **이자부부채** 비율을 가중치로 사용합니다.\n"
            "- `E`: 자기자본 시장가치, `D`: 이자부부채"
        )
        st.latex(
            r"\text{WACC} = \frac{E}{E+D}R_e + \frac{D}{E+D}R_d(1-T)"
        )

        st.markdown("**본 도구의 기본값**")
        st.markdown(
            """
| 항목 | 본 도구 | 비고 |
| --- | --- | --- |
| 자기자본비용 (Ke) | KOSPI 9.0%, KOSDAQ 11.0% | CAPM을 단순화한 시장별 기본값 |
| 세전 타인자본비용 (Kd) | 4.5% | 실제 차입금리로 조정 가능 |
| 자기자본 시장가치 (E) | 시가총액 | FinanceDataReader |
| 이자부부채 (D) | 최근 분기 이자부부채 | 재무상태표 |
| 법인세율 (T) | 최근 3년 유효세율 | 10–40% 밖이면 22% |
"""
        )
        st.caption(
            "본 도구는 Rf·β·ERP를 개별 입력받지 않고 시장 구분별 Ke 기본값을 사용합니다. "
            "개별 기업의 β·ERP를 반영하려면 DCF 탭에서 WACC를 직접 조정하세요."
        )
        st.warning(
            "WACC를 1%p 조정하면 DCF 적정주가가 크게 달라집니다. "
            "민감도 분석(WACC × 영구성장률)을 함께 확인하세요."
        )

    # ------------------------------------------------------------------
    # Terminal growth reference
    # ------------------------------------------------------------------
    with tabs[5]:
        st.subheader("영구성장률 기준 — Terminal Growth Rate")
        st.markdown(
            "영구성장률(g)은 예측 기간 이후 기업이 영구히 성장한다고 가정하는 비율입니다. "
            "DCF의 계속가치(Terminal Value)에 직접 반영되며, 평가 목적과 산업 특성에 따라 "
            "실무 기준이 달라집니다."
        )

        st.markdown("**1) 실무 통상 범위 비교**")
        st.markdown(
            """
| 구분 | 통상 범위 | 적용 근거 및 특징 |
| --- | --- | --- |
| 국내 회계법인·감사 목적 | 0–1% | 보수주의 관점에서 미래 불확실성과 가치 과대평가를 방지하기 위해 0% 또는 1%를 가장 보편적으로 사용합니다. |
| 글로벌 IB·M&A 자문 | 2–3% | 장기 기대 인플레이션(약 2%) 및 명목 GDP 성장률을 반영하며, 해외 평가 사례에서는 2–4%까지도 적용합니다. |
| 사양 산업·유한 수명 자산 | 0% 이하 | 구조적 쇠퇴기 산업이나 특정 기간 후 종료되는 프로젝트(인프라, 광산 등)는 0% 또는 마이너스 성장률을 적용합니다. |
"""
        )

        st.markdown("**2) 실무 설정의 3대 핵심 원칙**")
        st.markdown(
            """
| 원칙 | 설명 |
| --- | --- |
| 거시경제 성장률 상한선 | 어떤 기업도 국가 경제 전체보다 영원히 빠르게 성장할 수 없으므로, 장기 명목 GDP 성장률이나 물가상승률을 상한선으로 둡니다. |
| 할인율(WACC) 하회 필수 | 영구성장모형의 수학적 성립을 위해 반드시 `WACC > g`여야 합니다. 본 도구도 이를 위반하면 계산 오류를 표시합니다. |
| 민감도 검증 | 분모 `WACC − g`에 직접 영향을 주므로 g가 0.5%p만 변해도 잔존가치가 크게 움직입니다. 단일 수치를 확정한 뒤에도 ±0.5%p 구간의 민감도 분석을 병행하는 것이 표준입니다. |
"""
        )

        st.markdown("**3) 계속가치 계산식**")
        st.latex(
            r"\text{TV} = \frac{\text{FCFF}_n(1+g)}{\text{WACC}-g}"
        )
        st.latex(r"\text{PV(TV)} = \frac{\text{TV}}{(1+\text{WACC})^n}")
        st.markdown(
            "- `FCFF_n`: 예측 마지막 연도의 FCFF\n"
            "- `g`: 영구성장률, `WACC`: 가중평균자본비용\n"
            "- `g`가 `WACC`에 가까워질수록 계속가치와 적정주가가 급격히 커집니다."
        )

        st.markdown("**본 도구의 기본값**")
        st.markdown(
            """
| 항목 | 본 도구 | 비고 |
| --- | --- | --- |
| 영구성장률 (g) | 2.0% | 글로벌 IB·M&A 자문의 통상 범위에 해당 |
| DCF 검증 | `WACC > g` 필수 | 위반 시 계산 오류 안내 |
| 민감도 범위 | g ±1.0%p (0.5%p 간격) | WACC × g 민감도 표 |
"""
        )
        st.info(
            "국내 감사·세무 목적의 보수적 평가에서는 0–1%를, 글로벌 M&A·IB 자문에서는 2–3%를 "
            "참고하세요. 사양 산업은 0% 이하도 검토할 수 있습니다. "
            "기본값 2.0%는 글로벌 기준이며, DCF 탭에서 직접 조정할 수 있습니다."
        )
        st.warning(
            "영구성장률은 계속가치의 분모에 직접 영향을 줍니다. 0.5%p 변화만으로도 적정주가가 "
            "크게 달라질 수 있으므로 민감도 분석을 함께 확인하세요."
        )

    # ------------------------------------------------------------------
    # RIM
    # ------------------------------------------------------------------
    with tabs[6]:
        st.subheader("RIM — 잔여이익 모델")
        st.markdown(
            "자기자본의 **장부가치에** 미래 **잔여이익(RI)** 의 현재가치를 더합니다."
        )

        st.markdown("**1) 잔여이익과 장부가치**")
        st.latex(r"\text{RI}_t = \text{NI}_t - K_e\,B_{t-1}")
        st.latex(r"B_t = B_{t-1} + \text{NI}_t(1-\text{payout})")
        st.markdown(
            "- `B`: 자기자본 장부가치, `NI`: 당기순이익, `payout`: 배당성향\n"
            "- **평균자본 기준**을 선택하면 `RI_t = NI_t - K_e × (B_{t-1}+B_t)/2`로 계산합니다."
        )

        st.markdown("**2) 컨센서스 앵커**")
        st.latex(
            r"\text{ROE}_{2026} = \frac{\text{NI}^{cons}_{2026}}{B_{2025}}"
        )
        st.caption(
            "평균자본 기준을 선택하면 분모가 (B_2025 + B_2026) ÷ 2가 됩니다."
        )
        st.markdown(
            "- 기초 자기자본 `B_2025`는 **직전 회계연도 말** 자기자본입니다.\n"
            "- 초기 ROE 계산 기준은 RIM 화면에서 선택합니다. 기본은 **기초자본 기준**입니다.\n"
            "- 초기 ROE는 선택한 기준으로 계산하고, 영구 ROE까지 선형 감속합니다.\n"
            "- 배당성향은 컨센서스 DPS ÷ EPS를 사용합니다.\n"
            "- **컨센서스 모드**는 연도별 컨센서스 순이익·배당성향이 있는 해는 그 값을 사용하고,\n"
            "  이후 해는 **마지막 컨센서스 연도 ROE**에서 영구 ROE로 감속합니다.\n"
            "- **매뉴얼 모드**에서는 2026E ROE는 그대로 두고, 2027E부터 ROE를 직접 입력합니다."
        )
        st.latex(
            r"ROE_t = ROE_K + (ROE_{terminal} - ROE_K)\frac{t-K}{N-K}\quad(t>K)"
        )
        st.caption(
            "컨센서스 모드의 감속 경로입니다. K는 마지막 컨센서스 연도, N은 예측 기간입니다."
        )

        st.markdown("**ROE 정의와 데이터 제공처의 차이**")
        st.markdown(
            "- 초기 ROE 계산 기준은 두 가지이며, RIM 화면에서 선택할 수 있습니다.\n"
            "  - **기초자본 기준(기본)**: `순이익 ÷ 기초 자기자본(B_{t-1})`\n"
            "  - **평균자본 기준**: `순이익 ÷ (기초·기말 자기자본 평균)`\n"
            "- 네이버·FnGuide의 컨센서스 ROE는 **평균자본 기준**으로 계산됩니다.\n"
            "- SK하이닉스 2026E 예시: 순이익 254.9조, FY2025 자기자본 120.5조\n"
            "  - 기초자본 기준: 254.9 ÷ 120.5 = **211.5%**\n"
            "  - 평균자본 기준: 254.9 ÷ 약 236.8조 = **107.6%**\n"
            "  - 네이버 컨센서스 ROE: **100.59%** (기말자본 추정치 차이로 소폭 다름)\n"
            "- 기본값은 기초자본 기준이며, 평균자본 기준을 선택하면 잔여이익도 평균자본으로 계산합니다.\n"
            "- 컨센서스 모드에서는 컨센서스 종료 후 **마지막 컨센서스 연도 ROE**에서 영구 ROE로 감속합니다.\n"
            "- 기초자본 기준 SK하이닉스 예시: 2026E 211.5% → 2027E 107.3% → 2028E 60.1% → 2029E 36.0% → 2030E 12.0%\n"
            "- 기초 자기자본이 0 이하인 기업(예: AbbVie)은 RIM을 계산할 수 없습니다. DCF·EV/EBITDA를 사용하세요.\n"
            "- 초기 ROE 입력란은 1,000%까지 허용하지만, 비정상적으로 높은 값은 일회성 이익·자본 변동을 점검하세요."
        )

        st.markdown("**3) 자기자본가치·적정주가**")
        st.latex(
            r"\text{Equity} = B_0 + \sum_{t=1}^{N}\frac{\text{RI}_t}{(1+K_e)^t} + \frac{\text{TV}}{(1+K_e)^N}"
        )
        st.latex(r"\text{TV} = \frac{(\text{ROE}_N - K_e)B_N}{K_e - g}")
        st.latex(r"P = \frac{\text{Equity}}{\text{Shares}}")

        st.markdown("**입력 항목**")
        st.markdown(
            """
| 입력 | 의미 | 기본값 산정 |
| --- | --- | --- |
| 기초 자기자본 | 예측 시작 시점의 장부가치 | 직전 회계연도 말 (없으면 최근 분기) |
| 초기 ROE 기준 | 기초자본 또는 평균자본 선택 | 기초자본 기준 (현재) |
| 초기 ROE | 1년차(2026E) 자기자본이익률 | 선택 기준에 따라 컨센서스 순이익 ÷ 자기자본 |
| 매뉴얼 ROE | 2027E 이후 연도별 ROE | 매뉴얼 모드에서 직접 입력 |
| 영구 ROE | 예측기간 말·매뉴얼 이후 계속가치 ROE | 최근 ROE의 70%와 Ke+3% 중 작은 값, 최소 Ke |
| 배당성향 | 순이익 중 배당 비율 | 컨센서스 DPS ÷ EPS (없으면 DPS ÷ EPS) |
| 자기자본비용 (Ke) | 주주 요구수익률 | KOSPI 9.0%, KOSDAQ 11.0% |
| 예측 기간 | 명시적 예측 연수 | 5년 |
| 영구성장률 | 계속가치 성장률 | 2% |
"""
        )
        st.info(
            "영구 ROE가 자기자본비용과 같아지면 계속가치는 0이 됩니다. "
            "이는 잔여이익이 영구히 0으로 수렴하는 보수적 가정입니다."
        )

    # ------------------------------------------------------------------
    # EV/EBITDA
    # ------------------------------------------------------------------
    with tabs[7]:
        st.subheader("EV/EBITDA — 상대가치 평가")
        st.markdown("EBITDA에 목표 배수를 적용해 기업가치를 구합니다.")

        st.latex(r"\text{EV} = \text{EBITDA} \times \text{Multiple}")
        st.latex(r"P = \frac{\text{EV} - \text{Net Debt}}{\text{Shares}}")
        st.latex(
            r"\text{Current Multiple} = \frac{\text{Market Cap} + \text{Net Debt}}{\text{EBITDA}}"
        )

        st.markdown("**컨센서스 EBITDA**")
        st.latex(
            r"\text{EBITDA}^{cons} = \text{EBIT}^{cons} + \frac{D}{\text{Revenue}} \times \text{Revenue}^{cons}"
        )
        st.markdown(
            "- 연도별 컨센서스가 있으면 **당해년도와 차년도 컨센서스 EBITDA**를 각각 선택할 수 있습니다.\n"
            "- 감가상각비는 최근 연간 `D ÷ 매출` 비율을 컨센서스 매출에 적용합니다.\n"
            "- 미국은 Yahoo 매출 컨센서스에 최근 영업이익률을 적용해 영업이익을 추정합니다.\n"
            "- 컨센서스가 없는 연도는 LTM·최근 연간·3년 평균 EBITDA를 사용합니다."
        )

        st.markdown("**EBITDA 기준 선택**")
        st.markdown(
            """
| 기준 | 계산 |
| --- | --- |
| 2026E·2027E 컨센서스 | 연도별 컨센서스 영업이익 + 추정 감가상각비 (기본값: 당해년도) |
| LTM | 최근 4개 분기 EBITDA 합계 |
| 최근 연간 | 최근 확정 회계연도 EBITDA |
| 3년 평균 (정상화) | 최근 3개 회계연도 EBITDA 평균 |
"""
        )

        st.markdown("**입력 항목**")
        st.markdown(
            """
| 입력 | 의미 | 기본값 |
| --- | --- | --- |
| EBITDA | 기준에 따른 EBITDA | 위 기준 참고 |
| 목표 EV/EBITDA | 적용할 목표 배수 | KOSPI 7.0배, KOSDAQ 9.0배 |
| 순차입금 | 이자부부채 − 현금성자산 | 최근 분기 재무상태표 |
| 발행주식수 | 상장주식수 | FinanceDataReader |
"""
        )

        st.markdown("**국내 증시 주요 업종별 통상 EV/EBITDA 범위**")
        st.caption(
            "국내 증시는 수출 중심 제조업 비중이 높아 미국 증시 대비 전반적인 배수가 낮게 형성되는 경향이 있습니다. "
            "아래 범위는 참고치이며 업종·시점·기업에 따라 달라집니다."
        )
        st.markdown(
            """
| 업종 구분 | 통상 EV/EBITDA 범위 | 주요 특징 및 형성 배경 |
| --- | --- | --- |
| 전통 제조·철강·화학·정유 | 4–8배 | 대규모 설비투자와 감가상각비가 크고 경기 민감도가 높아 낮은 배수 형성 |
| 자동차·부품·조선·기계 | 5–9배 | 수주 및 경기 사이클 영향을 크게 받으며, 이익 피크아웃 우려 시 배수 하락 |
| 통신·유틸리티·유통 | 4–7배 | 현금흐름은 안정적이나 성장이 제한적이고 규제·내수 비중이 높아 저배수 유지 |
| 반도체·IT 하드웨어·2차전지 | 8–15배 | 업황 사이클과 AI·전방 수요 기대감에 따라 변동폭이 크며, 불황기엔 일시 급등 |
| 음식료·화장품·필수소비재 | 8–14배 | 안정적 내수 및 해외 수출 모멘텀·브랜드 가치에 따라 프리미엄 부여 |
| 소프트웨어·인터넷·콘텐츠 | 12–20배+ | 설비투자 부담이 적고 이익 레버리지가 높아 높은 멀티플 형성 |
| 제약·바이오·헬스케어 | 15–25배+ | R&D 파이프라인과 미래 성장 기대감이 반영되어 전통 산업 대비 고배수 |
"""
        )
        st.info(
            "은행·증권·보험 등 금융업은 이자 수익과 부채 자체가 영업 수단이므로 "
            "EV/EBITDA를 적용하지 않고 PBR이나 PER로 평가합니다."
        )

        st.markdown("**저평가·고평가 판단 기준**")
        st.markdown("**절대 기준 (원금 회수 기간 관점)**")
        st.markdown(
            """
- **5배 이하**: 기업을 통째로 인수했을 때 영업 현금흐름으로 5년 안에 투자 원금을 회수할 수 있다는 의미로, 통상적인 저평가(가치주) 영역입니다.
- **6–10배**: 국내 상장사 전반에서 가장 흔하게 관찰되는 적정·보통 수준입니다.
- **12배 이상**: 미래 이익 성장이 강하게 반영된 고성장주 영역이거나, 일시적 실적 부진으로 분모(EBITDA)가 줄어든 상태일 가능성이 높습니다.
"""
        )
        st.markdown("**상대 기준 (실전 핵심 원칙)**")
        st.markdown(
            """
- **동종 업계(Peer) 평균 대비**: 절대 수치가 10배라도 업종 평균이 18배인 소프트웨어 기업이라면 상대적 저평가로 판단합니다. 반대로 6배라도 업종 평균이 4배인 철강·정유주라면 고평가일 수 있습니다.
- **과거 3–5년 밴드 비교**: 해당 기업의 최근 3–5년 평균 EV/EBITDA 밴드 하단에 근접해 있고 실적 턴어라운드가 예상될 때 매수 매력도가 높아집니다.
"""
        )

        st.markdown("**해석 시 반드시 점검할 함정 3가지**")
        st.markdown(
            """
| 함정 | 점검 포인트 |
| --- | --- |
| 사이클 업종의 '저배수 함정' | 반도체·해운·화학 같은 경기민감주는 실적이 정점일 때 분모(EBITDA)가 극대화되어 EV/EBITDA가 3–4배까지 낮아집니다. 가장 싼 시점이 아니라 업황 고점 신호일 수 있습니다. |
| 유지보수 CAPEX 부담 | EBITDA는 감가상각비를 더해 계산하므로, 매년 노후 설비 교체에 막대한 현금이 빠져나가는 장치산업은 실제 주주에게 남는 FCF가 EBITDA보다 훨씬 적을 수 있습니다. |
| 순차입금(Net Debt) 증가 여부 | 주가(시가총액)가 떨어져 EV/EBITDA가 낮아진 것이 아니라, 차입금이 급증해 EV가 커진 상태라면 재무 건전성을 별도로 확인해야 합니다. |
"""
        )

        st.warning(
            "본 도구에서 2027E·2028E 등 미래 컨센서스 EBITDA를 선택하면 업황 정점 EBITDA에 "
            "높은 목표배수가 적용될 수 있습니다. 현재 시장 배수와 3년 평균 EBITDA를 함께 확인하고 "
            "목표배수를 조정하세요."
        )

    # ------------------------------------------------------------------
    # Buffett indicator
    # ------------------------------------------------------------------
    with tabs[8]:
        st.subheader("버핏 지수 (Buffett Indicator)")
        st.markdown(
            """
버핏 지수는 한 나라의 **전체 상장기업 시가총액을 명목 GDP로 나눈 값**입니다. 워런 버핏이
"어떤 시점의 밸류에이션 수준을 보여주는 가장 좋은 단일 지표일 것"이라고 언급하면서
널리 알려졌습니다.

**계산식**

`버핏 지수 = 전체 상장기업 시가총액 ÷ 명목 GDP × 100`

| 시장 | 분자(시가총액) | 분모(GDP) |
| --- | --- | --- |
| 한국 | KOSPI + KOSDAQ + KONEX 상장종목 시가총액 합계 (KRW) | World Bank 한국 명목 GDP (KRW, 연간) |
| 미국 | NASDAQ + NYSE + S&P500 종목 시가총액 합계 (USD, 중복 제거) | World Bank 미국 명목 GDP (USD, 연간) |

**해석**

| 수준 | 일반적 해석 |
| --- | --- |
| 100% | 시가총액과 GDP가 같은 수준 |
| 100% 초과 | 시장이 경제 규모보다 크게 평가된 구간 |
| 100% 미만 | 상대적으로 저평가된 구간 |
| 150% 이상 | 역사적으로 매우 높은 수준 |

**주의할 점**

- GDP는 **연간 확정치**라 최대 1년가량 지연될 수 있습니다. 시가총액은 조회 시점 기준입니다.
- 미국 지수에는 미국 거래소에 상장된 **해외 기업 ADR**과 대형 기술주가 포함되어 구조적으로 높게 나옵니다.
- 한국은 수출 비중과 대기업 집중도가 커서 GDP 대비 해석에 주의해야 합니다.
- 금리·기업 마진·상장 구조가 변하면 적정 배수 자체가 달라집니다. **절대 기준이 아니라 같은 시장의 장기 평균과 비교**하세요.
- 버핏 지수는 시장 전체의 온도만 보여줄 뿐, 개별 종목의 적정주가를 알려주지 않습니다.
  DCF·RIM·EV/EBITDA와 함께 참고하세요.

현재 값은 **대시보드 > 시장 전체 밸류에이션 — 버핏 지수**에서 확인할 수 있습니다.
"""
        )
        st.info(
            "버핏 지수는 '시장이 GDP 대비 비싼가'를 보는 거친 지표입니다. "
            "금리와 이익 성장률을 함께 보지 않으면 고평가·저평가를 단정할 수 없습니다."
        )

    # ------------------------------------------------------------------
    # PEGR
    # ------------------------------------------------------------------
    with tabs[9]:
        st.subheader("PEGR (PEG Ratio)")
        st.markdown(
            """
PEGR은 **PER을 EPS 성장률로 나눈 값**입니다. "이익 성장 속도에 비해 주가가
몇 배로 평가되고 있는가"를 보는 지표로, 일반적으로 **PEG와 같은 의미**로 사용됩니다.

**계산식**

`PEGR = PER ÷ EPS 성장률(%)`

성장률은 % 숫자로 넣습니다. (예: 20% → 20)

| PER | EPS 성장률 | PEGR | 해석 |
| --- | --- | --- | --- |
| 30배 | 15% | 2.0 | 성장 대비 비싼 편 |
| 30배 | 30% | 1.0 | 성장률과 밸류에이션 균형 |
| 20배 | 25% | 0.8 | 성장 대비 저평가 가능성 |
| 40배 | 20% | 2.0 | 높은 성장 프리미엄 반영 |

**이 앱의 계산**

- **PER**: 현재가 ÷ EPS(TTM). 한국은 네이버, 미국은 Yahoo(실패 시 네이버) 값을 사용합니다.
- **성장률**: 컨센서스 EPS가 2개년 이상 있으면 **Forward PER ÷ 예상 EPS 성장률**을 사용합니다.
  컨센서스가 부족하면 최근 3년 EPS CAGR, 그다음 최근 1년 EPS 성장률 순으로 대체합니다.
- 성장률이 **0 이하**이거나 EPS·PER이 유효하지 않으면 PEGR을 표시하지 않습니다.
- 대시보드의 PEGR 카드에 마우스를 올리면 적용된 성장률과 기준을 확인할 수 있습니다.

**해석 기준**

| PEGR | 일반적 해석 |
| --- | --- |
| 1 미만 | 성장률 대비 저평가 (또는 시장이 성장을 의심) |
| 1 전후 | 성장과 밸류에이션의 균형 |
| 1~2 | 성장 프리미엄이 일부 반영 |
| 2 초과 | 성장 대비 고평가 가능성 |

**계산 예시**

*예시 1 — 컨센서스가 있을 때 (Forward)*

| 단계 | 값 | 계산 |
| --- | --- | --- |
| 현재가 | 50,000원 |  |
| 2026E EPS | 2,000원 | Forward PER = 50,000 ÷ 2,000 = **25배** |
| 2027E EPS | 2,400원 | EPS 성장률 = 2,400 ÷ 2,000 − 1 = **20%** |
| PEGR |  | 25 ÷ 20 = **1.25** |

*예시 2 — 컨센서스가 없을 때 (Trailing + CAGR)*

| 단계 | 값 | 계산 |
| --- | --- | --- |
| PER | 30배 | 현재가 ÷ EPS(TTM) |
| 최근 3년 EPS CAGR | 15% | (최근 EPS ÷ 3년 전 EPS)^(1/3) − 1 |
| PEGR |  | 30 ÷ 15 = **2.0** |

*예시 3 — PEGY (배당 포함)*

| 단계 | 값 | 계산 |
| --- | --- | --- |
| PER | 20배 |  |
| EPS 성장률 | 10% |  |
| 배당수익률 | 3% |  |
| PEGY |  | 20 ÷ (10 + 3) = **1.54** |

*예시 4 — 역성장*

| 단계 | 값 | 결과 |
| --- | --- | --- |
| PER | 18배 |  |
| EPS 성장률 | −5% |  |
| PEGR |  | **계산하지 않음 (N/A)** |

**업종별 참고 범위**

아래 범위는 실무에서 흔히 참고하는 경험적 구간이며, **절대적인 적정 기준이 아닙니다.**
같은 업종이라도 성장 단계·금리·마진·ROIC에 따라 달라집니다.

| 업종 | 통상 참고 범위 | 해석 포인트 |
| --- | --- | --- |
| 반도체·장비 | 0.8 ~ 1.8 | 업황 정점 EPS가 성장률을 왜곡할 수 있음 |
| 소프트웨어·SaaS | 1.5 ~ 3.0 | 성장 지속기간, SBC·희석, FCF 마진 확인 |
| 인터넷·플랫폼 | 1.2 ~ 2.5 | 광고·소비 경기 민감도 |
| 바이오·헬스케어 | 1.5 ~ 3.5 | 파이프라인·임상 불확실성이 커 범위가 넓음 |
| 소비재(필수) | 1.0 ~ 2.0 | 안정 성장, 배당 포함 여부 확인 |
| 소비재(경기) | 0.8 ~ 1.8 | 경기 사이클과 재고 수준 |
| 금융·은행·보험 | 0.6 ~ 1.2 | 규제·금리·대손 비용 |
| 산업재 | 0.9 ~ 1.8 | CAPEX 사이클, 수주 잔고 |
| 에너지·소재·화학 | 0.7 ~ 1.5 | 원자재 가격·정점 이익 주의 |
| 유틸리티·통신 | 1.0 ~ 2.0 | 저성장·배당주, 금리 민감 |
| 자동차 | 0.7 ~ 1.5 | 사이클·전동화 투자 부담 |
| 리츠·부동산 | 0.8 ~ 1.5 | 금리·공실률·LTV |

**성장 단계별 참고 범위**

| 성장 단계 | EPS 성장률 | 참고 PEGR |
| --- | --- | --- |
| 성숙·저성장 | 0 ~ 5% | 0.7 ~ 1.2 |
| 안정 성장 | 5 ~ 15% | 1.0 ~ 1.8 |
| 고성장 | 15 ~ 30% | 1.5 ~ 2.5 |
| 초고성장 | 30% 이상 | 2.0 ~ 3.5 (지속기간 확인) |
| 역성장·적자 | 0% 이하 | 적용 곤란 (N/A) |

**주의할 점**

- 성장률 가정에 매우 민감합니다. 성장률이 20%에서 25%로만 바뀌어도 PEGR은 크게 달라집니다.
- 성장의 **질(ROIC > WACC)** 과 지속기간, 위험을 반영하지 못합니다.
- Trailing PER과 Forward 성장률을 섞으면 왜곡될 수 있어, 이 앱은 컨센서스가 있으면 Forward PER을 함께 사용합니다.
- 적자 기업, 역성장 기업, 경기 정점 기업에는 적용하기 어렵습니다.
- 업종·금리 환경에 따라 적정 PEGR이 달라지므로 **동일 업종·동일 성장 단계**끼리 비교해야 합니다.
- 단독 매매 신호가 아니라 DCF·RIM·EV/EBITDA를 보완하는 **스크리닝 지표**로 사용하세요.
"""
        )
        st.info(
            "PEGR이 1보다 낮다고 무조건 저평가가 아닙니다. "
            "성장률의 신뢰도, ROIC, 부채비율, 성장 지속기간을 함께 확인하세요."
        )

    # ------------------------------------------------------------------
    # N/M and alternatives
    # ------------------------------------------------------------------
    with tabs[10]:
        st.subheader("N/M · 대체 지표 가이드")
        st.markdown(
            """
밸류에이션 지표는 이익·자본·현금흐름이 음수이거나 데이터가 없으면 계산할 수 없습니다.
이 앱은 `-` 대신 **N/M**과 사유를 표시하고, 가능한 경우 대체 지표를 함께 보여줍니다.

**1) 왜 안 나오는지 표시하기**

| 지표 | 표시 불가 조건 | 카드 표시 | 사유 예시 |
| --- | --- | --- | --- |
| PER | EPS ≤ 0 또는 EPS 없음 | N/M | EPS가 0 이하(적자) |
| PBR | BPS ≤ 0 또는 BPS 없음 | N/M | 자기자본이 0 이하(자본잠식) |
| EV/EBITDA | EBITDA ≤ 0 또는 주식수 없음 | N/M | EBITDA가 0 이하(EBITDA 적자) |
| PEGR | PER 없음 또는 성장률 ≤ 0 | N/M | 성장률 0 이하·데이터 부족 |

카드에 마우스를 올리면 계산 불가 사유가 tooltip으로 표시됩니다. 데이터 누락과
계산 불가는 구분하며, `현재가 데이터가 없어…`, `발행주식수 데이터가 없어…`처럼
원인을 함께 안내합니다. PER 이력이 없으면 대시보드에서 **PBR·P/S 이력**을 대신 표시합니다.

**2) 대체 지표를 자동으로 보여주기**

| 상황 | 대체 지표 | 계산식 |
| --- | --- | --- |
| PER 불가 (적자) | P/S, EV/Sales | 시가총액 ÷ 매출, 기업가치 ÷ 매출 |
| PBR 불가 (자본잠식) | P/S, P/A, P/TBV | 시가총액 ÷ 매출, 총자산, 유형자본 |
| EV/EBITDA 불가 | P/S, EV/Sales, EV/EBIT | 매출 기준, EBIT 기준 |

대체 지표는 카드로 표시되며, 각 카드에 마우스를 올리면 계산식이 tooltip으로 표시됩니다.
카드 아래에는 왜 대체했는지(EPS 적자·자본잠식·EBITDA 적자 등)도 함께 표시됩니다.
`대체 지표 계산식 보기`를 펼치면 전체 설명을 확인할 수 있습니다. 예: `P/S 0.9배 · EV/Sales 0.8배`

**3) 데이터 보완 로직**

| 지표 | 보완 방법 |
| --- | --- |
| PBR | BPS가 없으면 최근 자기자본 ÷ 발행주식수. 무형자산을 제외한 P/TBV 병행 |
| EV/EBITDA | EBITDA가 없으면 영업이익 + 감가상각비. LTM·3년 평균·5년 mid-cycle 선택 |
| 공통 | 순차입금은 총부채 − 현금. 주식수가 없으면 per-share 값 대신 배수만 표시 |

현재 앱에 적용된 기능:
- BPS 누락 시 자기자본 ÷ 주식수, **정상화 BPS 수동 입력**
- EBITDA 누락 시 영업이익 + 감가상각비
- LTM·3년 평균·**5년 mid-cycle** EBITDA
- **Forward PER·PBR·EV/EBITDA** (당해년도 컨센서스)
- **P/TBV·EV/EBIT** 대체 지표
- **동일 업종 PBR 중앙값과 피어 기준 참고가**
- 금융주 **DDM 참고가**, 업종별 적합성 안내

**4) 업종 적합성 판단**

| 업종 | 적합한 지표 | 부적합한 지표 |
| --- | --- | --- |
| 은행·보험·증권 | PBR, RIM, DDM | EV/EBITDA |
| 리츠·부동산 | P/FFO, NAV, PBR | EV/EBITDA(보조) |
| 바이오·초기 성장 | EV/Sales, 시나리오 DCF | PER, EV/EBITDA |
| 경기민감·장치산업 | 정상화 EV/EBITDA, PBR | 정점 EBITDA 기준 배수 |
| 자본잠식 기업 | P/S, P/A, EV/Sales, DCF | PBR, RIM |

금융업은 EV/EBITDA 화면에서 경고와 함께 PBR·RIM·DDM을 우선하도록 안내하고,
DDM 참고가를 함께 표시합니다. 경기민감 업종은 5년 mid-cycle EBITDA를 선택할 수 있습니다.

**요약**

- `-` 대신 **N/M + 사유**로 왜 계산되지 않는지 보여줍니다.
- 적자·자본잠식·EBITDA 적자 기업에는 **P/S·EV/Sales·P/A·P/TBV·EV/EBIT**를 제시합니다.
- BPS·EBITDA는 재무제표에서 파생 계산하고, 5년 mid-cycle과 Forward 지표를 제공합니다.
- 금융주는 DDM, 경기민감주는 정상화 EBITDA, 자본잠식 기업은 P/S·P/A로 안내합니다.
"""
        )
        st.info(
            "N/M은 데이터 오류가 아니라 '이 지표로는 해석할 수 없다'는 의미입니다. "
            "대체 지표와 DCF·RIM·EV/EBITDA를 함께 확인하세요."
        )

    # ------------------------------------------------------------------
    # Common metrics
    # ------------------------------------------------------------------
    with tabs[11]:
        st.subheader("공통 지표")
        st.markdown(
            """
| 지표 | 계산식 | 비고 |
| --- | --- | --- |
| PER | 현재가 ÷ EPS(TTM) | EPS ≤ 0이면 표시하지 않음 |
| PBR | 현재가 ÷ BPS | BPS ≤ 0이면 표시하지 않음 |
| ROE | 당기순이익 ÷ 평균 자기자본 | 최근 2개년 평균 |
| 부채비율 | (자산총계 − 자본총계) ÷ 자본총계 | % |
| 배당수익률 | DPS ÷ 현재가 | % |
| 동일 업종 PER | 같은 업종 피어 PER 중앙값 | 네이버·Yahoo |
| 52주 최고·최저 | 최근 52주 주가 범위 | 네이버 금융 |
| PER/PBR 추이 | 일별 주가 ÷ 보고된 EPS·BPS | 연간 90일, 분기 45일 지연 반영 |
"""
        )

        st.markdown("**모델 비교**")
        st.markdown(
            """
| 모델 | 핵심 이익 | 할인율 | 계속가치 | 특징 |
| --- | --- | --- | --- | --- |
| DCF | FCFF | WACC | Gordon 성장모형 | 장기 현금흐름·가정 민감 |
| RIM | 잔여이익 | Ke | ROE 지속성 | 장부가치·금융주에 적합 |
| EV/EBITDA | EBITDA | 없음 | 목표 배수 | 업종 비교·정점 이익 주의 |
"""
        )

        st.markdown(
            """
**민감도 분석**
- DCF: WACC × 영구성장률
- RIM: 자기자본비용 × 영구성장률
- EV/EBITDA: 목표배수 × EBITDA

민감도 표의 값은 해당 조합에서 다시 계산한 **적정주가입니다**.
"""
        )

    # ------------------------------------------------------------------
    # Assumptions and limitations
    # ------------------------------------------------------------------
    with tabs[12]:
        st.subheader("가정과 한계")
        st.markdown(
            """
- **데이터 시점**: 조회 시점의 공개 API 응답을 사용합니다. 장 마감 후 스냅샷 차이로
  FinanceDataReader와 네이버의 현재가가 소폭 다를 수 있습니다.
- **Yahoo 재무제표 누락**: 한국 기업은 일부 계정이 비어 있을 수 있어, 화면의 기본값 입력란에서
  직접 보정할 수 있습니다.
- **컨센서스 대체**: 컨센서스가 없거나 비정상 범위(매출 급감·급증, 마진 이상)이면
  과거 확정 실적과 LTM EBITDA로 자동 대체합니다.
- **다년도 컨센서스**: 한국 2027E–2028E는 네이버 증권 컨센서스 탭의 **FnGuide 위즈리포트**
  데이터를 사용하며, 비공식 경로라 응답이 바뀔 수 있습니다. FnGuide가 없으면 Yahoo
  `0y`·`+1y` 추정치를 쓰고, 이 경우 차년도 영업이익은 최근 마진을 적용해 추정합니다.
- **동일 업종 PER**: 피어 표본이 1–6개로 적을 수 있고, 적자 기업은 중앙값에서 제외됩니다.
  업종 분류 기준이 제공처마다 달라 절대 기준으로 사용하지 마세요.
- **적자 기업**: EPS ≤ 0이면 PER을, EBITDA ≤ 0이면 EV/EBITDA를 계산하지 않습니다.
  DCF·RIM을 사용하거나 정상화 EBITDA를 직접 입력하세요.
- **자기자본 음수**: 기초 자기자본이 0 이하인 기업(예: AbbVie)은 RIM을 계산할 수 없습니다.
  DCF·EV/EBITDA를 사용하거나 정상화 자기자본을 직접 입력하세요.
- **컨센서스 EBITDA**: 업황 정점의 EBITDA에 높은 목표배수를 적용하면 과대평가될 수 있습니다.
- **캐시**: 데이터는 약 1시간 캐시됩니다. 최신 값이 필요하면 페이지를 새로고침하세요.
- **투자 판단**: 본 도구는 교육·참고용이며 투자 권유가 아닙니다. 가정과 데이터 오류에 따라
  결과가 크게 달라질 수 있습니다.
"""
        )
        st.divider()
        st.caption(
            "계산식과 기본값은 `main.py`·`valuation.py`의 구현과 함께 유지됩니다."
        )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def _render_footer() -> None:
    st.markdown(
        "<div style='text-align:center; color:#888; padding:2rem 0 1rem;'>"
        "Programmed by changhoon"
        "</div>",
        unsafe_allow_html=True,
    )


def _screen_latest_actual(
    frame: pd.DataFrame | None, consensus: set[str], item: str
) -> float:
    if frame is None or frame.empty or item not in frame.index:
        return float("nan")
    columns = [column for column in frame.columns if column not in consensus]
    if not columns:
        return float("nan")
    series = pd.to_numeric(frame.loc[item, columns], errors="coerce").dropna()
    return float(series.iloc[-1]) if not series.empty else float("nan")


def _eps_cagr(frame: pd.DataFrame | None, consensus: set[str]) -> float:
    if frame is None or frame.empty or "EPS" not in frame.index:
        return float("nan")
    columns = [column for column in frame.columns if column not in consensus]
    if len(columns) < 2:
        return float("nan")
    series = pd.to_numeric(frame.loc["EPS", columns], errors="coerce").dropna()
    series = series[series > 0]
    if len(series) < 2:
        return float("nan")
    first, last = float(series.iloc[0]), float(series.iloc[-1])
    years = len(series) - 1
    if first <= 0 or last <= 0 or years <= 0:
        return float("nan")
    return (last / first) ** (1 / years) - 1


def _screen_kr_row(row: pd.Series) -> dict[str, object]:
    code = str(row.get("Code", ""))
    name = str(row.get("Name", ""))
    market = str(row.get("Market", ""))
    price = float(row["Close"]) if pd.notna(row.get("Close")) else float("nan")
    market_cap = float(row["Marcap"]) if pd.notna(row.get("Marcap")) else float("nan")
    annual, consensus = ds.fetch_naver_finance(code, "annual")
    eps = _screen_latest_actual(annual, consensus, "EPS")
    bps = _screen_latest_actual(annual, consensus, "BPS")
    dps = _screen_latest_actual(annual, consensus, "주당배당금")
    per = (
        price / eps
        if pd.notna(price) and pd.notna(eps) and eps > 0
        else _screen_latest_actual(annual, consensus, "PER")
    )
    pbr = (
        price / bps
        if pd.notna(price) and pd.notna(bps) and bps > 0
        else _screen_latest_actual(annual, consensus, "PBR")
    )
    growth = _eps_cagr(annual, consensus)
    peg = (
        per / (growth * 100)
        if pd.notna(per) and pd.notna(growth) and per > 0 and growth > 0
        else float("nan")
    )
    if pd.notna(per) and per <= 0:
        per = float("nan")
    if pd.notna(pbr) and pbr <= 0:
        pbr = float("nan")
    return {
        "Code": code,
        "Name": name,
        "Market": market,
        "MarketCap": market_cap,
        "PER": per,
        "PBR": pbr,
        "ROE": _screen_latest_actual(annual, consensus, "ROE"),
        "OpMargin": _screen_latest_actual(annual, consensus, "영업이익률"),
        "DebtRatio": _screen_latest_actual(annual, consensus, "부채비율"),
        "DividendYield": (
            dps / price * 100
            if pd.notna(dps) and pd.notna(price) and price > 0
            else float("nan")
        ),
        "PEG": peg,
        "EPSGrowth": growth,
    }


def _screen_us_basic(row: pd.Series) -> dict[str, object]:
    code = str(row.get("Code", ""))
    reuters_code = str(row.get("ReutersCode", "") or "")
    price = float(row["Close"]) if pd.notna(row.get("Close")) else float("nan")
    market_cap = float(row["Marcap"]) if pd.notna(row.get("Marcap")) else float("nan")
    naver = ds.fetch_naver_us_metrics(code, reuters_code)
    if pd.isna(price):
        price = float(naver.get("price", float("nan")))
    if pd.isna(market_cap):
        market_cap = float(naver.get("market_cap", float("nan")))
    per = naver.get("per", float("nan"))
    pbr = naver.get("pbr", float("nan"))
    dividend = naver.get("dividend", float("nan"))
    if pd.notna(per) and per <= 0:
        per = float("nan")
    if pd.notna(pbr) and pbr <= 0:
        pbr = float("nan")
    return {
        "Code": code,
        "Name": str(row.get("Name", "")),
        "Market": "US",
        "MarketCap": market_cap,
        "PER": per,
        "PBR": pbr,
        "DividendYield": (
            dividend / price * 100
            if pd.notna(dividend) and pd.notna(price) and price > 0
            else float("nan")
        ),
        "Shares": naver.get("shares", float("nan")),
    }


def _screen_us_detail(code: str, shares: float, per: float) -> dict[str, object]:
    annual = ds._fetch_yahoo_period(code, "annual")
    revenue = _latest(annual, "TotalRevenue")
    ebit = _latest(annual, "OperatingIncome")
    net_income = _latest(annual, "NetIncome")
    equity = _latest(annual, "StockholdersEquity")
    assets = _latest(annual, "TotalAssets")
    equity_series = (
        pd.to_numeric(annual["StockholdersEquity"], errors="coerce").dropna()
        if annual is not None
        and not annual.empty
        and "StockholdersEquity" in annual.columns
        else pd.Series(dtype=float)
    )
    average_equity = (
        float(equity_series.tail(2).mean()) if not equity_series.empty else equity
    )
    roe = (
        net_income / average_equity * 100
        if pd.notna(net_income)
        and pd.notna(average_equity)
        and average_equity > 0
        else float("nan")
    )
    operating_margin = (
        ebit / revenue * 100
        if pd.notna(ebit) and pd.notna(revenue) and revenue > 0
        else float("nan")
    )
    debt_ratio = (
        (assets - equity) / equity * 100
        if pd.notna(assets) and pd.notna(equity) and equity > 0
        else float("nan")
    )
    eps_series = (
        pd.to_numeric(annual["BasicEPS"], errors="coerce").dropna()
        if annual is not None and not annual.empty and "BasicEPS" in annual.columns
        else pd.Series(dtype=float)
    )
    net_income_series = (
        pd.to_numeric(annual["NetIncome"], errors="coerce").dropna()
        if annual is not None and not annual.empty and "NetIncome" in annual.columns
        else pd.Series(dtype=float)
    )
    if (
        len(eps_series) < 2
        and not net_income_series.empty
        and pd.notna(shares)
        and shares > 0
    ):
        eps_series = net_income_series / shares
    eps_series = eps_series[eps_series > 0]
    growth = float("nan")
    if len(eps_series) >= 2:
        first, last = float(eps_series.iloc[0]), float(eps_series.iloc[-1])
        years = len(eps_series) - 1
        if first > 0 and last > 0 and years > 0:
            growth = (last / first) ** (1 / years) - 1
    peg = (
        per / (growth * 100)
        if pd.notna(per) and pd.notna(growth) and per > 0 and growth > 0
        else float("nan")
    )
    return {
        "Code": code,
        "ROE": roe,
        "OpMargin": operating_margin,
        "DebtRatio": debt_ratio,
        "PEG": peg,
        "EPSGrowth": growth,
    }


def _screen_us_row(row: pd.Series) -> dict[str, object]:
    code = str(row.get("Code", ""))
    name = str(row.get("Name", ""))
    reuters_code = str(row.get("ReutersCode", "") or "")
    price = float(row["Close"]) if pd.notna(row.get("Close")) else float("nan")
    market_cap = float(row["Marcap"]) if pd.notna(row.get("Marcap")) else float("nan")
    naver = ds.fetch_naver_us_metrics(code, reuters_code)
    annual = ds._fetch_yahoo_period(code, "annual")
    if pd.isna(price):
        price = float(naver.get("price", float("nan")))
    if pd.isna(market_cap):
        market_cap = float(naver.get("market_cap", float("nan")))
    per = naver.get("per", float("nan"))
    pbr = naver.get("pbr", float("nan"))
    dividend = naver.get("dividend", float("nan"))
    revenue = _latest(annual, "TotalRevenue")
    ebit = _latest(annual, "OperatingIncome")
    net_income = _latest(annual, "NetIncome")
    equity = _latest(annual, "StockholdersEquity")
    assets = _latest(annual, "TotalAssets")
    equity_series = (
        pd.to_numeric(annual["StockholdersEquity"], errors="coerce").dropna()
        if annual is not None and not annual.empty and "StockholdersEquity" in annual.columns
        else pd.Series(dtype=float)
    )
    average_equity = (
        float(equity_series.tail(2).mean()) if not equity_series.empty else equity
    )
    roe = (
        net_income / average_equity * 100
        if pd.notna(net_income)
        and pd.notna(average_equity)
        and average_equity > 0
        else float("nan")
    )
    operating_margin = (
        ebit / revenue * 100
        if pd.notna(ebit) and pd.notna(revenue) and revenue > 0
        else float("nan")
    )
    debt_ratio = (
        (assets - equity) / equity * 100
        if pd.notna(assets) and pd.notna(equity) and equity > 0
        else float("nan")
    )
    shares = naver.get("shares", float("nan"))
    eps_series = (
        pd.to_numeric(annual["BasicEPS"], errors="coerce").dropna()
        if annual is not None and not annual.empty and "BasicEPS" in annual.columns
        else pd.Series(dtype=float)
    )
    net_income_series = (
        pd.to_numeric(annual["NetIncome"], errors="coerce").dropna()
        if annual is not None and not annual.empty and "NetIncome" in annual.columns
        else pd.Series(dtype=float)
    )
    if (
        len(eps_series) < 2
        and not net_income_series.empty
        and pd.notna(shares)
        and shares > 0
    ):
        eps_series = net_income_series / shares
    eps_series = eps_series[eps_series > 0]
    growth = float("nan")
    if len(eps_series) >= 2:
        first, last = float(eps_series.iloc[0]), float(eps_series.iloc[-1])
        years = len(eps_series) - 1
        if first > 0 and last > 0 and years > 0:
            growth = (last / first) ** (1 / years) - 1
    peg = (
        per / (growth * 100)
        if pd.notna(per) and pd.notna(growth) and per > 0 and growth > 0
        else float("nan")
    )
    if pd.notna(per) and per <= 0:
        per = float("nan")
    if pd.notna(pbr) and pbr <= 0:
        pbr = float("nan")
    return {
        "Code": code,
        "Name": name,
        "Market": "US",
        "MarketCap": market_cap,
        "PER": per,
        "PBR": pbr,
        "ROE": roe,
        "OpMargin": operating_margin,
        "DebtRatio": debt_ratio,
        "DividendYield": (
            dividend / price * 100
            if pd.notna(dividend) and pd.notna(price) and price > 0
            else float("nan")
        ),
        "PEG": peg,
    }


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


def _open_screener_selection(code: str, name: str, market: str) -> None:
    st.session_state["selected_code"] = code
    st.session_state["selected_name"] = name
    st.session_state["selected_market"] = market
    st.session_state["page"] = "대시보드"


def _reset_screen_filters(columns: tuple[str, ...]) -> None:
    for column in columns:
        st.session_state.pop(f"screen_use_{column}", None)
        st.session_state.pop(f"screen_range_{column}", None)


def render_screener() -> None:
    _set_currency("KRW")
    st.title("🔎 종목 스크리닝")
    st.caption(
        "시가총액 상위 종목을 대상으로 재무 지표를 필터링합니다. "
        "전체 시장 전수 조사는 API 제한 때문에 지원하지 않습니다."
    )

    market_label = st.radio(
        "시장", ["한국", "미국"], horizontal=True, key="screen_market"
    )
    region = "US" if market_label == "미국" else "KR"
    universe_options = [50, 100, 150] if region == "US" else [50, 100, 200]
    default_universe = 150 if region == "US" else 100
    universe_size = st.select_slider(
        "데이터 조회 범위 (시가총액 상위)",
        options=universe_options,
        value=default_universe,
        key=f"screen_universe_{region}",
    )
    if region == "US":
        st.caption(
            "미국은 시가총액 상위 150개까지 조회합니다. "
            "1단계에서 150개 시세를, 2단계에서 기본 필터 통과 상위 50개만 "
            "Yahoo 연간 재무로 상세 조회합니다."
        )
    else:
        st.caption(
            "한국은 시가총액 상위 50~200개를 조회합니다. "
            "종목별 네이버 연간 재무 1회 호출로 PER/PBR/ROE/마진/부채/PEG를 계산합니다."
        )
    st.caption(
        "PER·PBR은 최근 확정 연간 EPS/BPS 기준, PEG는 연간 EPS CAGR 기준입니다. "
        "지표가 없는 종목은 해당 필터에서 자동 제외됩니다."
    )

    if region == "US":
        data = load_us_screening_basics(int(universe_size))
        if data is not None and not data.empty:
            for column in ("ROE", "OpMargin", "DebtRatio", "PEG", "EPSGrowth"):
                data[column] = float("nan")
    else:
        data = load_screening_data(region, int(universe_size))
    if data is None or data.empty:
        st.warning("스크리닝 데이터를 불러오지 못했습니다. 잠시 후 다시 시도하세요.")
        return

    data["MarketCapDisplay"] = data["MarketCap"] / (
        1e9 if region == "US" else 1e12
    )
    cap_unit = "$B" if region == "US" else "조원"

    with st.expander("검색 필터 선택", expanded=True):
        filter_columns = st.columns(2)
        specs = [
            ("PER", "PER", 0.0, 300.0, 1.0, (0.0, 300.0)),
            ("PBR", "PBR", 0.0, 100.0, 0.5, (0.0, 100.0)),
            ("ROE", "ROE (%)", -100.0, 500.0, 5.0, (-100.0, 500.0)),
            (
                "OpMargin",
                "영업이익률 (%)",
                -100.0,
                500.0,
                5.0,
                (-100.0, 500.0),
            ),
            ("DebtRatio", "부채비율 (%)", 0.0, 2000.0, 10.0, (0.0, 2000.0)),
            (
                "MarketCapDisplay",
                f"시가총액 ({cap_unit})",
                0.0,
                30000.0 if region == "US" else 10000.0,
                10.0,
                (
                    0.0,
                    30000.0 if region == "US" else 10000.0,
                ),
            ),
            ("DividendYield", "배당수익률 (%)", 0.0, 50.0, 0.5, (0.0, 50.0)),
            ("PEG", "PEG", 0.0, 50.0, 0.5, (0.0, 50.0)),
        ]
        active_filters = []
        for index, (column, label, minimum, maximum, step, default) in enumerate(specs):
            with filter_columns[index % 2]:
                use = st.checkbox(label, key=f"screen_use_{column}")
                if use:
                    low, high = st.slider(
                        f"{label} 범위",
                        min_value=minimum,
                        max_value=maximum,
                        value=default,
                        step=step,
                        key=f"screen_range_{column}",
                    )
                    active_filters.append((column, low, high))
        st.button(
            "필터 조건 초기화",
            key="screen_reset_filters",
            on_click=_reset_screen_filters,
            args=(tuple(spec[0] for spec in specs),),
        )

    basic_columns = {"PER", "PBR", "MarketCapDisplay", "DividendYield"}
    basic_mask = pd.Series(True, index=data.index)
    detail_filters = []
    for column, low, high in active_filters:
        if column in basic_columns:
            basic_mask &= data[column].between(low, high, inclusive="both")
        else:
            detail_filters.append((column, low, high))

    if region == "US":
        candidates = (
            data[basic_mask]
            .sort_values("MarketCap", ascending=False)
            .head(50)
        )
        entries = tuple(
            (
                str(row.Code),
                float(row.Shares) if pd.notna(row.Shares) else 0.0,
                float(row.PER) if pd.notna(row.PER) else 0.0,
            )
            for row in candidates.itertuples()
        )
        if entries:
            with st.spinner(f"2단계 상세 지표 조회 중 ({len(entries)}개)..."):
                details = load_us_screening_details(entries)
            if details is not None and not details.empty:
                data = data.drop(
                    columns=[
                        column
                        for column in details.columns
                        if column != "Code" and column in data.columns
                    ],
                    errors="ignore",
                ).merge(details, on="Code", how="left")
                data["MarketCapDisplay"] = data["MarketCap"] / 1e9
                if "ROE" in data.columns:
                    derivable = (
                        data["PER"].isna()
                        & data["PBR"].notna()
                        & data["ROE"].notna()
                        & (data["ROE"] > 0)
                    )
                    data.loc[derivable, "PER"] = (
                        data.loc[derivable, "PBR"]
                        / (data.loc[derivable, "ROE"] / 100)
                    )
                if "EPSGrowth" in data.columns:
                    peg_derivable = (
                        data["PEG"].isna()
                        & data["PER"].notna()
                        & data["EPSGrowth"].notna()
                        & (data["EPSGrowth"] > 0)
                    )
                    data.loc[peg_derivable, "PEG"] = (
                        data.loc[peg_derivable, "PER"]
                        / (data.loc[peg_derivable, "EPSGrowth"] * 100)
                    )
                basic_mask = pd.Series(True, index=data.index)
                for column, low, high in active_filters:
                    if column in basic_columns:
                        basic_mask &= data[column].between(
                            low, high, inclusive="both"
                        )
            st.caption(
                f"2단계: 기본 조건 통과 상위 {len(entries)}개 종목의 "
                "ROE·마진·부채·PEG를 조회했습니다."
            )
        else:
            st.caption("2단계: 기본 조건을 통과한 종목이 없어 상세 조회를 생략했습니다.")

    mask = basic_mask.copy()
    for column, low, high in detail_filters:
        mask &= data[column].between(low, high, inclusive="both")

    filtered = data[mask].sort_values("MarketCap", ascending=False)
    st.caption(
        f"조회 {len(data)}개 · 필터 통과 {len(filtered)}개 · "
        f"시가총액 상위 {universe_size}개 기준"
    )
    if filtered.empty:
        st.info("조건에 맞는 종목이 없습니다. 필터 범위를 넓혀 보세요.")
        return

    display_count = st.slider(
        "표시 종목 수", min_value=10, max_value=50, value=20, step=10
    )
    view = filtered.head(display_count).copy()
    view["시가총액"] = view["MarketCap"] / (1e9 if region == "US" else 1e12)

    def _cell(value: float, digits: int = 1) -> str:
        return "N/M" if pd.isna(value) else f"{value:,.{digits}f}"

    def _peg_reason(row: pd.Series) -> str:
        peg = row.get("PEG", float("nan"))
        per_value = row.get("PER", float("nan"))
        growth = row.get("EPSGrowth", float("nan"))
        if pd.notna(peg):
            return "-"
        if pd.isna(per_value) or (pd.notna(per_value) and per_value <= 0):
            return "PER 없음"
        if pd.notna(growth) and growth <= 0:
            return f"EPS {growth * 100:.1f}%"
        return "데이터 부족"

    table = pd.DataFrame(
        {
            "코드": view["Code"],
            "종목명": view["Name"],
            "시장": view["Market"],
            f"시가총액({cap_unit})": view["시가총액"].map(
                lambda value: _cell(value, 1)
            ),
            "PER": view["PER"].map(lambda value: _cell(value, 1)),
            "PBR": view["PBR"].map(lambda value: _cell(value, 2)),
            "ROE(%)": view["ROE"].map(lambda value: _cell(value, 1)),
            "영업이익률(%)": view["OpMargin"].map(lambda value: _cell(value, 1)),
            "부채비율(%)": view["DebtRatio"].map(lambda value: _cell(value, 1)),
            "배당수익률(%)": view["DividendYield"].map(
                lambda value: _cell(value, 2)
            ),
            "PEG": view["PEG"].map(lambda value: _cell(value, 2)),
            "PEG 사유": view.apply(_peg_reason, axis=1),
        }
    )
    st.dataframe(table, hide_index=True, width="stretch")
    st.caption(
        "PEG 사유는 최근 연간 EPS CAGR 기준입니다. 성장률이 0 이하이거나 PER이 없으면 N/M입니다."
    )

    st.download_button(
        "CSV 다운로드",
        table.to_csv(index=False).encode("utf-8-sig"),
        file_name=f"screening_{region}.csv",
        mime="text/csv",
    )

    if not view.empty:
        labels = [
            f"{row.Name} ({row.Code}) · {row.Market}"
            for row in view.itertuples()
        ]
        choice = st.selectbox(
            "종목 선택",
            options=list(range(len(view))),
            format_func=lambda index: labels[index],
            key="screen_choice",
        )
        row = view.iloc[choice]
        st.button(
            "선택 종목 대시보드로 이동",
            type="primary",
            on_click=_open_screener_selection,
            args=(str(row["Code"]), str(row["Name"]), str(row["Market"])),
        )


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


def _clean_company_summary(raw: str) -> str:
    text = str(raw or "")
    text = text.replace("<br>", "\n").replace("<br/>", "\n").replace("<br />", "\n")
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text).strip()


def _recommendation_label(score: float) -> str:
    if pd.isna(score):
        return "-"
    if score <= 1.5:
        return "적극 매도"
    if score <= 2.5:
        return "매도"
    if score <= 3.5:
        return "중립"
    if score <= 4.5:
        return "매수"
    return "적극 매수"


def _open_company_overview() -> None:
    st.session_state["page"] = "기업 개요"


def render_company_overview(bundle: ds.StockBundle) -> None:
    profile = bundle.profile
    _set_currency(profile.currency)
    region = "US" if str(profile.market).upper() == "US" else "KR"
    reuters_code = getattr(profile, "reuters_code", "") or ""

    st.title("🏢 기업 개요 · 컨센서스")
    st.caption(f"{profile.name} ({profile.code}) · {profile.market}")

    overview = load_company_overview(region, reuters_code)
    consensus = load_company_consensus(region, profile.code, reuters_code)

    if region == "US":
        company_name = overview.get("companyNameEng") or overview.get("companyName") or profile.name
        summary = _clean_company_summary(overview.get("summary", ""))
        score = pd.to_numeric(consensus.get("recommMean"), errors="coerce")
        target_mean = pd.to_numeric(consensus.get("priceTargetMean"), errors="coerce")
        target_high = pd.to_numeric(consensus.get("priceTargetHigh"), errors="coerce")
        target_low = pd.to_numeric(consensus.get("priceTargetLow"), errors="coerce")
        consensus_date = consensus.get("createDate") or "-"
        currency = (consensus.get("currencyType") or {}).get("code") or profile.currency
    else:
        company_name = profile.name
        summary = ""
        score = pd.to_numeric(consensus.get("investmentOpinionMean"), errors="coerce")
        target_mean = pd.to_numeric(consensus.get("targetPriceMean"), errors="coerce")
        target_high = float("nan")
        target_low = float("nan")
        consensus_date = consensus.get("createdDateKst") or "-"
        currency = "KRW"

    if region == "US" and not overview:
        st.info("네이버 기업 개요를 불러오지 못했습니다.")
    st.subheader(company_name)
    if summary:
        st.write(summary)
    elif region == "US":
        st.caption("기업 개요 설명이 제공되지 않습니다.")

    if region == "KR":
        info = (overview or {}).get("info") or {}
        info_rows = [
            {"항목": label, "내용": info.get(label, "")}
            for label in (
                "본사주소",
                "대표이사",
                "설립일",
                "홈페이지",
                "대표전화",
                "종업원수",
                "계열",
            )
            if info.get(label)
        ]
        if info_rows:
            st.markdown("**기업 정보**")
            st.dataframe(
                pd.DataFrame(info_rows),
                hide_index=True,
                width="stretch",
            )
        products = (overview or {}).get("products") or []
        if products:
            st.markdown("**주요 제품 매출구성**")
            product_table = pd.DataFrame(products).rename(
                columns={"비중": "비중(%)"}
            )
            st.dataframe(
                product_table, hide_index=True, width="stretch"
            )
        issues = (overview or {}).get("issues") or []
        if issues:
            st.markdown("**최근 이슈**")
            for issue in issues[:5]:
                st.markdown(
                    f"- **{issue.get('날짜', '')}** {issue.get('내용', '')}"
                )
        if not overview:
            st.caption("기업 개요 정보를 불러오지 못했습니다.")

    st.divider()
    st.subheader("애널리스트 컨센서스")
    if not consensus or pd.isna(score):
        st.info("컨센서스 데이터가 없습니다.")
    else:
        label = _recommendation_label(score)
        upside = (
            target_mean / profile.price - 1
            if pd.notna(target_mean) and pd.notna(profile.price) and profile.price > 0
            else float("nan")
        )
        score_key = f"cns_score_{profile.code}"
        upside_key = f"cns_upside_{profile.code}"
        st.markdown(
            metric_color_style(score_key, _recommendation_color(score))
            + metric_color_style(upside_key, _upside_color(upside)),
            unsafe_allow_html=True,
        )
        columns = st.columns(4)
        with columns[0]:
            with st.container(key=score_key):
                st.metric("투자의견", f"{label} · {score:.2f}", border=True)
        columns[1].metric("목표주가 평균", fmt_price(target_mean), border=True)
        columns[2].metric("목표주가 최고", fmt_price(target_high), border=True)
        columns[3].metric("목표주가 최저", fmt_price(target_low), border=True)

        caption_columns = st.columns(3)
        caption_columns[0].metric("현재가", fmt_price(profile.price), border=True)
        with caption_columns[1]:
            with st.container(key=upside_key):
                st.metric(
                    "평균 목표가 대비", fmt_pct(upside, signed=True), border=True
                )
        caption_columns[2].metric("컨센서스 기준일", str(consensus_date), border=True)
        st.caption(
            "투자의견은 1(적극 매도)~5(적극 매수) 척도입니다. "
            f"통화: {currency}"
        )

    defaults = compute_defaults(bundle)
    consensus_years = defaults.get("consensus_years", {}) or {}
    if consensus_years:
        st.divider()
        st.subheader("연도별 컨센서스")
        rows = []
        for year in sorted(consensus_years):
            data = consensus_years[year]
            eps = data.get("eps", float("nan"))
            bps = data.get("bps", float("nan"))
            rows.append(
                {
                    "연도": f"{year}E",
                    "매출": fmt_eok(data.get("revenue", float("nan"))),
                    "영업이익": fmt_eok(data.get("ebit", float("nan"))),
                    "순이익": fmt_eok(data.get("net_income", float("nan"))),
                    "EPS": fmt_price(eps),
                    "BPS": fmt_price(bps),
                    "PER": fmt_multiple(
                        profile.price / eps
                        if pd.notna(eps) and eps > 0
                        else float("nan")
                    ),
                    "PBR": fmt_multiple(
                        profile.price / bps
                        if pd.notna(bps) and bps > 0
                        else float("nan")
                    ),
                    "출처": data.get("source", ""),
                }
            )
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        st.caption(
            "DCF·RIM 기본/컨센서스 모드에 반영되는 연도별 추정치입니다. "
            "PER·PBR은 현재가 기준입니다."
        )

    if region == "US" and reuters_code:
        naver_url = (
            "https://stock.naver.com/worldstock/stock/"
            f"{reuters_code}/finance/overview"
        )
    else:
        naver_url = (
            "https://stock.naver.com/domestic/stock/"
            f"{profile.code}/info/overview"
        )
    st.link_button("네이버 증권에서 원문 보기", naver_url, width="stretch")


def main() -> None:
    selection = render_sidebar()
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
        render_screener()
        _render_footer()
        return

    if page == "계산기준":
        render_methodology()
        _render_footer()
        return

    bundle = get_bundle(code, market)
    if bundle is None:
        return

    if page == "대시보드":
        render_dashboard(bundle)
    elif page == "기술적 분석":
        render_chart_analysis(bundle)
    elif page == "기업 개요":
        render_company_overview(bundle)
    elif page == "세부 재무 정보":
        render_financials(bundle)
    elif page == "밸류에이션":
        render_valuation(bundle)
    _render_footer()


if __name__ == "__main__":
    main()
