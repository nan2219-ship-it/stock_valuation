"""Data access layer for the Korean/US stock valuation tool.

Sources
-------
* FinanceDataReader : KRX 종목 목록, 현재가/시가총액/상장주식수, 주가 시계열
* Naver Finance    : PER/PBR/EPS/BPS/배당, 실적 요약, 컨센서스, 수급, 미국 월드스톡
* FnGuide (via Naver) : 컨센서스, PER/PBR 밴드, 한국 기업 개요
* Yahoo Finance    : 연간·분기 상세 재무제표, 시세, 컨센서스, TTM EPS
* World Bank       : 명목 GDP, 시가총액/GDP 연간 이력 (버핏 지수)
* Wikipedia        : S&P500 구성종목
* Bundled snapshots: data/*.csv (목록·폴백용)

Monetary values use each market's native currency: KRW for Korean stocks and
USD for US stocks unless noted otherwise.
"""

from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache
import io
from pathlib import Path
import re
import time
from dataclasses import dataclass, field

import FinanceDataReader as fdr
import pandas as pd
import requests
from bs4 import BeautifulSoup

NAVER_API = "https://m.stock.naver.com/api/stock"
NAVER_US_API = "https://api.stock.naver.com/stock"
NAVER_STOCK_API = "https://stock.naver.com/api/securityService/stock"
NAVER_FINANCE_API = "https://stock.naver.com/api/securityService/stock/finance"
NAVER_DOMESTIC_API = "https://stock.naver.com/api/stockSecurity/items/v2/domestic"
YAHOO_TS = "https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries"

# FinanceDataReader's KRX listing is a dated CSV snapshot published on GitHub.
# The file for the latest trading day is often missing for a few hours, so the
# app walks back to the most recent published snapshot instead of failing.
KRX_RESOURCE_URL = (
    "http://data.krx.co.kr/comm/bldAttendant/executeForResourceBundle.cmd"
    "?baseName=krx.mdc.i18n.component&key=B128.bld"
)
FDR_KRX_CACHE_URL = (
    "https://raw.githubusercontent.com/FinanceData/fdr_krx_data_cache/"
    "refs/heads/master/data/listing/krx/{date}.csv"
)
KRX_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
    ),
    "Referer": "https://data.krx.co.kr/contents/MDC/MDI/outerLoader/index.cmd",
}

# US listings: S&P500 comes from Wikipedia, NASDAQ/NYSE from Naver. Both can
# fail or hang independently, so each market is fetched with its own timeout
# and a bundled snapshot fills in whatever could not be loaded.
US_MARKETS = ("S&P500", "NASDAQ", "NYSE")
US_SNAPSHOT = "us_listing.csv"
WIKI_SP500_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
NAVER_US_LISTING_URL = (
    "https://api.stock.naver.com/stock/exchange/{exchange}/marketValue"
)
NAVER_US_EXCHANGE = {"NASDAQ": "NASDAQ", "NYSE": "NYSE"}
WORLD_BANK_GDP_URL = (
    "https://api.worldbank.org/v2/country/{country}/indicator/"
    "NY.GDP.MKTP.CN?format=json&per_page=20&date=2010:2026"
)
WORLD_BANK_MARCAP_URL = (
    "https://api.worldbank.org/v2/country/{country}/indicator/"
    "CM.MKT.LCAP.GD.ZS?format=json&per_page=100&date=1980:2026"
)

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
    "OperatingRevenue",
    "CostOfRevenue",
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
    "Goodwill",
    "GoodwillAndOtherIntangibleAssets",
    "IntangibleAssets",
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
    "MinorityInterest",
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
    reuters_code: str = ""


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
    # Latest Naver worldstock financial snapshot (US fallback only).
    naver_us_financials: dict[str, float] = field(default_factory=dict)
    prices: pd.DataFrame = field(default_factory=pd.DataFrame)
    trailing_eps: pd.Series = field(default_factory=pd.Series)
    # Generic consensus snapshot in native currency (currently Yahoo/US).
    consensus: dict[str, float | str] = field(default_factory=dict)
    # Yahoo 0y/+1y revenue and EPS estimates (native currency).
    consensus_estimates: list[dict] = field(default_factory=list)
    # Median trailing PER / PBR of same-industry peers.
    industry_per: float = float("nan")
    industry_pbr: float = float("nan")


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
_DATA_DIR = Path(__file__).resolve().parent / "data"


def _load_snapshot(filename: str) -> pd.DataFrame | None:
    """Load a bundled listing snapshot used when the live endpoint fails."""
    path = _DATA_DIR / filename
    if not path.exists():
        return None
    try:
        return pd.read_csv(path, dtype={"Code": str})
    except Exception:
        return None


def _clean_krx_listing(df: pd.DataFrame | None) -> pd.DataFrame:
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


def get_krx_listing() -> pd.DataFrame:
    """Return a cleaned KRX stock list (KOSPI + KOSDAQ + KONEX).

    ``fdr.StockListing("KRX")`` reads a dated CSV snapshot from GitHub for the
    latest trading day. That snapshot is published with a delay, so the current
    day often returns 404 while the exchange itself still responds. When the
    live call fails, walk back day by day to the newest published snapshot,
    then fall back to the bundled CSV so the app can always start.
    """
    last_error: Exception | None = None
    try:
        df = fdr.StockListing("KRX")
        if df is not None and not df.empty:
            cleaned = _clean_krx_listing(df)
            # The current-day file is published before the market opens and can
            # contain only NaNs for price/market cap; use an older file instead.
            if cleaned["Marcap"].notna().any():
                return cleaned
    except Exception as exc:
        last_error = exc

    cached = _get_krx_listing_from_cache()
    if cached is not None and not cached.empty:
        return _clean_krx_listing(cached)

    snapshot = _load_snapshot("krx_listing.csv")
    if snapshot is not None and not snapshot.empty:
        return _clean_krx_listing(snapshot)

    if last_error is not None:
        raise last_error
    return _clean_krx_listing(None)


def _krx_reference_date() -> date:
    """Return the latest trading date reported by KRX (today on failure)."""
    try:
        response = requests.get(KRX_RESOURCE_URL, headers=KRX_HEADERS, timeout=TIMEOUT)
        response.raise_for_status()
        raw = response.json()["result"]["output"][0]["max_work_dt"]
        return date(int(raw[:4]), int(raw[4:6]), int(raw[6:8]))
    except Exception:
        return date.today()


def _get_krx_listing_from_cache(max_lookback_days: int = 14) -> pd.DataFrame | None:
    """Fetch the newest published KRX snapshot, walking back up to N days."""
    reference = _krx_reference_date()
    for offset in range(max_lookback_days + 1):
        day = reference - timedelta(days=offset)
        url = FDR_KRX_CACHE_URL.format(date=day.isoformat())
        try:
            response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
        except Exception:
            continue
        if response.status_code != 200 or not response.content:
            continue
        try:
            df = pd.read_csv(
                io.StringIO(response.text),
                index_col=0,
                dtype={"Code": str, "Dept": str, "ChangeCode": str, "MarketId": str},
            )
        except Exception:
            continue
        if not df.empty:
            marcap = (
                pd.to_numeric(df["Marcap"], errors="coerce")
                if "Marcap" in df.columns
                else None
            )
            if isinstance(marcap, pd.Series) and marcap.notna().any():
                return df
    return None


def _empty_us_listing() -> pd.DataFrame:
    return pd.DataFrame(
        columns=[
            "Code",
            "Name",
            "Market",
            "Industry",
            "Close",
            "Marcap",
            "Stocks",
            "ReutersCode",
        ]
    )


def _normalize_us_code(values: pd.Series) -> pd.Series:
    """Map Wikipedia/Naver tickers to Yahoo style (BRK.B, BRK B -> BRK-B)."""
    return (
        values.astype(str)
        .str.upper()
        .str.strip()
        .str.replace(r"[.\s]+", "-", regex=True)
    )


def _to_number_series(values: pd.Series) -> pd.Series:
    """Parse numeric API fields that may come as comma/currency strings."""
    cleaned = (
        values.astype(str)
        .str.replace(",", "", regex=False)
        .str.replace("$", "", regex=False)
        .str.strip()
    )
    return pd.to_numeric(cleaned, errors="coerce")


