"""Default valuation assumptions, industry classification, PEGR and DDM helpers."""
from __future__ import annotations

import numpy as np
import pandas as pd

import valuation as val
from .formatting import fmt_multiple


CURRENT_YEAR = pd.Timestamp.today().year


SECTOR_EBITDA_BANDS = [
    (("semiconductor",), 0.30, "반도체"),
    (("technology hardware", "computer hardware", "storage"), 0.22, "IT 하드웨어"),
    (("software", "internet", "information technology services"), 0.18, "소프트웨어·인터넷"),
    (("auto manufacturers", "auto parts"), 0.22, "자동차"),
    (("chemical",), 0.30, "화학·소재"),
    (("steel", "metals"), 0.30, "철강·금속"),
    (("oil & gas", "refining"), 0.35, "에너지·정유"),
    (("marine shipping", "shipping", "airlines"), 0.35, "해운·운송"),
    (("utilities",), 0.10, "유틸리티"),
    (("telecom",), 0.10, "통신"),
    (("packaged foods", "beverages", "household"), 0.10, "필수소비재"),
    (("drug manufacturers", "biotechnology", "medical"), 0.22, "제약·바이오"),
    (("retail", "discount stores"), 0.15, "유통"),
]



def ebitda_cycle_default(bundle: ds.StockBundle) -> tuple[float, str]:
    """Return a heuristic +/- EBITDA cycle band and its label."""
    industry = str(getattr(bundle.profile, "industry", "") or "").lower()
    for keywords, band, label in SECTOR_EBITDA_BANDS:
        if any(keyword in industry for keyword in keywords):
            return band, f"{label} · ±{band * 100:.0f}%"
    market = str(bundle.profile.market).upper()
    if market == "KOSDAQ":
        return 0.20, "KOSDAQ 시장 기본 (업종 정보 없음) · ±20%"
    if market == "KOSPI":
        return 0.15, "KOSPI 시장 기본 (업종 정보 없음) · ±15%"
    if industry:
        return 0.15, f"{bundle.profile.industry} · 기본 ±15%"
    return 0.15, "업종 정보 없음 · 기본 ±15%"



def ebitda_volatility(bundle: ds.StockBundle) -> tuple[float, list[float]]:
    """Return sample stdev of recent YoY EBITDA changes and the changes."""
    annual = bundle.annual
    if annual is None or annual.empty or "EBITDA" not in annual.columns:
        return float("nan"), []
    series = pd.to_numeric(annual["EBITDA"], errors="coerce").dropna().sort_index()
    series = series[series > 0].tail(6)
    changes = series.pct_change().dropna()
    if len(changes) < 2:
        return float("nan"), changes.tolist()
    return float(np.std(changes, ddof=1)), changes.tolist()



def _clip(value: float, low: float, high: float, fallback: float) -> float:
    if value is None or pd.isna(value):
        return fallback
    return float(min(max(value, low), high))



def _latest(df: pd.DataFrame | None, column: str) -> float:
    if df is None or df.empty or column not in df.columns:
        return float("nan")
    series = pd.to_numeric(df[column], errors="coerce").dropna()
    if series.empty:
        return float("nan")
    return float(series.sort_index().iloc[-1])



def _latest_any(frames: list[pd.DataFrame], column: str) -> float:
    for frame in frames:
        value = _latest(frame, column)
        if not pd.isna(value):
            return value
    return float("nan")



def _status_multiple(value: float, reason: str) -> tuple[str, str]:
    """Format a multiple, or N/M with the reason it is unavailable."""
    if value is None or pd.isna(value):
        return "N/M", reason
    return fmt_multiple(value), ""



FINANCIAL_KEYWORDS = (
    "은행", "보험", "증권", "금융", "bank", "insurance", "financial",
    "capital markets", "asset management",
)



REIT_KEYWORDS = ("리츠", "부동산", "reit", "real estate")



BIOTECH_KEYWORDS = (
    "바이오", "제약", "biotech", "biotechnology", "pharmaceutical", "drug",
)



CYCLICAL_KEYWORDS = (
    "반도체", "화학", "철강", "조선", "해운", "정유", "semiconductor",
    "chemical", "steel", "shipbuilding", "shipping", "oil", "gas", "materials",
)



def classify_industry(industry: str) -> str:
    """Map a free-text industry label to a broad valuation regime."""
    text = str(industry or "").lower()
    if any(keyword in text for keyword in FINANCIAL_KEYWORDS):
        return "financial"
    if any(keyword in text for keyword in REIT_KEYWORDS):
        return "reit"
    if any(keyword in text for keyword in BIOTECH_KEYWORDS):
        return "biotech"
    if any(keyword in text for keyword in CYCLICAL_KEYWORDS):
        return "cyclical"
    return "other"


INDUSTRY_LABELS: dict[str, str] = {
    "financial": "금융",
    "reit": "리츠",
    "biotech": "바이오/제약",
    "cyclical": "경기민감",
    "other": "일반",
}


def industry_label(industry: str) -> str:
    """Return a Korean display label for the classified valuation regime."""
    return INDUSTRY_LABELS.get(classify_industry(industry), "일반")



def tangible_equity(
    bundle: ds.StockBundle, defaults: dict[str, float]
) -> float:
    """Book equity excluding goodwill and other intangibles."""
    equity = defaults.get("equity", float("nan"))
    if pd.isna(equity):
        return float("nan")
    intangibles = _latest_any(
        [bundle.quarterly, bundle.annual], "GoodwillAndOtherIntangibleAssets"
    )
    if pd.isna(intangibles):
        parts = [
            value
            for value in (
                _latest_any([bundle.quarterly, bundle.annual], "Goodwill"),
                _latest_any([bundle.quarterly, bundle.annual], "IntangibleAssets"),
            )
            if pd.notna(value)
        ]
        intangibles = sum(parts) if parts else 0.0
    return float(equity) - float(intangibles)



