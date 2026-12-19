"""Stock screening page and row-metric calculators."""
from __future__ import annotations

import pandas as pd
import streamlit as st

import data_sources as ds
from ..components import Loaders
from ..defaults import _latest
from ..formatting import _set_currency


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



def _open_screener_selection(code: str, name: str, market: str) -> None:
    st.session_state["selected_code"] = code
    st.session_state["selected_name"] = name
    st.session_state["selected_market"] = market
    st.session_state["page"] = "대시보드"



def _reset_screen_filters(columns: tuple[str, ...]) -> None:
    for column in columns:
        st.session_state.pop(f"screen_use_{column}", None)
        st.session_state.pop(f"screen_range_{column}", None)



def render_screener(loaders: Loaders) -> None:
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
        data = loaders.us_screening_basics(int(universe_size))
        if data is not None and not data.empty:
            for column in ("ROE", "OpMargin", "DebtRatio", "PEG", "EPSGrowth"):
                data[column] = float("nan")
    else:
        data = loaders.screening_data(region, int(universe_size))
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
                details = loaders.us_screening_details(entries)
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

