"""Unit tests for pure valuation models in valuation.py."""
from __future__ import annotations

import math
import unittest

import pandas as pd

import valuation as val


class TestDCF(unittest.TestCase):
    def _base_inputs(self, **overrides) -> val.DCFInputs:
        params = dict(
            base_revenue=1_000.0,
            ebit_margin=0.15,
            tax_rate=0.22,
            da_pct=0.05,
            capex_pct=0.06,
            nwc_pct=0.10,
            growth_start=0.08,
            years=5,
            wacc=0.09,
            terminal_growth=0.02,
            net_debt=100.0,
            shares=100.0,
            base_year=2026,
        )
        params.update(overrides)
        return val.DCFInputs(**params)

    def test_basic_dcf_produces_consistent_totals(self) -> None:
        res = val.run_dcf(self._base_inputs())
        self.assertEqual(len(res.projection), 5)
        self.assertEqual(list(res.projection["연도"]), ["2026E", "2027E", "2028E", "2029E", "2030E"])
        self.assertAlmostEqual(res.pv_fcff, float(res.projection["현재가치"].sum()), places=6)
        self.assertAlmostEqual(res.enterprise_value, res.pv_fcff + res.pv_terminal, places=6)
        self.assertAlmostEqual(res.equity_value, res.enterprise_value - 100.0, places=6)
        self.assertAlmostEqual(res.value_per_share, res.equity_value / 100.0, places=6)
        self.assertGreater(res.value_per_share, 0.0)
        self.assertEqual(res.warnings, [])

    def test_dcf_manual_mode_and_optional_cashflow_overrides(self) -> None:
        inp = self._base_inputs(
            years=3,
            first_year_revenue=1_100.0,
            first_year_ebit=165.0,
            manual_revenue=[1_200.0, 1_300.0],
            manual_ebit=[180.0, 195.0],
            manual_da=[60.0, 65.0],
            manual_capex=[70.0, 75.0],
            manual_nwc=[-20.0, -25.0],
        )
        res = val.run_dcf(inp)
        self.assertEqual(list(res.projection["매출액"]), [1_100.0, 1_200.0, 1_300.0])
        self.assertEqual(list(res.projection["감가상각비"])[1:], [60.0, 65.0])
        self.assertEqual(list(res.projection["설비투자"])[1:], [70.0, 75.0])
        self.assertEqual(list(res.projection["순운전자본"])[1:], [-20.0, -25.0])

    def test_dcf_validation_errors(self) -> None:
        with self.assertRaises(ValueError):
            val.run_dcf(self._base_inputs(shares=0))
        with self.assertRaises(ValueError):
            val.run_dcf(self._base_inputs(years=0))
        with self.assertRaises(ValueError):
            val.run_dcf(self._base_inputs(wacc=0.02, terminal_growth=0.02))
        with self.assertRaises(ValueError):
            val.run_dcf(self._base_inputs(years=3, manual_revenue=[1_200.0], manual_ebit=[100.0, 110.0]))

    def test_dcf_negative_fcff_warning(self) -> None:
        res = val.run_dcf(self._base_inputs(ebit_margin=-0.10, capex_pct=0.20))
        self.assertTrue(any("음수" in w for w in res.warnings))
        self.assertLess(res.value_per_share, 0.0)

    def test_dcf_sensitivity_grid_and_nan_mask(self) -> None:
        grid = val.dcf_sensitivity(
            self._base_inputs(),
            wacc_values=[0.08, 0.09],
            growth_values=[0.02, 0.09],
        )
        self.assertEqual(grid.shape, (2, 2))
        self.assertFalse(pd.isna(grid.loc[0.08, 0.02]))
        self.assertTrue(pd.isna(grid.loc[0.08, 0.09]))
        self.assertTrue(pd.isna(grid.loc[0.09, 0.09]))