def ddm_reference(
    bundle: ds.StockBundle, defaults: dict[str, float]
) -> tuple[float, str]:
    """Simple Gordon DDM value for dividend-paying financials."""
    dividend = bundle.metrics.get("dividend", float("nan"))
    ke = defaults.get("ke", float("nan"))
    growth = defaults.get("terminal_growth", float("nan"))
    if (
        pd.notna(dividend)
        and dividend > 0
        and pd.notna(ke)
        and pd.notna(growth)
        and ke > growth
    ):
        value = float(dividend) * (1 + growth) / (ke - growth)
        return value, f"Ke {ke * 100:.1f}% · g {growth * 100:.1f}%"
    return float("nan"), ""



def forward_metrics(
    bundle: ds.StockBundle, defaults: dict[str, float], price: float
) -> tuple[int, list[tuple[str, float]]]:
    """Forward PER/PBR/EV-EBITDA using the current-year consensus."""
    year = int(defaults.get("base_year", CURRENT_YEAR))
    eps = defaults.get("consensus_eps", float("nan"))
    bps = defaults.get("consensus_bps", float("nan"))
    ebitda = defaults.get("consensus_ebitda", float("nan"))
    net_debt = defaults.get("net_debt", float("nan"))
    market_cap = bundle.profile.market_cap
    rows: list[tuple[str, float]] = []
    if pd.notna(price) and price > 0 and pd.notna(eps) and eps > 0:
        rows.append(("PER", price / eps))
    if pd.notna(price) and price > 0 and pd.notna(bps) and bps > 0:
        rows.append(("PBR", price / bps))
    if (
        pd.notna(market_cap)
        and market_cap > 0
        and pd.notna(net_debt)
        and pd.notna(ebitda)
        and ebitda > 0
    ):
        rows.append(("EV/EBITDA", (market_cap + net_debt) / ebitda))
    return year, rows



def alternative_multiples(
    bundle: ds.StockBundle, defaults: dict[str, float]
) -> list[tuple[str, str]]:
    """Fallback multiples used when PER/PBR/EV/EBITDA are unavailable."""
    market_cap = bundle.profile.market_cap
    if pd.isna(market_cap) or market_cap <= 0:
        return []
    revenue = defaults.get("revenue", float("nan"))
    ebit = defaults.get("ebit", float("nan"))
    net_debt = defaults.get("net_debt", float("nan"))
    total_assets = _latest_any([bundle.quarterly, bundle.annual], "TotalAssets")
    values: list[tuple[str, str]] = []
    if pd.notna(revenue) and revenue > 0:
        values.append(("P/S", fmt_multiple(market_cap / revenue)))
        if pd.notna(net_debt):
            values.append(
                ("EV/Sales", fmt_multiple((market_cap + net_debt) / revenue))
            )
    if pd.notna(total_assets) and total_assets > 0:
        values.append(("P/A", fmt_multiple(market_cap / total_assets)))
    if pd.notna(ebit) and ebit > 0 and pd.notna(net_debt):
        values.append(("EV/EBIT", fmt_multiple((market_cap + net_debt) / ebit)))
    tangible = tangible_equity(bundle, defaults)
    if pd.notna(tangible) and tangible > 0:
        values.append(("P/TBV", fmt_multiple(market_cap / tangible)))
    return values



ALTERNATIVE_HELP = {
    "P/S": "시가총액 ÷ 매출. 적자·저마진 기업의 상대가치 참고 지표",
    "EV/Sales": "(시가총액 + 순차입금) ÷ 매출. EBITDA가 음수일 때 유용",
    "P/A": "시가총액 ÷ 총자산. 자본잠식 기업의 자산 대비 평가",
    "EV/EBIT": "(시가총액 + 순차입금) ÷ 영업이익. EBITDA 대신 EBIT 기준",
    "P/TBV": "시가총액 ÷ 유형자본(자기자본 − 무형자산). 무형자산이 큰 기업 보조",
}



PER_ALT_REASONS = {
    "P/S": "EPS 적자 → PER 대신 매출 기준",
    "EV/Sales": "이익 적자 → PER 대신 기업가치/매출 기준",
}



PBR_ALT_REASONS = {
    "P/S": "자본잠식 → PBR 대신 매출 기준",
    "P/A": "자본잠식 → PBR 대신 총자산 기준",
    "P/TBV": "무형자산 제외 유형자본 기준",
}



EV_ALT_REASONS = {
    "P/S": "EBITDA 적자 → EV/EBITDA 대신 매출 기준",
    "EV/Sales": "EBITDA 적자 → 기업가치/매출 기준",
    "EV/EBIT": "EBITDA 음수 → EBIT 기준",
}



def _series(df: pd.DataFrame | None, column: str) -> pd.Series:
    if df is None or df.empty or column not in df.columns:
        return pd.Series(dtype=float)
    return pd.to_numeric(df[column], errors="coerce")


def yoy(df: pd.DataFrame | None, column: str) -> float:
    """Return latest year-over-year growth rate for `column`."""
    series = _series(df, column).dropna().sort_index()
    if len(series) < 2 or series.iloc[-2] == 0:
        return float("nan")
    return float(series.iloc[-1] / series.iloc[-2] - 1)