def _fetch_sp500_listing() -> pd.DataFrame:
    """Scrape the S&P 500 constituents table from Wikipedia."""
    response = requests.get(WIKI_SP500_URL, headers=HEADERS, timeout=TIMEOUT)
    response.raise_for_status()
    try:
        tables = pd.read_html(io.StringIO(response.text), header=0)
    except ValueError as exc:
        raise ValueError("S&P500 표를 읽지 못했습니다.") from exc
    if not tables:
        raise ValueError("S&P500 표가 비어 있습니다.")

    df = tables[0].rename(
        columns={
            "Security": "Name",
            "Ticker symbol": "Symbol",
            "GICS Sub-Industry": "Industry",
        }
    )
    if "Symbol" not in df.columns or "Name" not in df.columns:
        raise ValueError("S&P500 표 형식이 변경되었습니다.")

    df = df.copy()
    # Yahoo uses BRK-B where Wikipedia writes BRK.B.
    df["Symbol"] = _normalize_us_code(df["Symbol"])
    df["Name"] = df["Name"].astype(str).str.strip()
    df["Industry"] = df.get("Industry", "").fillna("").astype(str)
    df["Market"] = "US"
    df["Exchange"] = "S&P500"
    df["ReutersCode"] = ""
    df["Close"] = float("nan")
    df["Marcap"] = float("nan")
    return df[
        [
            "Symbol",
            "Name",
            "Market",
            "Industry",
            "Exchange",
            "ReutersCode",
            "Close",
            "Marcap",
        ]
    ].rename(columns={"Symbol": "Code"})


def _fetch_naver_us_listing(market: str) -> pd.DataFrame:
    """Page through Naver's US market-value listing for NASDAQ or NYSE."""
    exchange = NAVER_US_EXCHANGE.get(market)
    if exchange is None:
        raise ValueError(f"지원하지 않는 시장입니다: {market}")

    rows: list[dict] = []
    for page in range(1, 101):
        url = (
            f"{NAVER_US_LISTING_URL.format(exchange=exchange)}"
            f"?page={page}&pageSize=60"
        )
        response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
        response.raise_for_status()
        stocks = (response.json() or {}).get("stocks") or []
        if not stocks:
            break
        rows.extend(stocks)
    if not rows:
        raise ValueError(f"{market} 종목 목록이 비어 있습니다.")

    df = pd.DataFrame(rows)
    if "symbolCode" not in df.columns:
        raise ValueError(f"{market} 응답 형식이 변경되었습니다.")
    industries = df["industryCodeType"] if "industryCodeType" in df.columns else None
    result = pd.DataFrame(
        {
            "Code": _normalize_us_code(df["symbolCode"]),
            "Name": (
                df.get("stockNameEng", df.get("stockName", ""))
                .astype(str)
                .str.strip()
            ),
            "Market": "US",
            "Industry": industries.apply(
                lambda item: str(item.get("industryGroupKor") or "")
                if isinstance(item, dict)
                else ""
            )
            if industries is not None
            else "",
            "Exchange": market,
            "ReutersCode": (
                df["reutersCode"].fillna("").astype(str).str.strip()
                if "reutersCode" in df.columns
                else ""
            ),
            "Close": (
                _to_number_series(df["closePriceRaw"])
                if "closePriceRaw" in df.columns
                else float("nan")
            ),
            "Marcap": (
                _to_number_series(df["marketValueRaw"])
                if "marketValueRaw" in df.columns
                else float("nan")
            ),
        }
    )
    return result


def _fetch_us_market(market: str) -> pd.DataFrame:
    if market == "S&P500":
        return _fetch_sp500_listing()
    return _fetch_naver_us_listing(market)


def get_us_listing() -> pd.DataFrame:
    """Return a de-duplicated S&P500/NASDAQ/NYSE ticker list.

    Each market is fetched independently with retries and a per-request timeout.
    If a market fails, the bundled snapshot fills only that market, so a partial
    outage never empties the whole search list. ``listing_source`` in ``attrs``
    tells the UI whether live data, the snapshot, or a mix was used.
    """
    frames: list[pd.DataFrame] = []
    failed: list[str] = []
    last_error: Exception | None = None

    for market in US_MARKETS:
        loaded: pd.DataFrame | None = None
        for attempt in range(2):
            try:
                loaded = _fetch_us_market(market)
                if loaded is not None and not loaded.empty:
                    break
            except Exception as exc:
                last_error = exc
            time.sleep(0.8 * (attempt + 1))
        if loaded is not None and not loaded.empty:
            frames.append(loaded)
        else:
            failed.append(market)

    live_markets = len(frames)
    snapshot_used: list[str] = []
    snapshot = _load_snapshot(US_SNAPSHOT)

    if failed and snapshot is not None and not snapshot.empty and "Exchange" in snapshot:
        fill = snapshot[snapshot["Exchange"].isin(failed)].drop(
            columns=["Exchange"], errors="ignore"
        )
        if not fill.empty:
            frames.append(fill)
            snapshot_used = failed
    elif not frames and snapshot is not None and not snapshot.empty:
        frames = [snapshot.drop(columns=["Exchange"], errors="ignore")]
        snapshot_used = list(US_MARKETS)

    if not frames:
        if last_error is not None:
            raise last_error
        return _empty_us_listing()

    df = pd.concat(frames, ignore_index=True)
    for column in ("ReutersCode", "Close", "Marcap", "Stocks"):
        if column not in df.columns:
            df[column] = "" if column == "ReutersCode" else float("nan")
    df["ReutersCode"] = df["ReutersCode"].fillna("").astype(str).str.strip()
    df["Code"] = df["Code"].astype(str).str.upper().str.strip()

    # S&P500 rows come from Wikipedia and carry no Naver code or market cap;
    # borrow those values from the matching NASDAQ/NYSE row before de-duping.
    fill_maps: dict[str, pd.Series] = {}
    for column in ("ReutersCode", "Close", "Marcap"):
        valid = df[column].notna()
        if column == "ReutersCode":
            valid = valid & df[column].ne("")
        fill_maps[column] = (
            df.loc[valid, ["Code", column]]
            .drop_duplicates("Code")
            .set_index("Code")[column]
        )
    df = df.drop_duplicates("Code").copy()
    for column, mapping in fill_maps.items():
        missing = (
            df[column].astype(str).str.strip().eq("")
            if column == "ReutersCode"
            else df[column].isna()
        )
        if missing.any() and not mapping.empty:
            df.loc[missing, column] = df.loc[missing, "Code"].map(mapping)

    # Fill any remaining gaps (S&P 500 rows, partial Naver responses) from the
    # bundled snapshot so downstream screens such as the Buffett indicator
    # still have a market-cap total when a live endpoint is unavailable.
    if snapshot is not None and not snapshot.empty and "Code" in snapshot.columns:
        snap = snapshot.copy()
        snap["Code"] = snap["Code"].astype(str).str.upper().str.strip()
        snap = snap.drop_duplicates("Code").set_index("Code")
        for column in ("ReutersCode", "Close", "Marcap"):
            if column not in snap.columns or column not in df.columns:
                continue
            if column == "ReutersCode":
                missing = (
                    df[column].fillna("").astype(str).str.strip().eq("")
                )
            else:
                missing = df[column].isna()
            if missing.any():
                mapped = df.loc[missing, "Code"].map(snap[column])
                if column == "ReutersCode":
                    mapped = mapped.fillna("").astype(str)
                df.loc[missing, column] = mapped

    df["Name"] = df["Name"].astype(str).str.strip()
    df["Industry"] = df.get("Industry", "").fillna("").astype(str)
    df["Stocks"] = float("nan")
    result = (
        df[
            [
                "Code",
                "Name",
                "Market",
                "Industry",
                "Close",
                "Marcap",
                "Stocks",
                "ReutersCode",
            ]
        ]
        .sort_values("Code")
        .reset_index(drop=True)
    )
    result.attrs["listing_source"] = (
        "snapshot" if live_markets == 0 else ("mixed" if snapshot_used else "live")
    )
    result.attrs["listing_failed_markets"] = list(snapshot_used or failed)
    return result


