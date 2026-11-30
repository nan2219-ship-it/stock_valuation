"""Data access layer for the Korean stock valuation tool.

Sources
-------
* FinanceDataReader : KRX 종목 목록, 현재가/시가총액/상장주식수, 주가 시계열
* Naver Finance    : PER/PBR/EPS/BPS/배당, 연간·분기 실적 요약 및 컨센서스
* Yahoo Finance    : 연간·분기 상세 재무제표(손익/재무상태/현금흐름)

All monetary values returned by this module are in KRW unless noted otherwise.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

import FinanceDataReader as fdr
import pandas as pd
import requests

NAVER_API = "https://m.stock.naver.com/api/stock"
YAHOO_TS = "https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries"

TIMEOUT = 25
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
    )
}
MOBILE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"
    )
}

# Yahoo fundamentals-timeseries field names. Missing fields are simply skipped.
YAHOO_FIELDS = [
    "TotalRevenue",
    "GrossProfit",
    "OperatingIncome",
    "EBITDA",
    "ReconciledDepreciation",
    "PretaxIncome",
    "TaxProvision",
    "NetIncome",
    "NetIncomeCommonStockholders",
    "BasicEPS",
    "DilutedEPS",
    "TotalAssets",
    "CurrentAssets",
    "CashAndCashEquivalents",
    "CashCashEquivalentsAndShortTermInvestments",
    "AccountsReceivable",
    "Inventory",
    "NetPPE",
    "TotalDebt",
    "CurrentDebt",
    "LongTermDebt",
    "CurrentLiabilities",
    "TotalLiabilitiesNetMinorityInterest",
    "StockholdersEquity",
    "DilutedAverageShares",
    "BasicAverageShares",
    "OperatingCashFlow",
    "CapitalExpenditure",
    "FreeCashFlow",
    "InterestExpense",
]


@dataclass
class StockProfile:
    code: str
    name: str
    market: str
    yahoo_symbol: str
    price: float
    market_cap: float
    shares: float
    high_52w: float = float("nan")
    low_52w: float = float("nan")
    currency: str = "KRW"
    industry: str = ""


@dataclass
class StockBundle:
    profile: StockProfile
    annual: pd.DataFrame = field(default_factory=pd.DataFrame)
    quarterly: pd.DataFrame = field(default_factory=pd.DataFrame)
    naver_annual: pd.DataFrame = field(default_factory=pd.DataFrame)
    naver_quarterly: pd.DataFrame = field(default_factory=pd.DataFrame)
    naver_consensus: set[str] = field(default_factory=set)
    naver_quarterly_consensus: set[str] = field(default_factory=set)
    metrics: dict[str, float] = field(default_factory=dict)
    prices: pd.DataFrame = field(default_factory=pd.DataFrame)
    trailing_eps: pd.Series = field(default_factory=pd.Series)
    # Generic consensus snapshot in native currency (currently Yahoo/US).
    consensus: dict[str, float | str] = field(default_factory=dict)
    # Yahoo 0y/+1y revenue and EPS estimates (native currency).
    consensus_estimates: list[dict] = field(default_factory=list)
    # Median trailing PER of same-industry peers.
    industry_per: float = float("nan")


# ---------------------------------------------------------------------------
# Basic helpers
# ---------------------------------------------------------------------------
def _to_float(value) -> float:
    """Parse numbers such as '1,234', '-720', '5.69배', '1.2%'."""
    if value is None:
        return float("nan")
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "")
    if text in {"", "-", "N/A", "nan", "None"}:
        return float("nan")
    text = text.replace("배", "").replace("원", "").replace("%", "").replace("주", "")
    text = text.replace("+", "")
    try:
        return float(text)
    except ValueError:
        return float("nan")


def _parse_korean_amount(value) -> float:
    """Parse amounts such as '1조 2,345억', '8조 8,017억' into KRW."""
    if value is None:
        return float("nan")
    text = str(value).strip().replace(",", "")
    if text in {"", "-", "N/A"}:
        return float("nan")
    total = 0.0
    matched = False
    for unit, multiplier in (("조", 1e12), ("억", 1e8), ("만", 1e4)):
        match = re.search(rf"(-?\d+(?:\.\d+)?)\s*{unit}", text)
        if match:
            total += float(match.group(1)) * multiplier
            matched = True
    return total if matched else _to_float(text)


def _get_json(url: str, headers: dict[str, str] | None = None) -> dict:
    response = requests.get(url, headers=headers or HEADERS, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


# ---------------------------------------------------------------------------
# KRX listing / search
# ---------------------------------------------------------------------------
def get_krx_listing() -> pd.DataFrame:
    """Return a cleaned KRX stock list (KOSPI + KOSDAQ + KONEX)."""
    df = fdr.StockListing("KRX")
    if df is None or df.empty:
        return pd.DataFrame(columns=["Code", "Name", "Market", "Close", "Marcap", "Stocks"])

    df = df.copy()
    df["Code"] = df["Code"].astype(str).str.zfill(6)
    for column in ("Close", "Marcap", "Stocks"):
        if column in df.columns:
            df[column] = pd.to_numeric(df[column], errors="coerce")
    keep = [c for c in ("Code", "Name", "Market", "Close", "Marcap", "Stocks") if c in df.columns]
    df = df[keep].dropna(subset=["Code", "Name"])
    return df.sort_values("Marcap", ascending=False).reset_index(drop=True)


def get_us_listing() -> pd.DataFrame:
    """Return a de-duplicated S&P500/NASDAQ/NYSE ticker list.

    FinanceDataReader's US listings only provide symbol/name/industry, so price,
    market cap and share count are fetched later from Yahoo Finance.
    """
    frames: list[pd.DataFrame] = []
    for market_name in ("S&P500", "NASDAQ", "NYSE"):
        try:
            df = fdr.StockListing(market_name)
        except Exception:
            continue
        if df is None or df.empty:
            continue
        symbol_column = "Symbol" if "Symbol" in df.columns else "Code"
        if symbol_column not in df.columns or "Name" not in df.columns:
            continue
        columns = [symbol_column, "Name"]
        if "Industry" in df.columns:
            columns.append("Industry")
        temp = df[columns].rename(columns={symbol_column: "Code"})
        temp["Market"] = "US"
        if "Industry" not in temp.columns:
            temp["Industry"] = ""
        frames.append(temp)

    if not frames:
        return pd.DataFrame(
            columns=["Code", "Name", "Market", "Close", "Marcap", "Stocks"]
        )

    df = pd.concat(frames, ignore_index=True).drop_duplicates("Code")
    df["Code"] = df["Code"].astype(str).str.upper().str.strip()
    df["Name"] = df["Name"].astype(str).str.strip()
    df["Industry"] = df.get("Industry", "").fillna("").astype(str)
    df["Close"] = float("nan")
    df["Marcap"] = float("nan")
    df["Stocks"] = float("nan")
    return (
        df[["Code", "Name", "Market", "Industry", "Close", "Marcap", "Stocks"]]
        .sort_values("Code")
        .reset_index(drop=True)
    )


def search_stocks(listing: pd.DataFrame, query: str, limit: int = 50) -> pd.DataFrame:
    """Search by company name (partial) or ticker/code."""
    query = str(query or "").strip()
    if not query or listing.empty:
        return listing.head(0)
    mask = listing["Name"].str.contains(query, case=False, na=False, regex=False)
    mask = mask | listing["Code"].str.contains(
        query, case=False, na=False, regex=False
    )
    return listing[mask].head(limit)


def _yahoo_symbol(code: str, market: str) -> str:
    suffix = ".KS" if str(market).upper() == "KOSPI" else ".KQ"
    return f"{code}{suffix}"


# ---------------------------------------------------------------------------
# Naver Finance
# ---------------------------------------------------------------------------
def fetch_naver_metrics(code: str) -> dict[str, float]:
    """Current price / valuation multiples / 52-week range from Naver."""
    metrics: dict[str, float] = {}

    try:
        basic = _get_json(f"{NAVER_API}/{code}/basic", MOBILE_HEADERS)
        metrics["close_price"] = _to_float(basic.get("closePrice"))
    except Exception:
        metrics["close_price"] = float("nan")

    try:
        integration = _get_json(f"{NAVER_API}/{code}/integration", MOBILE_HEADERS)
        infos = {
            item.get("code"): item.get("value")
            for item in integration.get("totalInfos", [])
            if item.get("code")
        }
        metrics["market_cap"] = _parse_korean_amount(infos.get("marketValue"))
        metrics["per"] = _to_float(infos.get("per"))
        metrics["eps"] = _to_float(infos.get("eps"))
        metrics["pbr"] = _to_float(infos.get("pbr"))
        metrics["bps"] = _to_float(infos.get("bps"))
        # Naver returns percentages as numbers (0.92 means 0.92%); normalize to fractions.
        metrics["dividend_yield"] = _to_float(infos.get("dividendYieldRatio")) / 100
        metrics["dividend"] = _to_float(infos.get("dividend"))
        metrics["high_52w"] = _to_float(infos.get("highPriceOf52Weeks"))
        metrics["low_52w"] = _to_float(infos.get("lowPriceOf52Weeks"))
        metrics["foreign_rate"] = _to_float(infos.get("foreignRate")) / 100
    except Exception:
        pass

    return metrics


def fetch_naver_finance(code: str, period: str = "annual") -> tuple[pd.DataFrame, set[str]]:
    """Naver annual/quarterly summary.

    Returns a DataFrame with items as rows and periods as columns, plus the set
    of period labels that are consensus (estimates).
    """
    period = "quarter" if period.startswith("quarter") else "annual"
    try:
        payload = _get_json(f"{NAVER_API}/{code}/finance/{period}", MOBILE_HEADERS)
    except Exception:
        return pd.DataFrame(), set()

    info = payload.get("financeInfo") or {}
    titles = info.get("trTitleList") or []
    rows = info.get("rowList") or []
    if not titles or not rows:
        return pd.DataFrame(), set()

    period_labels = [t.get("title", "") for t in titles]
    data: dict[str, dict[str, float]] = {label: {} for label in period_labels}
    for row in rows:
        item = row.get("title")
        if not item:
            continue
        columns = row.get("columns") or {}
        for title in titles:
            label = title.get("title", "")
            cell = columns.get(title.get("key"), {}) or {}
            data[label][item] = _to_float(cell.get("value"))

    df = pd.DataFrame(data).loc[:, period_labels]
    consensus = {
        t.get("title", "")
        for t in titles
        if str(t.get("isConsensus", "N")).upper() == "Y"
    }
    return df, consensus


# ---------------------------------------------------------------------------
# Yahoo Finance detailed statements
# ---------------------------------------------------------------------------
def _fetch_yahoo_types(
    symbol: str,
    type_names: list[str],
    period1: int = 946684800,
    period2: int | None = None,
) -> pd.DataFrame:
    """Fetch arbitrary fundamentals-timeseries fields and pivot them by period."""
    if not type_names:
        return pd.DataFrame()
    end = period2 if period2 is not None else int(time.time()) + 86400
    types = ",".join(type_names)
    url = (
        f"{YAHOO_TS}/{symbol}?symbol={symbol}&type={types}"
        f"&period1={period1}&period2={end}"
    )
    response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    response.raise_for_status()
    payload = response.json()

    series: dict[str, pd.Series] = {}
    for item in payload.get("timeseries", {}).get("result", []) or []:
        meta = item.get("meta") or {}
        type_name = (meta.get("type") or [None])[0]
        if not type_name:
            continue
        field_name = type_name
        for prefix in ("annual", "quarterly", "trailing"):
            if type_name.startswith(prefix):
                field_name = type_name[len(prefix):]
                break
        values: dict[pd.Timestamp, float] = {}
        for entry in item.get(type_name) or []:
            if not entry:
                continue
            as_of = entry.get("asOfDate")
            raw = (entry.get("reportedValue") or {}).get("raw")
            if as_of is not None and raw is not None:
                values[pd.Timestamp(as_of)] = float(raw)
        if values:
            series[field_name] = pd.Series(values)

    df = pd.DataFrame(series)
    if not df.empty:
        df = df.sort_index()
        df = df[~df.index.duplicated(keep="last")]
        df.index.name = "date"
    return df


def _fetch_yahoo_period(symbol: str, period: str) -> pd.DataFrame:
    """Fetch statements, extending annual history with a windowed second call.

    Yahoo returns at most the latest four annual periods for a wide window.
    Requesting a window that ends just before the earliest returned period
    exposes the previous fiscal year as well, which gives us the five years
    needed for the valuation band chart.
    """
    df = _fetch_yahoo_types(symbol, [f"{period}{name}" for name in YAHOO_FIELDS])
    if period == "annual" and not df.empty:
        earliest = pd.Timestamp(df.index.min())
        if earliest > pd.Timestamp.today().normalize() - pd.DateOffset(years=5):
            try:
                older = _fetch_yahoo_types(
                    symbol,
                    [f"{period}{name}" for name in YAHOO_FIELDS],
                    period2=int(earliest.timestamp()) - 86400,
                )
            except Exception:
                older = pd.DataFrame()
            if not older.empty:
                df = pd.concat([older, df])
                df = df[~df.index.duplicated(keep="last")].sort_index()
    return df


def fetch_yahoo_trailing_eps(symbol: str) -> pd.Series:
    """Trailing-twelve-month EPS history (about 13 quarters)."""
    try:
        df = _fetch_yahoo_types(
            symbol,
            ["trailingBasicEPS", "trailingDilutedEPS"],
            period1=1262304000,
        )
    except Exception:
        return pd.Series(dtype=float)
    if df.empty:
        return pd.Series(dtype=float)
    column = "BasicEPS" if "BasicEPS" in df.columns else "DilutedEPS"
    if column not in df.columns:
        return pd.Series(dtype=float)
    series = pd.to_numeric(df[column], errors="coerce").dropna().sort_index()
    series.name = "EPS"
    return series


_YAHOO_SESSION: requests.Session | None = None
_YAHOO_CRUMB: str | None = None


def _yahoo_session() -> requests.Session:
    global _YAHOO_SESSION
    if _YAHOO_SESSION is None:
        session = requests.Session()
        session.headers.update(HEADERS)
        try:
            # fc.yahoo.com returns 404 but sets the cookies needed for the crumb.
            session.get("https://fc.yahoo.com", timeout=TIMEOUT)
        except Exception:
            pass
        _YAHOO_SESSION = session
    return _YAHOO_SESSION


def _yahoo_crumb(force: bool = False) -> str:
    global _YAHOO_CRUMB
    if _YAHOO_CRUMB is None or force:
        session = _yahoo_session()
        if force:
            try:
                session.get("https://fc.yahoo.com", timeout=TIMEOUT)
            except Exception:
                pass
        response = session.get(
            "https://query1.finance.yahoo.com/v1/test/getcrumb", timeout=TIMEOUT
        )
        response.raise_for_status()
        _YAHOO_CRUMB = response.text.strip()
    return _YAHOO_CRUMB


def fetch_yahoo_quote(symbol: str) -> dict[str, float | str]:
    """Current quote/metrics via Yahoo quoteSummary (quoteSummary needs a crumb)."""
    modules = (
        "price,summaryDetail,defaultKeyStatistics,financialData,earningsTrend"
    )
    for attempt in range(2):
        try:
            crumb = _yahoo_crumb(force=attempt > 0)
            url = (
                f"https://query1.finance.yahoo.com/v10/finance/quoteSummary/{symbol}"
                f"?modules={modules}&crumb={crumb}"
            )
            response = _yahoo_session().get(url, timeout=TIMEOUT)
            if response.status_code == 401:
                global _YAHOO_CRUMB
                _YAHOO_CRUMB = None
                continue
            response.raise_for_status()
            payload = response.json()
        except Exception:
            continue

        result = (payload.get("quoteSummary") or {}).get("result") or []
        if not result:
            return {}
        data = result[0]

        def raw(block: dict, key: str):
            value = block.get(key)
            if isinstance(value, dict):
                return value.get("raw")
            return value

        price = data.get("price") or {}
        stats = data.get("defaultKeyStatistics") or {}
        summary = data.get("summaryDetail") or {}
        financial = data.get("financialData") or {}
        trends = (data.get("earningsTrend") or {}).get("trend") or []
        current_year = next((row for row in trends if row.get("period") == "0y"), {})
        revenue_estimate = (
            (current_year.get("revenueEstimate") or {}).get("avg") or {}
        ).get("raw")
        eps_estimate = (
            (current_year.get("earningsEstimate") or {}).get("avg") or {}
        ).get("raw")
        estimate_year = None
        end_date = current_year.get("endDate")
        if end_date:
            try:
                estimate_year = int(str(end_date)[:4])
            except (TypeError, ValueError):
                estimate_year = None

        estimates = []
        for trend in trends:
            period = trend.get("period")
            if period not in ("0y", "+1y"):
                continue
            trend_end = trend.get("endDate")
            try:
                year = int(str(trend_end)[:4])
            except (TypeError, ValueError):
                continue
            trend_revenue = (
                (trend.get("revenueEstimate") or {}).get("avg") or {}
            ).get("raw")
            trend_eps = (
                (trend.get("earningsEstimate") or {}).get("avg") or {}
            ).get("raw")
            if trend_revenue is None and trend_eps is None:
                continue
            estimates.append(
                {
                    "period": period,
                    "year": year,
                    "revenue": trend_revenue,
                    "eps": trend_eps,
                }
            )

        market_cap = raw(price, "marketCap") or raw(summary, "marketCap")
        current_price = raw(price, "regularMarketPrice") or raw(
            financial, "currentPrice"
        )
        return {
            "name": price.get("longName") or price.get("shortName") or "",
            "currency": price.get("currency") or "USD",
            "price": current_price,
            "market_cap": market_cap,
            "shares": raw(stats, "sharesOutstanding"),
            "eps": raw(stats, "trailingEps"),
            "bps": raw(stats, "bookValue"),
            "dividend": raw(summary, "dividendRate"),
            "per": raw(summary, "trailingPE"),
            "pbr": raw(summary, "priceToBook"),
            "high_52w": raw(summary, "fiftyTwoWeekHigh"),
            "low_52w": raw(summary, "fiftyTwoWeekLow"),
            "total_debt": raw(financial, "totalDebt"),
            "total_cash": raw(financial, "totalCash"),
            "revenue_estimate": revenue_estimate,
            "eps_estimate": eps_estimate,
            "estimate_year": estimate_year,
            "estimates": estimates,
        }
    return {}


def fetch_yahoo_fundamentals(symbol: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Fetch annual/quarterly statements. Falls back to the other market suffix."""
    annual = _fetch_yahoo_period(symbol, "annual")
    quarterly = _fetch_yahoo_period(symbol, "quarterly")

    if annual.empty and symbol.endswith((".KS", ".KQ")):
        alternative = symbol[:-3] + (".KQ" if symbol.endswith(".KS") else ".KS")
        try:
            annual = _fetch_yahoo_period(alternative, "annual")
            quarterly = _fetch_yahoo_period(alternative, "quarterly")
        except Exception:
            pass

    return annual, quarterly