def _ebitda_series(frame: pd.DataFrame | None) -> pd.Series:
    """EBITDA series, falling back to OperatingIncome + D&A when Yahoo omits it."""
    if frame is None or frame.empty:
        return pd.Series(dtype=float)
    index = frame.index
    ebitda = (
        pd.to_numeric(frame["EBITDA"], errors="coerce")
        if "EBITDA" in frame.columns
        else pd.Series(float("nan"), index=index, dtype=float)
    )
    ebit = (
        pd.to_numeric(frame["OperatingIncome"], errors="coerce")
        if "OperatingIncome" in frame.columns
        else pd.Series(float("nan"), index=index, dtype=float)
    )
    depreciation = (
        pd.to_numeric(frame["ReconciledDepreciation"], errors="coerce")
        if "ReconciledDepreciation" in frame.columns
        else pd.Series(float("nan"), index=index, dtype=float)
    )
    derived = ebit + depreciation
    return ebitda.fillna(derived).dropna().sort_index()



def _naver_actual(bundle: ds.StockBundle, item: str) -> float:
    df = bundle.naver_annual
    if df is None or df.empty or item not in df.index:
        return float("nan")
    columns = [c for c in df.columns if c not in bundle.naver_consensus]
    if not columns:
        return float("nan")
    series = pd.to_numeric(df.loc[item, columns], errors="coerce").dropna()
    return float(series.iloc[-1]) if not series.empty else float("nan")



def _naver_consensus_value(bundle: ds.StockBundle, item: str, year: int) -> float:
    """Return a consensus value for a fiscal year (Naver units: 억원)."""
    df = bundle.naver_annual
    if df is None or df.empty or item not in df.index:
        return float("nan")
    for column in df.columns:
        if column not in bundle.naver_consensus:
            continue
        try:
            column_year = int(str(column).split(".")[0])
        except (TypeError, ValueError):
            continue
        if column_year == year:
            value = df.loc[item, column]
            return float(value) if pd.notna(value) else float("nan")
    return float("nan")