def snapshot_market_cap(region: str = "US") -> float:
    """Market-cap total from the bundled listing snapshot (offline fallback)."""
    region = "US" if str(region).upper() == "US" else "KR"
    snapshot = _load_snapshot(US_SNAPSHOT if region == "US" else "krx_listing.csv")
    if snapshot is None or snapshot.empty or "Marcap" not in snapshot.columns:
        return float("nan")
    return float(pd.to_numeric(snapshot["Marcap"], errors="coerce").sum())


def fetch_buffett_history(region: str) -> pd.DataFrame:
    """Annual market-cap/GDP history (%) from the World Bank."""
    country = "USA" if str(region).upper() == "US" else "KOR"
    try:
        payload = _get_json(WORLD_BANK_MARCAP_URL.format(country=country))
    except Exception:
        return pd.DataFrame(columns=["year", "ratio"])
    rows = payload[1] if isinstance(payload, list) and len(payload) > 1 else []
    points: list[tuple[int, float]] = []
    for row in rows:
        value = row.get("value")
        if value is None:
            continue
        try:
            points.append((int(row.get("date")), float(value)))
        except (TypeError, ValueError):
            continue
    if not points:
        return pd.DataFrame(columns=["year", "ratio"])
    return (
        pd.DataFrame(points, columns=["year", "ratio"])
        .sort_values("year")
        .reset_index(drop=True)
    )


def fetch_nominal_gdp(region: str) -> tuple[float, int]:
    """Latest annual nominal GDP in local currency (World Bank, no key)."""
    country = "USA" if str(region).upper() == "US" else "KOR"
    try:
        payload = _get_json(WORLD_BANK_GDP_URL.format(country=country))
    except Exception:
        return float("nan"), 0
    rows = payload[1] if isinstance(payload, list) and len(payload) > 1 else []
    for row in sorted(
        rows, key=lambda item: str(item.get("date") or ""), reverse=True
    ):
        value = row.get("value")
        if value is None:
            continue
        try:
            return float(value), int(row.get("date"))
        except (TypeError, ValueError):
            continue
    return float("nan"), 0


_KRX_INDEX_VAL_URL = "https://data.krx.co.kr/comm/bldAttendant/getJsonData.cmd"
_US_INDEX_PROXIES = (
    ("SPY", "S&P 500"),
    ("QQQ", "NASDAQ 100"),
    ("DIA", "Dow 30 (NYSE)"),
    ("IWM", "Russell 2000"),
)


def _fetch_krx_index_multiples() -> list[dict[str, float | str]]:
    """Fetch KOSPI and KOSDAQ market PER/PBR/dividend yield from KRX."""
    headers = {
        "User-Agent": HEADERS["User-Agent"],
        "Referer": "https://data.krx.co.kr/contents/MDC/MDI/mdiLoader",
    }
    targets = (("02", "코스피", "KOSPI"), ("03", "코스닥", "KOSDAQ"))
    results: list[dict[str, float | str]] = []
    today = pd.Timestamp.today()

    for mid_cls, target_name, label in targets:
        for offset in range(0, 8):
            dt = today - pd.Timedelta(days=offset)
            trd_dd = dt.strftime("%Y%m%d")
            try:
                resp = requests.post(
                    _KRX_INDEX_VAL_URL,
                    data={
                        "bld": "dbms/MDC/STAT/standard/MDCSTAT00701",
                        "idxIndMidclssCd": mid_cls,
                        "trdDd": trd_dd,
                    },
                    headers=headers,
                    timeout=TIMEOUT,
                )
                resp.raise_for_status()
                rows = resp.json().get("output") or []
            except Exception:
                continue
            matched = next(
                (r for r in rows if str(r.get("IDX_NM", "")).strip() == target_name),
                None,
            )
            if matched is None:
                continue
            per = _to_float(str(matched.get("WT_PER", "")).replace(",", ""))
            pbr = _to_float(str(matched.get("WT_STKPRC_NETASST_RTO", "")).replace(",", ""))
            div_y = _to_float(str(matched.get("DIV_YD", "")).replace(",", ""))
            if pd.isna(per) and pd.isna(pbr):
                continue
            results.append(
                {
                    "market": label,
                    "per": per,
                    "pbr": pbr,
                    "div_yield": div_y,
                    "as_of": dt.strftime("%Y-%m-%d"),
                    "source": "KRX",
                }
            )
            break
    return results


def _fetch_us_index_multiples() -> list[dict[str, float | str]]:
    """Fetch S&P 500, NASDAQ 100, Dow 30, and Russell 2000 PER/PBR via Yahoo ETFs."""
    results: list[dict[str, float | str]] = []
    session = _yahoo_session()
    for sym, label in _US_INDEX_PROXIES:
        per = float("nan")
        pbr = float("nan")
        for attempt in range(2):
            try:
                crumb = _yahoo_crumb(force=attempt > 0)
                url = (
                    f"https://query1.finance.yahoo.com/v10/finance/quoteSummary/{sym}"
                    f"?modules=summaryDetail,topHoldings&crumb={crumb}"
                )
                resp = session.get(url, timeout=TIMEOUT)
                if resp.status_code == 401:
                    global _YAHOO_CRUMB
                    _YAHOO_CRUMB = None
                    continue
                resp.raise_for_status()
                res_list = (resp.json().get("quoteSummary") or {}).get("result") or []
                if not res_list:
                    break
                sd = res_list[0].get("summaryDetail") or {}
                eh = (res_list[0].get("topHoldings") or {}).get("equityHoldings") or {}
                per = _to_float((sd.get("trailingPE") or {}).get("raw"))
                if pd.isna(per):
                    e_p = _to_float((eh.get("priceToEarnings") or {}).get("raw"))
                    if pd.notna(e_p) and e_p > 0:
                        per = 1.0 / e_p
                b_p = _to_float((eh.get("priceToBook") or {}).get("raw"))
                if pd.notna(b_p) and b_p > 0:
                    pbr = 1.0 / b_p
                break
            except Exception:
                continue
        if pd.notna(per) or pd.notna(pbr):
            results.append(
                {
                    "market": label,
                    "symbol": sym,
                    "per": per,
                    "pbr": pbr,
                    "source": f"Yahoo ({sym})",
                }
            )
    return results


def fetch_market_valuation_multiples(region: str) -> list[dict[str, float | str]]:
    """Fetch market-level PER and PBR split by major indices (KR: KOSPI/KOSDAQ, US: S&P500/NASDAQ/Dow/Russell)."""
    if str(region).upper() == "US":
        return _fetch_us_index_multiples()
    return _fetch_krx_index_multiples()


_FX_TARGETS = (
    ("FX_USDKRW", "달러 (USD)"),
    ("FX_EURKRW", "유로 (EUR)"),
    ("FX_JPYKRW", "엔 (JPY 100엔)"),
    ("FX_CNYKRW", "위안 (CNY)"),
)


def fetch_fx_rates() -> list[dict[str, float | str]]:
    """Fetch KRW-based exchange rates (USD, EUR, JPY 100, CNY) from Naver."""
    rows: list[dict[str, float | str]] = []
    for code, label in _FX_TARGETS:
        try:
            payload = _get_json(
                f"https://m.stock.naver.com/front-api/marketIndex/productDetail"
                f"?category=exchange&reutersCode={code}",
                MOBILE_HEADERS,
            )
            result = payload.get("result") or {}
            rate = _to_float(result.get("closePrice") or result.get("calcPrice"))
            if pd.isna(rate):
                continue
            rows.append(
                {
                    "code": code,
                    "label": label,
                    "rate": float(rate),
                    "change": _to_float(result.get("fluctuations")),
                    "change_pct": _to_float(result.get("fluctuationsRatio")),
                    "traded_at": str(result.get("localTradedAt") or ""),
                }
            )
        except Exception:
            continue
    return rows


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


def _naver_us_candidates(code: str, reuters_code: str = "") -> list[str]:
    """Candidate Naver codes for a US ticker.

    Naver uses ``AAPL.O`` for NASDAQ, the plain symbol for most NYSE names and
    special codes such as ``BRKb`` for share classes.
    """
    candidates: list[str] = []
    if reuters_code:
        candidates.append(reuters_code.strip())
    symbol = str(code or "").strip().upper()
    if symbol:
        candidates.extend([symbol, f"{symbol}.O", symbol.replace("-", ".")])
        if "-" in symbol:
            base, _, share_class = symbol.rpartition("-")
            candidates.append(f"{base}{share_class.lower()}")
    seen: set[str] = set()
    ordered: list[str] = []
    for candidate in candidates:
        if candidate and candidate not in seen:
            seen.add(candidate)
            ordered.append(candidate)
    return ordered


