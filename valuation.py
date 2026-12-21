"""Valuation models: DCF (FCFF), RIM and EV/EBITDA.

Every function is pure and unit-agnostic: inputs and outputs use the currency
units supplied by the caller (KRW for Korean stocks, USD for US stocks). The
Streamlit layer is responsible for converting user inputs into those units.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np
import pandas as pd


# ---------------------------------------------------------------------------
# DCF (FCFF)
# ---------------------------------------------------------------------------
@dataclass
class DCFInputs:
    base_revenue: float
    ebit_margin: float
    tax_rate: float
    da_pct: float
    capex_pct: float
    nwc_pct: float
    growth_start: float
    years: int
    wacc: float
    terminal_growth: float
    net_debt: float
    shares: float
    base_year: int | None = None
    # Current-year (anchor) values. They are NOT projected or discounted; they
    # seed the first forecast year and the working-capital roll-forward.
    first_year_revenue: float | None = None
    first_year_ebit: float | None = None
    normalized_margin: float | None = None
    # Manual forecast for the years after the anchor year. When supplied, these
    # replace the growth/margin path (length must equal `years`).
    manual_revenue: list[float] | None = None
    manual_ebit: list[float] | None = None
    # Optional manual D&A, capex, and net working capital for the same years
    # as manual_revenue. NWC may be negative (e.g., negative-working-capital
    # retailers); only D&A and capex are required to be non-negative.
    manual_da: list[float] | None = None
    manual_capex: list[float] | None = None
    manual_nwc: list[float] | None = None
    # Year-specific consensus overrides. Years not present use the normal
    # growth/margin path.
    consensus_revenues: dict[int, float] | None = None
    consensus_ebits: dict[int, float] | None = None
    # When True, terminal value assumes steady-state reinvestment (CapEx = D&A),
    # so terminal FCFF = NOPAT - delta_NWC instead of carrying over growth CapEx.
    normalize_terminal_reinvestment: bool = True
    # When True, apply mid-year convention (discount at t - 0.5 and TV at N - 0.5).
    mid_year: bool = True
    # Non-controlling (minority) interest deducted from EV to reach parent equity value.
    minority_interest: float = 0.0


@dataclass
class DCFResult:
    projection: pd.DataFrame
    enterprise_value: float
    equity_value: float
    value_per_share: float
    pv_fcff: float
    terminal_value: float
    pv_terminal: float
    terminal_share: float
    warnings: list[str]


def _growth_path(start: float, end: float, years: int) -> list[float]:
    if years <= 1:
        return [start]
    return [start + (end - start) * i / (years - 1) for i in range(years)]


def run_dcf(inp: DCFInputs) -> DCFResult:
    if inp.shares <= 0 or pd.isna(inp.shares):
        raise ValueError("발행주식수는 0보다 커야 합니다.")
    if inp.years < 1:
        raise ValueError("예측 기간은 1년 이상이어야 합니다.")
    if inp.wacc <= inp.terminal_growth:
        raise ValueError("WACC는 영구성장률보다 커야 합니다.")

    # The current year is the first forecast year. It is anchored to consensus
    # values when available. Later years follow the growth/margin path (basic
    # mode) or the manual revenue/EBIT arrays (years 2..N).
    anchor_revenue = (
        float(inp.first_year_revenue)
        if inp.first_year_revenue is not None
        and pd.notna(inp.first_year_revenue)
        and inp.first_year_revenue > 0
        else float(inp.base_revenue)
    )
    if pd.isna(anchor_revenue) or anchor_revenue <= 0:
        raise ValueError("첫 예측연도 매출액은 0보다 커야 합니다.")

    anchor_ebit = (
        float(inp.first_year_ebit)
        if inp.first_year_ebit is not None and pd.notna(inp.first_year_ebit)
        else None
    )
    anchor_margin = (
        anchor_ebit / anchor_revenue
        if anchor_ebit is not None and anchor_revenue > 0
        else inp.ebit_margin
    )
    normalized_margin = (
        float(inp.normalized_margin)
        if inp.normalized_margin is not None
        and pd.notna(inp.normalized_margin)
        else inp.ebit_margin
    )

    manual = inp.manual_revenue is not None and inp.manual_ebit is not None
    if manual:
        expected = max(inp.years - 1, 0)
        if len(inp.manual_revenue) != expected or len(inp.manual_ebit) != expected:
            raise ValueError(
                "매뉴얼 매출액·영업이익 개수는 (예측 기간 - 1)과 일치해야 합니다."
            )
        if any(pd.isna(value) or value <= 0 for value in inp.manual_revenue):
            raise ValueError("매뉴얼 매출액은 0보다 커야 합니다.")
        if any(pd.isna(value) for value in inp.manual_ebit):
            raise ValueError("매뉴얼 영업이익을 모두 입력하세요.")
        for label, values in (
            ("감가상각비", inp.manual_da),
            ("설비투자", inp.manual_capex),
        ):
            if values is None:
                continue
            if len(values) != expected:
                raise ValueError(
                    f"매뉴얼 {label} 개수는 (예측 기간 - 1)과 일치해야 합니다."
                )
            if any(pd.isna(value) or value < 0 for value in values):
                raise ValueError(f"매뉴얼 {label}은 0 이상이어야 합니다.")
        if inp.manual_nwc is not None:
            if len(inp.manual_nwc) != expected:
                raise ValueError(
                    "매뉴얼 순운전자본 개수는 (예측 기간 - 1)과 일치해야 합니다."
                )
            if any(pd.isna(value) for value in inp.manual_nwc):
                raise ValueError("매뉴얼 순운전자본을 모두 입력하세요.")

    warnings: list[str] = []
    rows: list[dict[str, float | str]] = []
    revenue_prev = (
        float(inp.base_revenue)
        if pd.notna(inp.base_revenue) and inp.base_revenue > 0
        else anchor_revenue
    )
    nwc_prev = inp.nwc_pct * revenue_prev
    fcff_last = 0.0
    nopat_last = 0.0
    delta_nwc_last = 0.0
    consensus_revenues = inp.consensus_revenues or {}
    consensus_ebits = inp.consensus_ebits or {}
    # Margin at each consensus year, used to fade smoothly from the last
    # consensus year to the normalized margin instead of jumping from year 1.
    consensus_margins_by_index: dict[int, float] = {}
    rev_consensus_indices: list[int] = [1]
    if inp.base_year:
        for index in range(1, inp.years + 1):
            year = inp.base_year + index - 1
            year_revenue = consensus_revenues.get(year)
            if year_revenue is not None and pd.notna(year_revenue) and year_revenue > 0:
                rev_consensus_indices.append(index)
            year_ebit = consensus_ebits.get(year)
            if (
                year_revenue is not None
                and pd.notna(year_revenue)
                and year_revenue > 0
                and year_ebit is not None
                and pd.notna(year_ebit)
            ):
                consensus_margins_by_index[index] = float(year_ebit) / float(
                    year_revenue
                )
    last_rev_consensus_index = max(rev_consensus_indices)
    if not manual:
        fade_growths = _growth_path(
            inp.growth_start,
            inp.terminal_growth,
            max(inp.years - last_rev_consensus_index, 1),
        )
    last_consensus_index = (
        max(consensus_margins_by_index) if consensus_margins_by_index else None
    )
    last_consensus_margin = (
        consensus_margins_by_index[last_consensus_index]
        if last_consensus_index is not None
        else None
    )

    for index in range(1, inp.years + 1):
        year = (inp.base_year + index - 1) if inp.base_year else None
        consensus_ebit = (
            consensus_ebits.get(year) if year is not None else None
        )
        if manual:
            if index == 1:
                revenue = anchor_revenue
                ebit = anchor_revenue * anchor_margin
            else:
                revenue = float(inp.manual_revenue[index - 2])
                ebit = float(inp.manual_ebit[index - 2])
            growth = revenue / revenue_prev - 1 if revenue_prev > 0 else float("nan")
            margin = ebit / revenue if revenue > 0 else float("nan")
        else:
            if year is not None and year in consensus_revenues:
                revenue = float(consensus_revenues[year])
                growth = (
                    revenue / revenue_prev - 1
                    if revenue_prev > 0
                    else float("nan")
                )
            elif index == 1:
                revenue = anchor_revenue
                growth = (
                    revenue / revenue_prev - 1
                    if revenue_prev > 0
                    else inp.growth_start
                )
            else:
                if index > last_rev_consensus_index:
                    fade_offset = index - last_rev_consensus_index - 1
                else:
                    fade_offset = 0
                growth = fade_growths[min(fade_offset, len(fade_growths) - 1)]
                revenue = revenue_prev * (1 + growth)

            if consensus_ebit is not None and pd.notna(consensus_ebit):
                ebit = float(consensus_ebit)
                margin = ebit / revenue if revenue > 0 else float("nan")
            else:
                if (
                    last_consensus_index is not None
                    and last_consensus_margin is not None
                    and index > last_consensus_index
                    and inp.years > last_consensus_index
                ):
                    progress = (index - last_consensus_index) / (
                        inp.years - last_consensus_index
                    )
                    margin = last_consensus_margin + (
                        normalized_margin - last_consensus_margin
                    ) * progress
                elif inp.years > 1:
                    margin = anchor_margin + (normalized_margin - anchor_margin) * (
                        index - 1
                    ) / (inp.years - 1)
                else:
                    margin = anchor_margin
                ebit = revenue * margin

        nopat = ebit * (1 - inp.tax_rate)
        if manual and index > 1 and inp.manual_da is not None:
            depreciation = float(inp.manual_da[index - 2])
        else:
            depreciation = revenue * inp.da_pct
        if manual and index > 1 and inp.manual_capex is not None:
            capex = float(inp.manual_capex[index - 2])
        else:
            capex = revenue * inp.capex_pct
        if manual and index > 1 and inp.manual_nwc is not None:
            nwc = float(inp.manual_nwc[index - 2])
        else:
            nwc = revenue * inp.nwc_pct
        delta_nwc = nwc - nwc_prev
        fcff = nopat + depreciation - capex - delta_nwc
        discount_period = index - 0.5 if inp.mid_year else index
        discount = 1 / (1 + inp.wacc) ** discount_period
        present_value = fcff * discount

        if inp.base_year:
            label = f"{inp.base_year + index - 1}E"
        else:
            label = f"{index}년차"

        rows.append(
            {
                "연도": label,
                "매출액": revenue,
                "매출성장률": growth,
                "영업이익": ebit,
                "영업이익률": margin,
                "NOPAT": nopat,
                "감가상각비": depreciation,
                "설비투자": capex,
                "순운전자본": nwc,
                "순운전자본 증가": delta_nwc,
                "FCFF": fcff,
                "할인계수": discount,
                "현재가치": present_value,
            }
        )
        revenue_prev = revenue
        nwc_prev = nwc
        fcff_last = fcff
        nopat_last = nopat
        delta_nwc_last = delta_nwc

    terminal_fcff = (
        nopat_last - delta_nwc_last
        if inp.normalize_terminal_reinvestment
        else fcff_last
    )
    terminal_value = (
        terminal_fcff * (1 + inp.terminal_growth) / (inp.wacc - inp.terminal_growth)
    )
    terminal_discount_period = inp.years - 0.5 if inp.mid_year else inp.years
    pv_terminal = terminal_value / (1 + inp.wacc) ** terminal_discount_period
    pv_fcff = sum(float(row["현재가치"]) for row in rows)
    enterprise_value = pv_fcff + pv_terminal
    minority = (
        float(inp.minority_interest)
        if inp.minority_interest is not None and pd.notna(inp.minority_interest)
        else 0.0
    )
    equity_value = enterprise_value - inp.net_debt - minority
    value_per_share = equity_value / inp.shares

    if (
        not inp.normalize_terminal_reinvestment
        and not (manual and inp.manual_capex is not None and inp.manual_da is not None)
        and inp.capex_pct < inp.da_pct
        and inp.terminal_growth > 0
    ):
        warnings.append(
            "영구성장률이 양수인데 설비투자율(CapEx)이 감가상각비율(D&A)보다 낮아 "
            "계속가치가 과대평가될 수 있습니다."
        )
    if terminal_fcff <= 0:
        warnings.append("최종 연도 FCFF가 음수여서 계속가치가 음수로 계산되었습니다.")
    if value_per_share <= 0:
        warnings.append("적정주가가 0 이하입니다. 가정을 재검토하세요.")
    if pv_terminal < 0:
        warnings.append("계속가치의 현재가치가 음수입니다.")

    projection = pd.DataFrame(rows)
    terminal_share = pv_terminal / enterprise_value if enterprise_value else np.nan

    return DCFResult(
        projection=projection,
        enterprise_value=enterprise_value,
        equity_value=equity_value,
        value_per_share=value_per_share,
        pv_fcff=pv_fcff,
        terminal_value=terminal_value,
        pv_terminal=pv_terminal,
        terminal_share=terminal_share,
        warnings=warnings,
    )


def dcf_sensitivity(
    inp: DCFInputs,
    wacc_values: list[float],
    growth_values: list[float],
) -> pd.DataFrame:
    data: dict[float, dict[float, float]] = {}
    for wacc in wacc_values:
        data[wacc] = {}
        for growth in growth_values:
            try:
                result = run_dcf(replace(inp, wacc=wacc, terminal_growth=growth))
                data[wacc][growth] = result.value_per_share
            except ValueError:
                data[wacc][growth] = np.nan
    df = pd.DataFrame(data)  # index = growth, columns = wacc
    df = df.T
    df.index.name = "WACC"
    df.columns.name = "영구성장률"
    return df


# ---------------------------------------------------------------------------
# RIM (Residual Income Model)
# ---------------------------------------------------------------------------
@dataclass
class RIMInputs:
    book_value: float
    shares: float
    roe_start: float
    roe_terminal: float
    payout_ratio: float
    years: int
    cost_of_equity: float
    terminal_growth: float
    base_year: int | None = None
    # Manual ROE path for years 2..N. Year 1 keeps `roe_start` (the current
    # year/consensus value); the manual list must have `years - 1` entries.
    manual_roe: list[float] | None = None
    # Year-specific consensus net income / payout overrides.
    consensus_net_incomes: dict[int, float] | None = None
    consensus_payout_ratios: dict[int, float] | None = None
    # "beginning": RI = NI - Ke * B_{t-1} (standard RIM, default)
    # "average": RI = NI - Ke * average(B_{t-1}, B_t)
    roe_basis: str = "beginning"


@dataclass
class RIMResult:
    projection: pd.DataFrame
    equity_value: float
    value_per_share: float
    pv_residual_income: float
    terminal_value: float
    pv_terminal: float
    terminal_share: float
    warnings: list[str]


def run_rim(inp: RIMInputs) -> RIMResult:
    if inp.shares <= 0 or pd.isna(inp.shares):
        raise ValueError("발행주식수가 0보다 커야 합니다.")
    if inp.book_value <= 0:
        raise ValueError("기초 자기자본은 0보다 커야 합니다.")
    if inp.years < 1:
        raise ValueError("예측 기간은 1년 이상이어야 합니다.")
    if inp.cost_of_equity <= inp.terminal_growth:
        raise ValueError("자기자본비용은 영구성장률보다 커야 합니다.")
    if not 0 <= inp.payout_ratio <= 1:
        raise ValueError("배당성향은 0–100% 사이여야 합니다.")
    if inp.roe_basis not in {"beginning", "average"}:
        raise ValueError("ROE 기준은 beginning 또는 average여야 합니다.")

    warnings: list[str] = []
    if inp.manual_roe is not None:
        expected = max(inp.years - 1, 0)
        if len(inp.manual_roe) != expected:
            raise ValueError(
                "매뉴얼 ROE 개수는 (예측 기간 - 1)과 일치해야 합니다."
            )
        if any(pd.isna(value) for value in inp.manual_roe):
            raise ValueError("매뉴얼 ROE를 모두 입력하세요.")
        roe_path = [inp.roe_start] + [float(value) for value in inp.manual_roe]
    else:
        roe_path = _growth_path(inp.roe_start, inp.roe_terminal, inp.years)

    book_value = inp.book_value
    book_value_start = inp.book_value
    pv_ri = 0.0
    rows: list[dict[str, float | str]] = []
    consensus_ni = inp.consensus_net_incomes or {}
    consensus_payouts = inp.consensus_payout_ratios or {}

    consensus_indices: list[int] = []
    if inp.base_year:
        for offset in range(1, inp.years + 1):
            offset_year = inp.base_year + offset - 1
            override = consensus_ni.get(offset_year)
            if override is not None and pd.notna(override):
                consensus_indices.append(offset)
    last_consensus_index = max(consensus_indices) if consensus_indices else None
    last_consensus_roe: float | None = None

    for index in range(1, inp.years + 1):
        year = (inp.base_year + index - 1) if inp.base_year else None
        ni_override = consensus_ni.get(year) if year is not None else None
        if ni_override is not None and pd.notna(ni_override):
            eps = float(ni_override)
            payout = consensus_payouts.get(year, inp.payout_ratio)
            if pd.isna(payout) or not 0 <= payout <= 1:
                payout = inp.payout_ratio
        else:
            if (
                last_consensus_index is not None
                and last_consensus_roe is not None
                and pd.notna(last_consensus_roe)
                and index > last_consensus_index
                and inp.years > last_consensus_index
            ):
                progress = (index - last_consensus_index) / (
                    inp.years - last_consensus_index
                )
                roe = last_consensus_roe + (
                    inp.roe_terminal - last_consensus_roe
                ) * progress
            else:
                roe = roe_path[index - 1]
            payout = inp.payout_ratio

        if ni_override is not None and pd.notna(ni_override):
            retained = eps * (1 - payout)
            book_value_end = book_value + retained
            equity_base = (
                (book_value + book_value_end) / 2
                if inp.roe_basis == "average"
                else book_value
            )
            roe = eps / equity_base if equity_base > 0 else float("nan")
            last_consensus_roe = roe
            residual_income = eps - inp.cost_of_equity * equity_base
        elif inp.roe_basis == "average":
            denominator = 1 - roe * (1 - payout) / 2
            if denominator <= 0.05:
                # Extremely high ROE makes the average-equity solution
                # unstable; fall back to beginning equity for this year.
                eps = book_value * roe
                retained = eps * (1 - payout)
                book_value_end = book_value + retained
                equity_base = book_value
                residual_income = eps - inp.cost_of_equity * equity_base
                fallback_warning = (
                    "ROE가 너무 높아 일부 연도를 기초자본 기준으로 계산했습니다."
                )
                if fallback_warning not in warnings:
                    warnings.append(fallback_warning)
            else:
                eps = book_value * roe / denominator
                retained = eps * (1 - payout)
                book_value_end = book_value + retained
                equity_base = (book_value + book_value_end) / 2
                residual_income = eps - inp.cost_of_equity * equity_base
        else:
            eps = book_value * roe
            retained = eps * (1 - payout)
            book_value_end = book_value + retained
            equity_base = book_value
            residual_income = eps - inp.cost_of_equity * equity_base

        dps = eps * payout
        discount = 1 / (1 + inp.cost_of_equity) ** index
        present_value = residual_income * discount

        if inp.base_year:
            label = f"{inp.base_year + index - 1}E"
        else:
            label = f"{index}년차"

        rows.append(
            {
                "연도": label,
                "기초 BPS": book_value / inp.shares,
                "ROE": roe,
                "EPS": eps / inp.shares,
                "DPS": dps / inp.shares,
                "잔여이익(RI)": residual_income,
                "할인계수": discount,
                "현재가치": present_value,
                "기말 BPS": book_value_end / inp.shares,
            }
        )
        pv_ri += present_value
        book_value = book_value_end

    if inp.roe_basis == "average":
        terminal_denominator = (
            1 - inp.roe_terminal * (1 - inp.payout_ratio) / 2
        )
        if terminal_denominator <= 0.05:
            terminal_base = book_value
        else:
            terminal_eps = (
                inp.roe_terminal * book_value / terminal_denominator
            )
            terminal_book = book_value + terminal_eps * (1 - inp.payout_ratio)
            terminal_base = (book_value + terminal_book) / 2
    else:
        terminal_base = book_value
    residual_income_next = (
        inp.roe_terminal - inp.cost_of_equity
    ) * terminal_base
    terminal_value = residual_income_next / (inp.cost_of_equity - inp.terminal_growth)
    pv_terminal = terminal_value / (1 + inp.cost_of_equity) ** inp.years

    equity_value = book_value_start + pv_ri + pv_terminal
    value_per_share = equity_value / inp.shares
    terminal_share = pv_terminal / equity_value if equity_value else np.nan

    if inp.roe_terminal < inp.cost_of_equity:
        warnings.append(
            "영구 ROE가 자기자본비용보다 낮아 계속가치(잔여이익)가 음수입니다."
        )
    if value_per_share <= 0:
        warnings.append("적정주가가 0 이하입니다. 가정을 재검토하세요.")

    return RIMResult(
        projection=pd.DataFrame(rows),
        equity_value=equity_value,
        value_per_share=value_per_share,
        pv_residual_income=pv_ri,
        terminal_value=terminal_value,
        pv_terminal=pv_terminal,
        terminal_share=terminal_share,
        warnings=warnings,
    )


def rim_sensitivity(
    inp: RIMInputs,
    ke_values: list[float],
    growth_values: list[float],
) -> pd.DataFrame:
    data: dict[float, dict[float, float]] = {}
    for ke in ke_values:
        data[ke] = {}
        for growth in growth_values:
            try:
                result = run_rim(replace(inp, cost_of_equity=ke, terminal_growth=growth))
                data[ke][growth] = result.value_per_share
            except ValueError:
                data[ke][growth] = np.nan
    df = pd.DataFrame(data).T
    df.index.name = "자기자본비용"
    df.columns.name = "영구성장률"
    return df


# ---------------------------------------------------------------------------
# EV / EBITDA
# ---------------------------------------------------------------------------
@dataclass
class EVEBITDAInputs:
    ebitda: float
    multiple: float
    net_debt: float
    shares: float


@dataclass
class EVEBITDAResult:
    enterprise_value: float
    equity_value: float
    value_per_share: float
    warnings: list[str]


def run_ev_ebitda(inp: EVEBITDAInputs) -> EVEBITDAResult:
    if inp.shares <= 0 or pd.isna(inp.shares):
        raise ValueError("발행주식수는 0보다 커야 합니다.")
    if pd.isna(inp.ebitda) or inp.ebitda <= 0:
        raise ValueError("EBITDA는 0보다 커야 합니다.")
    if pd.isna(inp.multiple) or inp.multiple <= 0:
        raise ValueError("EV/EBITDA 배수는 0보다 커야 합니다.")
    if pd.isna(inp.net_debt):
        raise ValueError("순차입금 데이터가 없습니다.")

    warnings: list[str] = []
    enterprise_value = inp.ebitda * inp.multiple
    equity_value = enterprise_value - inp.net_debt
    value_per_share = equity_value / inp.shares
    if value_per_share <= 0:
        warnings.append("순차입금이 기업가치를 초과하여 적정주가가 0 이하입니다.")

    return EVEBITDAResult(
        enterprise_value=enterprise_value,
        equity_value=equity_value,
        value_per_share=value_per_share,
        warnings=warnings,
    )


def ev_ebitda_sensitivity(
    inp: EVEBITDAInputs,
    multiples: list[float],
    ebitda_values: list[float],
) -> pd.DataFrame:
    data: dict[float, dict[float, float]] = {}
    for multiple in multiples:
        data[multiple] = {}
        for ebitda in ebitda_values:
            try:
                result = run_ev_ebitda(replace(inp, multiple=multiple, ebitda=ebitda))
                data[multiple][ebitda] = result.value_per_share
            except ValueError:
                data[multiple][ebitda] = np.nan
    df = pd.DataFrame(data).T
    df.index.name = "EV/EBITDA"
    df.columns.name = "EBITDA"
    return df


def implied_ev_ebitda(market_cap: float, net_debt: float, ebitda: float) -> float:
    if not ebitda or pd.isna(ebitda) or ebitda <= 0:
        return float("nan")
    return (market_cap + net_debt) / ebitda


def upside(value: float, price: float) -> float:
    if not price or pd.isna(price) or price <= 0 or pd.isna(value):
        return float("nan")
    return value / price - 1
