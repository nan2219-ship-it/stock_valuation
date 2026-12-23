"""Offline unit tests for data_sources, ui.defaults, and ui.formatting."""
from __future__ import annotations

import math
import unittest

import numpy as np
import pandas as pd
import streamlit as st

import data_sources as ds
from ui import defaults as df
from ui import formatting as fmt


def make_sample_bundle(currency: str = "KRW") -> ds.StockBundle:
    is_us = currency == "USD"
    price = 200.0 if is_us else 70_000.0
    shares = 1_000_000.0
    scale = 1.0 if is_us else 1e8
    profile = ds.StockProfile(
        code="AAPL" if is_us else "005930",
        name="Apple" if is_us else "삼성전자",
        market="NASDAQ" if is_us else "KOSPI",
        yahoo_symbol="AAPL" if is_us else "005930.KS",
        price=price,
        market_cap=price * shares,
        shares=shares,
        high_52w=price * 1.15,
        low_52w=price * 0.80,
        currency=currency,
        industry="반도체" if not is_us else "Technology",
    )
    annual = pd.DataFrame(
        {
            "TotalRevenue": [800 * scale, 900 * scale, 1_000 * scale],
            "OperatingIncome": [120 * scale, 145 * scale, 170 * scale],
            "NetIncome": [100 * scale, 115 * scale, 135 * scale],
            "EBITDA": [150 * scale, 175 * scale, 205 * scale],
            "StockholdersEquity": [900 * scale, 1_000 * scale, 1_100 * scale],
            "ReconciledDepreciation": [50 * scale, 45 * scale, 40 * scale],
            "CashAndCashEquivalents": [100 * scale, 120 * scale, 140 * scale],
            "TotalDebt": [40 * scale, 47 * scale, 55 * scale],
            "BasicEPS": [100.0, 115.0, 135.0],
            "BasicAverageShares": [shares, shares, shares],
        },
        index=pd.to_datetime(["2023-12-31", "2024-12-31", "2025-12-31"]),
    )
    dates = pd.bdate_range("2024-01-02", periods=600)
    closes = np.linspace(price * 0.85, price, len(dates))
    prices = pd.DataFrame(
        {
            "Open": closes * 0.995,
            "High": closes * 1.01,
            "Low": closes * 0.99,
            "Close": closes,
            "Volume": np.full(len(dates), 100_000.0),
        },
        index=dates,
    )
    return ds.StockBundle(
        profile=profile,
        annual=annual,
        prices=prices,
        metrics={"PER": 15.0, "PBR": 1.8, "배당수익률": 0.02},
        industry_per=16.0,
        industry_pbr=1.9,
    )


