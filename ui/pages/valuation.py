"""Valuation page: DCF (FCFF), RIM, EV/EBITDA, scenarios, comparison, and reports."""
from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import data_sources as ds
from ..defaults import compute_defaults, industry_label
from ..formatting import _set_currency, _usd, fmt_price
from ..report_builder import _chart_cache, _report_cache, _show_chart
from .valuation_tabs.dcf import render_dcf_tab
from .valuation_tabs.ev_ebitda import render_ev_tab
from .valuation_tabs.reports import render_valuation_reports
from .valuation_tabs.rim import render_rim_tab
from .valuation_tabs.scenario import render_scenario_tab
from .valuation_tabs.summary import render_summary_tab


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


def render_valuation(bundle: ds.StockBundle) -> None:
    _chart_cache().clear()
    _report_cache().clear()
    profile = bundle.profile
    _set_currency(profile.currency)
    defaults = compute_defaults(bundle)

    st.title("🧮 밸류에이션")
    industry_text = profile.industry.strip() if profile.industry else "업종 정보 없음"
    sector_text = industry_label(profile.industry)
    st.caption(
        f"{profile.name} ({profile.code}) · 현재가 {fmt_price(profile.price)} · "
        f"업종: {industry_text} ({sector_text})"
    )

    if defaults["shares"] is None or pd.isna(defaults["shares"]) or defaults["shares"] <= 0:
        st.error("발행주식수를 확인할 수 없어 밸류에이션을 계산할 수 없습니다.")
        return

    tab_dcf, tab_rim, tab_ev, tab_scenario, tab_summary = st.tabs(
        ["DCF (FCFF)", "RIM", "EV/EBITDA", "시나리오", "종합 비교"]
    )

    with tab_dcf:
        dcf_inputs, dcf_result = render_dcf_tab(profile, defaults)

    with tab_rim:
        rim_inputs, rim_result = render_rim_tab(bundle, profile, defaults)

    with tab_ev:
        ev_inputs, ev_result = render_ev_tab(profile, defaults)

    with tab_scenario:
        dcf_scenario_results, rim_scenario_results, ev_scenario_results = render_scenario_tab(
            bundle,
            profile,
            defaults,
            dcf_inputs,
            dcf_result,
            rim_inputs,
            rim_result,
            ev_inputs,
            ev_result,
            render_scenario_chart,
        )

    with tab_summary:
        rows = render_summary_tab(
            profile,
            defaults,
            dcf_inputs,
            dcf_result,
            rim_inputs,
            rim_result,
            ev_inputs,
            ev_result,
        )

    render_valuation_reports(
        profile,
        dcf_inputs,
        dcf_result,
        rim_inputs,
        rim_result,
        ev_inputs,
        ev_result,
        dcf_scenario_results,
        rim_scenario_results,
        ev_scenario_results,
        rows,
    )

    st.divider()
    st.caption(
        "본 도구는 교육·참고용이며 투자 권유가 아닙니다. "
        "데이터 오류와 가정에 따라 결과가 크게 달라질 수 있습니다."
    )
