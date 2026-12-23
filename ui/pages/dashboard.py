"""Dashboard page: valuation summary, Buffett indicator, multiples, bands, and reports."""
from __future__ import annotations

import html

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import data_sources as ds
import valuation as val
from ..components import (
    Loaders,
    _buffett_region,
    _open_company_overview,
    render_buffett_indicator,
    render_fx_rates,
)
from ..defaults import (
    ALTERNATIVE_HELP,
    EV_ALT_REASONS,
    PBR_ALT_REASONS,
    PER_ALT_REASONS,
    _latest,
    _status_multiple,
    alternative_multiples,
    classify_industry,
    compute_defaults,
    compute_pegr,
    ddm_reference,
    default_dcf_inputs,
    default_ev_inputs,
    default_rim_inputs,
    forward_metrics,
    yoy,
)
from ..formatting import (
    _heat_color,
    _set_currency,
    _usd,
    fmt_eok,
    fmt_market_cap,
    fmt_multiple,
    fmt_pct,
    fmt_price,
    naver_display,
    render_metric_card,
)
from ..report_builder import (
    _cached_chart,
    _chart_cache,
    _render_report_ui,
    _report_cache,
    _report_caption,
    _report_chart,
    _report_metrics,
    _report_table,
    _show_chart,
)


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



def render_dashboard(bundle: ds.StockBundle, loaders: Loaders) -> None:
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
    render_buffett_indicator(loaders, profile.market)
    st.divider()
    render_fx_rates(loaders)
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

