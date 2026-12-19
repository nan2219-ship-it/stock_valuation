"""Detailed financial statements and ratio tables page."""
from __future__ import annotations

import numpy as np
import pandas as pd
import streamlit as st

import data_sources as ds
from ..defaults import CURRENT_YEAR, _latest, _latest_any, _series, compute_defaults
from ..formatting import _set_currency, fmt_eok, fmt_pct, unit_label, unit_scale


INCOME_ROWS = [
    ("TotalRevenue", "매출액"),
    ("GrossProfit", "매출총이익"),
    ("OperatingIncome", "영업이익"),
    ("EBITDA", "EBITDA"),
    ("ReconciledDepreciation", "감가상각비"),
    ("PretaxIncome", "세전이익"),
    ("TaxProvision", "법인세비용"),
    ("NetIncome", "당기순이익"),
    ("NetIncomeCommonStockholders", "지배주주순이익"),
]



BALANCE_ROWS = [
    ("TotalAssets", "자산총계"),
    ("CurrentAssets", "유동자산"),
    ("CashAndCashEquivalents", "현금성자산"),
    ("AccountsReceivable", "매출채권"),
    ("Inventory", "재고자산"),
    ("NetPPE", "유형자산"),
    ("TotalLiabilities", "부채총계(추정)"),
    ("TotalDebt", "이자부부채"),
    ("CurrentLiabilities", "유동부채"),
    ("LongTermDebt", "장기차입금"),
    ("StockholdersEquity", "자본총계"),
]



CASHFLOW_ROWS = [
    ("OperatingCashFlow", "영업활동현금흐름"),
    ("CapitalExpenditure", "설비투자(Capex)"),
    ("FreeCashFlow", "잉여현금흐름(FCF)"),
]



def _format_period(index_value, quarterly: bool) -> str:
    timestamp = pd.Timestamp(index_value)
    if quarterly:
        return f"{timestamp.year}.{(timestamp.month - 1) // 3 + 1}Q"
    if timestamp.month == 12:
        return f"{timestamp.year}.12"
    return f"{timestamp.year}.{timestamp.month:02d}"



def statement_table(
    df: pd.DataFrame | None,
    row_defs: list[tuple[str, str]],
    periods: int,
    quarterly: bool,
) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()

    work = df.copy()
    if "TotalAssets" in work.columns and "StockholdersEquity" in work.columns:
        work["TotalLiabilities"] = work["TotalAssets"] - work["StockholdersEquity"]
    if "EBITDA" not in work.columns and {"OperatingIncome", "ReconciledDepreciation"} <= set(work.columns):
        work["EBITDA"] = work["OperatingIncome"] + work["ReconciledDepreciation"]

    series: dict[str, pd.Series] = {}
    for field, label in row_defs:
        if field in work.columns:
            values = pd.to_numeric(work[field], errors="coerce").dropna()
            if not values.empty:
                series[label] = values

    if not series:
        return pd.DataFrame()

    table = pd.DataFrame(series).T
    table = table.sort_index(axis=1).iloc[:, -periods:]
    table.columns = [_format_period(column, quarterly) for column in table.columns]
    return table / unit_scale()



def ratio_table(df: pd.DataFrame | None, quarterly: bool) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()

    revenue = _series(df, "TotalRevenue")
    ebit = _series(df, "OperatingIncome")
    net_income = _series(df, "NetIncome")
    ebitda = _series(df, "EBITDA")
    if ebitda.empty:
        ebitda = ebit + _series(df, "ReconciledDepreciation")
    assets = _series(df, "TotalAssets")
    equity = _series(df, "StockholdersEquity")
    current_assets = _series(df, "CurrentAssets")
    current_liabilities = _series(df, "CurrentLiabilities")
    free_cash_flow = _series(df, "FreeCashFlow")
    interest = _series(df, "InterestExpense")

    metrics = {
        "매출 성장률(YoY)": revenue.pct_change(fill_method=None),
        "영업이익률": ebit / revenue,
        "순이익률": net_income / revenue,
        "EBITDA 마진": ebitda / revenue,
        "ROE": net_income / equity,
        "ROA": net_income / assets,
        "부채비율": (assets - equity) / equity,
        "유동비율": current_assets / current_liabilities,
        "FCF 마진": free_cash_flow / revenue,
        "이자보상배율": ebit / interest,
    }
    table = pd.DataFrame(metrics).T.sort_index(axis=1)
    table = table.replace([np.inf, -np.inf], np.nan)
    table.columns = [_format_period(column, quarterly) for column in table.columns]
    return table