class TestDataSourcesOffline(unittest.TestCase):
    def test_parsing_helpers(self) -> None:
        self.assertAlmostEqual(ds._to_float("1,234.5배"), 1234.5)
        self.assertAlmostEqual(ds._to_float("-12.3%"), -12.3)
        self.assertTrue(math.isnan(ds._to_float("-")))
        self.assertAlmostEqual(ds._parse_korean_amount("1조 2,345억"), 12345e8)
        self.assertAlmostEqual(ds._parse_korean_amount("500억"), 500e8)
        self.assertEqual(ds._yahoo_symbol("005930", "KOSPI"), "005930.KS")
        self.assertEqual(ds._yahoo_symbol("035720", "KOSDAQ"), "035720.KQ")

        nums = ds._to_number_series(pd.Series(["$1,234.50", "N/A", "200"]))
        self.assertAlmostEqual(float(nums.iloc[0]), 1234.50)
        self.assertTrue(pd.isna(nums.iloc[1]))
        self.assertAlmostEqual(float(nums.iloc[2]), 200.0)

    def test_snapshots_and_search_stocks(self) -> None:
        krx = ds._load_snapshot("krx_listing.csv")
        us = ds._load_snapshot("us_listing.csv")
        self.assertIsNotNone(krx)
        self.assertIsNotNone(us)
        self.assertFalse(krx.empty)
        self.assertFalse(us.empty)
        self.assertGreater(ds.snapshot_market_cap("KR"), 0.0)
        self.assertGreater(ds.snapshot_market_cap("US"), 0.0)

        from unittest.mock import Mock, patch

        ds.fetch_kr_industry.cache_clear()
        fake_resp = Mock()
        fake_resp.text = '<dl><dt class="line-left">KOSPI : 코스피 전기·전자</dt><dt class="line-left">WICS : 반도체와반도체장비</dt></dl>'
        fake_resp.raise_for_status = Mock()
        with patch.object(ds.requests, "get", return_value=fake_resp):
            ind = ds.fetch_kr_industry("005930")
        self.assertEqual(ind, "반도체와반도체장비")
        self.assertEqual(df.classify_industry(ind), "cyclical")

        fake_fx = {
            "result": {
                "closePrice": "1,339.00",
                "fluctuations": "0.50",
                "fluctuationsRatio": "0.04",
                "localTradedAt": "2026-12-23T21:36:53+09:00",
            }
        }
        with patch.object(ds, "_get_json", return_value=fake_fx):
            fx_rows = ds.fetch_fx_rates()
        self.assertEqual(len(fx_rows), 4)
        self.assertEqual(
            [row["label"] for row in fx_rows],
            ["달러 (USD)", "유로 (EUR)", "엔 (JPY 100엔)", "위안 (CNY)"],
        )
        self.assertAlmostEqual(float(fx_rows[0]["rate"]), 1339.0, places=2)

        hits = ds.search_stocks(krx, "삼성전자", limit=10)
        self.assertFalse(hits.empty)
        self.assertTrue((hits["Code"].astype(str) == "005930").any())

    def test_build_valuation_history_with_synthetic_bundle(self) -> None:
        bundle = make_sample_bundle("KRW")
        hist = ds.build_valuation_history(bundle, years=5)
        self.assertFalse(hist.empty)
        self.assertIn("PER", hist.columns)
        self.assertIn("PBR", hist.columns)


