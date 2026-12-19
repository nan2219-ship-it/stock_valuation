"""Company overview and analyst-consensus page."""
from __future__ import annotations

import html
import re

import pandas as pd
import streamlit as st

import data_sources as ds
from ..components import Loaders
from ..defaults import compute_defaults
from ..formatting import (
    _recommendation_color,
    _set_currency,
    _upside_color,
    fmt_eok,
    fmt_multiple,
    fmt_pct,
    fmt_price,
    metric_color_style,
)


def _clean_company_summary(raw: str) -> str:
    text = str(raw or "")
    text = text.replace("<br>", "\n").replace("<br/>", "\n").replace("<br />", "\n")
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text).strip()



def _recommendation_label(score: float) -> str:
    if pd.isna(score):
        return "-"
    if score <= 1.5:
        return "적극 매도"
    if score <= 2.5:
        return "매도"
    if score <= 3.5:
        return "중립"
    if score <= 4.5:
        return "매수"
    return "적극 매수"



def _open_company_overview() -> None:
    st.session_state["page"] = "기업 개요"



def render_company_overview(bundle: ds.StockBundle, loaders: Loaders) -> None:
    profile = bundle.profile
    _set_currency(profile.currency)
    region = "US" if str(profile.market).upper() == "US" else "KR"
    reuters_code = getattr(profile, "reuters_code", "") or ""

    st.title("🏢 기업 개요 · 컨센서스")
    st.caption(f"{profile.name} ({profile.code}) · {profile.market}")

    overview = loaders.company_overview(region, reuters_code)
    consensus = loaders.company_consensus(region, profile.code, reuters_code)

    if region == "US":
        company_name = overview.get("companyNameEng") or overview.get("companyName") or profile.name
        summary = _clean_company_summary(overview.get("summary", ""))
        score = pd.to_numeric(consensus.get("recommMean"), errors="coerce")
        target_mean = pd.to_numeric(consensus.get("priceTargetMean"), errors="coerce")
        target_high = pd.to_numeric(consensus.get("priceTargetHigh"), errors="coerce")
        target_low = pd.to_numeric(consensus.get("priceTargetLow"), errors="coerce")
        consensus_date = consensus.get("createDate") or "-"
        currency = (consensus.get("currencyType") or {}).get("code") or profile.currency
    else:
        company_name = profile.name
        summary = ""
        score = pd.to_numeric(consensus.get("investmentOpinionMean"), errors="coerce")
        target_mean = pd.to_numeric(consensus.get("targetPriceMean"), errors="coerce")
        target_high = float("nan")
        target_low = float("nan")
        consensus_date = consensus.get("createdDateKst") or "-"
        currency = "KRW"

    if region == "US" and not overview:
        st.info("네이버 기업 개요를 불러오지 못했습니다.")
    st.subheader(company_name)
    if summary:
        st.write(summary)
    elif region == "US":
        st.caption("기업 개요 설명이 제공되지 않습니다.")

    if region == "KR":
        info = (overview or {}).get("info") or {}
        info_rows = [
            {"항목": label, "내용": info.get(label, "")}
            for label in (
                "본사주소",
                "대표이사",
                "설립일",
                "홈페이지",
                "대표전화",
                "종업원수",
                "계열",
            )
            if info.get(label)
        ]
        if info_rows:
            st.markdown("**기업 정보**")
            st.dataframe(
                pd.DataFrame(info_rows),
                hide_index=True,
                width="stretch",
            )
        products = (overview or {}).get("products") or []
        if products:
            st.markdown("**주요 제품 매출구성**")
            product_table = pd.DataFrame(products).rename(
                columns={"비중": "비중(%)"}
            )
            st.dataframe(
                product_table, hide_index=True, width="stretch"
            )
        issues = (overview or {}).get("issues") or []
        if issues:
            st.markdown("**최근 이슈**")
            for issue in issues[:5]:
                st.markdown(
                    f"- **{issue.get('날짜', '')}** {issue.get('내용', '')}"
                )
        if not overview:
            st.caption("기업 개요 정보를 불러오지 못했습니다.")

    st.divider()
    st.subheader("애널리스트 컨센서스")
    if not consensus or pd.isna(score):
        st.info("컨센서스 데이터가 없습니다.")
    else:
        label = _recommendation_label(score)
        upside = (
            target_mean / profile.price - 1
            if pd.notna(target_mean) and pd.notna(profile.price) and profile.price > 0
            else float("nan")
        )
        score_key = f"cns_score_{profile.code}"
        upside_key = f"cns_upside_{profile.code}"
        st.markdown(
            metric_color_style(score_key, _recommendation_color(score))
            + metric_color_style(upside_key, _upside_color(upside)),
            unsafe_allow_html=True,
        )
        columns = st.columns(4)
        with columns[0]:
            with st.container(key=score_key):
                st.metric("투자의견", f"{label} · {score:.2f}", border=True)
        columns[1].metric("목표주가 평균", fmt_price(target_mean), border=True)
        columns[2].metric("목표주가 최고", fmt_price(target_high), border=True)
        columns[3].metric("목표주가 최저", fmt_price(target_low), border=True)

        caption_columns = st.columns(3)
        caption_columns[0].metric("현재가", fmt_price(profile.price), border=True)
        with caption_columns[1]:
            with st.container(key=upside_key):
                st.metric(
                    "평균 목표가 대비", fmt_pct(upside, signed=True), border=True
                )
        caption_columns[2].metric("컨센서스 기준일", str(consensus_date), border=True)
        st.caption(
            "투자의견은 1(적극 매도)~5(적극 매수) 척도입니다. "
            f"통화: {currency}"
        )

    defaults = compute_defaults(bundle)
    consensus_years = defaults.get("consensus_years", {}) or {}
    if consensus_years:
        st.divider()
        st.subheader("연도별 컨센서스")
        rows = []
        for year in sorted(consensus_years):
            data = consensus_years[year]
            eps = data.get("eps", float("nan"))
            bps = data.get("bps", float("nan"))
            rows.append(
                {
                    "연도": f"{year}E",
                    "매출": fmt_eok(data.get("revenue", float("nan"))),
                    "영업이익": fmt_eok(data.get("ebit", float("nan"))),
                    "순이익": fmt_eok(data.get("net_income", float("nan"))),
                    "EPS": fmt_price(eps),
                    "BPS": fmt_price(bps),
                    "PER": fmt_multiple(
                        profile.price / eps
                        if pd.notna(eps) and eps > 0
                        else float("nan")
                    ),
                    "PBR": fmt_multiple(
                        profile.price / bps
                        if pd.notna(bps) and bps > 0
                        else float("nan")
                    ),
                    "출처": data.get("source", ""),
                }
            )
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        st.caption(
            "DCF·RIM 기본/컨센서스 모드에 반영되는 연도별 추정치입니다. "
            "PER·PBR은 현재가 기준입니다."
        )

    if region == "US" and reuters_code:
        naver_url = (
            "https://stock.naver.com/worldstock/stock/"
            f"{reuters_code}/finance/overview"
        )
    else:
        naver_url = (
            "https://stock.naver.com/domestic/stock/"
            f"{profile.code}/info/overview"
        )
    st.link_button("네이버 증권에서 원문 보기", naver_url, width="stretch")