def compute_defaults(bundle: ds.StockBundle) -> dict[str, float]:
    """Derive sensible valuation defaults from the latest statements."""
    annual, quarterly = bundle.annual, bundle.quarterly
    profile, metrics = bundle.profile, bundle.metrics
    naver_us = getattr(bundle, "naver_us_financials", {}) or {}

    def naver_us_value(key: str) -> float:
        value = naver_us.get(key, float("nan"))
        return float(value) if pd.notna(value) else float("nan")

    shares = profile.shares
    if pd.isna(shares) or shares <= 0:
        shares = _latest(annual, "DilutedAverageShares")
    if (pd.isna(shares) or shares <= 0) and pd.notna(profile.market_cap) and pd.notna(profile.price) and profile.price > 0:
        shares = profile.market_cap / profile.price
    if pd.isna(shares) or shares <= 0:
        shares = naver_us_value("BasicAverageShares")

    revenue = _latest(annual, "TotalRevenue")
    if pd.isna(revenue):
        revenue = _latest(annual, "OperatingRevenue")
    if pd.isna(revenue):
        gross_profit = _latest(annual, "GrossProfit")
        cost_of_revenue = _latest(annual, "CostOfRevenue")
        if pd.notna(gross_profit) and pd.notna(cost_of_revenue):
            revenue = gross_profit + cost_of_revenue
    if pd.isna(revenue):
        revenue = _naver_actual(bundle, "매출액") * 1e8
    if pd.isna(revenue):
        revenue = naver_us_value("TotalRevenue")

    ebit = _latest(annual, "OperatingIncome")
    if pd.isna(ebit):
        ebit = _naver_actual(bundle, "영업이익") * 1e8
    if pd.isna(ebit):
        ebit = naver_us_value("OperatingIncome")

    net_income = _latest(annual, "NetIncome")
    if pd.isna(net_income):
        net_income = _naver_actual(bundle, "당기순이익") * 1e8
    if pd.isna(net_income):
        net_income = naver_us_value("NetIncome")

    depreciation = _latest(annual, "ReconciledDepreciation")
    if pd.isna(depreciation):
        depreciation = naver_us_value("ReconciledDepreciation")
    if pd.isna(depreciation):
        depreciation = 0.0

    capex = _latest(annual, "CapitalExpenditure")
    if pd.isna(capex):
        capex = naver_us_value("CapitalExpenditure")
    capex = abs(capex) if pd.notna(capex) else 0.0

    annual_ebitda_series = _ebitda_series(annual)
    ebitda = (
        float(annual_ebitda_series.iloc[-1])
        if not annual_ebitda_series.empty
        else ebit + depreciation
    )
    if pd.isna(ebitda):
        ebitda = naver_us_value("EBITDA")

    equity = _latest_any([quarterly, annual], "StockholdersEquity")
    if pd.isna(equity):
        total_assets = _latest_any([quarterly, annual], "TotalAssets")
        total_liabilities = _latest_any(
            [quarterly, annual], "TotalLiabilitiesNetMinorityInterest"
        )
        if pd.isna(total_liabilities):
            total_liabilities = _latest_any([quarterly, annual], "TotalLiabilities")
        if pd.notna(total_assets) and pd.notna(total_liabilities):
            equity = total_assets - total_liabilities
    if pd.isna(equity):
        bps = metrics.get("bps", float("nan"))
        if pd.notna(bps) and pd.notna(shares):
            equity = bps * shares
    if pd.isna(equity):
        equity = naver_us_value("StockholdersEquity")

    debt = _latest_any([quarterly, annual], "TotalDebt")
    if pd.isna(debt):
        debt_ratio = _naver_actual(bundle, "부채비율")
        if pd.notna(debt_ratio) and pd.notna(equity):
            debt = equity * debt_ratio / 100
    if pd.isna(debt):
        debt = naver_us_value("TotalDebt")

    cash = _latest_any([quarterly, annual], "CashCashEquivalentsAndShortTermInvestments")
    if pd.isna(cash):
        cash = _latest_any([quarterly, annual], "CashAndCashEquivalents")
    if pd.isna(cash):
        cash = naver_us_value("CashCashEquivalentsAndShortTermInvestments")
    if pd.isna(cash):
        cash = 0.0

    net_debt = (debt if pd.notna(debt) else 0.0) - cash
    minority_raw = _latest_any([quarterly, annual], "MinorityInterest")
    minority_interest = (
        float(minority_raw)
        if pd.notna(minority_raw) and minority_raw > 0
        else 0.0
    )

    # --- margins ---------------------------------------------------------
    ebit_margin = ebit / revenue if pd.notna(revenue) and revenue > 0 and pd.notna(ebit) else 0.10
    margin_history: list[float] = []
    if annual is not None and not annual.empty:
        for _, row in annual.sort_index().iterrows():
            past_revenue = row.get("TotalRevenue")
            past_ebit = row.get("OperatingIncome")
            if (
                pd.notna(past_revenue)
                and past_revenue > 0
                and pd.notna(past_ebit)
            ):
                margin_history.append(float(past_ebit) / float(past_revenue))
    sector = classify_industry(profile.industry)
    margin_3y_mean = (
        float(np.mean(margin_history[-3:])) if margin_history else ebit_margin
    )
    margin_5y_median = (
        float(np.median(margin_history[-5:])) if margin_history else ebit_margin
    )
    if sector == "cyclical" and len(margin_history) >= 3:
        normalized_margin = margin_5y_median
        normalized_margin_basis = f"경기민감 {min(len(margin_history), 5)}년 중앙값"
    elif margin_history:
        normalized_margin = float(np.median(margin_history[-3:]))
        normalized_margin_basis = f"최근 {min(len(margin_history), 3)}년 중앙값"
    else:
        normalized_margin = ebit_margin
        normalized_margin_basis = "최근 영업이익률"
    normalized_margin = float(np.clip(normalized_margin, -1.0, 1.0))
    da_pct = depreciation / revenue if pd.notna(revenue) and revenue > 0 else 0.0
    capex_pct_latest = capex / revenue if pd.notna(revenue) and revenue > 0 else 0.0
    capex_ratios: list[float] = []
    if annual is not None and not annual.empty:
        for _, row in annual.tail(3).iterrows():
            past_revenue = row.get("TotalRevenue")
            past_capex = row.get("CapitalExpenditure")
            if (
                pd.notna(past_revenue)
                and past_revenue > 0
                and pd.notna(past_capex)
            ):
                capex_ratios.append(abs(float(past_capex)) / float(past_revenue))
    capex_pct = (
        float(np.mean(capex_ratios)) if len(capex_ratios) >= 2 else capex_pct_latest
    )

    nwc_ratios: list[float] = []
    for _, row in annual.tail(3).iterrows():
        row_revenue = row.get("TotalRevenue")
        current_assets = row.get("CurrentAssets")
        current_liabilities = row.get("CurrentLiabilities")
        if (
            pd.notna(row_revenue)
            and row_revenue > 0
            and pd.notna(current_assets)
            and pd.notna(current_liabilities)
        ):
            nwc_ratios.append((current_assets - current_liabilities) / row_revenue)
    nwc_pct = float(np.mean(nwc_ratios)) if nwc_ratios else 0.0
    nwc_pct = _clip(nwc_pct, -0.5, 0.5, 0.0)

    # --- growth ----------------------------------------------------------
    revenue_series = _series(annual, "TotalRevenue").dropna().sort_index()
    if len(revenue_series) >= 2:
        first, last = revenue_series.iloc[0], revenue_series.iloc[-1]
        span_years = (revenue_series.index[-1] - revenue_series.index[0]).days / 365.25
        if first > 0 and span_years > 0:
            growth = (last / first) ** (1 / span_years) - 1
        else:
            growth = 0.03
    else:
        growth = 0.03
    growth = _clip(growth, -0.10, 0.30, 0.03)

    # --- current-year consensus ------------------------------------------
    us_consensus = getattr(bundle, "consensus", {}) or {}
    forecast_year = (
        int(pd.Timestamp(annual.index[-1]).year) + 1
        if annual is not None and not annual.empty
        else CURRENT_YEAR
    )
    if us_consensus:
        try:
            forecast_year = int(us_consensus.get("year") or forecast_year)
        except (TypeError, ValueError):
            pass
        consensus_revenue = float(us_consensus.get("revenue", float("nan")))
        consensus_ebit = float(us_consensus.get("ebit", float("nan")))
        consensus_growth = float(us_consensus.get("growth", float("nan")))
        consensus_margin = float(us_consensus.get("margin", float("nan")))
        consensus_source = str(us_consensus.get("source", "Yahoo"))
    else:
        consensus_revenue = _naver_consensus_value(bundle, "매출액", forecast_year) * 1e8
        consensus_ebit = _naver_consensus_value(bundle, "영업이익", forecast_year) * 1e8
        consensus_growth = (
            consensus_revenue / revenue - 1
            if pd.notna(revenue) and revenue > 0 and pd.notna(consensus_revenue) and consensus_revenue > 0
            else float("nan")
        )
        consensus_margin = (
            consensus_ebit / consensus_revenue
            if pd.notna(consensus_revenue) and consensus_revenue > 0 and pd.notna(consensus_ebit)
            else float("nan")
        )
        consensus_source = "Naver"
    # Ignore obviously broken consensus rows and fall back to historical data.
    has_consensus = (
        pd.notna(consensus_revenue)
        and consensus_revenue > 0
        and pd.notna(consensus_ebit)
        and pd.notna(consensus_growth)
        and -0.5 <= consensus_growth <= 3.0
        and pd.notna(consensus_margin)
        and -0.5 <= consensus_margin <= 0.8
    )
    if not has_consensus:
        consensus_revenue = consensus_ebit = consensus_growth = consensus_margin = float("nan")

    # --- tax rate --------------------------------------------------------
    tax_rates: list[float] = []
    for _, row in annual.tail(5).iterrows():
        pretax = row.get("PretaxIncome")
        tax = row.get("TaxProvision")
        if pd.notna(pretax) and pd.notna(tax) and pretax > 0:
            tax_rates.append(tax / pretax)
    average_tax = float(np.mean(tax_rates[-3:])) if tax_rates else float("nan")
    # 세액공제 등으로 유효세율이 비정상적으로 낮으면 법인세율 22%를 기본값으로 사용
    tax_rate = average_tax if pd.notna(average_tax) and 0.10 <= average_tax <= 0.40 else 0.22

    # --- LTM / 정상화 EBITDA ---------------------------------------------
    ebitda_ltm = ebitda
    quarterly_ebitda = _ebitda_series(quarterly)
    if len(quarterly_ebitda) >= 4:
        ebitda_ltm = float(quarterly_ebitda.tail(4).sum())

    ebitda_3y = (
        float(annual_ebitda_series.tail(3).mean())
        if len(annual_ebitda_series) >= 2
        else ebitda
    )

    # 5-year mid-cycle EBITDA: average margin applied to current revenue.
    ebitda_margins: list[float] = []
    if annual is not None and not annual.empty and "TotalRevenue" in annual.columns:
        for date, past_ebitda in annual_ebitda_series.tail(5).items():
            past_revenue = annual.loc[date, "TotalRevenue"]
            if (
                pd.notna(past_revenue)
                and past_revenue > 0
                and pd.notna(past_ebitda)
            ):
                ebitda_margins.append((past_ebitda / past_revenue, past_ebitda))
    if len(ebitda_margins) >= 2:
        midcycle_margin = float(np.mean([item[0] for item in ebitda_margins]))
        ebitda_midcycle = midcycle_margin * revenue if pd.notna(revenue) else ebitda_3y
    else:
        ebitda_midcycle = ebitda_3y

    # --- ROE / payout ----------------------------------------------------
    equity_series = _series(annual, "StockholdersEquity").dropna().sort_index()
    if len(equity_series) >= 2:
        average_equity = float((equity_series.iloc[-1] + equity_series.iloc[-2]) / 2)
    else:
        average_equity = equity
    roe = (
        net_income / average_equity
        if pd.notna(average_equity) and average_equity > 0 and pd.notna(net_income)
        else float("nan")
    )
    if pd.isna(roe):
        roe = _naver_actual(bundle, "ROE") / 100
    if pd.isna(roe):
        roe = naver_us_value("ROE")
    roe = _clip(roe, -0.20, 0.60, 0.10)

    dps = metrics.get("dividend", float("nan"))
    eps = _naver_actual(bundle, "EPS")
    if pd.isna(eps):
        eps = metrics.get("eps", float("nan"))
    if pd.isna(eps):
        eps = naver_us_value("BasicEPS")
    payout = dps / eps if pd.notna(dps) and pd.notna(eps) and eps > 0 else 0.20
    payout = _clip(payout, 0.0, 1.0, 0.20)

    # --- consensus anchors for RIM / EV/EBITDA ---------------------------
    equity_annual = _latest(annual, "StockholdersEquity")
    if pd.isna(equity_annual) or equity_annual <= 0:
        equity_annual = equity
    if us_consensus:
        consensus_net_income = float(
            us_consensus.get("net_income", float("nan"))
        )
        consensus_eps = float(us_consensus.get("eps", float("nan")))
        consensus_bps = float(us_consensus.get("bps", float("nan")))
        consensus_dps = float(us_consensus.get("dps", float("nan")))
        consensus_payout = float(us_consensus.get("payout", float("nan")))
    else:
        consensus_net_income = _naver_consensus_value(bundle, "당기순이익", forecast_year) * 1e8
        consensus_eps = _naver_consensus_value(bundle, "EPS", forecast_year)
        consensus_bps = _naver_consensus_value(bundle, "BPS", forecast_year)
        consensus_dps = _naver_consensus_value(bundle, "주당배당금", forecast_year)
        consensus_payout = (
            consensus_dps / consensus_eps
            if pd.notna(consensus_dps)
            and pd.notna(consensus_eps)
            and consensus_eps > 0
            and consensus_dps >= 0
            else float("nan")
        )
    has_consensus_rim = (
        pd.notna(consensus_net_income)
        and consensus_net_income > 0
        and pd.notna(equity_annual)
        and equity_annual > 0
    )
    rim_book_value = equity_annual if has_consensus_rim else equity
    rim_roe_start = (
        consensus_net_income / rim_book_value if has_consensus_rim else roe
    )
    rim_roe_start_average = roe
    if has_consensus_rim:
        average_payout = (
            consensus_payout
            if pd.notna(consensus_payout) and 0 <= consensus_payout <= 1
            else payout
        )
        projected_equity = rim_book_value + consensus_net_income * (
            1 - average_payout
        )
        average_equity = (rim_book_value + projected_equity) / 2
        if average_equity > 0:
            rim_roe_start_average = consensus_net_income / average_equity
    rim_payout = (
        consensus_payout
        if has_consensus_rim
        and pd.notna(consensus_payout)
        and 0.0 <= consensus_payout <= 1.0
        else payout
    )
    consensus_ebitda = (
        consensus_ebit + da_pct * consensus_revenue
        if has_consensus
        and pd.notna(consensus_ebit)
        and pd.notna(consensus_revenue)
        and consensus_revenue > 0
        else float("nan")
    )

    # --- multi-year consensus -------------------------------------------
    consensus_years: dict[int, dict[str, float]] = {}
    if has_consensus:
        consensus_years[forecast_year] = {
            "source": consensus_source,
            "revenue": consensus_revenue,
            "ebit": consensus_ebit,
            "margin": consensus_margin,
            "eps": consensus_eps,
            "net_income": consensus_net_income,
            "dps": consensus_dps,
            "payout": consensus_payout,
            "bps": consensus_bps,
        }
    rolling_bps = (
        consensus_bps
        if pd.notna(consensus_bps)
        else (
            equity / shares
            if pd.notna(equity) and pd.notna(shares) and shares > 0
            else float("nan")
        )
    )
    current_dps = metrics.get("dividend", float("nan"))
    base_margin = consensus_margin if pd.notna(consensus_margin) else ebit_margin
    for estimate in getattr(bundle, "consensus_estimates", []) or []:
        try:
            year = int(estimate.get("year"))
        except (TypeError, ValueError):
            continue
        if year < forecast_year or year in consensus_years:
            continue
        est_revenue_raw = estimate.get("revenue")
        has_revenue = (
            est_revenue_raw is not None
            and pd.notna(est_revenue_raw)
            and float(est_revenue_raw) > 0
        )
        est_revenue = float(est_revenue_raw) if has_revenue else float("nan")
        is_fnguide = str(estimate.get("source", "")).lower() == "fnguide"
        explicit_ebit = estimate.get("ebit")
        explicit_net = estimate.get("net_income")
        explicit_bps = estimate.get("bps")
        est_eps = estimate.get("eps")
        if est_eps is None or pd.isna(est_eps):
            if (
                is_fnguide
                and explicit_net is not None
                and pd.notna(explicit_net)
                and pd.notna(shares)
                and shares > 0
            ):
                est_eps = float(explicit_net) / shares
            else:
                est_eps = float("nan")
        else:
            est_eps = float(est_eps)
        if (
            not has_revenue
            and explicit_ebit is None
            and explicit_net is None
            and pd.isna(est_eps)
        ):
            continue
        if has_revenue:
            if explicit_ebit is not None and pd.notna(explicit_ebit):
                est_ebit = float(explicit_ebit)
                est_margin = est_ebit / est_revenue
            else:
                if not is_fnguide and pd.notna(est_eps) and est_eps <= 0:
                    continue
                est_margin = (
                    base_margin if pd.notna(base_margin) else ebit_margin
                )
                est_ebit = (
                    est_revenue * est_margin
                    if pd.notna(est_margin)
                    else float("nan")
                )
        else:
            est_ebit = (
                float(explicit_ebit)
                if explicit_ebit is not None and pd.notna(explicit_ebit)
                else float("nan")
            )
            est_margin = float("nan")
        if not is_fnguide and pd.notna(est_eps) and est_eps <= 0:
            continue
        est_net = (
            est_eps * shares
            if pd.notna(est_eps) and pd.notna(shares)
            else (
                float(explicit_net)
                if explicit_net is not None and pd.notna(explicit_net)
                else float("nan")
            )
        )
        if pd.notna(est_eps) and est_eps > 0:
            est_payout = (
                consensus_payout
                if pd.notna(consensus_payout)
                and 0 <= consensus_payout <= 1
                else (current_dps / est_eps if pd.notna(current_dps) else payout)
            )
        else:
            est_payout = 0.0
        if pd.isna(est_payout) or not 0 <= est_payout <= 1:
            est_payout = payout
        if pd.notna(rolling_bps) and pd.notna(est_eps):
            est_bps = rolling_bps + est_eps * (1 - est_payout)
        elif explicit_bps is not None and pd.notna(explicit_bps):
            est_bps = float(explicit_bps)
        else:
            est_bps = float("nan")
        consensus_years[year] = {
            "source": "FnGuide" if is_fnguide else "Yahoo",
            "revenue": float(est_revenue),
            "ebit": float(est_ebit) if pd.notna(est_ebit) else float("nan"),
            "margin": float(est_margin) if pd.notna(est_margin) else float("nan"),
            "eps": est_eps,
            "net_income": float(est_net) if pd.notna(est_net) else float("nan"),
            "dps": (
                float(consensus_dps)
                if pd.notna(consensus_dps)
                else (float(current_dps) if pd.notna(current_dps) else float("nan"))
            ),
            "payout": float(est_payout),
            "bps": float(est_bps) if pd.notna(est_bps) else float("nan"),
        }
        if pd.notna(est_bps):
            rolling_bps = est_bps

    # --- discount rates --------------------------------------------------
    market_key = str(profile.market).upper()
    if market_key == "KOSPI":
        ke = 0.09
    elif market_key == "US":
        ke = 0.085
    else:
        ke = 0.11
    equity_mv = profile.market_cap if pd.notna(profile.market_cap) and profile.market_cap > 0 else equity
    debt_value = debt if pd.notna(debt) and debt > 0 else 0.0
    interest_expense = _latest(annual, "InterestExpense")
    if (
        debt_value > 0
        and pd.notna(interest_expense)
        and abs(float(interest_expense)) > 0
    ):
        kd = _clip(abs(float(interest_expense)) / debt_value, 0.02, 0.12, 0.045)
    else:
        kd = 0.045
    if pd.notna(equity_mv) and equity_mv > 0:
        total_capital = equity_mv + debt_value
        wacc = (equity_mv / total_capital) * ke + (debt_value / total_capital) * kd * (1 - tax_rate)
    else:
        wacc = ke
    wacc = _clip(wacc, 0.05, 0.20, ke)

    roe_terminal = max(ke, min(roe * 0.7, ke + 0.03))
    roe_terminal = _clip(roe_terminal, -0.10, 0.50, ke)

    # 현재 시장 배수를 그대로 쓰면 적정주가가 현재가와 같아지므로,
    # 기본 목표배수는 시장 구분에 따른 관행값을 사용하고 현재 배수는 별도로 보여준다.
    if market_key == "KOSPI":
        ev_multiple = 7.0
    elif market_key == "US":
        ev_multiple = 20.0
    else:
        ev_multiple = 9.0
    terminal_growth = 0.03 if market_key == "US" else 0.02

    return {
        "revenue": revenue,
        "ebit": ebit,
        "net_income": net_income,
        "ebitda": ebitda,
        "ebitda_ltm": ebitda_ltm,
        "ebitda_3y": ebitda_3y,
        "ebitda_midcycle": ebitda_midcycle,
        "depreciation": depreciation,
        "capex": capex,
        "equity": equity,
        "debt": debt,
        "cash": cash,
        "net_debt": net_debt,
        "minority_interest": minority_interest,
        "shares": shares,
        "tax_rate": tax_rate,
        "growth": growth,
        "ebit_margin": ebit_margin,
        "normalized_margin": normalized_margin,
        "normalized_margin_3y_mean": margin_3y_mean,
        "normalized_margin_5y_median": margin_5y_median,
        "normalized_margin_basis": normalized_margin_basis,
        "da_pct": da_pct,
        "capex_pct": capex_pct,
        "capex_pct_latest": capex_pct_latest,
        "capex_pct_years": len(capex_ratios),
        "nwc_pct": nwc_pct,
        "roe": roe,
        "roe_terminal": roe_terminal,
        "payout": payout,
        "wacc": wacc,
        "ke": ke,
        "kd": kd,
        "terminal_growth": terminal_growth,
        "ev_multiple": ev_multiple,
        "base_year": forecast_year,
        "consensus_revenue": consensus_revenue,
        "consensus_ebit": consensus_ebit,
        "consensus_growth": consensus_growth,
        "consensus_margin": consensus_margin,
        "consensus_source": consensus_source,
        "consensus_net_income": consensus_net_income,
        "consensus_eps": consensus_eps,
        "consensus_bps": consensus_bps,
        "consensus_dps": consensus_dps,
        "consensus_payout": consensus_payout,
        "consensus_years": consensus_years,
        "consensus_ebitda": consensus_ebitda,
        "normalized_margin": normalized_margin,
        "equity_annual": equity_annual,
        "rim_book_value": rim_book_value,
        "rim_roe_start": rim_roe_start,
        "rim_roe_start_average": rim_roe_start_average,
        "rim_payout": rim_payout,
        "has_consensus_rim": has_consensus_rim,
    }