class TestDefaultsAndFormatting(unittest.TestCase):
    def test_classify_industry_and_compute_defaults(self) -> None:
        self.assertEqual(df.classify_industry("은행/금융"), "financial")
        self.assertEqual(df.classify_industry("리츠"), "reit")
        self.assertEqual(df.classify_industry("제약·바이오"), "biotech")
        self.assertEqual(df.classify_industry("반도체"), "cyclical")
        self.assertEqual(df.classify_industry("음식료"), "other")

        bundle = make_sample_bundle("KRW")
        defaults = df.compute_defaults(bundle)
        self.assertGreater(defaults["revenue"], 0.0)
        self.assertGreater(defaults["shares"], 0.0)
        self.assertGreater(defaults["wacc"], defaults["terminal_growth"])
        self.assertGreater(defaults["ke"], defaults["terminal_growth"])

        dcf_in = df.default_dcf_inputs(defaults)
        rim_in = df.default_rim_inputs(defaults)
        ev_in = df.default_ev_inputs(defaults)
        self.assertEqual(dcf_in.shares, defaults["shares"])
        self.assertEqual(rim_in.shares, defaults["shares"])
        self.assertEqual(ev_in.shares, defaults["shares"])

        # Kd estimation from InterestExpense / TotalDebt & MinorityInterest deduction
        bundle_mi = make_sample_bundle("USD")
        bundle_mi.annual["InterestExpense"] = [4.0, 4.4, 4.4]  # 4.4 / 55 = 0.08
        bundle_mi.annual["MinorityInterest"] = [10.0, 12.0, 15.0]
        defaults_mi = df.compute_defaults(bundle_mi)
        self.assertAlmostEqual(defaults_mi["kd"], 0.08, places=6)
        self.assertAlmostEqual(defaults_mi["minority_interest"], 15.0, places=6)
        self.assertAlmostEqual(df.default_dcf_inputs(defaults_mi).minority_interest, 15.0, places=6)

        # Normalized margin: 3Y median resists 1Y outlier; cyclical uses 5Y median
        bundle_outlier = make_sample_bundle("USD")
        bundle_outlier.profile.industry = "음식료"
        bundle_outlier.annual["TotalRevenue"] = [100.0, 100.0, 100.0]
        bundle_outlier.annual["OperatingIncome"] = [-50.0, 15.0, 16.0]
        defaults_outlier = df.compute_defaults(bundle_outlier)
        self.assertAlmostEqual(defaults_outlier["normalized_margin"], 0.15, places=6)

        bundle_cyc = make_sample_bundle("USD")
        bundle_cyc.profile.industry = "반도체"
        bundle_cyc.annual = pd.DataFrame(
            {
                "TotalRevenue": [100.0] * 5,
                "OperatingIncome": [-10.0, 5.0, 20.0, 25.0, 30.0],
                "NetIncome": [10.0] * 5,
                "StockholdersEquity": [100.0] * 5,
                "BasicAverageShares": [100.0] * 5,
            },
            index=pd.to_datetime(["2021-12-31", "2022-12-31", "2023-12-31", "2024-12-31", "2025-12-31"]),
        )
        defaults_cyc = df.compute_defaults(bundle_cyc)
        self.assertAlmostEqual(defaults_cyc["normalized_margin"], 0.20, places=6)

    def test_formatting_krw_and_usd(self) -> None:
        st.session_state.clear()
        fmt._set_currency("KRW")
        self.assertEqual(fmt.unit_label(), "억원")
        self.assertEqual(fmt.fmt_eok(150e8), "150억원")
        self.assertEqual(fmt.fmt_won(70_000), "70,000원")
        self.assertEqual(fmt.fmt_market_cap(2.5e12), "2.5조원")
        self.assertEqual(fmt.fmt_pct(0.123, signed=True), "+12.3%")
        self.assertEqual(fmt.fmt_multiple(12.34, digits=1), "12.3배")
        self.assertEqual(fmt._upside_color(-0.05), "#DC2626")

        fmt._set_currency("USD")
        self.assertEqual(fmt.unit_label(), "백만 달러")
        self.assertEqual(fmt.fmt_won(123.456), "$123.46")
        self.assertEqual(fmt.fmt_market_cap(2.5e12), "$2.50T")

    def test_report_ui_defers_builder_and_screening_pool_counts_failures(self) -> None:
        from unittest.mock import patch
        import main as app_main
        from ui import report_builder as rb

        called = False

        def _builder() -> str:
            nonlocal called
            called = True
            return "<p>ok</p>"

        captured = {}

        def _fake_download_button(label, data, **kwargs):
            captured["data"] = data
            return False

        with (
            patch.object(st, "divider"),
            patch.object(st, "expander"),
            patch.object(st, "caption"),
            patch.object(st, "columns", return_value=[st.container(), st.container(), st.container()]),
            patch.object(st, "checkbox", return_value=True),
            patch.object(st, "download_button", side_effect=_fake_download_button),
        ):
            rb._render_report_ui(
                "test",
                "Title",
                "Sub",
                [{"key": "k1", "label": "Item 1", "builder": _builder}],
            )
        self.assertFalse(called)
        self.assertTrue(callable(captured["data"]))
        payload = captured["data"]()
        self.assertTrue(called)
        self.assertIn(b"<p>ok</p>", payload)

        def _worker(x: int):
            if x == 2:
                raise RuntimeError("boom")
            return {"v": x}

        results, failed = app_main._run_screening_pool([1, 2, 3], _worker, "test")
        self.assertEqual(results, [{"v": 1}, {"v": 3}])
        self.assertEqual(failed, 1)


if __name__ == "__main__":
    unittest.main()