def format_ratio_table(table: pd.DataFrame) -> pd.DataFrame:
    display = pd.DataFrame(index=table.index, columns=table.columns, dtype=object)
    for label in table.index:
        for column in table.columns:
            value = table.loc[label, column]
            if pd.isna(value):
                display.loc[label, column] = "-"
            elif label in {"유동비율", "이자보상배율"}:
                display.loc[label, column] = f"{value:.2f}배"
            else:
                display.loc[label, column] = f"{value * 100:.2f}%"
    return display



NAVER_UNITS = {
    "매출액": "매출액(억원)",
    "영업이익": "영업이익(억원)",
    "당기순이익": "당기순이익(억원)",
    "지배주주순이익": "지배주주순이익(억원)",
    "비지배주주순이익": "비지배주주순이익(억원)",
}



NAVER_PERCENT = {"영업이익률", "순이익률", "ROE", "부채비율", "당좌비율", "유보율"}



NAVER_MULTIPLE = {"PER", "PBR"}



NAVER_WON = {"EPS", "BPS", "주당배당금"}



def naver_display(df: pd.DataFrame, consensus: set[str]) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    labels = [NAVER_UNITS.get(item, item) for item in df.index]
    columns = [f"{column}{' (E)' if column in consensus else ''}" for column in df.columns]
    display = pd.DataFrame(index=labels, columns=columns, dtype=object)
    for item, label in zip(df.index, labels):
        for column, display_column in zip(df.columns, columns):
            value = df.loc[item, column]
            if pd.isna(value):
                text = "-"
            elif item in NAVER_PERCENT:
                text = f"{value:.2f}%"
            elif item in NAVER_MULTIPLE:
                text = f"{value:.2f}배"
            elif item in NAVER_WON:
                text = f"{value:,.0f}원"
            else:
                text = f"{value:,.0f}"
            display.loc[label, display_column] = text
    return display



def yoy(df: pd.DataFrame | None, column: str) -> float:
    series = _series(df, column).dropna().sort_index()
    if len(series) < 2 or series.iloc[-2] == 0:
        return float("nan")
    return float(series.iloc[-1] / series.iloc[-2] - 1)