def _annual_growth_points(
    annual: pd.DataFrame | None, columns: tuple[str, ...]
) -> list[tuple[int, float]]:
    """Annual values keyed by fiscal year, de-duplicated and sorted."""
    if annual is None or annual.empty:
        return []
    column = next((name for name in columns if name in annual.columns), None)
    if column is None:
        return []
    series = pd.to_numeric(annual[column], errors="coerce").dropna()
    points: dict[int, float] = {}
    for index, value in series.items():
        try:
            year = pd.Timestamp(index).year
        except (TypeError, ValueError):
            continue
        if pd.notna(value):
            points[year] = float(value)
    return sorted(points.items())



def compute_pegr(
    bundle: ds.StockBundle, per: float
) -> tuple[float, float, str]:
    """Return (PEGR, EPS growth rate, basis).

    Forward estimates are preferred: forward PER ÷ expected EPS growth. When
    consensus EPS is unavailable, fall back to 3-year EPS CAGR and then to the
    latest year-over-year growth. Non-positive growth makes PEGR meaningless.
    """
    price = float(getattr(bundle.profile, "price", float("nan")))
    estimates: dict[int, float] = {}
    for item in getattr(bundle, "consensus_estimates", []) or []:
        try:
            year = int(item.get("year"))
            value = item.get("eps")
            if value is None:
                continue
            eps = float(value)
        except (TypeError, ValueError):
            continue
        if pd.notna(eps) and eps > 0:
            estimates[year] = eps
    points = sorted(estimates.items())

    if len(points) >= 2:
        (year0, eps0), (year1, eps1) = points[0], points[1]
        growth = eps1 / eps0 - 1
        forward_per = price / eps0 if pd.notna(price) and price > 0 else per
        if growth > 0 and pd.notna(forward_per) and forward_per > 0:
            return (
                forward_per / (growth * 100),
                growth,
                f"{year0}E→{year1}E 컨센서스 EPS",
            )
        if growth <= 0:
            return (
                float("nan"),
                growth,
                f"{year0}E→{year1}E 컨센서스 EPS",
            )

    history: list[tuple[int, float]] = []
    growth_label = "EPS"
    for columns, label in ((("DilutedEPS", "BasicEPS"), "EPS"), (("NetIncome",), "순이익")):
        history = _annual_growth_points(bundle.annual, columns)
        if len(history) >= 2:
            growth_label = label
            break
    else:
        history = []

    if len(points) == 1 and history:
        year, eps = points[0]
        last_year, last_value = history[-1]
        if year > last_year and last_value > 0:
            growth = eps / last_value - 1
            if growth > 0 and pd.notna(per) and per > 0:
                return (
                    per / (growth * 100),
                    growth,
                    f"{last_year}→{year}E 컨센서스 EPS",
                )
            if growth <= 0:
                return (
                    float("nan"),
                    growth,
                    f"{last_year}→{year}E 컨센서스 EPS",
                )

    if len(history) >= 2:
        (year0, value0), (year1, value1) = history[0], history[-1]
        years = max(year1 - year0, 1)
        if value0 > 0 and value1 > 0:
            growth = (value1 / value0) ** (1 / years) - 1
            if growth > 0 and pd.notna(per) and per > 0:
                return per / (growth * 100), growth, f"최근 {years}년 {growth_label} CAGR"
            if growth <= 0:
                return float("nan"), growth, f"최근 {years}년 {growth_label} CAGR"
        (prev_year, prev_value), (last_year, last_value) = history[-2], history[-1]
        if (
            prev_value > 0
            and last_value > 0
            and last_year > prev_year
            and pd.notna(per)
            and per > 0
        ):
            growth = last_value / prev_value - 1
            if growth > 0:
                return per / (growth * 100), growth, f"최근 1년 {growth_label} 성장률"
            if growth <= 0:
                return float("nan"), growth, f"최근 1년 {growth_label} 성장률"

    return float("nan"), float("nan"), ""