def fetch_naver_us_metrics(code: str, reuters_code: str = "") -> dict[str, float | str]:
    """Current US quote metrics from Naver, used when Yahoo quoteSummary fails.

    Yahoo blocks quoteSummary from some cloud IP ranges, which leaves market
    cap, shares, EPS, BPS and PER/PBR empty. Naver's basic endpoint exposes the
    same fields and is already used for the US listing, so it is a dependable
    fallback. Yahoo values still take precedence when available.
    """
    for candidate in _naver_us_candidates(code, reuters_code):
        try:
            payload = _get_json(f"{NAVER_US_API}/{candidate}/basic", HEADERS)
        except Exception:
            continue
        if not payload or payload.get("closePrice") is None:
            continue
        infos = {
            item.get("code"): item.get("value")
            for item in payload.get("stockItemTotalInfos") or []
            if item.get("code")
        }
        price = _to_float(payload.get("closePriceRaw") or payload.get("closePrice"))
        eps = _to_float(infos.get("eps"))
        bps = _to_float(infos.get("bps"))
        per = _to_float(infos.get("per"))
        pbr = _to_float(infos.get("pbr"))
        # Naver mixes class-share figures for some tickers (e.g. BRK-B inherits
        # class-A EPS). Drop ratios that cannot be right for the quoted price so
        # the caller falls back to statement-based calculations.
        if pd.notna(price) and price > 0 and pd.notna(eps) and eps > 0:
            ratio = price / eps
            if ratio < 1 or ratio > 500:
                eps = float("nan")
                per = float("nan")
        if pd.notna(price) and price > 0 and pd.notna(bps) and bps > 0:
            ratio = price / bps
            if ratio < 0.1 or ratio > 500:
                bps = float("nan")
                pbr = float("nan")
        return {
            "name": payload.get("stockNameEng") or payload.get("stockName") or "",
            "currency": (payload.get("currencyType") or {}).get("code") or "USD",
            "price": price,
            "market_cap": _to_float(payload.get("marketValueFullRaw")),
            "shares": _to_float(payload.get("countOfListedStock")),
            "eps": eps,
            "bps": bps,
            "per": per,
            "pbr": pbr,
            "dividend": _to_float(infos.get("dividend")),
            "high_52w": _to_float(infos.get("highPriceOf52Weeks")),
            "low_52w": _to_float(infos.get("lowPriceOf52Weeks")),
        }
    return {}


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
# Naver worldstock financials (US fallback)
# ---------------------------------------------------------------------------
def _naver_finance_table(
    reuters_code: str, statement: str, period: str = "annual"
) -> tuple[dict[str, dict[str, float]], list[dict], str]:
    url = f"{NAVER_FINANCE_API}/{statement}/{period}"
    response = requests.get(
        url,
        params={"reutersCode": reuters_code},
        headers=HEADERS,
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    payload = response.json()
    table: dict[str, dict[str, float]] = {}
    for row in payload.get("rowList") or []:
        title = row.get("title")
        if not title:
            continue
        table[title] = {
            key: _to_float((cell or {}).get("value"))
            for key, cell in (row.get("columns") or {}).items()
        }
    return table, payload.get("trTitleList") or [], str(payload.get("unit") or "")


def _latest_finance_key(
    titles: list[dict], prefer_ttm: bool = False
) -> str | None:
    if prefer_ttm:
        for item in titles:
            if item.get("key") == "last12month":
                return "last12month"
    keys = [
        str(item.get("key"))
        for item in titles
        if str(item.get("isConsensus", "N")).upper() == "N"
        and item.get("key") not in (None, "last12month")
    ]
    return max(keys) if keys else None


_NAVER_FINANCE_TABLES = (
    ("income", "annual"),
    ("balance", "annual"),
    ("cash", "annual"),
    ("ratios", "annual"),
    ("income", "quarter"),
    ("balance", "quarter"),
    ("ratios", "quarter"),
)


def _naver_us_tables(reuters_code: str) -> tuple[dict, str]:
    """Fetch each Naver worldstock statement once and share it downstream."""
    tables: dict[tuple[str, str], tuple[dict, list]] = {}
    unit = ""
    for statement, period in _NAVER_FINANCE_TABLES:
        try:
            table, titles, table_unit = _naver_finance_table(
                reuters_code, statement, period
            )
        except Exception:
            table, titles, table_unit = {}, [], ""
        tables[(statement, period)] = (table, titles)
        if not unit and statement in ("income", "ratios") and table_unit:
            unit = table_unit
    return tables, unit


def _naver_period_stamp(label: object) -> pd.Timestamp | None:
    text = str(label or "").strip()
    if not text or text == "last12month":
        return None
    try:
        return pd.Timestamp(text)
    except (TypeError, ValueError):
        return None


def _naver_column_series(
    table: dict[str, dict[str, float]], title: str, scale: float = 1.0
) -> pd.Series:
    values: dict[pd.Timestamp, float] = {}
    for key, raw in (table.get(title) or {}).items():
        stamp = _naver_period_stamp(key)
        if stamp is None or pd.isna(raw):
            continue
        values[stamp] = float(raw) * scale
    return pd.Series(values).sort_index()


def _naver_history(tables: dict) -> dict:
    """EPS/BPS/share history built from the shared Naver tables."""

    def build(
        statement: str,
        period: str,
        specs: dict[str, tuple[str, float]],
    ) -> pd.DataFrame:
        table, titles = tables.get((statement, period), ({}, []))
        frame = pd.DataFrame(
            {
                column: _naver_column_series(table, title, scale)
                for column, (title, scale) in specs.items()
            }
        )
        if frame.empty:
            return frame
        actual = {
            stamp
            for stamp in (
                _naver_period_stamp(item.get("key"))
                for item in titles
                if str(item.get("isConsensus", "N")).upper() != "Y"
            )
            if stamp is not None
        }
        if actual:
            frame = frame.loc[frame.index.intersection(sorted(actual))]
        return frame.dropna(how="all")

    annual = build(
        "ratios",
        "annual",
        {
            "BasicEPS": ("EPS", 1.0),
            "BPS": ("BPS", 1.0),
        },
    )
    shares_a = build(
        "balance", "annual", {"BasicAverageShares": ("보통주발행(백만 주)", 1e6)}
    )
    if not shares_a.empty:
        annual = annual.join(shares_a, how="outer") if not annual.empty else shares_a
    quarterly = build(
        "ratios",
        "quarter",
        {
            "BasicEPS": ("EPS", 1.0),
            "BPS": ("BPS", 1.0),
        },
    )
    shares_q = build(
        "balance", "quarter", {"BasicAverageShares": ("보통주발행(백만 주)", 1e6)}
    )
    income_q = build(
        "income", "quarter", {"TotalRevenue": ("매출", 1e6), "NetIncome": ("순이익", 1e6)}
    )
    quarterly = pd.concat([quarterly, shares_q, income_q], axis=1).sort_index()
    quarterly = quarterly.loc[:, ~quarterly.columns.duplicated()]

    trailing = pd.Series(dtype=float)
    eps = (
        pd.to_numeric(quarterly["BasicEPS"], errors="coerce").dropna().sort_index()
        if "BasicEPS" in quarterly.columns
        else pd.Series(dtype=float)
    )
    if len(eps) >= 4:
        trailing = eps.rolling(4).sum().dropna()
        trailing.name = "EPS"
    if trailing.empty:
        ratios_a, _ = tables.get(("ratios", "annual"), ({}, []))
        ttm = (ratios_a.get("EPS") or {}).get("last12month")
        if pd.notna(ttm):
            latest = annual.index.max() if not annual.empty else pd.Timestamp.today()
            trailing = pd.Series({latest: float(ttm)}, name="EPS")
    return {"annual": annual, "quarterly": quarterly, "trailing_eps": trailing}


def _naver_snapshot(tables: dict, period: str = "annual") -> dict[str, float]:
    income, income_titles = tables.get(("income", period), ({}, []))
    balance, balance_titles = tables.get(("balance", period), ({}, []))
    cash, cash_titles = tables.get(("cash", period), ({}, []))
    ratios, ratio_titles = tables.get(("ratios", period), ({}, []))

    annual_key = _latest_finance_key(income_titles)
    balance_key = _latest_finance_key(balance_titles) or annual_key
    cash_key = _latest_finance_key(cash_titles) or annual_key
    ratio_key = _latest_finance_key(ratio_titles, prefer_ttm=True)
    if not annual_key:
        return {}

    def value(
        table: dict[str, dict[str, float]], title: str, key: str | None, scale: float = 1.0
    ) -> float:
        if key is None:
            return float("nan")
        raw = table.get(title, {}).get(key, float("nan"))
        return float(raw) * scale if pd.notna(raw) else float("nan")

    snapshot: dict[str, float] = {
        "TotalRevenue": value(income, "매출", annual_key, 1e6),
        "OperatingIncome": value(income, "영업이익", annual_key, 1e6),
        "NetIncome": value(income, "순이익", annual_key, 1e6),
        "StockholdersEquity": value(balance, "총 자본", balance_key, 1e6),
        "TotalAssets": value(balance, "자산", balance_key, 1e6),
        "TotalLiabilitiesNetMinorityInterest": value(
            balance, "총 부채", balance_key, 1e6
        ),
        "CurrentAssets": value(balance, "유동자산", balance_key, 1e6),
        "CurrentLiabilities": value(balance, "유동부채", balance_key, 1e6),
        "TotalDebt": value(balance, "부채", balance_key, 1e6),
        "CashCashEquivalentsAndShortTermInvestments": value(
            balance, "현금 및 단기투자자산", balance_key, 1e6
        ),
        "BasicAverageShares": value(balance, "보통주발행(백만 주)", balance_key, 1e6),
        "CapitalExpenditure": value(cash, "자본적지출", cash_key, 1e6),
        "EBITDA": value(ratios, "EBITDA", ratio_key, 1e6),
        "BasicEPS": value(ratios, "EPS", ratio_key),
        "BPS": value(ratios, "BPS", ratio_key),
        "PER": value(ratios, "PER", ratio_key),
        "PBR": value(ratios, "PBR", ratio_key),
        "ROE": value(ratios, "ROE", ratio_key) / 100,
        "DebtRatio": value(ratios, "부채비율", ratio_key) / 100,
        "OperatingMargin": value(ratios, "영업이익마진율", ratio_key) / 100,
        "DividendYield": value(ratios, "배당수익률", ratio_key) / 100,
    }
    depreciation = value(cash, "감가상각비/감모상각비", cash_key, 1e6)
    if pd.isna(depreciation):
        depreciation = value(income, "감가상각비", annual_key, 1e6)
    snapshot["ReconciledDepreciation"] = depreciation
    return {key: value for key, value in snapshot.items() if pd.notna(value)}


def fetch_naver_us_data(
    reuters_code: str, period: str = "annual"
) -> tuple[dict[str, float], dict]:
    """Naver snapshot plus EPS/share history for a US stock."""
    empty = {"annual": pd.DataFrame(), "quarterly": pd.DataFrame(), "trailing_eps": pd.Series(dtype=float)}
    if not reuters_code:
        return {}, empty
    tables, unit = _naver_us_tables(reuters_code)
    if not unit.upper().startswith("USD"):
        return {}, empty
    return _naver_snapshot(tables, period), _naver_history(tables)


def fetch_naver_us_financials(
    reuters_code: str, period: str = "annual"
) -> dict[str, float]:
    """Latest Naver worldstock financial snapshot, used only to fill Yahoo gaps."""
    return fetch_naver_us_data(reuters_code, period)[0]


@lru_cache(maxsize=128)
def fetch_kr_industry(code: str) -> str:
    """Fetch Korean stock WICS/KRX industry label from FnGuide summary page."""
    try:
        response = requests.get(
            "https://navercomp.wisereport.co.kr/v2/company/c1010001.aspx",
            params={"cmp_cd": code},
            headers={
                **HEADERS,
                "Referer": "https://stock.naver.com/",
            },
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")
    except Exception:
        return ""

    fallback = ""
    for el in soup.select("dt.line-left"):
        text = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
        if text.startswith("WICS"):
            return text.split(":", 1)[-1].strip()
        if ":" in text and not fallback:
            fallback = text.split(":", 1)[-1].strip()
    return fallback


@lru_cache(maxsize=64)
def _fnguide_overview_html(code: str) -> str:
    try:
        response = requests.get(
            "https://navercomp.wisereport.co.kr/v3/company/c1020001.aspx",
            params={"cmp_cd": code, "theme": "light", "cn": ""},
            headers={
                **HEADERS,
                "Referer": "https://stock.naver.com/",
            },
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        return response.text
    except Exception:
        return ""


def fetch_naver_kr_overview(code: str) -> dict:
    """Company profile from the FnGuide overview page used by Naver."""
    html = _fnguide_overview_html(str(code))
    if not html:
        return {}
    soup = BeautifulSoup(html, "html.parser")

    def clean(text: str) -> str:
        return re.sub(r"\s+", " ", str(text).replace("\xa0", " ")).strip()

    info: dict[str, str] = {}
    table = soup.find("table", id="cTB201")
    if table is not None:
        for row in table.find_all("tr"):
            cells = [
                clean(cell.get_text(" ", strip=True))
                for cell in row.find_all(["th", "td"])
            ]
            for index in range(0, len(cells) - 1, 2):
                key, value = cells[index], cells[index + 1]
                if key and value and key != "항목":
                    info[key] = value

    products: list[dict[str, object]] = []
    table = soup.find("table", id="cTB203")
    if table is not None:
        for row in table.find_all("tr")[1:]:
            cells = [
                clean(cell.get_text(" ", strip=True))
                for cell in row.find_all(["th", "td"])
            ]
            if len(cells) < 2 or not cells[0]:
                continue
            try:
                share = float(cells[1].replace(",", ""))
            except (TypeError, ValueError):
                continue
            products.append({"제품": cells[0], "비중": share})

    issues: list[dict[str, str]] = []
    table = soup.find("table", id="cTB202")
    if table is not None:
        for row in table.find_all("tr")[1:]:
            cells = [
                clean(cell.get_text(" ", strip=True))
                for cell in row.find_all(["th", "td"])
            ]
            if len(cells) >= 2 and cells[0]:
                issues.append({"날짜": cells[0], "내용": cells[1]})

    return {
        "info": info,
        "products": products,
        "issues": issues,
        "source": "FnGuide",
    }


def fetch_naver_us_overview(reuters_code: str) -> dict:
    """Company overview from Naver worldstock."""
    try:
        return _get_json(
            f"{NAVER_STOCK_API}/overview?reutersCode={reuters_code}", HEADERS
        )
    except Exception:
        return {}


def fetch_naver_us_consensus(reuters_code: str) -> dict:
    """Analyst consensus (recommendation mean and target price) from Naver."""
    try:
        return _get_json(
            f"{NAVER_STOCK_API}/{reuters_code}/consensus", HEADERS
        )
    except Exception:
        return {}


def fetch_naver_domestic_consensus(code: str) -> dict:
    """Analyst consensus for a Korean stock from Naver."""
    try:
        return _get_json(f"{NAVER_DOMESTIC_API}/{code}/consensus", HEADERS)
    except Exception:
        return {}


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
    payload = None
    last_error: Exception | None = None
    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        url = (
            f"https://{host}/ws/fundamentals-timeseries/v1/finance/timeseries/{symbol}"
            f"?symbol={symbol}&type={types}&period1={period1}&period2={end}"
        )
        try:
            response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
            response.raise_for_status()
            payload = response.json()
            break
        except Exception as exc:
            last_error = exc
    if payload is None:
        raise last_error or RuntimeError("Yahoo fundamentals request failed")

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

    # Yahoo sometimes omits TotalRevenue; OperatingRevenue or GrossProfit +
    # CostOfRevenue provides the same figure.
    if not df.empty:
        has_revenue = any(
            column in df.columns
            for column in ("TotalRevenue", "OperatingRevenue")
        )
        revenue = (
            pd.to_numeric(df["TotalRevenue"], errors="coerce")
            if "TotalRevenue" in df.columns
            else pd.Series(float("nan"), index=df.index, dtype=float)
        )
        if "OperatingRevenue" in df.columns:
            revenue = revenue.fillna(
                pd.to_numeric(df["OperatingRevenue"], errors="coerce")
            )
            has_revenue = True
        if "GrossProfit" in df.columns and "CostOfRevenue" in df.columns:
            derived = pd.to_numeric(
                df["GrossProfit"], errors="coerce"
            ) + pd.to_numeric(df["CostOfRevenue"], errors="coerce")
            revenue = revenue.fillna(derived)
            has_revenue = True
        if has_revenue:
            df["TotalRevenue"] = revenue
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
    annual = pd.DataFrame()
    quarterly = pd.DataFrame()
    for attempt in range(2):
        try:
            annual = _fetch_yahoo_period(symbol, "annual")
            quarterly = _fetch_yahoo_period(symbol, "quarterly")
        except Exception:
            annual, quarterly = pd.DataFrame(), pd.DataFrame()
        if not annual.empty:
            break
        if attempt == 0:
            time.sleep(0.6)

    if annual.empty and symbol.endswith((".KS", ".KQ")):
        alternative = symbol[:-3] + (".KQ" if symbol.endswith(".KS") else ".KS")
        try:
            annual = _fetch_yahoo_period(alternative, "annual")
            quarterly = _fetch_yahoo_period(alternative, "quarterly")
        except Exception:
            pass

    return annual, quarterly


def _fetch_yahoo_chart(symbol: str, years: int = 5) -> pd.DataFrame:
    """Daily OHLCV fallback when FinanceDataReader's price endpoint fails."""
    end = int(time.time())
    start = end - int(365.25 * years * 86400)
    result = []
    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        url = (
            f"https://{host}/v8/finance/chart/{symbol}"
            f"?period1={start}&period2={end}&interval=1d&events=div%2Csplits"
        )
        try:
            response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
            response.raise_for_status()
            result = (response.json().get("chart") or {}).get("result") or []
        except Exception:
            result = []
        if result:
            break
    if not result:
        return pd.DataFrame()
    data = result[0]
    timestamps = data.get("timestamp") or []
    if not timestamps:
        return pd.DataFrame()
    quote = ((data.get("indicators") or {}).get("quote") or [{}])[0] or {}
    index = pd.to_datetime(timestamps, unit="s", utc=True).tz_localize(None)
    frame = pd.DataFrame(
        {
            "Open": quote.get("open"),
            "High": quote.get("high"),
            "Low": quote.get("low"),
            "Close": quote.get("close"),
            "Volume": quote.get("volume"),
        },
        index=index,
    )
    return frame.dropna(subset=["Close"]).sort_index()


def fetch_prices(code: str, years: int = 5) -> pd.DataFrame:
    start = (pd.Timestamp.today() - pd.DateOffset(years=years)).strftime("%Y-%m-%d")
    try:
        prices = fdr.DataReader(code, start)
        if prices is not None and not prices.empty:
            prices = prices.copy()
            prices.index = pd.to_datetime(prices.index)
            return prices.sort_index()
    except Exception:
        pass

    # Yahoo chart endpoint is a reliable fallback for US tickers and KR codes.
    symbols = [str(code)]
    if str(code).isdigit():
        symbols = [f"{code}.KS", f"{code}.KQ"]
    for symbol in symbols:
        fallback = _fetch_yahoo_chart(symbol, years)
        if not fallback.empty:
            return fallback
    return pd.DataFrame()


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


def fetch_naver_peer_metrics(peers: list[str]) -> tuple[float, float]:
    """Median PER and PBR of Naver peer companies."""
    if not peers:
        return float("nan"), float("nan")
    from concurrent.futures import ThreadPoolExecutor

    def _peer_metrics(peer: str) -> tuple[float, float]:
        try:
            metrics = fetch_naver_metrics(peer)
            return (
                metrics.get("per", float("nan")),
                metrics.get("pbr", float("nan")),
            )
        except Exception:
            return float("nan"), float("nan")

    with ThreadPoolExecutor(max_workers=min(6, len(peers))) as pool:
        values = list(pool.map(_peer_metrics, peers[:8]))
    return (
        _median_per([value[0] for value in values]),
        _median_per([value[1] for value in values]),
    )


def fetch_naver_investor_flow(
    code: str, limit: int = 40
) -> pd.DataFrame:
    """Daily foreign/institution/individual net buying from Naver."""
    try:
        response = requests.get(
            f"{NAVER_API}/{code}/trend",
            params={"pageSize": max(limit, 5)},
            headers=MOBILE_HEADERS,
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception:
        return pd.DataFrame()
    if not isinstance(payload, list):
        return pd.DataFrame()
    rows: list[dict[str, object]] = []
    for item in payload[: max(limit, 1)]:
        stamp = pd.to_datetime(
            str(item.get("bizdate") or ""), format="%Y%m%d", errors="coerce"
        )
        if pd.isna(stamp):
            continue
        rows.append(
            {
                "date": stamp,
                "foreign": _to_float(item.get("foreignerPureBuyQuant")),
                "institution": _to_float(item.get("organPureBuyQuant")),
                "individual": _to_float(item.get("individualPureBuyQuant")),
                "foreign_hold": _to_float(item.get("foreignerHoldRatio")),
                "volume": _to_float(item.get("accumulatedTradingVolume")),
            }
        )
    if not rows:
        return pd.DataFrame()
    frame = pd.DataFrame(rows).set_index("date").sort_index()
    return frame


def fetch_naver_peer_per(peers: list[str]) -> float:
    return fetch_naver_peer_metrics(peers)[0]


@lru_cache(maxsize=64)
def _fnguide_band_payload(code: str) -> dict:
    """Raw FnGuide band chart JSON (PER/PBR bands) for a Korean stock."""
    try:
        response = requests.get(
            "https://navercomp.wisereport.co.kr/v3/common/BandChart3.aspx",
            params={"cmp_cd": code, "gubun": "4"},
            headers={
                **HEADERS,
                "Referer": "https://navercomp.wisereport.co.kr/",
            },
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        return response.json()
    except Exception:
        return {}


def fetch_fnguide_bands(code: str) -> dict[str, pd.DataFrame]:
    """PER/PBR band chart frames from FnGuide, including consensus years."""
    payload = _fnguide_band_payload(str(code))
    frames: dict[str, pd.DataFrame] = {}
    for key, metric in (("bandChart1", "PER"), ("bandChart2", "PBR")):
        chart = payload.get(key) or {}
        price = chart.get("price") or []
        if not price:
            continue
        index = pd.DatetimeIndex(
            [pd.to_datetime(item.get("x"), unit="ms") for item in price]
        )
        frame = pd.DataFrame(index=index)
        frame["price"] = pd.to_numeric(
            pd.Series([item.get("y") for item in price], index=index),
            errors="coerce",
        )
        names = chart.get("name") or {}
        labels: list[str] = []
        for position, value_key in enumerate(
            ("val4", "val3", "val2", "val1"), start=1
        ):
            points = chart.get(value_key) or []
            values = pd.to_numeric(
                pd.Series(
                    [item.get("y") for item in points], index=index[: len(points)]
                ),
                errors="coerce",
            )
            frame[f"band{position}"] = values.reindex(index)
            labels.append(
                str(names.get(value_key.upper(), "")).strip() or value_key
            )
        frame.attrs["labels"] = labels
        frame.attrs["source"] = "FnGuide"
        frame.attrs["last_price_date"] = (
            frame["price"].dropna().index.max()
            if frame["price"].notna().any()
            else None
        )
        frames[metric] = frame.sort_index()
    return frames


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
        ebit = _to_float(row.get("OP"))
        eps = _to_float(row.get("EPS"))
        net_income = _to_float(row.get("NP"))
        bps = _to_float(row.get("BPS"))
        # Banks and financial holdings often leave revenue blank while still
        # providing operating income, net income, EPS and BPS.
        if pd.isna(ebit) and pd.isna(eps) and pd.isna(net_income):
            continue
        estimates.append(
            {
                "period": "estimate",
                "year": year,
                "revenue": (
                    float(revenue) * 1e8
                    if pd.notna(revenue) and revenue > 0
                    else None
                ),
                "ebit": ebit * 1e8 if pd.notna(ebit) else None,
                "eps": eps if pd.notna(eps) else None,
                "net_income": net_income * 1e8 if pd.notna(net_income) else None,
                "bps": bps if pd.notna(bps) else None,
                "source": "FnGuide",
            }
        )
    return estimates


def fetch_yahoo_peer_metrics(peers: list[str]) -> tuple[float, float]:
    """Median PER and PBR of US peers, with a Naver fallback."""
    if not peers:
        return float("nan"), float("nan")
    from concurrent.futures import ThreadPoolExecutor

    def _peer_metrics(peer: str) -> tuple[float, float]:
        try:
            quote = fetch_yahoo_quote(peer)
            per = quote.get("per")
            pbr = quote.get("pbr")
            price = quote.get("price")
            eps = quote.get("eps")
            bps = quote.get("bps")
            if (per is None or pd.isna(per)) and price and eps and eps > 0:
                per = float(price) / float(eps)
            if (pbr is None or pd.isna(pbr)) and price and bps and bps > 0:
                pbr = float(price) / float(bps)
            if per is None or pd.isna(per) or pbr is None or pd.isna(pbr):
                naver = fetch_naver_us_metrics(peer)
                if per is None or pd.isna(per):
                    per = naver.get("per", float("nan"))
                if pbr is None or pd.isna(pbr):
                    pbr = naver.get("pbr", float("nan"))
            return per, pbr
        except Exception:
            return float("nan"), float("nan")

    with ThreadPoolExecutor(max_workers=min(4, len(peers))) as pool:
        values = list(pool.map(_peer_metrics, peers[:6]))
    return (
        _median_per([value[0] for value in values]),
        _median_per([value[1] for value in values]),
    )


def fetch_yahoo_peer_per(peers: list[str]) -> float:
    return fetch_yahoo_peer_metrics(peers)[0]


# ---------------------------------------------------------------------------
# Bundle
# ---------------------------------------------------------------------------
def _latest_value(df: pd.DataFrame | None, column: str) -> float:
    if df is None or df.empty or column not in df.columns:
        return float("nan")
    series = pd.to_numeric(df[column], errors="coerce").dropna()
    return float(series.iloc[-1]) if not series.empty else float("nan")


def _naver_finance_frame(
    frame: pd.DataFrame | None,
    consensus: set[str],
    items: tuple[str, ...],
    scale: float = 1.0,
) -> pd.DataFrame:
    """Convert Naver mobile statement rows (억원) into a period-indexed frame."""
    if frame is None or frame.empty:
        return pd.DataFrame()
    rows: dict[pd.Timestamp, dict[str, float]] = {}
    for column in frame.columns:
        if column in consensus:
            continue
        stamp = _period_end(column)
        if stamp is None:
            continue
        values: dict[str, float] = {}
        for item in items:
            if item not in frame.index:
                continue
            value = frame.loc[item, column]
            if pd.notna(value):
                values[item] = float(value) * scale
        if values:
            rows[stamp] = values
    out = pd.DataFrame.from_dict(rows, orient="index").sort_index()
    return out.rename(
        columns={
            "EPS": "BasicEPS",
            "매출액": "TotalRevenue",
            "영업이익": "OperatingIncome",
            "당기순이익": "NetIncome",
        }
    )


def _merge_period_frame(
    base: pd.DataFrame | None,
    extra: pd.DataFrame | None,
    tolerance_days: int = 20,
) -> pd.DataFrame:
    """Merge an alternate history, snapping near-identical period ends.

    Yahoo and Naver label the same fiscal period a few days apart (for example
    2025-09-30 vs 2025-09-27), so exact index matching would duplicate rows.
    Base values win; the alternate frame only fills gaps and new periods.
    """
    if extra is None or extra.empty:
        return base if base is not None else pd.DataFrame()
    extra = extra.copy()
    extra.index = pd.to_datetime(extra.index)
    if base is None or base.empty:
        return extra.sort_index()
    result = base.copy()
    result.index = pd.to_datetime(result.index)
    mapped: list[pd.Timestamp] = []
    for stamp in extra.index:
        deltas = pd.Series((result.index - stamp).days, index=result.index).abs()
        if not deltas.empty and int(deltas.min()) <= tolerance_days:
            mapped.append(pd.Timestamp(deltas.idxmin()))
        else:
            mapped.append(pd.Timestamp(stamp))
    extra.index = pd.DatetimeIndex(mapped)
    extra = extra[~extra.index.duplicated(keep="last")]
    merged = result.combine_first(extra)
    return merged.sort_index()


def _ttm_eps_from_net_income(
    quarterly: pd.DataFrame | None, shares: float
) -> pd.Series:
    """Trailing EPS from the last four quarterly net-income values."""
    if (
        quarterly is None
        or quarterly.empty
        or "NetIncome" not in quarterly.columns
        or pd.isna(shares)
        or not shares
        or shares <= 0
    ):
        return pd.Series(dtype=float)
    income = pd.to_numeric(quarterly["NetIncome"], errors="coerce").dropna().sort_index()
    if len(income) < 4:
        return pd.Series(dtype=float)
    eps = (income.rolling(4).sum() / float(shares)).dropna()
    eps.name = "EPS"
    return eps


def build_bundle(
    code: str,
    name: str,
    market: str,
    price: float,
    market_cap: float,
    shares: float,
    peers: tuple[str, ...] = (),
    industry: str = "",
    reuters_code: str = "",
) -> StockBundle:
    """Fetch everything needed by the UI for one stock (KR or US)."""
    is_us = str(market).upper() == "US"
    prices = fetch_prices(code)
    consensus_data: dict[str, float | str] = {}
    consensus_estimates: list[dict] = []
    industry_per = float("nan")
    industry_pbr = float("nan")
    naver_financials: dict[str, float] = {}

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
        naver_quote = fetch_naver_us_metrics(symbol, reuters_code)
        naver_financials: dict[str, float] = {}
        naver_history: dict = {
            "annual": pd.DataFrame(),
            "quarterly": pd.DataFrame(),
            "trailing_eps": pd.Series(dtype=float),
        }
        if reuters_code:
            naver_financials, naver_history = fetch_naver_us_data(reuters_code)
        annual = _merge_period_frame(annual, naver_history.get("annual"))
        quarterly = _merge_period_frame(quarterly, naver_history.get("quarterly"))
        if trailing_eps is None or trailing_eps.empty:
            trailing_eps = naver_history.get("trailing_eps", pd.Series(dtype=float))
        if naver_quote:
            # Yahoo quoteSummary is blocked from some cloud IPs; keep its values
            # when present and fill the gaps from Naver.
            merged = dict(naver_quote)
            for key, value in quote.items():
                if value is None:
                    continue
                if isinstance(value, float) and pd.isna(value):
                    continue
                merged[key] = value
            quote = merged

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
            if shares is None or pd.isna(shares):
                shares = _latest_value(annual, "BasicAverageShares")
            if shares is None or pd.isna(shares):
                shares = naver_financials.get("BasicAverageShares")
        if trailing_eps is None or trailing_eps.empty:
            trailing_eps = _ttm_eps_from_net_income(quarterly, shares)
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
        industry_per, industry_pbr = fetch_yahoo_peer_metrics(list(peers))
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

        naver_extra = _naver_finance_frame(naver_annual, consensus, ("EPS", "BPS"))
        annual = _merge_period_frame(annual, naver_extra)
        naver_financial_rows = _naver_finance_frame(
            naver_annual,
            consensus,
            ("매출액", "영업이익", "당기순이익"),
            scale=1e8,
        )
        annual = _merge_period_frame(annual, naver_financial_rows)

        if not price or pd.isna(price):
            price = metrics.get("close_price", float("nan"))
        if not shares or pd.isna(shares) or shares <= 0:
            if not market_cap or pd.isna(market_cap):
                market_cap = metrics.get("market_cap", float("nan"))
            if (
                price
                and not pd.isna(price)
                and market_cap
                and not pd.isna(market_cap)
            ):
                shares = float(market_cap) / float(price)
            else:
                shares = float("nan")
        if trailing_eps is None or trailing_eps.empty:
            trailing_eps = _ttm_eps_from_net_income(quarterly, shares)
        currency = "KRW"

        industry_peers = fetch_naver_industry_peers(code)
        industry_per, industry_pbr = fetch_naver_peer_metrics(industry_peers)
        # FnGuide consensus (2026E~2028E) is richer than Yahoo's 0y/+1y:
        # it includes operating income and net income, not just revenue/EPS.
        consensus_estimates = fetch_fnguide_consensus(code)
        needs_yahoo = len(consensus_estimates) < 2 or any(
            estimate.get("revenue") is None
            or pd.isna(estimate.get("revenue"))
            for estimate in consensus_estimates
        )
        if needs_yahoo:
            try:
                kr_quote = fetch_yahoo_quote(symbol)
            except Exception:
                kr_quote = {}
            by_year = {
                int(estimate["year"]): estimate
                for estimate in consensus_estimates
                if estimate.get("year")
            }
            for estimate in kr_quote.get("estimates", []) or []:
                try:
                    year = int(estimate.get("year"))
                except (TypeError, ValueError):
                    continue
                if year in by_year:
                    row = by_year[year]
                    if row.get("revenue") is None or pd.isna(row.get("revenue")):
                        row["revenue"] = estimate.get("revenue")
                    if row.get("eps") is None or pd.isna(row.get("eps")):
                        row["eps"] = estimate.get("eps")
                else:
                    consensus_estimates.append(estimate)
            consensus_estimates.sort(key=lambda item: int(item.get("year") or 0))
        if not industry:
            industry = fetch_kr_industry(code)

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
        reuters_code=reuters_code if is_us else code,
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
        naver_us_financials=naver_financials,
        prices=prices,
        trailing_eps=trailing_eps,
        consensus=consensus_data,
        consensus_estimates=consensus_estimates,
        industry_per=industry_per,
        industry_pbr=industry_pbr,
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
    """Daily PER/PBR/P-S history from reported EPS/BPS/sales and prices.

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
            if pd.isna(shares) or not shares or shares <= 0:
                shares = bundle.profile.shares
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

            revenue = row.get("TotalRevenue")
            if pd.notna(revenue) and pd.notna(shares) and shares > 0:
                events.append(
                    {
                        "effective": period_end + pd.Timedelta(days=90),
                        "kind": "SPS",
                        "value": float(revenue) / shares,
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
                shares = bundle.profile.shares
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

    # --- trailing 12M sales per share (P/S history) ----------------------
    if bundle.quarterly is not None and not bundle.quarterly.empty:
        quarterly_sorted = bundle.quarterly.sort_index()
        revenues = (
            pd.to_numeric(quarterly_sorted["TotalRevenue"], errors="coerce")
            if "TotalRevenue" in quarterly_sorted.columns
            else None
        )
        if isinstance(revenues, pd.Series):
            for position, (date, row) in enumerate(quarterly_sorted.iterrows()):
                window = revenues.iloc[max(0, position - 3) : position + 1].dropna()
                if len(window) < 4:
                    continue
                shares = row.get("BasicAverageShares")
                if pd.isna(shares) or not shares or shares <= 0:
                    shares = row.get("DilutedAverageShares")
                if pd.isna(shares) or not shares or shares <= 0:
                    shares = bundle.profile.shares
                if pd.isna(shares) or not shares or shares <= 0:
                    continue
                events.append(
                    {
                        "effective": pd.Timestamp(date) + pd.Timedelta(days=45),
                        "kind": "SPS",
                        "value": float(window.sum()) / float(shares),
                    }
                )

    # If statement events are unusable, anchor the current metrics so the chart
    # still renders instead of showing an empty state.
    fallback_used = False
    anchor = close.index.min()
    current_eps = bundle.metrics.get("eps", float("nan"))
    current_bps = bundle.metrics.get("bps", float("nan"))
    if (
        not any(event["kind"] == "EPS" for event in events)
        and pd.notna(current_eps)
        and current_eps > 0
    ):
        events.append({"effective": anchor, "kind": "EPS", "value": float(current_eps)})
        fallback_used = True
    if (
        not any(event["kind"] == "BPS" for event in events)
        and pd.notna(current_bps)
        and current_bps > 0
    ):
        events.append({"effective": anchor, "kind": "BPS", "value": float(current_bps)})
        fallback_used = True

    if not events:
        return pd.DataFrame()

    frame = pd.DataFrame(events).sort_values(["effective", "kind"], kind="stable")
    history = pd.DataFrame(index=close.index)
    for kind, column in (("EPS", "PER"), ("BPS", "PBR"), ("SPS", "PS")):
        subset = frame[frame["kind"] == kind]
        if subset.empty:
            continue
        series = subset.set_index("effective")["value"].astype(float)
        if series.index.min() > close.index.max():
            continue
        aligned = _step_align(series, close.index)
        history[column] = close / aligned.where(aligned > 0)

    history = history.dropna(how="all")
    history.attrs["fallback"] = fallback_used
    return history


def build_valuation_bands(
    bundle: StockBundle, metric: str = "PER", years: int = 5
) -> pd.DataFrame:
    """PER/PBR band chart data, extended with consensus EPS/BPS.

    The four band multiples come from the 10/30/70/90th percentiles of the
    historical multiple. Past prices use reported per-share values; the
    projection after the last price date interpolates toward consensus EPS/BPS
    so the bands behave like Naver's band chart.
    """
    metric = str(metric).upper()
    if metric not in ("PER", "PBR"):
        return pd.DataFrame()
    # Korean stocks: use FnGuide's band chart, the same data Naver displays.
    if str(bundle.profile.code).isdigit():
        try:
            fnguide = fetch_fnguide_bands(str(bundle.profile.code)).get(metric)
        except Exception:
            fnguide = None
        if fnguide is not None and not fnguide.empty:
            return fnguide
    history = build_valuation_history(bundle, years=years)
    prices = bundle.prices
    if (
        history.empty
        or metric not in history.columns
        or prices is None
        or prices.empty
        or "Close" not in prices.columns
    ):
        return pd.DataFrame()
    close = pd.to_numeric(prices["Close"], errors="coerce").dropna()
    if close.empty:
        return pd.DataFrame()
    close.index = pd.to_datetime(close.index)
    close = close.sort_index()

    multiple = pd.to_numeric(history[metric], errors="coerce")
    multiple = multiple.replace([float("inf"), float("-inf")], pd.NA).dropna()
    multiple = multiple[multiple > 0].reindex(close.index).dropna()
    if len(multiple) < 30:
        return pd.DataFrame()
    quantiles = multiple.quantile([0.1, 0.3, 0.7, 0.9])
    per_share = (close.reindex(multiple.index) / multiple).dropna()
    if per_share.empty:
        return pd.DataFrame()

    key = "eps" if metric == "PER" else "bps"
    estimates: dict[int, float] = {}
    for item in getattr(bundle, "consensus_estimates", []) or []:
        try:
            year = int(item.get("year"))
        except (TypeError, ValueError):
            continue
        value = item.get(key)
        if value is None or pd.isna(value) or float(value) <= 0:
            continue
        estimates[year] = float(value)

    if estimates:
        last_date = per_share.index.max()
        anchors: dict[pd.Timestamp, float] = {last_date: float(per_share.iloc[-1])}
        for year in sorted(estimates):
            stamp = pd.Timestamp(year=year, month=12, day=31)
            if stamp > last_date:
                anchors[stamp] = estimates[year]
        if len(anchors) > 1:
            anchor_series = pd.Series(anchors).sort_index()
            start = (last_date + pd.offsets.MonthBegin(1)).normalize()
            end = max(anchors)
            if start <= end:
                future_index = pd.date_range(start, end, freq="MS")
                combined = anchor_series.reindex(
                    anchor_series.index.union(future_index)
                ).interpolate(method="time")
                projected = combined.reindex(future_index).ffill()
                per_share = pd.concat([per_share, projected])
                per_share = per_share[
                    ~per_share.index.duplicated(keep="first")
                ].sort_index()

    frame = pd.DataFrame(index=per_share.index)
    frame["price"] = close.reindex(per_share.index)
    labels: list[str] = []
    for position, (quantile, value) in enumerate(quantiles.items(), start=1):
        frame[f"band{position}"] = per_share * float(value)
        labels.append(f"{int(round(float(quantile) * 100))}% · {float(value):.1f}배")
    frame.attrs["labels"] = labels
    frame.attrs["last_price_date"] = close.index.max()
    frame.attrs["multiples"] = [float(value) for value in quantiles.values]
    return frame.sort_index()
