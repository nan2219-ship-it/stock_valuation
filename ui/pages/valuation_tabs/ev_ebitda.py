"""EV/EBITDA tab renderer."""
from __future__ import annotations

from dataclasses import replace

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import data_sources as ds
import valuation as val
from ...defaults import (
    _naver_consensus_value,
    classify_industry,
    ebitda_cycle_default,
    ebitda_volatility,
)
from ...formatting import (
    _upside_color,
    _usd,
    fmt_eok,
    fmt_market_cap,
    fmt_multiple,
    fmt_pct,
    fmt_price,
    metric_color_style,
    price_number_format,
    unit_label,
    unit_scale,
)
from ...report_builder import (
    _cached_chart,
    _render_report_ui,
    _report_caption,
    _report_chart,
    _report_metrics,
    _report_sensitivity,
    _report_table,
    _show_chart,
)


def render_ev_tab(
    profile: ds.StockProfile, defaults: dict
) -> tuple[val.EVEBITDAInputs | None, val.EVEBITDAResult | None]:
    """Render the EV/EBITDA valuation tab and return (inputs, result)."""
    code = profile.code
    ev_inputs: val.EVEBITDAInputs | None = None
    ev_result: val.EVEBITDAResult | None = None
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

    return ev_inputs, ev_result
