"""Scenario analysis (Bear / Base / Bull) tab renderer."""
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


def render_scenario_tab(
    bundle: ds.StockBundle,
    profile: ds.StockProfile,
    defaults: dict,
    dcf_inputs: val.DCFInputs | None,
    dcf_result: val.DCFResult | None,
    rim_inputs: val.RIMInputs | None,
    rim_result: val.RIMResult | None,
    ev_inputs: val.EVEBITDAInputs | None,
    ev_result: val.EVEBITDAResult | None,
    render_scenario_chart,
) -> tuple[list[dict[str, object]], list[dict[str, object]], list[dict[str, object]]]:
    """Render the Bear/Base/Bull scenario comparison tab."""
    code = profile.code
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

    return dcf_scenario_results, rim_scenario_results, ev_scenario_results