def default_dcf_inputs(
    defaults: dict[str, float], consensus_mode: bool = True
) -> val.DCFInputs:
    consensus_revenue = defaults.get("consensus_revenue", float("nan"))
    consensus_ebit = defaults.get("consensus_ebit", float("nan"))
    first_revenue = None
    first_ebit = None
    if pd.notna(consensus_revenue) and consensus_revenue > 0:
        first_revenue = float(consensus_revenue)
        first_ebit = (
            float(consensus_ebit)
            if pd.notna(consensus_ebit)
            else first_revenue * defaults["ebit_margin"]
        )
    elif pd.notna(defaults["revenue"]):
        first_revenue = defaults["revenue"] * (1 + defaults["growth"])
        first_ebit = first_revenue * defaults["ebit_margin"]

    consensus_years = defaults.get("consensus_years", {}) if consensus_mode else {}
    consensus_revenues = {}
    consensus_ebits = {}
    for year, data in (consensus_years or {}).items():
        revenue = data.get("revenue")
        ebit = data.get("ebit")
        if pd.notna(revenue):
            consensus_revenues[int(year)] = float(revenue)
            if pd.notna(ebit):
                consensus_ebits[int(year)] = float(ebit)

    return val.DCFInputs(
        base_revenue=defaults["revenue"],
        ebit_margin=defaults["ebit_margin"],
        tax_rate=defaults["tax_rate"],
        da_pct=defaults["da_pct"],
        capex_pct=defaults["capex_pct"],
        nwc_pct=defaults["nwc_pct"],
        growth_start=defaults["growth"],
        years=5,
        wacc=defaults["wacc"],
        terminal_growth=defaults["terminal_growth"],
        net_debt=defaults["net_debt"],
        minority_interest=defaults.get("minority_interest", 0.0),
        shares=defaults["shares"],
        base_year=defaults["base_year"],
        first_year_revenue=first_revenue,
        first_year_ebit=first_ebit,
        normalized_margin=defaults["normalized_margin"],
        consensus_revenues=consensus_revenues or None,
        consensus_ebits=consensus_ebits or None,
    )



