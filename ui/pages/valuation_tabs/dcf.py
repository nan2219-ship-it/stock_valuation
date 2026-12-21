"""DCF (FCFF) tab renderer."""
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
    industry_label,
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


def render_dcf_tab(
    profile: ds.StockProfile, defaults: dict
) -> tuple[val.DCFInputs | None, val.DCFResult | None]:
    """Render the DCF (FCFF) valuation tab and return (inputs, result)."""
    code = profile.code
    dcf_inputs: val.DCFInputs | None = None
    dcf_result: val.DCFResult | None = None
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
            margin_basis = defaults.get("normalized_margin_basis", "최근 3년 중앙값")
            ebit_margin_pct = st.number_input(
                "정상화 영업이익률 (%)",
                min_value=-100.0,
                max_value=100.0,
                value=float(
                    np.clip(defaults["normalized_margin"] * 100, -100, 100)
                ),
                step=0.5,
                key=f"dcf_margin_{code}",
                help=f"예측 기간 말에 수렴할 장기 영업이익률입니다. 기본값은 {margin_basis}이며, "
                "주식 유형별 가이드는 '정상화 마진' 탭을 참고하세요.",
            )
            ref_parts = [
                f"3년 평균 {fmt_pct(defaults.get('normalized_margin_3y_mean', float('nan')))}",
                f"5년 중앙값 {fmt_pct(defaults.get('normalized_margin_5y_median', float('nan')))}",
            ]
            if pd.notna(consensus_margin):
                ref_parts.append(f"컨센서스 {fmt_pct(consensus_margin)}")
            ind_name = profile.industry.strip() if profile.industry else "미분류"
            ind_group = industry_label(profile.industry)
            st.caption(
                f"업종: {ind_name} ({ind_group}) · 기준: {margin_basis} · 참고: "
                + " · ".join(ref_parts)
            )
            if ebit_margin_pct <= 0:
                st.warning(
                    "정상화 영업이익률이 0% 이하입니다. 턴어라운드·적자 기업은 "
                    "컨센서스 마진이나 목표 마진을 직접 입력해 검토하세요."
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
        normalize_terminal_reinvestment = st.checkbox(
            "계속가치 CapEx = D&A 정규화",
            value=True,
            key=f"dcf_norm_tv_{code}",
            help="영구 구간(계속가치)에서는 성장 투자가 종료되고 유지 투자만 발생한다고 보아 "
            "설비투자(CapEx)가 감가상각비(D&A)와 같아지도록 정규화합니다.",
        )
        mid_year = st.checkbox(
            "연중 할인 적용 (Mid-Year)",
            value=True,
            key=f"dcf_mid_year_{code}",
            help="현금흐름이 연말이 아닌 연중 고르게 발생한다고 가정해 "
            "각 연도 FCFF와 계속가치를 0.5년 앞당겨(t - 0.5) 할인합니다.",
        )
        minority_note = (
            f", 비지배주주지분 {fmt_eok(defaults['minority_interest'])}"
            if defaults.get("minority_interest", 0.0) > 0
            else ""
        )
        st.info(
            f"참고: 현재 시가총액 {fmt_market_cap(profile.market_cap)}, "
            f"순차입금 {fmt_eok(defaults['net_debt'])}{minority_note}"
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
        minority_interest=float(defaults.get("minority_interest", 0.0)),
        shares=shares_m * 1e6,
        base_year=defaults["base_year"],
        normalize_terminal_reinvestment=normalize_terminal_reinvestment,
        mid_year=mid_year,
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

    return dcf_inputs, dcf_result
