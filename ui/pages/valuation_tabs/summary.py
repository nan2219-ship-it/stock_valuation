"""Valuation summary comparison tab renderer."""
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


def render_summary_tab(
    profile: ds.StockProfile,
    defaults: dict,
    dcf_inputs: val.DCFInputs | None,
    dcf_result: val.DCFResult | None,
    rim_inputs: val.RIMInputs | None,
    rim_result: val.RIMResult | None,
    ev_inputs: val.EVEBITDAInputs | None,
    ev_result: val.EVEBITDAResult | None,
) -> list[dict[str, object]]:
    """Render the summary comparison tab and return summary rows."""
    code = profile.code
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

    return rows
