"""RIM tab renderer."""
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


def render_rim_tab(
    bundle: ds.StockBundle, profile: ds.StockProfile, defaults: dict
) -> tuple[val.RIMInputs | None, val.RIMResult | None]:
    """Render the RIM valuation tab and return (inputs, result)."""
    code = profile.code
    rim_inputs: val.RIMInputs | None = None
    rim_result: val.RIMResult | None = None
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

    return rim_inputs, rim_result
