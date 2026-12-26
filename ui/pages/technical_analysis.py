"""Technical analysis page: moving averages, indicators, levels, and supply/demand."""
from __future__ import annotations

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import data_sources as ds
from ..components import Loaders
from ..formatting import _set_currency, _usd, fmt_pct, fmt_price, metric_color_style
from ..report_builder import (
    _cached_chart,
    _chart_cache,
    _render_report_ui,
    _report_cache,
    _report_caption,
    _report_chart,
    _report_metrics,
    _report_note,
    _report_table,
    _show_chart,
)
from ..technical import (
    _band_zone,
    _fmt_shares,
    _last_cross,
    _ma_alignment,
    _mfi,
    _mfi_zone,
    _net_buy_streak,
    _obv,
    _render_buy_zone,
    _rsi,
    _rsi_zone,
    _technical_buy_zone,
    _technical_level_data,
    _trendline_value,
)


def render_chart_analysis(bundle: ds.StockBundle, loaders: Loaders) -> None:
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
        height="stretch",
    )
    with cards[1]:
        with st.container(key=f"ma_align_{profile.code}"):
            st.metric("이동평균 배열", alignment, border=True, height="stretch")
    with cards[2]:
        with st.container(key=f"ma_cross_{profile.code}"):
            st.metric("최근 크로스 (5·20)", cross_label, border=True, height="stretch")
    with cards[3]:
        with st.container(key=f"rsi_value_{profile.code}"):
            st.metric(
                "RSI (14)",
                f"{rsi_last:.1f}  \n{rsi_label}" if pd.notna(rsi_last) else "-",
                border=True,
                height="stretch",
            )
    with cards[4]:
        with st.container(key=f"band_value_{profile.code}"):
            st.metric(
                "볼린저 위치",
                f"{pct_b_last * 100:.0f}%  \n{band_label}"
                if pd.notna(pct_b_last)
                else "-",
                border=True,
                height="stretch",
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
    flow = loaders.investor_flow(profile.code) if not is_us else pd.DataFrame()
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