def render_financials(bundle: ds.StockBundle) -> None:
    profile = bundle.profile
    _set_currency(profile.currency)
    defaults = compute_defaults(bundle)

    st.title("📑 세부 재무 정보")
    st.caption(f"{profile.name} ({profile.code}) · 단위: {unit_label()}")

    if bundle.annual is None or bundle.annual.empty:
        st.warning("Yahoo Finance 상세 재무제표를 불러오지 못했습니다.")
    elif int(pd.Timestamp(bundle.annual.index[-1]).year) < CURRENT_YEAR - 1:
        st.warning("최근 회계연도 재무제표가 없습니다. 데이터가 오래되었을 수 있습니다.")

    st.subheader("최근 연간 주요 지표")
    first_row = st.columns(5)
    first_row[0].metric("매출액", fmt_eok(defaults["revenue"]), border=True)
    first_row[1].metric("영업이익", fmt_eok(defaults["ebit"]), border=True)
    first_row[2].metric("당기순이익", fmt_eok(defaults["net_income"]), border=True)
    first_row[3].metric("EBITDA", fmt_eok(defaults["ebitda"]), border=True)
    first_row[4].metric("FCF", fmt_eok(_latest(bundle.annual, "FreeCashFlow")), border=True)

    total_assets = _latest_any([bundle.quarterly, bundle.annual], "TotalAssets")
    if pd.notna(total_assets) and pd.notna(defaults["equity"]) and defaults["equity"] > 0:
        debt_ratio = (total_assets - defaults["equity"]) / defaults["equity"]
    else:
        debt_ratio = float("nan")

    second_row = st.columns(5)
    second_row[0].metric("자산총계", fmt_eok(total_assets), border=True)
    second_row[1].metric("자본총계", fmt_eok(defaults["equity"]), border=True)
    second_row[2].metric("현금성자산", fmt_eok(defaults["cash"]), border=True)
    second_row[3].metric("순차입금", fmt_eok(defaults["net_debt"]), border=True)
    second_row[4].metric("부채비율", fmt_pct(debt_ratio), border=True)

    st.divider()
    period = st.radio("기간", ["연간", "분기"], horizontal=True, key="financial_period")
    quarterly = period == "분기"
    raw = bundle.quarterly if quarterly else bundle.annual
    periods = 8 if quarterly else 6

    tabs = st.tabs(["손익계산서", "재무상태표", "현금흐름표", "주요 재무비율", "네이버 요약"])

    with tabs[0]:
        table = statement_table(raw, INCOME_ROWS, periods, quarterly)
        if table.empty:
            st.info("손익계산서 데이터가 없습니다.")
        else:
            st.dataframe(table.style.format("{:,.0f}", na_rep="-"), width="stretch")
            st.download_button(
                "CSV 다운로드",
                table.to_csv().encode("utf-8-sig"),
                file_name=f"{profile.code}_income_{period}.csv",
                mime="text/csv",
            )

    with tabs[1]:
        table = statement_table(raw, BALANCE_ROWS, periods, quarterly)
        if table.empty:
            st.info("재무상태표 데이터가 없습니다.")
        else:
            st.dataframe(table.style.format("{:,.0f}", na_rep="-"), width="stretch")
            st.caption("부채총계(추정) = 자산총계 - 자본총계, 이자부부채 = TotalDebt")
            st.download_button(
                "CSV 다운로드",
                table.to_csv().encode("utf-8-sig"),
                file_name=f"{profile.code}_balance_{period}.csv",
                mime="text/csv",
            )

    with tabs[2]:
        table = statement_table(raw, CASHFLOW_ROWS, periods, quarterly)
        if table.empty:
            st.info("현금흐름표 데이터가 없습니다.")
        else:
            st.dataframe(table.style.format("{:,.0f}", na_rep="-"), width="stretch")
            st.caption("설비투자(Capex)는 현금 유출이므로 음수로 표시됩니다.")
            st.download_button(
                "CSV 다운로드",
                table.to_csv().encode("utf-8-sig"),
                file_name=f"{profile.code}_cashflow_{period}.csv",
                mime="text/csv",
            )

    with tabs[3]:
        ratios = ratio_table(raw, quarterly)
        if ratios.empty:
            st.info("재무비율을 계산할 데이터가 없습니다.")
        else:
            st.dataframe(format_ratio_table(ratios), width="stretch")
            st.caption("ROE/ROA는 기말 잔액 기준, 매출 성장률은 전기 대비입니다.")

    with tabs[4]:
        if str(profile.market).upper() == "US":
            st.info(
                "미국 주식은 네이버 요약/컨센서스 대신 Yahoo Finance 재무제표를 "
                "사용합니다. 위의 손익·재무상태·현금흐름 표를 확인하세요."
            )
        else:
            naver_df = bundle.naver_quarterly if quarterly else bundle.naver_annual
            naver_consensus = (
                bundle.naver_quarterly_consensus
                if quarterly
                else bundle.naver_consensus
            )
            if naver_df is None or naver_df.empty:
                st.info("네이버 요약 데이터가 없습니다.")
            else:
                st.dataframe(naver_display(naver_df, naver_consensus), width="stretch")
                st.caption("(E)는 컨센서스 추정치입니다.")

    with st.expander("원본 데이터 확인"):
        st.caption("Yahoo Finance 원본 통화 기준입니다. (미국: USD, 한국: KRW)")
        st.write("연간 재무제표 (Yahoo Finance)")
        st.dataframe(bundle.annual.tail(6), width="stretch")
        st.write("분기 재무제표 (Yahoo Finance)")
        st.dataframe(bundle.quarterly.tail(8), width="stretch")