def default_rim_inputs(
    defaults: dict[str, float], consensus_mode: bool = True
) -> val.RIMInputs:
    consensus_years = defaults.get("consensus_years", {}) if consensus_mode else {}
    consensus_net_incomes = {}
    consensus_payouts = {}
    for year, data in (consensus_years or {}).items():
        net_income = data.get("net_income")
        payout = data.get("payout")
        if pd.notna(net_income):
            consensus_net_incomes[int(year)] = float(net_income)
        if pd.notna(payout):
            consensus_payouts[int(year)] = float(payout)

    return val.RIMInputs(
        book_value=defaults["rim_book_value"],
        shares=defaults["shares"],
        roe_start=defaults["rim_roe_start"],
        roe_terminal=defaults["roe_terminal"],
        payout_ratio=defaults["rim_payout"],
        years=5,
        cost_of_equity=defaults["ke"],
        terminal_growth=defaults["terminal_growth"],
        base_year=defaults["base_year"],
        consensus_net_incomes=consensus_net_incomes or None,
        consensus_payout_ratios=consensus_payouts or None,
        roe_basis="beginning",
    )



def default_ev_inputs(
    defaults: dict[str, float], year: int | None = None
) -> val.EVEBITDAInputs:
    consensus_years = defaults.get("consensus_years", {}) or {}
    if year is not None and year in consensus_years:
        data = consensus_years[year]
        ebitda = data.get("ebit", float("nan")) + defaults["da_pct"] * data.get(
            "revenue", float("nan")
        )
    else:
        ebitda = defaults.get("consensus_ebitda", float("nan"))
    if pd.isna(ebitda) or ebitda <= 0:
        ebitda = defaults["ebitda_ltm"]
    return val.EVEBITDAInputs(
        ebitda=ebitda,
        multiple=defaults["ev_multiple"],
        net_debt=defaults["net_debt"],
        shares=defaults["shares"],
    )

