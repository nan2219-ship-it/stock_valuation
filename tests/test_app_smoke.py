"""Offline Streamlit AppTest smoke tests for main.py pages."""
from __future__ import annotations

from pathlib import Path
import unittest
from unittest.mock import patch

import pandas as pd
import streamlit as st
from streamlit.testing.v1 import AppTest

import data_sources as ds
from tests.test_data_sources_and_formatting import make_sample_bundle


MAIN_PY = str(Path(__file__).resolve().parent.parent / "main.py")


def _krx_snapshot() -> pd.DataFrame:
    df = ds._load_snapshot("krx_listing.csv")
    assert df is not None
    return df


def _us_snapshot() -> pd.DataFrame:
    df = ds._load_snapshot("us_listing.csv")
    assert df is not None
    return df


class TestAppSmoke(unittest.TestCase):
    def setUp(self) -> None:
        st.cache_data.clear()

    def _run_with_mocks(self, selected: bool = False, page: str = "대시보드") -> AppTest:
        sample_bundle = make_sample_bundle("KRW")
        empty_flow = pd.DataFrame(columns=["날짜", "외국인", "기관", "개인"])
        sample_fx = [
            {"code": "FX_USDKRW", "label": "달러 (USD)", "rate": 1339.0, "change": 0.5, "change_pct": 0.04, "traded_at": "2026-12-23T21:36:53+09:00"},
            {"code": "FX_EURKRW", "label": "유로 (EUR)", "rate": 1429.52, "change": -2.61, "change_pct": -0.18, "traded_at": "2026-12-23T21:36:53+09:00"},
            {"code": "FX_JPYKRW", "label": "엔 (JPY 100엔)", "rate": 827.59, "change": -0.43, "change_pct": -0.05, "traded_at": "2026-12-23T21:36:53+09:00"},
            {"code": "FX_CNYKRW", "label": "위안 (CNY)", "rate": 199.53, "change": 0.07, "change_pct": 0.04, "traded_at": "2026-12-23T21:36:53+09:00"},
        ]
        with (
            patch.object(ds, "get_krx_listing", side_effect=_krx_snapshot),
            patch.object(ds, "get_us_listing", side_effect=_us_snapshot),
            patch.object(ds, "build_bundle", return_value=sample_bundle),
            patch.object(ds, "fetch_nominal_gdp", return_value=(2_663_300_000_000_000.0, 2025)),
            patch.object(ds, "fetch_buffett_history", return_value=pd.DataFrame()),
            patch.object(ds, "fetch_fx_rates", return_value=sample_fx),
            patch.object(ds, "fetch_naver_investor_flow", return_value=empty_flow),
            patch.object(ds, "fetch_naver_kr_overview", return_value={"summary": "테스트 기업 개요"}),
            patch.object(ds, "fetch_naver_domestic_consensus", return_value={}),
            patch.object(ds, "fetch_fnguide_bands", return_value={}),
        ):
            at = AppTest.from_file(MAIN_PY, default_timeout=30)
            at.session_state["page"] = page
            if selected:
                at.session_state["selected_code"] = "005930"
                at.session_state["selected_name"] = "삼성전자"
                at.session_state["selected_market"] = "KOSPI"
            at.run()
            return at

    def test_landing_and_methodology_without_stock(self) -> None:
        at = self._run_with_mocks(selected=False, page="대시보드")
        self.assertFalse(at.exception, msg=str(at.exception))

        at_method = self._run_with_mocks(selected=False, page="계산기준")
        self.assertFalse(at_method.exception, msg=str(at_method.exception))

    def test_stock_pages_render_without_exception(self) -> None:
        for page in ("대시보드", "기술적 분석", "기업 개요", "세부 재무 정보", "밸류에이션"):
            with self.subTest(page=page):
                at = self._run_with_mocks(selected=True, page=page)
                self.assertFalse(at.exception, msg=f"{page}: {at.exception}")
                if page == "대시보드":
                    metric_labels = {m.label for m in at.metric}
                    self.assertTrue(
                        {"달러 (USD)", "유로 (EUR)", "엔 (JPY 100엔)", "위안 (CNY)"}.issubset(
                            metric_labels
                        )
                    )
                if page == "밸류에이션":
                    scenario_tables = [
                        df.value
                        for df in at.dataframe
                        if "시나리오" in df.value.columns
                    ]
                    self.assertGreaterEqual(len(scenario_tables), 3)
                    for tbl in scenario_tables[:3]:
                        self.assertEqual(
                            list(tbl["시나리오"])[:3],
                            ["Bear", "Base", "Bull"],
                        )


if __name__ == "__main__":
    unittest.main()
