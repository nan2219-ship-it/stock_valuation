"""HTML report builders for the valuation page."""
from __future__ import annotations

from dataclasses import replace

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import data_sources as ds
import valuation as val
from ...defaults import (
    _naver_consensus_value,
    classify_industry,
    ebitda_cycle_default,
    ebitda_volatility,
)
from ...formatting import (
    _upside_color,
    _usd,
    fmt_eok,
    fmt_market_cap,
    fmt_multiple,
    fmt_pct,
    fmt_price,
    metric_color_style,
    price_number_format,
    unit_label,
    unit_scale,
)
from ...report_builder import (
    _cached_chart,
    _render_report_ui,
    _report_caption,
    _report_chart,
    _report_metrics,
    _report_sensitivity,
    _report_table,
    _show_chart,
)


def render_valuation_reports(
    profile: ds.StockProfile,
    dcf_inputs: val.DCFInputs | None,
    dcf_result: val.DCFResult | None,
    rim_inputs: val.RIMInputs | None,
    rim_result: val.RIMResult | None,
    ev_inputs: val.EVEBITDAInputs | None,
    ev_result: val.EVEBITDAResult | None,
    dcf_scenario_results: list[dict[str, object]],
    rim_scenario_results: list[dict[str, object]],
    ev_scenario_results: list[dict[str, object]],
    rows: list[dict[str, object]],
) -> None:
    """Render the 5-item valuation HTML report exporter."""
    def _report_projection(frame: pd.DataFrame) -> pd.DataFrame:
        display = frame.copy()
        for column in display.columns:
            if str(column) == "연도":
                continue
            series = pd.to_numeric(display[column], errors="coerce")
            if "률" in str(column) or str(column) in ("ROE", "할인계수"):
                display[column] = series.map(
                    lambda value: fmt_pct(value) if pd.notna(value) else "-"
                )
            elif str(column) in ("EPS", "BPS", "기초 BPS", "기말 BPS"):
                display[column] = series.map(fmt_price)
            else:
                display[column] = series.map(fmt_eok)
        return display

    def _report_dcf() -> str:
        if dcf_result is None or dcf_inputs is None:
            return "<p class='meta'>DCF 계산 결과가 없습니다.</p>"
        metrics = _report_metrics(
            [
                ("적정주가", fmt_price(dcf_result.value_per_share)),
                (
            "상승여력",
            fmt_pct(
                val.upside(dcf_result.value_per_share, profile.price),
                signed=True,
            ),
        ),
                ("기업가치(EV)", fmt_eok(dcf_result.enterprise_value)),
                ("자기자본가치", fmt_eok(dcf_result.equity_value)),
                ("PV(FCFF)", fmt_eok(dcf_result.pv_fcff)),
                ("계속가치 비중", fmt_pct(dcf_result.terminal_share)),
            ]
        )
        assumptions = pd.DataFrame(
            [
                ("WACC", fmt_pct(dcf_inputs.wacc)),
                ("초기 성장률", fmt_pct(dcf_inputs.growth_start)),
                ("영구성장률", fmt_pct(dcf_inputs.terminal_growth)),
                ("유효법인세율", fmt_pct(dcf_inputs.tax_rate)),
                ("감가상각비/매출", fmt_pct(dcf_inputs.da_pct)),
                ("설비투자/매출", fmt_pct(dcf_inputs.capex_pct)),
                ("순운전자본/매출", fmt_pct(dcf_inputs.nwc_pct)),
                ("정상화 영업이익률", fmt_pct(dcf_inputs.normalized_margin)),
                ("예측 기간", f"{dcf_inputs.years}년"),
                ("기준연도", str(dcf_inputs.base_year)),
                (
                    "계속가치 CapEx=D&A 정규화",
                    "적용" if dcf_inputs.normalize_terminal_reinvestment else "미적용",
                ),
                (
                    "할인 시점",
                    "연중 할인 (Mid-Year)" if dcf_inputs.mid_year else "기말 할인",
                ),
                *(
                    [("비지배주주지분", fmt_eok(dcf_inputs.minority_interest))]
                    if dcf_inputs.minority_interest > 0
                    else []
                ),
                (
            "첫 예측연도 매출",
            fmt_eok(dcf_inputs.first_year_revenue)
            if dcf_inputs.first_year_revenue is not None
            else "-",
        ),
                (
            "첫 예측연도 영업이익",
            fmt_eok(dcf_inputs.first_year_ebit)
            if dcf_inputs.first_year_ebit is not None
            else "-",
        ),
            ],
            columns=["항목", "값"],
        )
        sensitivity_html = ""
        try:
            wacc_values = [
                dcf_inputs.wacc + step for step in np.arange(-0.02, 0.0201, 0.005)
            ]
            growth_values = [
                dcf_inputs.terminal_growth + step
                for step in np.arange(-0.01, 0.0101, 0.005)
            ]
            sensitivity = val.dcf_sensitivity(
                dcf_inputs, wacc_values, growth_values
            )
            sensitivity.columns = [
                f"{value * 100:.2f}%" for value in sensitivity.columns
            ]
            sensitivity.index = [
                f"{value * 100:.2f}%" for value in sensitivity.index
            ]
            sensitivity_html = (
                "<h3>민감도 분석 (적정주가)</h3>"
                + _report_sensitivity(sensitivity, "WACC / 영구성장률")
            )
        except Exception:
            sensitivity_html = ""
        note = _report_caption(
            "FCFF = NOPAT + 감가상각비 - 설비투자 - 순운전자본 증가. "
            "민감도 표의 행은 WACC, 열은 영구성장률입니다."
        )
        return (
            note
            + metrics
            + "<h3>주요 가정</h3>"
            + _report_table(assumptions)
            + "<h3>예측 재무제표</h3>"
            + _report_table(_report_projection(dcf_result.projection))
            + sensitivity_html
        )

    def _report_rim() -> str:
        if rim_result is None or rim_inputs is None:
            return "<p class='meta'>RIM 계산 결과가 없습니다.</p>"
        metrics = _report_metrics(
            [
                ("적정주가", fmt_price(rim_result.value_per_share)),
                (
            "상승여력",
            fmt_pct(
                val.upside(rim_result.value_per_share, profile.price),
                signed=True,
            ),
        ),
                ("자기자본가치", fmt_eok(rim_result.equity_value)),
                ("PV(잔여이익)", fmt_eok(rim_result.pv_residual_income)),
                ("계속가치 비중", fmt_pct(rim_result.terminal_share)),
            ]
        )
        assumptions = pd.DataFrame(
            [
                ("자기자본비용(Ke)", fmt_pct(rim_inputs.cost_of_equity)),
                ("초기 ROE", fmt_pct(rim_inputs.roe_start)),
                ("영구 ROE", fmt_pct(rim_inputs.roe_terminal)),
                ("배당성향", fmt_pct(rim_inputs.payout_ratio)),
                ("기초 자기자본", fmt_eok(rim_inputs.book_value)),
                ("예측 기간", f"{rim_inputs.years}년"),
                ("기준연도", str(rim_inputs.base_year)),
                (
            "ROE 기준",
            "평균자본" if rim_inputs.roe_basis == "average" else "기초자본",
        ),
            ],
            columns=["항목", "값"],
        )
        sensitivity_html = ""
        try:
            ke_values = [
                rim_inputs.cost_of_equity + step
                for step in np.arange(-0.02, 0.0201, 0.005)
            ]
            growth_values = [
                rim_inputs.terminal_growth + step
                for step in np.arange(-0.01, 0.0101, 0.005)
            ]
            sensitivity = val.rim_sensitivity(
                rim_inputs, ke_values, growth_values
            )
            sensitivity.columns = [
                f"{value * 100:.2f}%" for value in sensitivity.columns
            ]
            sensitivity.index = [
                f"{value * 100:.2f}%" for value in sensitivity.index
            ]
            sensitivity_html = (
                "<h3>민감도 분석 (적정주가)</h3>"
                + _report_sensitivity(sensitivity, "Ke / 영구성장률")
            )
        except Exception:
            sensitivity_html = ""
        note = _report_caption(
            "적정주가 = 기초 BPS + PV(잔여이익) + PV(계속가치), "
            "잔여이익 = (ROE - Ke) × 기초 BPS. "
            "민감도 표의 행은 자기자본비용(Ke), 열은 영구성장률입니다."
        )
        return (
            note
            + metrics
            + "<h3>주요 가정</h3>"
            + _report_table(assumptions)
            + "<h3>예측 재무제표</h3>"
            + _report_table(_report_projection(rim_result.projection))
            + sensitivity_html
        )

    def _report_ev() -> str:
        if ev_result is None or ev_inputs is None:
            return "<p class='meta'>EV/EBITDA 계산 결과가 없습니다.</p>"
        metrics = _report_metrics(
            [
                ("적정주가", fmt_price(ev_result.value_per_share)),
                (
            "상승여력",
            fmt_pct(
                val.upside(ev_result.value_per_share, profile.price),
                signed=True,
            ),
        ),
                ("기업가치(EV)", fmt_eok(ev_result.enterprise_value)),
                ("자기자본가치", fmt_eok(ev_result.equity_value)),
            ]
        )
        assumptions = pd.DataFrame(
            [
                ("EBITDA", fmt_eok(ev_inputs.ebitda)),
                ("목표 배수", fmt_multiple(ev_inputs.multiple)),
                ("순차입금", fmt_eok(ev_inputs.net_debt)),
                ("발행주식수", f"{ev_inputs.shares / 1e6:,.1f}백만주"),
            ],
            columns=["항목", "값"],
        )
        sensitivity_html = ""
        try:
            multiple_values = [
                ev_inputs.multiple + step
                for step in np.arange(-2.0, 2.01, 0.5)
            ]
            multiple_values = [value for value in multiple_values if value > 0]
            ebitda_values = [
                ev_inputs.ebitda * factor
                for factor in (0.8, 0.9, 1.0, 1.1, 1.2)
            ]
            sensitivity = val.ev_ebitda_sensitivity(
                ev_inputs, multiple_values, ebitda_values
            )
            if _usd():
                sensitivity.columns = [
                    f"${value / 1e6:,.1f}M" for value in sensitivity.columns
                ]
            else:
                sensitivity.columns = [
                    f"{value / 1e8:,.1f}억" for value in sensitivity.columns
                ]
            sensitivity.index = [
                f"{value:.1f}배" for value in sensitivity.index
            ]
            sensitivity_html = (
                "<h3>민감도 분석 (적정주가)</h3>"
                + _report_sensitivity(sensitivity, "목표배수 / EBITDA")
            )
        except Exception:
            sensitivity_html = ""
        note = _report_caption(
            "적정주가 = (EBITDA × 목표배수 - 순차입금) ÷ 발행주식수. "
            "민감도 표의 행은 목표배수, 열은 EBITDA 수준입니다."
        )
        return (
            note
            + metrics
            + "<h3>주요 가정</h3>"
            + _report_table(assumptions)
            + sensitivity_html
        )

    def _report_scenarios() -> str:
        blocks: list[str] = [
            _report_caption(
                "DCF·RIM·EV/EBITDA를 각각 Bear/Base/Bull로 계산합니다. "
                "Base는 각 모델 탭의 현재 입력값을 사용하며, "
                "확률은 주관적 입력이고 확률가중 값은 참고용입니다."
            )
        ]
        chart_keys = {
            "DCF": f"dcf_scenario_chart_{profile.code}",
            "RIM": f"rim_scenario_chart_{profile.code}",
            "EV/EBITDA": f"ev_scenario_chart_{profile.code}",
        }
        for model_name, items in (
            ("DCF", dcf_scenario_results),
            ("RIM", rim_scenario_results),
            ("EV/EBITDA", ev_scenario_results),
        ):
            if not items:
                continue
            table_rows = []
            for item in items:
                result = item.get("result")
                table_rows.append(
                    {
                        "시나리오": item.get("name"),
                        "확률": fmt_pct(item.get("probability")),
                        "적정주가": (
                            fmt_price(result.value_per_share) if result else "-"
                        ),
                        "상승여력": (
                            fmt_pct(
                                val.upside(result.value_per_share, profile.price),
                                signed=True,
                            )
                            if result
                            else "-"
                        ),
                    }
                )
        blocks.append(
            f"<h3>{model_name}</h3>"
            + _report_table(pd.DataFrame(table_rows))
            + _report_chart(
                _cached_chart(chart_keys[model_name]),
                f"{model_name} Bear/Base/Bull 적정주가 · 점선은 현재가",
            )
        )
        return "".join(blocks) or "<p class='meta'>시나리오 결과가 없습니다.</p>"

    def _report_summary() -> str:
        if not rows:
            return "<p class='meta'>종합 비교 결과가 없습니다.</p>"
        display = pd.DataFrame(rows)
        display["적정주가"] = display["적정주가"].map(fmt_price)
        display["상승여력"] = display["상승여력"].map(
            lambda value: fmt_pct(value, signed=True)
        )
        values = [
            float(row["적정주가"])
            for row in rows
            if pd.notna(row["적정주가"])
        ]
        extra = ""
        if values:
            average = float(np.mean(values))
            extra = _report_metrics(
                [
                    ("평균 적정주가", fmt_price(average)),
                    (
                        "평균 상승여력",
                        fmt_pct(val.upside(average, profile.price), signed=True),
                    ),
                    ("현재가", fmt_price(profile.price)),
                ]
            )
        chart = _report_chart(
            _cached_chart(f"summary_chart_{profile.code}"),
            "모델별 적정주가 · 빨간 점선은 현재가",
        )
        note = _report_caption(
            "평균은 각 모델의 가정에 따라 달라지며, 특히 EV/EBITDA 목표 배수의 "
            "영향을 크게 받습니다."
        )
        return extra + _report_table(display) + chart + note

    _render_report_ui(
        f"valuation_{profile.code}",
        f"{profile.name} ({profile.code}) 밸류에이션 리포트",
        f"{profile.market} · 현재가 {fmt_price(profile.price)}",
        [
            {"key": "dcf", "label": "DCF (FCFF)", "builder": _report_dcf},
            {"key": "rim", "label": "RIM", "builder": _report_rim},
            {"key": "ev", "label": "EV/EBITDA", "builder": _report_ev},
            {"key": "scenario", "label": "시나리오", "builder": _report_scenarios},
            {"key": "summary", "label": "종합 비교", "builder": _report_summary},
        ],
    )