def fetch_prices(code: str, years: int = 5) -> pd.DataFrame:
    start = (pd.Timestamp.today() - pd.DateOffset(years=years)).strftime("%Y-%m-%d")
    try:
        prices = fdr.DataReader(code, start)
    except Exception:
        return pd.DataFrame()
    if prices is None or prices.empty:
        return pd.DataFrame()
    prices = prices.copy()
    prices.index = pd.to_datetime(prices.index)
    return prices.sort_index()


def fetch_naver_industry_peers(code: str, limit: int = 8) -> list[str]:
    """Same-industry peer codes from Naver's integration payload."""
    try:
        integration = _get_json(f"{NAVER_API}/{code}/integration", MOBILE_HEADERS)
    except Exception:
        return []
    peers: list[str] = []
    for peer in integration.get("industryCompareInfo") or []:
        peer_code = peer.get("itemCode")
        if peer_code and str(peer_code) != code:
            peers.append(str(peer_code))
        if len(peers) >= limit:
            break
    return peers


def _median_per(values) -> float:
    clean = []
    for value in values:
        if value is None or pd.isna(value):
            continue
        value = float(value)
        if 0 < value <= 200:
            clean.append(value)
    return float(pd.Series(clean).median()) if clean else float("nan")


def fetch_naver_peer_per(peers: list[str]) -> float:
    if not peers:
        return float("nan")
    from concurrent.futures import ThreadPoolExecutor

    def _peer_per(peer: str) -> float:
        try:
            return fetch_naver_metrics(peer).get("per", float("nan"))
        except Exception:
            return float("nan")

    with ThreadPoolExecutor(max_workers=min(6, len(peers))) as pool:
        values = list(pool.map(_peer_per, peers[:8]))
    return _median_per(values)