class TestRIM(unittest.TestCase):
    def _base_inputs(self, **overrides) -> val.RIMInputs:
        params = dict(
            book_value=1_000.0,
            shares=100.0,
            roe_start=0.14,
            roe_terminal=0.10,
            payout_ratio=0.30,
            years=5,
            cost_of_equity=0.09,
            terminal_growth=0.02,
            base_year=2026,
        )
        params.update(overrides)
        return val.RIMInputs(**params)

    def test_rim_beginning_vs_average_basis(self) -> None:
        res_beg = val.run_rim(self._base_inputs(roe_basis="beginning"))
        res_avg = val.run_rim(self._base_inputs(roe_basis="average"))
        self.assertEqual(len(res_beg.projection), 5)
        self.assertEqual(len(res_avg.projection), 5)
        self.assertAlmostEqual(
            res_beg.equity_value,
            1_000.0 + res_beg.pv_residual_income + res_beg.pv_terminal,
            places=6,
        )
        self.assertGreater(res_beg.value_per_share, 10.0)
        self.assertGreater(res_avg.value_per_share, 10.0)
        self.assertNotAlmostEqual(res_beg.value_per_share, res_avg.value_per_share)

    def test_rim_consensus_override_and_low_roe_warning(self) -> None:
        res = val.run_rim(
            self._base_inputs(
                roe_terminal=0.05,
                consensus_net_incomes={2026: 150.0, 2027: 160.0},
                consensus_payout_ratios={2026: 0.25},
            )
        )
        self.assertAlmostEqual(float(res.projection.loc[0, "EPS"]), 1.5, places=6)
        self.assertAlmostEqual(float(res.projection.loc[0, "DPS"]), 0.375, places=6)
        self.assertTrue(any("자기자본비용보다 낮아" in w for w in res.warnings))

    def test_rim_validation_errors(self) -> None:
        with self.assertRaises(ValueError):
            val.run_rim(self._base_inputs(book_value=0))
        with self.assertRaises(ValueError):
            val.run_rim(self._base_inputs(payout_ratio=1.2))
        with self.assertRaises(ValueError):
            val.run_rim(self._base_inputs(roe_basis="ending"))
        with self.assertRaises(ValueError):
            val.run_rim(self._base_inputs(years=4, manual_roe=[0.12, 0.11]))

    def test_rim_sensitivity_grid(self) -> None:
        grid = val.rim_sensitivity(
            self._base_inputs(),
            ke_values=[0.08, 0.10],
            growth_values=[0.02, 0.08],
        )
        self.assertEqual(grid.shape, (2, 2))
        self.assertFalse(pd.isna(grid.loc[0.08, 0.02]))
        self.assertTrue(pd.isna(grid.loc[0.08, 0.08]))


class TestEVEBITDAAndHelpers(unittest.TestCase):
    def test_ev_ebitda_and_sensitivity(self) -> None:
        inp = val.EVEBITDAInputs(ebitda=250.0, multiple=10.0, net_debt=500.0, shares=100.0)
        res = val.run_ev_ebitda(inp)
        self.assertAlmostEqual(res.enterprise_value, 2_500.0)
        self.assertAlmostEqual(res.equity_value, 2_000.0)
        self.assertAlmostEqual(res.value_per_share, 20.0)
        self.assertEqual(res.warnings, [])

        grid = val.ev_ebitda_sensitivity(inp, multiples=[8.0, 10.0], ebitda_values=[200.0, 250.0])
        self.assertEqual(grid.shape, (2, 2))
        self.assertAlmostEqual(float(grid.loc[8.0, 200.0]), (1_600.0 - 500.0) / 100.0)

    def test_ev_ebitda_negative_equity_warning_and_errors(self) -> None:
        res = val.run_ev_ebitda(val.EVEBITDAInputs(ebitda=100.0, multiple=5.0, net_debt=800.0, shares=50.0))
        self.assertLess(res.value_per_share, 0.0)
        self.assertTrue(any("초과" in w for w in res.warnings))

        with self.assertRaises(ValueError):
            val.run_ev_ebitda(val.EVEBITDAInputs(ebitda=0.0, multiple=5.0, net_debt=0.0, shares=50.0))
        with self.assertRaises(ValueError):
            val.run_ev_ebitda(val.EVEBITDAInputs(ebitda=100.0, multiple=0.0, net_debt=0.0, shares=50.0))

    def test_implied_ev_ebitda_and_upside(self) -> None:
        self.assertAlmostEqual(val.implied_ev_ebitda(2_000.0, 500.0, 250.0), 10.0)
        self.assertTrue(math.isnan(val.implied_ev_ebitda(2_000.0, 500.0, 0.0)))
        self.assertAlmostEqual(val.upside(120.0, 100.0), 0.2)
        self.assertTrue(math.isnan(val.upside(120.0, 0.0)))


if __name__ == "__main__":
    unittest.main()
