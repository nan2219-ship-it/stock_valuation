"""Technical indicators, support/resistance, trendlines, and buy zones."""
from __future__ import annotations

import numpy as np
import pandas as pd
import streamlit as st

import data_sources as ds
from .formatting import fmt_pct, fmt_price, metric_color_style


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