def fetch_fnguide_consensus(code: str) -> list[dict]:
    """Annual consensus (E rows) from FnGuide's report embedded in Naver.

    Naver's stock API only exposes the current-year consensus. The consensus
    tab of the new Naver stock page is an FnGuide iframe, whose table includes
    revenue, operating income, net income, EPS and BPS for 2026E~2028E.
    """
    url = "https://navercomp.wisereport.co.kr/v3/company/ajax/c1050001_data.aspx"
    try:
        response = requests.get(
            url,
            params={
                "flag": 2,
                "cmp_cd": code,
                "finGubun": "MAIN",
                "frq": 0,
                "sDT": pd.Timestamp.today().strftime("%Y%m%d"),
                "chartType": "svg",
            },
            headers={
                **HEADERS,
                "Referer": "https://stock.naver.com/",
                "Accept": "application/json, text/plain, */*",
                "X-Requested-With": "XMLHttpRequest",
            },
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception:
        return []

    estimates: list[dict] = []
    for row in payload.get("JsonData") or []:
        label = str(row.get("YYMM") or "")
        if "(E)" not in label:
            continue
        try:
            year = int(label.split(".")[0])
        except (TypeError, ValueError):
            continue
        revenue = _to_float(row.get("SALES"))
        if pd.isna(revenue) or revenue <= 0:
            continue
        ebit = _to_float(row.get("OP"))
        eps = _to_float(row.get("EPS"))
        net_income = _to_float(row.get("NP"))
        bps = _to_float(row.get("BPS"))
        estimates.append(
            {
                "period": "estimate",
                "year": year,
                "revenue": revenue * 1e8,
                "ebit": ebit * 1e8 if pd.notna(ebit) else None,
                "eps": eps if pd.notna(eps) else None,
                "net_income": net_income * 1e8 if pd.notna(net_income) else None,
                "bps": bps if pd.notna(bps) else None,
                "source": "FnGuide",
            }
        )
    return estimates


def fetch_yahoo_peer_per(peers: list[str]) -> float:
    if not peers:
        return float("nan")
    from concurrent.futures import ThreadPoolExecutor

    def _peer_per(peer: str) -> float:
        try:
            quote = fetch_yahoo_quote(peer)
            per = quote.get("per")
            if per is None or pd.isna(per):
                price = quote.get("price")
                eps = quote.get("eps")
                per = (
                    float(price) / float(eps)
                    if price is not None
                    and eps is not None
                    and not pd.isna(price)
                    and not pd.isna(eps)
                    and eps > 0
                    else float("nan")
                )
            return per
        except Exception:
            return float("nan")

    with ThreadPoolExecutor(max_workers=min(4, len(peers))) as pool:
        values = list(pool.map(_peer_per, peers[:6]))
    return _median_per(values)


# ---------------------------------------------------------------------------
# Bundle
# ---------------------------------------------------------------------------
def _latest_value(df: pd.DataFrame | None, column: str) -> float:
    if df is None or df.empty or column not in df.columns:
        return float("nan")
    series = pd.to_numeric(df[column], errors="coerce").dropna()
    return float(series.iloc[-1]) if not series.empty else float("nan")


def build_bundle(
    code: str,
    name: str,
    market: str,
    price: float,
    market_cap: float,
    shares: float,
    peers: tuple[str, ...] = (),
    industry: str = "",
) -> StockBundle:
    """Fetch everything needed by the UI for one stock (KR or US)."""
    is_us = str(market).upper() == "US"
    prices = fetch_prices(code)
    consensus_data: dict[str, float | str] = {}
    consensus_estimates: list[dict] = []
    industry_per = float("nan")

    if is_us:
        symbol = str(code).upper()
        naver_annual = pd.DataFrame()
        naver_quarterly = pd.DataFrame()
        consensus: set[str] = set()
        quarterly_consensus: set[str] = set()

        try:
            annual, quarterly = fetch_yahoo_fundamentals(symbol)
        except Exception:
            annual, quarterly = pd.DataFrame(), pd.DataFrame()
        trailing_eps = fetch_yahoo_trailing_eps(symbol)
        quote = fetch_yahoo_quote(symbol)

        if quote.get("price") is not None and pd.notna(quote.get("price")):
            price = float(quote["price"])
        if not price or pd.isna(price):
            if prices is not None and not prices.empty and "Close" in prices.columns:
                price = float(prices["Close"].iloc[-1])
            else:
                price = float("nan")

        if not shares or pd.isna(shares):
            shares = quote.get("shares")
            if shares is None or pd.isna(shares):
                shares = _latest_value(annual, "DilutedAverageShares")
        if not market_cap or pd.isna(market_cap):
            market_cap = quote.get("market_cap")
            if market_cap is None or pd.isna(market_cap):
                if pd.notna(price) and pd.notna(shares):
                    market_cap = price * shares
                else:
                    market_cap = float("nan")

        eps = quote.get("eps")
        if eps is None or pd.isna(eps):
            net_income = _latest_value(annual, "NetIncome")
            eps = net_income / shares if pd.notna(shares) and shares > 0 else float("nan")
        bps = quote.get("bps")
        if bps is None or pd.isna(bps):
            equity = _latest_value(annual, "StockholdersEquity")
            bps = equity / shares if pd.notna(shares) and shares > 0 else float("nan")

        dividend = quote.get("dividend")
        if dividend is None or pd.isna(dividend):
            dividend = 0.0
        per = (
            price / eps
            if pd.notna(price) and pd.notna(eps) and eps > 0
            else quote.get("per", float("nan"))
        )
        pbr = (
            price / bps
            if pd.notna(price) and pd.notna(bps) and bps > 0
            else quote.get("pbr", float("nan"))
        )
        high_52w = quote.get("high_52w", float("nan"))
        low_52w = quote.get("low_52w", float("nan"))
        if prices is not None and not prices.empty:
            recent = prices.tail(252)
            if pd.isna(high_52w) or high_52w is None:
                high_52w = float(recent["High"].max()) if "High" in recent else float(recent["Close"].max())
            if pd.isna(low_52w) or low_52w is None:
                low_52w = float(recent["Low"].min()) if "Low" in recent else float(recent["Close"].min())

        metrics = {
            "close_price": float(price) if pd.notna(price) else float("nan"),
            "market_cap": float(market_cap) if pd.notna(market_cap) else float("nan"),
            "per": float(per) if pd.notna(per) else float("nan"),
            "eps": float(eps) if pd.notna(eps) else float("nan"),
            "pbr": float(pbr) if pd.notna(pbr) else float("nan"),
            "bps": float(bps) if pd.notna(bps) else float("nan"),
            "dividend": float(dividend) if pd.notna(dividend) else float("nan"),
            "dividend_yield": (
                float(dividend) / float(price)
                if pd.notna(dividend) and pd.notna(price) and price > 0
                else float("nan")
            ),
            "high_52w": float(high_52w) if pd.notna(high_52w) else float("nan"),
            "low_52w": float(low_52w) if pd.notna(low_52w) else float("nan"),
        }
        currency = quote.get("currency") or "USD"

        revenue_estimate = quote.get("revenue_estimate")
        eps_estimate = quote.get("eps_estimate")
        latest_revenue = _latest_value(annual, "TotalRevenue")
        latest_ebit = _latest_value(annual, "OperatingIncome")
        if (
            revenue_estimate is not None
            and pd.notna(revenue_estimate)
            and revenue_estimate > 0
            and pd.notna(latest_revenue)
            and latest_revenue > 0
        ):
            consensus_margin = (
                latest_ebit / latest_revenue
                if pd.notna(latest_ebit)
                else float("nan")
            )
            consensus_ebit = (
                float(revenue_estimate) * consensus_margin
                if pd.notna(consensus_margin)
                else float("nan")
            )
            consensus_net_income = (
                float(eps_estimate) * shares
                if eps_estimate is not None
                and pd.notna(eps_estimate)
                and pd.notna(shares)
                else float("nan")
            )
            consensus_payout = (
                float(dividend) / float(eps_estimate)
                if eps_estimate is not None
                and pd.notna(eps_estimate)
                and eps_estimate > 0
                and pd.notna(dividend)
                else float("nan")
            )
            consensus_bps = (
                float(bps) + float(eps_estimate) * (1 - consensus_payout)
                if pd.notna(bps)
                and eps_estimate is not None
                and pd.notna(eps_estimate)
                and pd.notna(consensus_payout)
                else float("nan")
            )
            consensus_data = {
                "source": "Yahoo",
                "year": quote.get("estimate_year"),
                "revenue": float(revenue_estimate),
                "ebit": consensus_ebit,
                "margin": consensus_margin,
                "growth": float(revenue_estimate) / float(latest_revenue) - 1,
                "net_income": consensus_net_income,
                "eps": (
                    float(eps_estimate) if pd.notna(eps_estimate) else float("nan")
                ),
                "bps": consensus_bps,
                "dps": float(dividend) if pd.notna(dividend) else float("nan"),
                "payout": consensus_payout,
            }
        consensus_estimates = quote.get("estimates", []) or []
        industry_per = fetch_yahoo_peer_per(list(peers))
    else:
        metrics = fetch_naver_metrics(code)
        naver_annual, consensus = fetch_naver_finance(code, "annual")
        naver_quarterly, quarterly_consensus = fetch_naver_finance(code, "quarter")

        symbol = _yahoo_symbol(code, market)
        try:
            annual, quarterly = fetch_yahoo_fundamentals(symbol)
        except Exception:
            annual, quarterly = pd.DataFrame(), pd.DataFrame()

        trailing_eps = fetch_yahoo_trailing_eps(symbol)
        if trailing_eps.empty:
            alternative = symbol[:-3] + (".KQ" if symbol.endswith(".KS") else ".KS")
            trailing_eps = fetch_yahoo_trailing_eps(alternative)

        if not price or pd.isna(price):
            price = metrics.get("close_price", float("nan"))
        if not shares or pd.isna(shares):
            if price and not pd.isna(price):
                shares = market_cap / price
            else:
                shares = float("nan")
        currency = "KRW"

        industry_peers = fetch_naver_industry_peers(code)
        industry_per = fetch_naver_peer_per(industry_peers)
        # FnGuide consensus (2026E~2028E) is richer than Yahoo's 0y/+1y:
        # it includes operating income and net income, not just revenue/EPS.
        consensus_estimates = fetch_fnguide_consensus(code)
        if len(consensus_estimates) < 2:
            try:
                kr_quote = fetch_yahoo_quote(symbol)
            except Exception:
                kr_quote = {}
            existing_years = {
                int(estimate["year"])
                for estimate in consensus_estimates
                if estimate.get("year")
            }
            for estimate in kr_quote.get("estimates", []) or []:
                try:
                    year = int(estimate.get("year"))
                except (TypeError, ValueError):
                    continue
                if year not in existing_years:
                    consensus_estimates.append(estimate)
            consensus_estimates.sort(key=lambda item: int(item.get("year") or 0))

    profile = StockProfile(
        code=code,
        name=name,
        market=market,
        yahoo_symbol=symbol,
        price=float(price) if price is not None else float("nan"),
        market_cap=float(market_cap) if market_cap is not None else float("nan"),
        shares=float(shares) if shares is not None else float("nan"),
        high_52w=metrics.get("high_52w", float("nan")),
        low_52w=metrics.get("low_52w", float("nan")),
        currency=currency,
        industry=industry,
    )
    return StockBundle(
        profile=profile,
        annual=annual,
        quarterly=quarterly,
        naver_annual=naver_annual,
        naver_quarterly=naver_quarterly,
        naver_consensus=consensus,
        naver_quarterly_consensus=quarterly_consensus,
        metrics=metrics,
        prices=prices,
        trailing_eps=trailing_eps,
        consensus=consensus_data,
        consensus_estimates=consensus_estimates,
        industry_per=industry_per,
    )


# ---------------------------------------------------------------------------
# Historical valuation multiples (PER / PBR)
# ---------------------------------------------------------------------------
def _period_end(label: str) -> pd.Timestamp | None:
    """Parse Naver period labels such as '2023.12.' into a month-end date."""
    parts = str(label).strip().rstrip(".").split(".")
    if len(parts) < 2:
        return None
    try:
        year, month = int(parts[0]), int(parts[1])
        return pd.Timestamp(year=year, month=month, day=1) + pd.offsets.MonthEnd(0)
    except (TypeError, ValueError):
        return None


def _step_align(series: pd.Series, index: pd.DatetimeIndex) -> pd.Series:
    """Forward-fill an event series onto a daily index."""
    series = series[~series.index.duplicated(keep="last")].sort_index()
    combined = series.reindex(series.index.union(index)).ffill()
    return combined.reindex(index)


def build_valuation_history(bundle: StockBundle, years: int = 5) -> pd.DataFrame:
    """Daily PER/PBR history from reported EPS/BPS and the price series.

    Annual figures are applied 90 days after the fiscal year end and quarterly
    figures 45 days after the quarter end (approximate Korean filing deadlines),
    so the chart only uses information that was actually available at the time.
    Trailing-twelve-month EPS from Yahoo takes precedence once available.
    """
    prices = bundle.prices
    if prices is None or prices.empty or "Close" not in prices.columns:
        return pd.DataFrame()

    close = pd.to_numeric(prices["Close"], errors="coerce").dropna()
    if close.empty:
        return pd.DataFrame()
    close.index = pd.to_datetime(close.index)
    close = close.sort_index()
    cutoff = close.index.max() - pd.DateOffset(years=years)
    close = close[close.index >= cutoff]
    if close.empty:
        return pd.DataFrame()

    events: list[dict[str, object]] = []

    # --- annual EPS / BPS ------------------------------------------------
    annual = bundle.annual
    annual_eps_years: set[int] = set()
    if annual is not None and not annual.empty:
        for date, row in annual.iterrows():
            period_end = pd.Timestamp(date)
            shares = row.get("BasicAverageShares")
            if pd.isna(shares) or not shares or shares <= 0:
                shares = row.get("DilutedAverageShares")
            shares = float(shares) if pd.notna(shares) and shares > 0 else float("nan")

            eps = row.get("BasicEPS")
            if pd.isna(eps) and pd.notna(shares) and pd.notna(row.get("NetIncome")):
                eps = float(row["NetIncome"]) / shares
            if pd.notna(eps):
                events.append(
                    {
                        "effective": period_end + pd.Timedelta(days=90),
                        "kind": "EPS",
                        "value": float(eps),
                    }
                )
                annual_eps_years.add(period_end.year)

            bps = float("nan")
            if pd.notna(shares) and pd.notna(row.get("StockholdersEquity")):
                bps = float(row["StockholdersEquity"]) / shares
            if pd.notna(bps) and bps > 0:
                events.append(
                    {
                        "effective": period_end + pd.Timedelta(days=90),
                        "kind": "BPS",
                        "value": float(bps),
                    }
                )

    # --- Naver annual fills gaps and supplies reported BPS ---------------
    naver_annual = bundle.naver_annual
    if naver_annual is not None and not naver_annual.empty:
        for column in naver_annual.columns:
            if column in bundle.naver_consensus:
                continue
            period_end = _period_end(column)
            if period_end is None:
                continue
            effective = period_end + pd.Timedelta(days=90)
            for item, kind in (("EPS", "EPS"), ("BPS", "BPS")):
                if item not in naver_annual.index:
                    continue
                if kind == "EPS" and period_end.year in annual_eps_years:
                    continue
                value = naver_annual.loc[item, column]
                if pd.isna(value):
                    continue
                if kind == "BPS" and value <= 0:
                    continue
                events.append({"effective": effective, "kind": kind, "value": float(value)})

    # --- trailing 12M EPS (more timely than annual steps) ----------------
    trailing = bundle.trailing_eps
    if trailing is not None and not trailing.empty:
        for date, eps in trailing.sort_index().items():
            if pd.notna(eps):
                events.append(
                    {
                        "effective": pd.Timestamp(date) + pd.Timedelta(days=45),
                        "kind": "EPS",
                        "value": float(eps),
                    }
                )

    # --- quarterly BPS ---------------------------------------------------
    quarterly_bps = False
    naver_quarterly = bundle.naver_quarterly
    if (
        naver_quarterly is not None
        and not naver_quarterly.empty
        and "BPS" in naver_quarterly.index
    ):
        for column in naver_quarterly.columns:
            if column in bundle.naver_quarterly_consensus:
                continue
            period_end = _period_end(column)
            if period_end is None:
                continue
            value = naver_quarterly.loc["BPS", column]
            if pd.isna(value) or value <= 0:
                continue
            events.append(
                {
                    "effective": period_end + pd.Timedelta(days=45),
                    "kind": "BPS",
                    "value": float(value),
                }
            )
            quarterly_bps = True

    if not quarterly_bps and bundle.quarterly is not None and not bundle.quarterly.empty:
        for date, row in bundle.quarterly.iterrows():
            shares = row.get("BasicAverageShares")
            if pd.isna(shares) or not shares or shares <= 0:
                shares = row.get("DilutedAverageShares")
            if pd.isna(shares) or not shares or shares <= 0:
                continue
            equity = row.get("StockholdersEquity")
            if pd.isna(equity) or equity <= 0:
                continue
            events.append(
                {
                    "effective": pd.Timestamp(date) + pd.Timedelta(days=45),
                    "kind": "BPS",
                    "value": float(equity) / float(shares),
                }
            )

    if not events:
        return pd.DataFrame()

    frame = pd.DataFrame(events).sort_values(["effective", "kind"], kind="stable")
    history = pd.DataFrame(index=close.index)
    for kind, column in (("EPS", "PER"), ("BPS", "PBR")):
        subset = frame[frame["kind"] == kind]
        if subset.empty:
            continue
        series = subset.set_index("effective")["value"].astype(float)
        if series.index.min() > close.index.max():
            continue
        aligned = _step_align(series, close.index)
        history[column] = close / aligned.where(aligned > 0)

    history = history.dropna(how="all")
    return history
