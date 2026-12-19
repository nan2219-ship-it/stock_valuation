"""Calculation methodology and reference documentation page."""
from __future__ import annotations

import pandas as pd
import streamlit as st

import data_sources as ds
from ..formatting import _set_currency


def render_methodology() -> None:
    _set_currency("KRW")
    st.title("🧮 계산기준")
    st.caption("밸류에이션 계산식, 입력 항목의 의미, 데이터 출처를 정리했습니다.")

    st.markdown(
        """
        이 도구는 **확정 실적과** **컨센서스(네이버·FnGuide·Yahoo)** 를 결합해 적정주가를 계산합니다.
        컨센서스가 있으면 당해년도(예: 2026E) 매출·영업이익·순이익을 기준값으로 사용하고,
        다음 연도 컨센서스가 있으면 그 값도 연도별로 반영합니다. 컨센서스가 끝난 이후 해는
        성장률·마진·ROE를 정상 수준으로 감속합니다. DCF는 당해년도를 첫 예측연도로 포함하며,
        **컨센서스 모드·기본 모드·매뉴얼 모드** 중에서 선택할 수 있습니다.
        """
    )

    tabs = st.tabs(
        [
            "데이터 출처",
            "DCF (FCFF)",
            "정상화 마진",
            "성장주 밸류에이션",
            "WACC 기준",
            "영구성장률 기준",
            "RIM",
            "EV/EBITDA",
            "버핏 지수",
            "PEGR",
            "N/M·대체 지표",
            "공통 지표",
            "가정과 한계",
        ]
    )

    # ------------------------------------------------------------------
    # Data sources
    # ------------------------------------------------------------------
    with tabs[0]:
        st.subheader("데이터 출처와 사용 항목")
        st.markdown(
            """
| 구분 | 출처 | 사용하는 데이터 |
| --- | --- | --- |
| 종목·시세 | **FinanceDataReader** (KRX) | 종목코드·종목명·시장, 현재가, 시가총액, 상장주식수 |
| 주가 | **FinanceDataReader** | 일별 시가·고가·저가·종가·거래량 (최근 5년) |
| 투자지표 | **네이버 금융 모바일 API** | PER, PBR, EPS, BPS, DPS, 배당수익률, 52주 최고·최저 |
| 실적·컨센서스 | **네이버 금융 모바일 API** | 연간·분기 매출·영업이익·순이익, EPS·BPS·DPS, 당해년도 컨센서스 |
| 다년도 컨센서스 | **FnGuide 위즈리포트** (네이버 증권 컨센서스 탭) | 2026E–2028E 매출·영업이익·순이익·EPS·BPS (한국) |
| 다년도 컨센서스 (미국) | **Yahoo Finance earningsTrend** | `0y`·`+1y` 매출·EPS 추정치 |
| 동일 업종 PER | **네이버 금융 + Yahoo Finance** | 같은 업종 피어의 PER 중앙값 (한국·미국) |
| 상세 재무제표 | **Yahoo Finance Fundamentals Timeseries** | 손익계산서, 재무상태표, 현금흐름표, TTM EPS |
| 미국 종목 목록 | **Wikipedia S&P500 + 네이버 금융(미국)** | S&P500·NASDAQ·NYSE 티커, 회사명, 업종, 시가총액 |
| 미국 시세·지표 | **Yahoo quoteSummary + 네이버 금융(미국)** | 현재가, 시가총액, 발행주식수, EPS/BPS, 52주 최고·최저 (Yahoo 실패 시 네이버 폴백) |
| 시장 GDP | **World Bank API** | 버핏 지수 계산용 명목 GDP (현지 통화, 연간) |
"""
        )
        st.caption(
            "모든 화면 값은 조회 시점의 API 응답을 사용하며, 데이터 제공처 사정에 따라 지연·누락될 수 있습니다."
        )

        st.markdown("**호출 경로**")
        st.code(
            """FinanceDataReader
  fdr.StockListing("KRX")                 # 종목 목록·현재가·시가총액·상장주식수
  fdr.DataReader(code, start)             # 일별 주가

네이버 금융 모바일 API
  GET https://m.stock.naver.com/api/stock/{code}/basic
  GET https://m.stock.naver.com/api/stock/{code}/integration
  GET https://m.stock.naver.com/api/stock/{code}/finance/annual
  GET https://m.stock.naver.com/api/stock/{code}/finance/quarter

FnGuide 위즈리포트 (네이버 증권 컨센서스 탭)
  GET https://navercomp.wisereport.co.kr/v3/company/ajax/c1050001_data.aspx
      ?flag=2&cmp_cd={code}&finGubun=MAIN&frq=0&sDT={YYYYMMDD}&chartType=svg

Yahoo Finance
  GET https://query1.finance.yahoo.com/v10/finance/quoteSummary/{symbol}
      ?modules=price,summaryDetail,defaultKeyStatistics,financialData,earningsTrend
      &crumb={crumb}                     # 쿠키 + crumb 인증
  GET https://query1.finance.yahoo.com/v7/finance/quote?symbols={peers}
  GET https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/{symbol}
      ?symbol={symbol}&type=annualTotalRevenue,annualOperatingIncome,...
      &period1=...&period2=...
  symbol: KOSPI=005930.KS, KOSDAQ=247540.KQ

네이버 금융 (미국 목록·시세 폴백)
  GET https://api.stock.naver.com/stock/exchange/{NASDAQ|NYSE}/marketValue
  GET https://api.stock.naver.com/stock/{reutersCode}/basic

World Bank (버핏 지수용 GDP)
  GET https://api.worldbank.org/v2/country/{KOR|USA}/indicator/NY.GDP.MKTP.CN""",
            language="text",
        )

        st.markdown(
            """
**단위와 변환**
- Yahoo Finance 재무제표: **원(KRW)** 단위
- 네이버 금융 요약: 매출·영업이익·순이익은 **억원**, EPS·BPS·DPS는 **원**, 비율은 **%**
- 화면 표시: 금액은 `억원` 또는 `조원`, 주가는 `원`, 비율은 `%`
- 미국 주식: **USD**, 화면 금액은 `$` 및 `백만 달러`, 주가는 `$`로 표시합니다.
- PER/PBR은 EPS·BPS와 현재가로 재계산합니다. (한국: 네이버, 미국: Yahoo → 실패 시 네이버)
- 동일 업종 PER은 네이버 `industryCompareInfo`(한국) 또는 미국 종목 업종 분류에서
  같은 업종 피어 최대 6개의 PER 중앙값으로 계산합니다.

**다년도 컨센서스**
- 한국은 당해년도 **네이버 컨센서스**, 2027E–2028E는 **FnGuide 위즈리포트**의
  매출·영업이익·순이익·EPS를 연도 기준으로 병합합니다. FnGuide가 없으면 Yahoo 추정치를 씁니다.
- 미국은 Yahoo `earningsTrend`의 `0y`(당해년도)·`+1y`(차년도) 매출·EPS 추정치를 사용합니다.
- 컨센서스 모드는 컨센서스가 있는 연도는 해당 값을, 이후 연도는 정상화 가정을 사용합니다.

**PER/PBR 추이**
- 일별 주가 ÷ 보고된 EPS(TTM)·BPS로 계산합니다.
- 연간 실적은 회계연도 종료 후 **90일**, 분기 실적은 **45일** 뒤에 반영합니다(국내 공시 시차 가정).
- 최근 구간은 Yahoo TTM EPS를 사용하고, Yahoo에 EPS가 없으면 네이버 월드스탁 분기 EPS(미국)나 최근 4개 분기 순이익(국내)으로 계산합니다.

**미국 주식**
- 사이드바에서 시장을 **미국**으로 선택하고 티커·회사명으로 검색합니다.
- 종목 목록은 **Wikipedia S&P500**과 **네이버 금융(미국)** 의 NASDAQ·NYSE 목록을 합칩니다.
- 시세·재무제표·PER/EPS는 Yahoo Finance에서 가져오며, `quoteSummary`가 차단되면
  네이버 `basic`의 시가총액·주식수·EPS·BPS·PER/PBR로 보완합니다.
- Yahoo 재무 시계열에 EPS·주식수가 없으면 네이버 월드스탁의 연간·분기 EPS, BPS,
  발행주식수로 보완하고, 최근 4개 분기 합으로 TTM EPS를 계산합니다.
- 컨센서스는 Yahoo의 **매출·EPS 추정치**를 사용하며, 영업이익은 최근 영업이익률로 추정합니다.
- 화면 금액은 **USD·백만 달러** 기준이며, DCF/RIM/EV에 컨센서스와 매뉴얼 입력을 함께 사용할 수 있습니다.
"""
        )

        with st.expander("데이터 연결 진단 (클라우드)"):
            st.caption(
                "NVIDIA(NVDA) 기준으로 각 데이터 소스의 응답을 확인합니다. "
                "Streamlit Cloud에서만 이력이 비어 있을 때 실행해 보세요."
            )
            if st.button("연결 테스트 실행", key="diagnose_nvda"):
                with st.spinner("데이터 소스를 확인하는 중입니다..."):
                    prices = ds.fetch_prices("NVDA")
                    chart = ds._fetch_yahoo_chart("NVDA")
                    annual, quarterly = ds.fetch_yahoo_fundamentals("NVDA")
                    naver = ds.fetch_naver_us_metrics("NVDA", "NVDA.O")
                    bundle = ds.build_bundle(
                        "NVDA",
                        "NVIDIA",
                        "US",
                        0.0,
                        0.0,
                        0.0,
                        peers=(),
                        industry="",
                        reuters_code="NVDA.O",
                    )
                    history = ds.build_valuation_history(bundle, 5)
                per_rows = (
                    int(history["PER"].notna().sum())
                    if not history.empty and "PER" in history.columns
                    else 0
                )

                def nonnull(frame, columns):
                    for name in columns:
                        if frame is not None and name in frame.columns:
                            series = pd.to_numeric(frame[name], errors="coerce")
                            return int(series.notna().sum())
                    return 0

                annual_eps_rows = nonnull(bundle.annual, ("BasicEPS", "DilutedEPS"))
                annual_equity_rows = nonnull(
                    bundle.annual, ("StockholdersEquity",)
                )
                annual_share_rows = nonnull(
                    bundle.annual, ("BasicAverageShares", "DilutedAverageShares")
                )
                annual_income_rows = nonnull(bundle.annual, ("NetIncome",))
                annual_revenue_rows = nonnull(bundle.annual, ("TotalRevenue",))
                quarterly_share_rows = nonnull(
                    bundle.quarterly, ("BasicAverageShares", "DilutedAverageShares")
                )
                price_tz = (
                    str(bundle.prices.index.tz)
                    if bundle.prices is not None
                    and not bundle.prices.empty
                    and bundle.prices.index.tz is not None
                    else (
                        "없음 (일 단위 종가)"
                        if bundle.prices is not None and not bundle.prices.empty
                        else "-"
                    )
                )
                profile_shares = bundle.profile.shares

                def shares_label(rows: int) -> str:
                    if rows:
                        return f"{rows}행"
                    if pd.notna(profile_shares) and profile_shares > 0:
                        return "대체 (현재 주식수)"
                    return "0행"
                diagnostic = pd.DataFrame(
                    [
                        {
                            "소스": "FinanceDataReader 주가",
                            "상태": f"{len(prices)}행" if not prices.empty else "실패",
                        },
                        {
                            "소스": "Yahoo Chart 폴백",
                            "상태": f"{len(chart)}행" if not chart.empty else "실패",
                        },
                        {
                            "소스": "Yahoo 연간 재무",
                            "상태": f"{len(annual)}행" if not annual.empty else "실패",
                        },
                        {
                            "소스": "Yahoo 분기 재무",
                            "상태": f"{len(quarterly)}행" if not quarterly.empty else "실패",
                        },
                        {
                            "소스": "네이버 미국 지표",
                            "상태": (
                                f"현재가 {naver.get('price')}"
                                if naver
                                else "실패"
                            ),
                        },
                        {
                            "소스": "번들 주가",
                            "상태": (
                                f"{len(bundle.prices)}행"
                                if bundle.prices is not None and not bundle.prices.empty
                                else "실패"
                            ),
                        },
                        {
                            "소스": "번들 연간 재무",
                            "상태": (
                                f"{len(bundle.annual)}행"
                                if bundle.annual is not None and not bundle.annual.empty
                                else "실패"
                            ),
                        },
                        {
                            "소스": "연간 EPS 유효",
                            "상태": f"{annual_eps_rows}행",
                        },
                        {
                            "소스": "연간 자본 유효",
                            "상태": f"{annual_equity_rows}행",
                        },
                        {
                            "소스": "연간 주식수 유효",
                            "상태": shares_label(annual_share_rows),
                        },
                        {
                            "소스": "연간 순이익 유효",
                            "상태": f"{annual_income_rows}행",
                        },
                        {
                            "소스": "연간 매출 유효",
                            "상태": f"{annual_revenue_rows}행",
                        },
                        {
                            "소스": "분기 주식수 유효",
                            "상태": shares_label(quarterly_share_rows),
                        },
                        {
                            "소스": "Trailing EPS",
                            "상태": f"{len(bundle.trailing_eps)}행",
                        },
                        {
                            "소스": "주가 시간대",
                            "상태": price_tz,
                        },
                        {
                            "소스": "PER/PBR 이력",
                            "상태": f"{len(history)}행" if not history.empty else "실패",
                        },
                        {
                            "소스": "PER 유효 행",
                            "상태": f"{per_rows}행",
                        },
                    ]
                )
                st.dataframe(diagnostic, hide_index=True, width="stretch")
                st.caption(
                    "EPS·주식수는 Yahoo 응답에서 빠지면 네이버 월드스탁(미국)과 "
                    "최근 4개 분기 순이익·현재 주식수(국내)로 보완합니다. "
                    "주가는 일 단위 종가여서 시간대가 없습니다."
                )

            if st.button("캐시 초기화 후 다시 조회", key="clear_bundle_cache"):
                st.cache_data.clear()
                st.rerun()

        st.markdown("**바로가기**")
        link_columns = st.columns(3)
        with link_columns[0]:
            st.link_button(
                "FinanceDataReader",
                "https://github.com/FinanceData/FinanceDataReader",
                width="stretch",
            )
        with link_columns[1]:
            st.link_button(
                "네이버 금융",
                "https://finance.naver.com/item/main.naver?code=005930",
                width="stretch",
            )
        with link_columns[2]:
            st.link_button(
                "Yahoo Finance",
                "https://finance.yahoo.com/quote/005930.KS",
                width="stretch",
            )

    # ------------------------------------------------------------------
    # DCF
    # ------------------------------------------------------------------
    with tabs[1]:
        st.subheader("DCF (FCFF) — 기업가치 평가")
        st.markdown(
            "기업이 창출하는 **잉여현금흐름(FCFF)** 을 WACC로 할인해 기업가치를 구합니다."
        )

        st.markdown("**1) FCFF**")
        st.latex(
            r"\text{FCFF}_t = \text{EBIT}_t(1-\tau) + D_t - \text{CapEx}_t - \Delta\text{NWC}_t"
        )
        st.markdown(
            "- `EBIT`: 영업이익, `τ`: 유효법인세율, `D`: 감가상각비, "
            "`CapEx`: 설비투자, `ΔNWC`: 순운전자본 증가"
        )

        st.markdown("**2) 매출·마진 경로**")
        st.latex(r"\text{Revenue}_{2026} = \text{Revenue}^{cons}_{2026}\quad(\text{첫 예측연도})")
        st.latex(r"g_t = g_{norm} + (g - g_{norm})\frac{t-2}{N-2}\quad(t=2,\ldots,N)")
        st.latex(r"\text{Margin}_t = m_{cons} + (m_{norm} - m_{cons})\frac{t-1}{N-1}")
        st.markdown(
            """
            - `t=1`은 첫 예측연도(예: 2026E), `N`은 예측 기간입니다.
            - 당해년도(2026E)는 **첫 예측연도로 포함**되어 할인됩니다.
            - 첫 예측연도 매출·영업이익은 **네이버·Yahoo 컨센서스**를 사용하며, 없으면 최근 확정 실적을 씁니다.
            - **컨센서스 모드**는 연도별 컨센서스가 있는 해(예: 2026E·2027E·2028E)는 해당
              매출·영업이익을 그대로 사용하고, 컨센서스가 끝난 이후 해는 **마지막 컨센서스
              마진에서 정상화 마진으로** 감속합니다. 한국 2027E 이후는 **FnGuide**,
              미국은 **Yahoo** 추정치를 씁니다.
            - **기본 모드**는 2027E부터 성장률을 `g_norm`에서 영구성장률 `g`까지, 마진을
              컨센서스 마진에서 정상화 마진까지 선형으로 감속합니다.
            - **매뉴얼 모드**는 2026E는 컨센서스로 두고, 2027E부터 매출액·영업이익·
              감가상각비·설비투자·순운전자본을 직접 입력합니다. 이때 성장률·마진 경로는 사용하지 않습니다.
            - **정상화 영업이익률**의 기본값은 최근 3년 평균 영업이익률이며, 주식 유형별
              설정 가이드는 **'정상화 마진' 탭**에 정리했습니다.
            """
        )

        st.markdown("**3) 기업가치·적정주가**")
        st.latex(
            r"\text{EV} = \sum_{t=1}^{N}\frac{\text{FCFF}_t}{(1+\text{WACC})^t} + \frac{\text{FCFF}_N(1+g)}{(\text{WACC}-g)(1+\text{WACC})^N}"
        )
        st.latex(r"P = \frac{\text{EV} - \text{Net Debt}}{\text{Shares}}")
        st.markdown(
            "- `NOPAT` = 영업이익 × (1 − τ): 세후 영업이익\n"
            "- `할인계수` = 1 ÷ (1 + WACC)^t: t년 뒤 현금의 현재가치 환산계수\n"
            "- `현재가치` = FCFF × 할인계수: 합계가 PV(FCFF), 여기에 PV(계속가치)를 더해 EV를 구합니다."
        )

        st.markdown("**4) 순운전자본(NWC)**")
        st.latex(r"\text{NWC} = \text{유동자산} - \text{유동부채}")
        st.markdown(
            """
- **유동자산**: 현금, 매출채권, 재고자산 등 1년 내 현금화 가능한 자산
- **유동부채**: 외상매입금, 단기차입금 등 1년 내 상환해야 하는 부채
- DCF에서는 **ΔNWC = NWC_t − NWC_{t−1}**를 FCFF에서 차감합니다.
"""
        )
        st.markdown(
            """
| 구분 | 의미 | 해석 |
| --- | --- | --- |
| 양수 | 유동자산 > 유동부채 | 단기 지급 능력이 양호하고 성장의 기초 체력이 튼튼함 |
| 음수 | 유동부채 > 유동자산 | 단기 유동성 위험이 있을 수 있음. 대형 유통업체처럼 현금 회전이 매우 빠르면 전략적으로 음수를 유지하기도 함 |
"""
        )
        st.warning(
            "순운전자본이 무조건 높다고 좋은 것은 아닙니다. 지나치게 높으면 재고자산이나 "
            "회수되지 않는 매출채권에 자금이 묶여 자산 운영 효율성이 떨어지고 있다는 신호일 수 있습니다."
        )
        st.markdown(
            "- **매뉴얼 모드**에서는 2027E 이후 NWC를 직접 입력할 수 있습니다. 음수도 가능하며, "
            "전년 대비 증가분이 FCFF에서 차감됩니다.\n"
            "- 첫 예측연도(2026E)의 NWC는 `순운전자본 / 매출` 비율로 계산합니다."
        )

        st.markdown("**입력 항목**")
        st.markdown(
            """
| 입력 | 의미 | 기본값 산정 |
| --- | --- | --- |
| 기초 매출액 | 최근 확정 연간 매출 | Yahoo 연간 매출 (없으면 네이버) |
| 2026E 매출액 | 첫 예측연도 매출 | 컨센서스 (한국: 네이버, 미국: Yahoo) |
| 2026E 영업이익률 | 첫 예측연도 마진 | 컨센서스 영업이익 ÷ 매출 (미국은 최근 마진) |
| 정상화 영업이익률 | 예측기간 말에 수렴할 마진 (기본 모드) | 최근 3년 평균 영업이익률 (유형별 가이드: '정상화 마진' 탭) |
| 매뉴얼 입력 | 2027E 이후 연도별 매출액·영업이익·감가상각비·설비투자·순운전자본 | 매뉴얼 모드에서 직접 입력 |
| 유효법인세율 | 법인세 부담 | 최근 3년 평균, 10–40% 밖이면 22% |
| 감가상각비 / 매출 | D&A 비율 (기본 모드·첫 예측연도) | 최근 연간 D&A ÷ 매출 |
| 설비투자 / 매출 | CapEx 비율 (기본 모드·첫 예측연도) | 최근 연간 CapEx ÷ 매출 |
| 순운전자본 / 매출 | (유동자산−유동부채) ÷ 매출 | 최근 3년 평균, 첫 예측연도 NWC |
| 순차입금 | 이자부부채 − 현금성자산 | 최근 분기 재무상태표 |
| 발행주식수 | 상장주식수 | FinanceDataReader |
| 2027년 이후 성장률 | 정상화 성장률 | FY2021–FY2025 매출 CAGR |
| 예측 기간 | 명시적 예측 연수 | 5년 |
| WACC | 가중평균자본비용 | 아래 공식 |
| 영구성장률 | 계속가치 성장률 | 2% |
"""
        )
        st.latex(
            r"\text{WACC} = \frac{E}{E+D}K_e + \frac{D}{E+D}K_d(1-\tau)"
        )
        st.markdown(
            "- `Ke`: KOSPI 9.0%, KOSDAQ 11.0% (시장 구분별 기본값)\n"
            "- `Kd`: 세전 4.5% 가정, `E`: 시가총액, `D`: 이자부부채"
        )

    # ------------------------------------------------------------------
    # Normalized operating margin
    # ------------------------------------------------------------------
    with tabs[2]:
        st.subheader("정상화 영업이익률 — Normalized Operating Margin")
        st.markdown(
            "정상화 영업이익률은 **예측기간이 끝난 뒤 기업이 장기적으로 유지한다고 보는 "
            "영업이익률**입니다. DCF에서 마지막 연도의 마진이 어디에 수렴하는지를 결정하며, "
            "계속가치를 통해 적정주가에 큰 영향을 줍니다."
        )

        st.markdown("**1) 이 앱의 기본값 결정 방식**")
        st.latex(
            r"m_{norm} = \frac{1}{3}\sum_{t=1}^{3}\frac{EBIT_t}{Revenue_t}"
        )
        st.markdown(
            """
- Yahoo Finance 연간 재무제표의 **최근 3개 회계연도** 영업이익률을 각각 계산해 **산술평균**합니다.
- 3개 연도가 없으면 있는 연도만 평균하고, Yahoo 데이터가 전혀 없으면 네이버 최근
  확정 실적의 1개년 마진을 사용합니다.
- **업종 평균·경기 조정은 하지 않습니다.** 3년 평균도 3년 모두 저점·정점이면 왜곡될 수 있어,
  DCF 화면에서 직접 수정할 수 있습니다.
- DCF 화면의 `정상화 영업이익률 (%)` 입력란 기본값입니다.
"""
        )
        st.caption(
            "예: 삼성전자 2023년 2.54% · 2024년 10.88% · 2025년 13.07% → 3년 평균 8.83%"
        )

        st.markdown("**2) DCF에서의 역할**")
        st.latex(
            r"m_t = m_{\text{2026E}} + (m_{norm} - m_{\text{2026E}})\frac{t-1}{N-1}"
        )
        st.caption("기본 모드의 마진 경로입니다. t=1은 2026E, N은 예측 기간입니다.")
        st.latex(
            r"m_t = m_K + (m_{norm} - m_K)\frac{t-K}{N-K}\quad(t>K)"
        )
        st.caption(
            "컨센서스 모드의 감속 경로입니다. K는 마지막 컨센서스 연도입니다."
        )
        st.markdown(
            """
- **기본 모드**: 2026E 컨센서스 마진에서 정상화 마진까지 예측기간(5년) 동안 선형으로 감속합니다.
- **컨센서스 모드**: 컨센서스가 있는 연도는 FnGuide·Yahoo의 실제 영업이익을 사용하고,
  **마지막 컨센서스 연도 마진**에서 정상화 마진까지 남은 기간 동안 선형으로 감속합니다.
- 정상화 마진을 낮게 잡으면 미래 FCFF와 적정주가가 낮아지고, 높게 잡으면 반대입니다.
"""
        )
        st.warning(
            "3년 평균을 기본값으로 사용하지만, 3년 모두 업황 저점이거나 정점이면 왜곡될 수 있습니다. "
            "삼성전자는 2023–2025년 평균이 8.83%이고 2026E 컨센서스는 53.2%입니다. "
            "경기민감주는 5년 평균이나 mid-cycle 마진을 함께 검토하세요."
        )
        st.info(
            "컨센서스 모드는 마지막 컨센서스 마진에서 정상화 마진으로 감속하므로, "
            "삼성전자 예시는 2028E 59.1% → 2029E 34.0% → 2030E 8.8%처럼 이어집니다. "
            "그래도 단차가 크면 **매뉴얼 모드**로 연도별 매출·영업이익을 직접 입력하는 편이 안전합니다."
        )

        st.markdown("**3) 주식 유형별 가이드**")
        st.markdown(
            """
| 유형 | 특징 | 정상화 마진 설정 가이드 | 주의점 |
| --- | --- | --- | --- |
| **대형 우량주** | 성숙·안정적 시장 지위, 긴 실적 이력 | 최근 3–5년 평균 또는 중앙값. 최근값과 비슷하면 최근값 사용 | 일회성 이익·비용을 제거하고, 브랜드·규모의 경제가 유지되는지 확인 |
| **저성장주** | 유틸리티·통신·필수소비재, 수요 정체 | 최근 3–5년 중앙값을 그대로 사용. 마진 확장 가정은 보수적으로 | 규제, 원가 전가 능력, 배당 지속성 확인 |
| **고성장주** | 소프트웨어·플랫폼·바이오, 초기 적자 가능 | 성숙기 업종 마진의 70–100%로 5–10년 내 수렴. 적자라면 피어 중앙값 참고 | 현재 마진의 영구 유지나 급격한 마진 확장을 가정하지 말 것 |
| **회생주** | 적자·구조조정·턴어라운드 진행 | 위기 전 3년 평균의 50–80% 또는 피어 중앙값의 70–90% | 회복 시점과 실행 리스크를 보수적으로 반영. 낮은 마진에서 시작 |
| **자산주** | 지주회사·부동산·리츠·자원 보유 | 임대·운영 마진은 최근 3년 평균. 영업외 자산가치는 별도 평가 | DCF보다 NAV·PBR·배당 모델을 보조로 사용. 영업이익률만으로 판단하지 말 것 |
| **경기민감주** | 반도체·화학·철강·해운·자동차 | 최근 3–5년 **mid-cycle 평균**(최고·최저 연도 제외) 또는 업종 장기 평균 | 정점·저점 1개년을 그대로 쓰지 말 것. 재고·가동률·CAPEX 사이클 확인 |
| **금융주** | 은행·보험·증권·카드 | EBIT·EBITDA 개념이 맞지 않아 DCF/EV 대신 **RIM·PBR** 사용 | ROE·ROA·자본비율·대손비용이 핵심. 정상화 마진은 참고하지 않음 |
"""
        )
        st.caption(
            "대형주라도 반도체·화학처럼 경기민감 업종이면 '경기민감주' 기준을 우선 적용합니다. "
            "위 가이드는 실무 휴리스틱이며, 같은 유형이라도 기업·산업·시점에 따라 달라집니다."
        )

        st.markdown("**4) 실무 적용 순서**")
        st.markdown(
            """
1. 최근 3–5년 영업이익률을 확인하고, 일회성 요인(구조조정·소송·자산매각)을 제거합니다.
2. 기업 유형을 판별해 위 표에서 출발점을 정합니다.
3. 앱의 기본값(최근 3년 평균)과 비교해 ±2–5%p 범위에서 조정합니다.
4. DCF 화면의 `정상화 영업이익률 (%)`에 직접 입력합니다.
5. 값을 2–3%p 바꿔 적정주가 변화를 확인하고, WACC·영구성장률 민감도와 함께 검토합니다.
"""
        )
        st.info(
            "정상화 마진은 계속가치에 직접 영향을 주므로, 확신이 낮을수록 보수적인(낮은) 마진을 "
            "적용하고 시나리오별 범위로 결과를 해석하세요."
        )

    # ------------------------------------------------------------------
    # Growth stock valuation
    # ------------------------------------------------------------------
    with tabs[3]:
        st.subheader("성장주 밸류에이션 — Growth Stock Valuation")
        st.markdown(
            "성장주 밸류에이션의 핵심은 **성장률이 얼마인가**가 아니라, "
            "**그 성장이 ROIC > WACC로 얼마나 오래 지속되는가**입니다. "
            "성장은 그 자체로 가치를 만들지 않으며, 성장을 위해 투자한 자본이 "
            "자본비용보다 많은 수익을 내야 가치가 커집니다."
        )

        st.markdown("**1) 성장이 가치를 만드는 조건**")
        st.latex(
            r"Value = \frac{NOPAT_1 \times (1 - g/ROIC)}{WACC - g}"
        )
        st.markdown(
            """
- `g`: 성장률
- `ROIC`: 투하자본이익률
- `g / ROIC`: 성장을 위해 재투자해야 하는 비율

| 상황 | 성장의 효과 |
| --- | --- |
| ROIC > WACC | 성장할수록 가치가 커짐 |
| ROIC = WACC | 성장해도 가치가 그대로 |
| ROIC < WACC | 성장할수록 가치가 훼손됨 |

따라서 매출이 빨리 크는 회사보다 **높은 ROIC를 오래 유지할 수 있는 회사**가
성장주 투자에서 중요합니다.
"""
        )

        st.markdown("**2) 성장주 유형별 적합한 모델**")
        st.markdown(
            """
| 유형 | 특징 | 추천 모델 | 주의점 |
| --- | --- | --- | --- |
| 초기 하이퍼성장 (SaaS·플랫폼·바이오) | 적자, FCF 마이너스, 매출 성장 중심 | 시나리오 DCF, EV/Sales | EV/EBITDA·PER은 의미 없을 수 있음 |
| 이익 전환 성장주 | 매출 성장 + 마진 확대 | DCF + forward EV/EBITDA | 마진 확대 경로가 핵심 |
| 안정 성장 대형주 | 높은 ROIC, 현금흐름 양호 | DCF, RIM, PER | 성숙기 마진·영구성장률 |
| 경기민감 성장주 (반도체·2차전지) | 업황 사이클과 성장이 혼재 | 정상화 DCF, 3년 평균 EV/EBITDA | 정점 이익을 그대로 쓰면 왜곡 |
| 금융·자산형 성장주 | 장부가치·ROE 중요 | RIM, PBR | 자기자본 음수 여부 확인 |

이 앱은 **DCF·RIM·EV/EBITDA**를 지원합니다. EV/Sales나 DDM은 없으므로,
초기 적자 성장주는 DCF 시나리오와 외부 EV/Sales를 병행하는 것이 좋습니다.
"""
        )

        st.markdown("**3) DCF로 성장주를 평가하는 방법**")
        st.markdown(
            """
**① 매출 성장 경로**
- TAM(전체 시장), 침투율, 고객 수, ARPU, 점유율로 하향식·상향식 추정을 합니다.
- 과거 성장률을 영구 연장하지 않습니다. 경쟁 심화·시장 성숙으로 성장률이 감속하는 경로를 넣습니다.
- 앱에서는 `2027년 이후 성장률`과 예측 기간을 조정해 감속 경로를 만듭니다.

**② 마진**
- 현재 마진이 투자 때문에 낮은지, 구조적으로 낮은지 구분합니다.
- 성장기에는 영업레버리지로 마진이 확대될 수 있지만, 경쟁·인건비·마케팅 비용으로 상쇄될 수 있습니다.
- 앱의 `정상화 영업이익률`은 기본적으로 최근 3년 평균입니다. 성장주의 현재 마진이 투자 단계라면
  **성숙기 마진을 직접 입력**해야 합니다.

**③ 재투자**
- 성장은 공짜가 아닙니다. 설비투자(CapEx), 순운전자본(NWC), R&D·마케팅·인수합병,
  주식보상비용(SBC)과 희석효과가 함께 증가해야 합니다.
- 앱의 **매뉴얼 모드**에서 매출액·영업이익·감가상각비·설비투자·순운전자본을 직접 입력하면,
  "매출만 성장하고 투자는 늘지 않는" 오류를 줄일 수 있습니다.

**④ 계속가치**
- 영구성장률은 장기 명목 GDP 성장률(대략 2–3%)을 넘지 않게 둡니다.
- 계속가치 비중이 70–80%를 넘으면 사실상 마지막 연도 가정이 기업가치의 대부분을 결정합니다.
- 앱의 `계속가치 비중`과 민감도 표를 반드시 확인하세요.

**⑤ WACC**
- 성장주는 불확실성이 크므로 WACC를 높게 잡습니다. 작은 기업·적자 기업·테마주는 10–15% 이상도 검토합니다.
- WACC를 낮게 잡으면 성장 프리미엄이 과대 반영됩니다.

**⑥ 시나리오와 역DCF**
- **Bear/Base/Bull** 세 가지로 성장률·마진·WACC를 바꿔 각각 계산합니다.
- **역DCF**로 현재 주가가 이미 어떤 성장률·마진을 반영하고 있는지 확인합니다.
  "이 가격이면 10년간 25% 성장을 가정해야 하는데, 그게 가능한가?"를 묻는 방식입니다.
"""
        )

        st.markdown("**4) RIM·EV/EBITDA·PER 보조지표**")
        st.markdown(
            """
**RIM**
- 성장주는 ROE가 높아도 장부가치가 작으면 RIM 가치가 왜곡될 수 있습니다.
- 초기 ROE는 **기초자본 기준**과 **평균자본 기준** 중 선택해 비교하세요.
- 높은 ROE가 영구히 지속된다고 가정하지 말고, 영구 ROE를 성숙 수준으로 낮춰야 합니다.
- 자기자본이 음수인 기업(AbbVie 등)은 RIM을 계산할 수 없습니다.

**EV/EBITDA**
- 이익이 양수인 성장주에 유용합니다.
- 현재 EBITDA가 투자·SBC로 눌려 있으면 **정상화 EBITDA** 또는 forward EBITDA를 사용합니다.
- 목표 배수는 성장률·마진·위험을 반영해 조정합니다. 단순히 동종 업종 평균을 쓰면 안 됩니다.

**PER·PEG**
- PEGR(=PEG) = PER ÷ EPS 성장률은 간편하지만 **위험·마진·ROIC·성장 지속기간**을 무시합니다.
- PEGR은 컨센서스가 있으면 Forward PER과 예상 성장률로 계산하고, 없으면 과거 CAGR을 사용합니다.
- 성장률이 둔화되는 기업에 높은 PEGR을 적용하면 과대평가됩니다.
- PER은 적자·일회성 이익에 취약하므로 DCF와 교차 검증합니다.
"""
        )

        st.markdown("**5) 이 앱에서 성장주를 평가하는 순서**")
        st.markdown(
            """
1. **대시보드·세부 재무 정보**에서 매출 성장률, 영업이익률, ROE, FCF, 부채비율을 확인합니다.
2. **DCF > 매뉴얼 모드**에서 향후 5년 매출·영업이익·D&A·CapEx·NWC를 직접 입력합니다.
3. `정상화 영업이익률`은 현재 마진이 아니라 **성숙기 마진**으로 조정합니다.
4. `2027년 이후 성장률`은 높게 시작하되, 예측 기간 안에 감속시키고 영구성장률은 2–3%로 둡니다.
5. WACC를 성장주 위험에 맞게 높이고, 민감도 표에서 WACC×g 범위를 확인합니다.
6. RIM은 ROE가 의미 있고 자기자본이 양수일 때만 보조로 사용합니다.
7. EV/EBITDA는 EBITDA가 양수이고 정상화된 경우에만 사용합니다.
8. Bear/Base/Bull 시나리오를 각각 계산하고, **계속가치 비중**과 **역DCF**로 시장 기대를 점검합니다.
"""
        )

        st.markdown("**6) 성장주 투자에서 자주 하는 실수**")
        st.markdown(
            """
- **성장률 영구 연장**: 경쟁과 시장 성숙을 무시합니다.
- **현재 마진을 성숙 마진으로 착각**: 투자 단계의 낮은 마진, 또는 일시적 고마진을 그대로 씁니다.
- **재투자 누락**: 매출은 늘리면서 CapEx·NWC를 늘리지 않습니다.
- **SBC·희석 무시**: 주식보상비용과 발행주식수 증가를 반영하지 않습니다.
- **TAM 환상**: 전체 시장이 커도 자사 점유율·단위경제성이 뒷받침되지 않으면 가치가 없습니다.
- **계속가치 과신**: 마지막 연도 가정이 전체 가치의 대부분을 차지합니다.
- **멀티플 단순 비교**: 성장률·마진·위험이 다른 기업을 같은 배수로 비교합니다.
"""
        )

        st.info(
            "성장주 밸류에이션은 성장률 × 지속기간 × 마진 × 재투자 효율(ROIC)의 함수입니다. "
            "성장이 ROIC > WACC를 유지하는지, 그 성장이 언제까지 지속되는지, "
            "현재 주가가 어떤 성장·마진을 이미 반영하고 있는지를 함께 확인하세요."
        )
        st.warning(
            "높은 성장률과 높은 마진을 동시에 영구히 가정하면 적정주가가 과대평가됩니다. "
            "Bear/Base/Bull 시나리오와 계속가치 비중을 반드시 확인하세요."
        )
        st.caption(
            "실제 계산은 `밸류에이션 > 시나리오` 탭에서 DCF·RIM·EV/EBITDA "
            "Bear/Base/Bull로 수행할 수 있습니다."
        )

    # ------------------------------------------------------------------
    # WACC reference
    # ------------------------------------------------------------------
    with tabs[4]:
        st.subheader("WACC 기준 — 할인율 참고 범위")
        st.markdown(
            "WACC는 DCF의 할인율로, 자기자본비용과 세후 타인자본비용을 "
            "자본구조 비중으로 가중평균한 값입니다. 아래 범위는 실무 참고치이며, "
            "실제 값은 기업의 베타·차입금리·자본구조에 따라 달라집니다."
        )

        st.markdown("**1) 기업 규모·성장 단계별 통상 범위**")
        st.markdown(
            """
| 구분 | 통상 WACC | 주요 특징 |
| --- | --- | --- |
| 안정적 상장 대기업 | 7–10% | 현금흐름이 예측 가능하고 신용등급이 높아 자본조달 비용이 낮습니다. |
| 비상장 중소·중견기업 | 10–13% | 유동성 위험과 규모 위험 프리미엄(Size Risk Premium)이 추가로 반영됩니다. |
| 초기 스타트업·벤처 | 15% 이상 | 미래 현금흐름의 불확실성과 사업 실패 리스크가 커 높은 요구수익률이 적용됩니다. |
"""
        )
        st.info(
            "본 도구의 기본 자기자본비용(Ke)은 KOSPI 9.0%, KOSDAQ 11.0%입니다. "
            "이는 각각 안정적 대기업과 중소·중견기업 범위에 대응하며, 실제 WACC는 "
            "여기에 타인자본 비중과 세후 차입비용을 가중해 계산됩니다."
        )

        st.markdown("**2) 주요 산업별 평균 범위 (국내 기준)**")
        st.markdown(
            """
| 산업군 | 통상 WACC 범위 | 주요 특징 |
| --- | --- | --- |
| 에너지 / 유틸리티 | 5–7% | 규제 산업으로 현금흐름 예측 가능성이 매우 높습니다. |
| 금융 서비스 | 5–8% | 규제 환경 및 안정적 수익 구조를 보유합니다. |
| 전통 제조업 | 6–9% | 설비 기반의 안정적인 현금흐름을 창출합니다. |
| IT / 기술 / 바이오 | 8–12% 이상 | 높은 성장 잠재력과 동시에 실적 변동성 및 불확실성이 큽니다. |
"""
        )
        st.caption(
            "위 구간은 국내 실무에서 자주 인용되는 참고 범위이며, "
            "개별 기업의 실제 WACC와는 차이가 있을 수 있습니다."
        )

        st.markdown("**3) 실무 산출 기준**")
        st.markdown("**(1) 자기자본비용 (Re)**")
        st.latex(r"R_e = R_f + \beta \times ERP")
        st.markdown(
            "- `Rf`: 국고채 10년물 금리(무위험수익률)\n"
            "- `β`: 동종업계 베타\n"
            "- `ERP`: 시장위험프리미엄(통상 5–7%)"
        )

        st.markdown("**(2) 세후 타인자본비용**")
        st.latex(r"R_d(1-T)")
        st.markdown(
            "- `Rd`: 기업의 실제 차입금리 또는 회사채 수익률\n"
            "- `T`: 법인세율(감세 효과 반영)"
        )

        st.markdown("**(3) 자본구조 비중**")
        st.markdown(
            "- 장부가치가 아닌 **자기자본의 시장가치(시가총액)와** **이자부부채** 비율을 가중치로 사용합니다.\n"
            "- `E`: 자기자본 시장가치, `D`: 이자부부채"
        )
        st.latex(
            r"\text{WACC} = \frac{E}{E+D}R_e + \frac{D}{E+D}R_d(1-T)"
        )

        st.markdown("**본 도구의 기본값**")
        st.markdown(
            """
| 항목 | 본 도구 | 비고 |
| --- | --- | --- |
| 자기자본비용 (Ke) | KOSPI 9.0%, KOSDAQ 11.0% | CAPM을 단순화한 시장별 기본값 |
| 세전 타인자본비용 (Kd) | 4.5% | 실제 차입금리로 조정 가능 |
| 자기자본 시장가치 (E) | 시가총액 | FinanceDataReader |
| 이자부부채 (D) | 최근 분기 이자부부채 | 재무상태표 |
| 법인세율 (T) | 최근 3년 유효세율 | 10–40% 밖이면 22% |
"""
        )
        st.caption(
            "본 도구는 Rf·β·ERP를 개별 입력받지 않고 시장 구분별 Ke 기본값을 사용합니다. "
            "개별 기업의 β·ERP를 반영하려면 DCF 탭에서 WACC를 직접 조정하세요."
        )
        st.warning(
            "WACC를 1%p 조정하면 DCF 적정주가가 크게 달라집니다. "
            "민감도 분석(WACC × 영구성장률)을 함께 확인하세요."
        )

    # ------------------------------------------------------------------
    # Terminal growth reference
    # ------------------------------------------------------------------
    with tabs[5]:
        st.subheader("영구성장률 기준 — Terminal Growth Rate")
        st.markdown(
            "영구성장률(g)은 예측 기간 이후 기업이 영구히 성장한다고 가정하는 비율입니다. "
            "DCF의 계속가치(Terminal Value)에 직접 반영되며, 평가 목적과 산업 특성에 따라 "
            "실무 기준이 달라집니다."
        )

        st.markdown("**1) 실무 통상 범위 비교**")
        st.markdown(
            """
| 구분 | 통상 범위 | 적용 근거 및 특징 |
| --- | --- | --- |
| 국내 회계법인·감사 목적 | 0–1% | 보수주의 관점에서 미래 불확실성과 가치 과대평가를 방지하기 위해 0% 또는 1%를 가장 보편적으로 사용합니다. |
| 글로벌 IB·M&A 자문 | 2–3% | 장기 기대 인플레이션(약 2%) 및 명목 GDP 성장률을 반영하며, 해외 평가 사례에서는 2–4%까지도 적용합니다. |
| 사양 산업·유한 수명 자산 | 0% 이하 | 구조적 쇠퇴기 산업이나 특정 기간 후 종료되는 프로젝트(인프라, 광산 등)는 0% 또는 마이너스 성장률을 적용합니다. |
"""
        )

        st.markdown("**2) 실무 설정의 3대 핵심 원칙**")
        st.markdown(
            """
| 원칙 | 설명 |
| --- | --- |
| 거시경제 성장률 상한선 | 어떤 기업도 국가 경제 전체보다 영원히 빠르게 성장할 수 없으므로, 장기 명목 GDP 성장률이나 물가상승률을 상한선으로 둡니다. |
| 할인율(WACC) 하회 필수 | 영구성장모형의 수학적 성립을 위해 반드시 `WACC > g`여야 합니다. 본 도구도 이를 위반하면 계산 오류를 표시합니다. |
| 민감도 검증 | 분모 `WACC − g`에 직접 영향을 주므로 g가 0.5%p만 변해도 잔존가치가 크게 움직입니다. 단일 수치를 확정한 뒤에도 ±0.5%p 구간의 민감도 분석을 병행하는 것이 표준입니다. |
"""
        )

        st.markdown("**3) 계속가치 계산식**")
        st.latex(
            r"\text{TV} = \frac{\text{FCFF}_n(1+g)}{\text{WACC}-g}"
        )
        st.latex(r"\text{PV(TV)} = \frac{\text{TV}}{(1+\text{WACC})^n}")
        st.markdown(
            "- `FCFF_n`: 예측 마지막 연도의 FCFF\n"
            "- `g`: 영구성장률, `WACC`: 가중평균자본비용\n"
            "- `g`가 `WACC`에 가까워질수록 계속가치와 적정주가가 급격히 커집니다."
        )

        st.markdown("**본 도구의 기본값**")
        st.markdown(
            """
| 항목 | 본 도구 | 비고 |
| --- | --- | --- |
| 영구성장률 (g) | 2.0% | 글로벌 IB·M&A 자문의 통상 범위에 해당 |
| DCF 검증 | `WACC > g` 필수 | 위반 시 계산 오류 안내 |
| 민감도 범위 | g ±1.0%p (0.5%p 간격) | WACC × g 민감도 표 |
"""
        )
        st.info(
            "국내 감사·세무 목적의 보수적 평가에서는 0–1%를, 글로벌 M&A·IB 자문에서는 2–3%를 "
            "참고하세요. 사양 산업은 0% 이하도 검토할 수 있습니다. "
            "기본값 2.0%는 글로벌 기준이며, DCF 탭에서 직접 조정할 수 있습니다."
        )
        st.warning(
            "영구성장률은 계속가치의 분모에 직접 영향을 줍니다. 0.5%p 변화만으로도 적정주가가 "
            "크게 달라질 수 있으므로 민감도 분석을 함께 확인하세요."
        )

    # ------------------------------------------------------------------
    # RIM
    # ------------------------------------------------------------------
    with tabs[6]:
        st.subheader("RIM — 잔여이익 모델")
        st.markdown(
            "자기자본의 **장부가치에** 미래 **잔여이익(RI)** 의 현재가치를 더합니다."
        )

        st.markdown("**1) 잔여이익과 장부가치**")
        st.latex(r"\text{RI}_t = \text{NI}_t - K_e\,B_{t-1}")
        st.latex(r"B_t = B_{t-1} + \text{NI}_t(1-\text{payout})")
        st.markdown(
            "- `B`: 자기자본 장부가치, `NI`: 당기순이익, `payout`: 배당성향\n"
            "- **평균자본 기준**을 선택하면 `RI_t = NI_t - K_e × (B_{t-1}+B_t)/2`로 계산합니다."
        )

        st.markdown("**2) 컨센서스 앵커**")
        st.latex(
            r"\text{ROE}_{2026} = \frac{\text{NI}^{cons}_{2026}}{B_{2025}}"
        )
        st.caption(
            "평균자본 기준을 선택하면 분모가 (B_2025 + B_2026) ÷ 2가 됩니다."
        )
        st.markdown(
            "- 기초 자기자본 `B_2025`는 **직전 회계연도 말** 자기자본입니다.\n"
            "- 초기 ROE 계산 기준은 RIM 화면에서 선택합니다. 기본은 **기초자본 기준**입니다.\n"
            "- 초기 ROE는 선택한 기준으로 계산하고, 영구 ROE까지 선형 감속합니다.\n"
            "- 배당성향은 컨센서스 DPS ÷ EPS를 사용합니다.\n"
            "- **컨센서스 모드**는 연도별 컨센서스 순이익·배당성향이 있는 해는 그 값을 사용하고,\n"
            "  이후 해는 **마지막 컨센서스 연도 ROE**에서 영구 ROE로 감속합니다.\n"
            "- **매뉴얼 모드**에서는 2026E ROE는 그대로 두고, 2027E부터 ROE를 직접 입력합니다."
        )
        st.latex(
            r"ROE_t = ROE_K + (ROE_{terminal} - ROE_K)\frac{t-K}{N-K}\quad(t>K)"
        )
        st.caption(
            "컨센서스 모드의 감속 경로입니다. K는 마지막 컨센서스 연도, N은 예측 기간입니다."
        )

        st.markdown("**ROE 정의와 데이터 제공처의 차이**")
        st.markdown(
            "- 초기 ROE 계산 기준은 두 가지이며, RIM 화면에서 선택할 수 있습니다.\n"
            "  - **기초자본 기준(기본)**: `순이익 ÷ 기초 자기자본(B_{t-1})`\n"
            "  - **평균자본 기준**: `순이익 ÷ (기초·기말 자기자본 평균)`\n"
            "- 네이버·FnGuide의 컨센서스 ROE는 **평균자본 기준**으로 계산됩니다.\n"
            "- SK하이닉스 2026E 예시: 순이익 254.9조, FY2025 자기자본 120.5조\n"
            "  - 기초자본 기준: 254.9 ÷ 120.5 = **211.5%**\n"
            "  - 평균자본 기준: 254.9 ÷ 약 236.8조 = **107.6%**\n"
            "  - 네이버 컨센서스 ROE: **100.59%** (기말자본 추정치 차이로 소폭 다름)\n"
            "- 기본값은 기초자본 기준이며, 평균자본 기준을 선택하면 잔여이익도 평균자본으로 계산합니다.\n"
            "- 컨센서스 모드에서는 컨센서스 종료 후 **마지막 컨센서스 연도 ROE**에서 영구 ROE로 감속합니다.\n"
            "- 기초자본 기준 SK하이닉스 예시: 2026E 211.5% → 2027E 107.3% → 2028E 60.1% → 2029E 36.0% → 2030E 12.0%\n"
            "- 기초 자기자본이 0 이하인 기업(예: AbbVie)은 RIM을 계산할 수 없습니다. DCF·EV/EBITDA를 사용하세요.\n"
            "- 초기 ROE 입력란은 1,000%까지 허용하지만, 비정상적으로 높은 값은 일회성 이익·자본 변동을 점검하세요."
        )

        st.markdown("**3) 자기자본가치·적정주가**")
        st.latex(
            r"\text{Equity} = B_0 + \sum_{t=1}^{N}\frac{\text{RI}_t}{(1+K_e)^t} + \frac{\text{TV}}{(1+K_e)^N}"
        )
        st.latex(r"\text{TV} = \frac{(\text{ROE}_N - K_e)B_N}{K_e - g}")
        st.latex(r"P = \frac{\text{Equity}}{\text{Shares}}")

        st.markdown("**입력 항목**")
        st.markdown(
            """
| 입력 | 의미 | 기본값 산정 |
| --- | --- | --- |
| 기초 자기자본 | 예측 시작 시점의 장부가치 | 직전 회계연도 말 (없으면 최근 분기) |
| 초기 ROE 기준 | 기초자본 또는 평균자본 선택 | 기초자본 기준 (현재) |
| 초기 ROE | 1년차(2026E) 자기자본이익률 | 선택 기준에 따라 컨센서스 순이익 ÷ 자기자본 |
| 매뉴얼 ROE | 2027E 이후 연도별 ROE | 매뉴얼 모드에서 직접 입력 |
| 영구 ROE | 예측기간 말·매뉴얼 이후 계속가치 ROE | 최근 ROE의 70%와 Ke+3% 중 작은 값, 최소 Ke |
| 배당성향 | 순이익 중 배당 비율 | 컨센서스 DPS ÷ EPS (없으면 DPS ÷ EPS) |
| 자기자본비용 (Ke) | 주주 요구수익률 | KOSPI 9.0%, KOSDAQ 11.0% |
| 예측 기간 | 명시적 예측 연수 | 5년 |
| 영구성장률 | 계속가치 성장률 | 2% |
"""
        )
        st.info(
            "영구 ROE가 자기자본비용과 같아지면 계속가치는 0이 됩니다. "
            "이는 잔여이익이 영구히 0으로 수렴하는 보수적 가정입니다."
        )

    # ------------------------------------------------------------------
    # EV/EBITDA
    # ------------------------------------------------------------------
    with tabs[7]:
        st.subheader("EV/EBITDA — 상대가치 평가")
        st.markdown("EBITDA에 목표 배수를 적용해 기업가치를 구합니다.")

        st.latex(r"\text{EV} = \text{EBITDA} \times \text{Multiple}")
        st.latex(r"P = \frac{\text{EV} - \text{Net Debt}}{\text{Shares}}")
        st.latex(
            r"\text{Current Multiple} = \frac{\text{Market Cap} + \text{Net Debt}}{\text{EBITDA}}"
        )

        st.markdown("**컨센서스 EBITDA**")
        st.latex(
            r"\text{EBITDA}^{cons} = \text{EBIT}^{cons} + \frac{D}{\text{Revenue}} \times \text{Revenue}^{cons}"
        )
        st.markdown(
            "- 연도별 컨센서스가 있으면 **당해년도와 차년도 컨센서스 EBITDA**를 각각 선택할 수 있습니다.\n"
            "- 감가상각비는 최근 연간 `D ÷ 매출` 비율을 컨센서스 매출에 적용합니다.\n"
            "- 미국은 Yahoo 매출 컨센서스에 최근 영업이익률을 적용해 영업이익을 추정합니다.\n"
            "- 컨센서스가 없는 연도는 LTM·최근 연간·3년 평균 EBITDA를 사용합니다."
        )

        st.markdown("**EBITDA 기준 선택**")
        st.markdown(
            """
| 기준 | 계산 |
| --- | --- |
| 2026E·2027E 컨센서스 | 연도별 컨센서스 영업이익 + 추정 감가상각비 (기본값: 당해년도) |
| LTM | 최근 4개 분기 EBITDA 합계 |
| 최근 연간 | 최근 확정 회계연도 EBITDA |
| 3년 평균 (정상화) | 최근 3개 회계연도 EBITDA 평균 |
"""
        )

        st.markdown("**입력 항목**")
        st.markdown(
            """
| 입력 | 의미 | 기본값 |
| --- | --- | --- |
| EBITDA | 기준에 따른 EBITDA | 위 기준 참고 |
| 목표 EV/EBITDA | 적용할 목표 배수 | KOSPI 7.0배, KOSDAQ 9.0배 |
| 순차입금 | 이자부부채 − 현금성자산 | 최근 분기 재무상태표 |
| 발행주식수 | 상장주식수 | FinanceDataReader |
"""
        )

        st.markdown("**국내 증시 주요 업종별 통상 EV/EBITDA 범위**")
        st.caption(
            "국내 증시는 수출 중심 제조업 비중이 높아 미국 증시 대비 전반적인 배수가 낮게 형성되는 경향이 있습니다. "
            "아래 범위는 참고치이며 업종·시점·기업에 따라 달라집니다."
        )
        st.markdown(
            """
| 업종 구분 | 통상 EV/EBITDA 범위 | 주요 특징 및 형성 배경 |
| --- | --- | --- |
| 전통 제조·철강·화학·정유 | 4–8배 | 대규모 설비투자와 감가상각비가 크고 경기 민감도가 높아 낮은 배수 형성 |
| 자동차·부품·조선·기계 | 5–9배 | 수주 및 경기 사이클 영향을 크게 받으며, 이익 피크아웃 우려 시 배수 하락 |
| 통신·유틸리티·유통 | 4–7배 | 현금흐름은 안정적이나 성장이 제한적이고 규제·내수 비중이 높아 저배수 유지 |
| 반도체·IT 하드웨어·2차전지 | 8–15배 | 업황 사이클과 AI·전방 수요 기대감에 따라 변동폭이 크며, 불황기엔 일시 급등 |
| 음식료·화장품·필수소비재 | 8–14배 | 안정적 내수 및 해외 수출 모멘텀·브랜드 가치에 따라 프리미엄 부여 |
| 소프트웨어·인터넷·콘텐츠 | 12–20배+ | 설비투자 부담이 적고 이익 레버리지가 높아 높은 멀티플 형성 |
| 제약·바이오·헬스케어 | 15–25배+ | R&D 파이프라인과 미래 성장 기대감이 반영되어 전통 산업 대비 고배수 |
"""
        )
        st.info(
            "은행·증권·보험 등 금융업은 이자 수익과 부채 자체가 영업 수단이므로 "
            "EV/EBITDA를 적용하지 않고 PBR이나 PER로 평가합니다."
        )

        st.markdown("**저평가·고평가 판단 기준**")
        st.markdown("**절대 기준 (원금 회수 기간 관점)**")
        st.markdown(
            """
- **5배 이하**: 기업을 통째로 인수했을 때 영업 현금흐름으로 5년 안에 투자 원금을 회수할 수 있다는 의미로, 통상적인 저평가(가치주) 영역입니다.
- **6–10배**: 국내 상장사 전반에서 가장 흔하게 관찰되는 적정·보통 수준입니다.
- **12배 이상**: 미래 이익 성장이 강하게 반영된 고성장주 영역이거나, 일시적 실적 부진으로 분모(EBITDA)가 줄어든 상태일 가능성이 높습니다.
"""
        )
        st.markdown("**상대 기준 (실전 핵심 원칙)**")
        st.markdown(
            """
- **동종 업계(Peer) 평균 대비**: 절대 수치가 10배라도 업종 평균이 18배인 소프트웨어 기업이라면 상대적 저평가로 판단합니다. 반대로 6배라도 업종 평균이 4배인 철강·정유주라면 고평가일 수 있습니다.
- **과거 3–5년 밴드 비교**: 해당 기업의 최근 3–5년 평균 EV/EBITDA 밴드 하단에 근접해 있고 실적 턴어라운드가 예상될 때 매수 매력도가 높아집니다.
"""
        )

        st.markdown("**해석 시 반드시 점검할 함정 3가지**")
        st.markdown(
            """
| 함정 | 점검 포인트 |
| --- | --- |
| 사이클 업종의 '저배수 함정' | 반도체·해운·화학 같은 경기민감주는 실적이 정점일 때 분모(EBITDA)가 극대화되어 EV/EBITDA가 3–4배까지 낮아집니다. 가장 싼 시점이 아니라 업황 고점 신호일 수 있습니다. |
| 유지보수 CAPEX 부담 | EBITDA는 감가상각비를 더해 계산하므로, 매년 노후 설비 교체에 막대한 현금이 빠져나가는 장치산업은 실제 주주에게 남는 FCF가 EBITDA보다 훨씬 적을 수 있습니다. |
| 순차입금(Net Debt) 증가 여부 | 주가(시가총액)가 떨어져 EV/EBITDA가 낮아진 것이 아니라, 차입금이 급증해 EV가 커진 상태라면 재무 건전성을 별도로 확인해야 합니다. |
"""
        )

        st.warning(
            "본 도구에서 2027E·2028E 등 미래 컨센서스 EBITDA를 선택하면 업황 정점 EBITDA에 "
            "높은 목표배수가 적용될 수 있습니다. 현재 시장 배수와 3년 평균 EBITDA를 함께 확인하고 "
            "목표배수를 조정하세요."
        )

    # ------------------------------------------------------------------
    # Buffett indicator
    # ------------------------------------------------------------------
    with tabs[8]:
        st.subheader("버핏 지수 (Buffett Indicator)")
        st.markdown(
            """
버핏 지수는 한 나라의 **전체 상장기업 시가총액을 명목 GDP로 나눈 값**입니다. 워런 버핏이
"어떤 시점의 밸류에이션 수준을 보여주는 가장 좋은 단일 지표일 것"이라고 언급하면서
널리 알려졌습니다.

**계산식**

`버핏 지수 = 전체 상장기업 시가총액 ÷ 명목 GDP × 100`

| 시장 | 분자(시가총액) | 분모(GDP) |
| --- | --- | --- |
| 한국 | KOSPI + KOSDAQ + KONEX 상장종목 시가총액 합계 (KRW) | World Bank 한국 명목 GDP (KRW, 연간) |
| 미국 | NASDAQ + NYSE + S&P500 종목 시가총액 합계 (USD, 중복 제거) | World Bank 미국 명목 GDP (USD, 연간) |

**해석**

| 수준 | 일반적 해석 |
| --- | --- |
| 100% | 시가총액과 GDP가 같은 수준 |
| 100% 초과 | 시장이 경제 규모보다 크게 평가된 구간 |
| 100% 미만 | 상대적으로 저평가된 구간 |
| 150% 이상 | 역사적으로 매우 높은 수준 |

**주의할 점**

- GDP는 **연간 확정치**라 최대 1년가량 지연될 수 있습니다. 시가총액은 조회 시점 기준입니다.
- 미국 지수에는 미국 거래소에 상장된 **해외 기업 ADR**과 대형 기술주가 포함되어 구조적으로 높게 나옵니다.
- 한국은 수출 비중과 대기업 집중도가 커서 GDP 대비 해석에 주의해야 합니다.
- 금리·기업 마진·상장 구조가 변하면 적정 배수 자체가 달라집니다. **절대 기준이 아니라 같은 시장의 장기 평균과 비교**하세요.
- 버핏 지수는 시장 전체의 온도만 보여줄 뿐, 개별 종목의 적정주가를 알려주지 않습니다.
  DCF·RIM·EV/EBITDA와 함께 참고하세요.

현재 값은 **대시보드 > 시장 전체 밸류에이션 — 버핏 지수**에서 확인할 수 있습니다.
"""
        )
        st.info(
            "버핏 지수는 '시장이 GDP 대비 비싼가'를 보는 거친 지표입니다. "
            "금리와 이익 성장률을 함께 보지 않으면 고평가·저평가를 단정할 수 없습니다."
        )

    # ------------------------------------------------------------------
    # PEGR
    # ------------------------------------------------------------------
    with tabs[9]:
        st.subheader("PEGR (PEG Ratio)")
        st.markdown(
            """
PEGR은 **PER을 EPS 성장률로 나눈 값**입니다. "이익 성장 속도에 비해 주가가
몇 배로 평가되고 있는가"를 보는 지표로, 일반적으로 **PEG와 같은 의미**로 사용됩니다.

**계산식**

`PEGR = PER ÷ EPS 성장률(%)`

성장률은 % 숫자로 넣습니다. (예: 20% → 20)

| PER | EPS 성장률 | PEGR | 해석 |
| --- | --- | --- | --- |
| 30배 | 15% | 2.0 | 성장 대비 비싼 편 |
| 30배 | 30% | 1.0 | 성장률과 밸류에이션 균형 |
| 20배 | 25% | 0.8 | 성장 대비 저평가 가능성 |
| 40배 | 20% | 2.0 | 높은 성장 프리미엄 반영 |

**이 앱의 계산**

- **PER**: 현재가 ÷ EPS(TTM). 한국은 네이버, 미국은 Yahoo(실패 시 네이버) 값을 사용합니다.
- **성장률**: 컨센서스 EPS가 2개년 이상 있으면 **Forward PER ÷ 예상 EPS 성장률**을 사용합니다.
  컨센서스가 부족하면 최근 3년 EPS CAGR, 그다음 최근 1년 EPS 성장률 순으로 대체합니다.
- 성장률이 **0 이하**이거나 EPS·PER이 유효하지 않으면 PEGR을 표시하지 않습니다.
- 대시보드의 PEGR 카드에 마우스를 올리면 적용된 성장률과 기준을 확인할 수 있습니다.

**해석 기준**

| PEGR | 일반적 해석 |
| --- | --- |
| 1 미만 | 성장률 대비 저평가 (또는 시장이 성장을 의심) |
| 1 전후 | 성장과 밸류에이션의 균형 |
| 1~2 | 성장 프리미엄이 일부 반영 |
| 2 초과 | 성장 대비 고평가 가능성 |

**계산 예시**

*예시 1 — 컨센서스가 있을 때 (Forward)*

| 단계 | 값 | 계산 |
| --- | --- | --- |
| 현재가 | 50,000원 |  |
| 2026E EPS | 2,000원 | Forward PER = 50,000 ÷ 2,000 = **25배** |
| 2027E EPS | 2,400원 | EPS 성장률 = 2,400 ÷ 2,000 − 1 = **20%** |
| PEGR |  | 25 ÷ 20 = **1.25** |

*예시 2 — 컨센서스가 없을 때 (Trailing + CAGR)*

| 단계 | 값 | 계산 |
| --- | --- | --- |
| PER | 30배 | 현재가 ÷ EPS(TTM) |
| 최근 3년 EPS CAGR | 15% | (최근 EPS ÷ 3년 전 EPS)^(1/3) − 1 |
| PEGR |  | 30 ÷ 15 = **2.0** |

*예시 3 — PEGY (배당 포함)*

| 단계 | 값 | 계산 |
| --- | --- | --- |
| PER | 20배 |  |
| EPS 성장률 | 10% |  |
| 배당수익률 | 3% |  |
| PEGY |  | 20 ÷ (10 + 3) = **1.54** |

*예시 4 — 역성장*

| 단계 | 값 | 결과 |
| --- | --- | --- |
| PER | 18배 |  |
| EPS 성장률 | −5% |  |
| PEGR |  | **계산하지 않음 (N/A)** |

**업종별 참고 범위**

아래 범위는 실무에서 흔히 참고하는 경험적 구간이며, **절대적인 적정 기준이 아닙니다.**
같은 업종이라도 성장 단계·금리·마진·ROIC에 따라 달라집니다.

| 업종 | 통상 참고 범위 | 해석 포인트 |
| --- | --- | --- |
| 반도체·장비 | 0.8 ~ 1.8 | 업황 정점 EPS가 성장률을 왜곡할 수 있음 |
| 소프트웨어·SaaS | 1.5 ~ 3.0 | 성장 지속기간, SBC·희석, FCF 마진 확인 |
| 인터넷·플랫폼 | 1.2 ~ 2.5 | 광고·소비 경기 민감도 |
| 바이오·헬스케어 | 1.5 ~ 3.5 | 파이프라인·임상 불확실성이 커 범위가 넓음 |
| 소비재(필수) | 1.0 ~ 2.0 | 안정 성장, 배당 포함 여부 확인 |
| 소비재(경기) | 0.8 ~ 1.8 | 경기 사이클과 재고 수준 |
| 금융·은행·보험 | 0.6 ~ 1.2 | 규제·금리·대손 비용 |
| 산업재 | 0.9 ~ 1.8 | CAPEX 사이클, 수주 잔고 |
| 에너지·소재·화학 | 0.7 ~ 1.5 | 원자재 가격·정점 이익 주의 |
| 유틸리티·통신 | 1.0 ~ 2.0 | 저성장·배당주, 금리 민감 |
| 자동차 | 0.7 ~ 1.5 | 사이클·전동화 투자 부담 |
| 리츠·부동산 | 0.8 ~ 1.5 | 금리·공실률·LTV |

**성장 단계별 참고 범위**

| 성장 단계 | EPS 성장률 | 참고 PEGR |
| --- | --- | --- |
| 성숙·저성장 | 0 ~ 5% | 0.7 ~ 1.2 |
| 안정 성장 | 5 ~ 15% | 1.0 ~ 1.8 |
| 고성장 | 15 ~ 30% | 1.5 ~ 2.5 |
| 초고성장 | 30% 이상 | 2.0 ~ 3.5 (지속기간 확인) |
| 역성장·적자 | 0% 이하 | 적용 곤란 (N/A) |

**주의할 점**

- 성장률 가정에 매우 민감합니다. 성장률이 20%에서 25%로만 바뀌어도 PEGR은 크게 달라집니다.
- 성장의 **질(ROIC > WACC)** 과 지속기간, 위험을 반영하지 못합니다.
- Trailing PER과 Forward 성장률을 섞으면 왜곡될 수 있어, 이 앱은 컨센서스가 있으면 Forward PER을 함께 사용합니다.
- 적자 기업, 역성장 기업, 경기 정점 기업에는 적용하기 어렵습니다.
- 업종·금리 환경에 따라 적정 PEGR이 달라지므로 **동일 업종·동일 성장 단계**끼리 비교해야 합니다.
- 단독 매매 신호가 아니라 DCF·RIM·EV/EBITDA를 보완하는 **스크리닝 지표**로 사용하세요.
"""
        )
        st.info(
            "PEGR이 1보다 낮다고 무조건 저평가가 아닙니다. "
            "성장률의 신뢰도, ROIC, 부채비율, 성장 지속기간을 함께 확인하세요."
        )

    # ------------------------------------------------------------------
    # N/M and alternatives
    # ------------------------------------------------------------------
    with tabs[10]:
        st.subheader("N/M · 대체 지표 가이드")
        st.markdown(
            """
밸류에이션 지표는 이익·자본·현금흐름이 음수이거나 데이터가 없으면 계산할 수 없습니다.
이 앱은 `-` 대신 **N/M**과 사유를 표시하고, 가능한 경우 대체 지표를 함께 보여줍니다.

**1) 왜 안 나오는지 표시하기**

| 지표 | 표시 불가 조건 | 카드 표시 | 사유 예시 |
| --- | --- | --- | --- |
| PER | EPS ≤ 0 또는 EPS 없음 | N/M | EPS가 0 이하(적자) |
| PBR | BPS ≤ 0 또는 BPS 없음 | N/M | 자기자본이 0 이하(자본잠식) |
| EV/EBITDA | EBITDA ≤ 0 또는 주식수 없음 | N/M | EBITDA가 0 이하(EBITDA 적자) |
| PEGR | PER 없음 또는 성장률 ≤ 0 | N/M | 성장률 0 이하·데이터 부족 |

카드에 마우스를 올리면 계산 불가 사유가 tooltip으로 표시됩니다. 데이터 누락과
계산 불가는 구분하며, `현재가 데이터가 없어…`, `발행주식수 데이터가 없어…`처럼
원인을 함께 안내합니다. PER 이력이 없으면 대시보드에서 **PBR·P/S 이력**을 대신 표시합니다.

**2) 대체 지표를 자동으로 보여주기**

| 상황 | 대체 지표 | 계산식 |
| --- | --- | --- |
| PER 불가 (적자) | P/S, EV/Sales | 시가총액 ÷ 매출, 기업가치 ÷ 매출 |
| PBR 불가 (자본잠식) | P/S, P/A, P/TBV | 시가총액 ÷ 매출, 총자산, 유형자본 |
| EV/EBITDA 불가 | P/S, EV/Sales, EV/EBIT | 매출 기준, EBIT 기준 |

대체 지표는 카드로 표시되며, 각 카드에 마우스를 올리면 계산식이 tooltip으로 표시됩니다.
카드 아래에는 왜 대체했는지(EPS 적자·자본잠식·EBITDA 적자 등)도 함께 표시됩니다.
`대체 지표 계산식 보기`를 펼치면 전체 설명을 확인할 수 있습니다. 예: `P/S 0.9배 · EV/Sales 0.8배`

**3) 데이터 보완 로직**

| 지표 | 보완 방법 |
| --- | --- |
| PBR | BPS가 없으면 최근 자기자본 ÷ 발행주식수. 무형자산을 제외한 P/TBV 병행 |
| EV/EBITDA | EBITDA가 없으면 영업이익 + 감가상각비. LTM·3년 평균·5년 mid-cycle 선택 |
| 공통 | 순차입금은 총부채 − 현금. 주식수가 없으면 per-share 값 대신 배수만 표시 |

현재 앱에 적용된 기능:
- BPS 누락 시 자기자본 ÷ 주식수, **정상화 BPS 수동 입력**
- EBITDA 누락 시 영업이익 + 감가상각비
- LTM·3년 평균·**5년 mid-cycle** EBITDA
- **Forward PER·PBR·EV/EBITDA** (당해년도 컨센서스)
- **P/TBV·EV/EBIT** 대체 지표
- **동일 업종 PBR 중앙값과 피어 기준 참고가**
- 금융주 **DDM 참고가**, 업종별 적합성 안내

**4) 업종 적합성 판단**

| 업종 | 적합한 지표 | 부적합한 지표 |
| --- | --- | --- |
| 은행·보험·증권 | PBR, RIM, DDM | EV/EBITDA |
| 리츠·부동산 | P/FFO, NAV, PBR | EV/EBITDA(보조) |
| 바이오·초기 성장 | EV/Sales, 시나리오 DCF | PER, EV/EBITDA |
| 경기민감·장치산업 | 정상화 EV/EBITDA, PBR | 정점 EBITDA 기준 배수 |
| 자본잠식 기업 | P/S, P/A, EV/Sales, DCF | PBR, RIM |

금융업은 EV/EBITDA 화면에서 경고와 함께 PBR·RIM·DDM을 우선하도록 안내하고,
DDM 참고가를 함께 표시합니다. 경기민감 업종은 5년 mid-cycle EBITDA를 선택할 수 있습니다.

**요약**

- `-` 대신 **N/M + 사유**로 왜 계산되지 않는지 보여줍니다.
- 적자·자본잠식·EBITDA 적자 기업에는 **P/S·EV/Sales·P/A·P/TBV·EV/EBIT**를 제시합니다.
- BPS·EBITDA는 재무제표에서 파생 계산하고, 5년 mid-cycle과 Forward 지표를 제공합니다.
- 금융주는 DDM, 경기민감주는 정상화 EBITDA, 자본잠식 기업은 P/S·P/A로 안내합니다.
"""
        )
        st.info(
            "N/M은 데이터 오류가 아니라 '이 지표로는 해석할 수 없다'는 의미입니다. "
            "대체 지표와 DCF·RIM·EV/EBITDA를 함께 확인하세요."
        )

    # ------------------------------------------------------------------
    # Common metrics
    # ------------------------------------------------------------------
    with tabs[11]:
        st.subheader("공통 지표")
        st.markdown(
            """
| 지표 | 계산식 | 비고 |
| --- | --- | --- |
| PER | 현재가 ÷ EPS(TTM) | EPS ≤ 0이면 표시하지 않음 |
| PBR | 현재가 ÷ BPS | BPS ≤ 0이면 표시하지 않음 |
| ROE | 당기순이익 ÷ 평균 자기자본 | 최근 2개년 평균 |
| 부채비율 | (자산총계 − 자본총계) ÷ 자본총계 | % |
| 배당수익률 | DPS ÷ 현재가 | % |
| 동일 업종 PER | 같은 업종 피어 PER 중앙값 | 네이버·Yahoo |
| 52주 최고·최저 | 최근 52주 주가 범위 | 네이버 금융 |
| PER/PBR 추이 | 일별 주가 ÷ 보고된 EPS·BPS | 연간 90일, 분기 45일 지연 반영 |
"""
        )

        st.markdown("**모델 비교**")
        st.markdown(
            """
| 모델 | 핵심 이익 | 할인율 | 계속가치 | 특징 |
| --- | --- | --- | --- | --- |
| DCF | FCFF | WACC | Gordon 성장모형 | 장기 현금흐름·가정 민감 |
| RIM | 잔여이익 | Ke | ROE 지속성 | 장부가치·금융주에 적합 |
| EV/EBITDA | EBITDA | 없음 | 목표 배수 | 업종 비교·정점 이익 주의 |
"""
        )

        st.markdown(
            """
**민감도 분석**
- DCF: WACC × 영구성장률
- RIM: 자기자본비용 × 영구성장률
- EV/EBITDA: 목표배수 × EBITDA

민감도 표의 값은 해당 조합에서 다시 계산한 **적정주가입니다**.
"""
        )

    # ------------------------------------------------------------------
    # Assumptions and limitations
    # ------------------------------------------------------------------
    with tabs[12]:
        st.subheader("가정과 한계")
        st.markdown(
            """
- **데이터 시점**: 조회 시점의 공개 API 응답을 사용합니다. 장 마감 후 스냅샷 차이로
  FinanceDataReader와 네이버의 현재가가 소폭 다를 수 있습니다.
- **Yahoo 재무제표 누락**: 한국 기업은 일부 계정이 비어 있을 수 있어, 화면의 기본값 입력란에서
  직접 보정할 수 있습니다.
- **컨센서스 대체**: 컨센서스가 없거나 비정상 범위(매출 급감·급증, 마진 이상)이면
  과거 확정 실적과 LTM EBITDA로 자동 대체합니다.
- **다년도 컨센서스**: 한국 2027E–2028E는 네이버 증권 컨센서스 탭의 **FnGuide 위즈리포트**
  데이터를 사용하며, 비공식 경로라 응답이 바뀔 수 있습니다. FnGuide가 없으면 Yahoo
  `0y`·`+1y` 추정치를 쓰고, 이 경우 차년도 영업이익은 최근 마진을 적용해 추정합니다.
- **동일 업종 PER**: 피어 표본이 1–6개로 적을 수 있고, 적자 기업은 중앙값에서 제외됩니다.
  업종 분류 기준이 제공처마다 달라 절대 기준으로 사용하지 마세요.
- **적자 기업**: EPS ≤ 0이면 PER을, EBITDA ≤ 0이면 EV/EBITDA를 계산하지 않습니다.
  DCF·RIM을 사용하거나 정상화 EBITDA를 직접 입력하세요.
- **자기자본 음수**: 기초 자기자본이 0 이하인 기업(예: AbbVie)은 RIM을 계산할 수 없습니다.
  DCF·EV/EBITDA를 사용하거나 정상화 자기자본을 직접 입력하세요.
- **컨센서스 EBITDA**: 업황 정점의 EBITDA에 높은 목표배수를 적용하면 과대평가될 수 있습니다.
- **캐시**: 데이터는 약 1시간 캐시됩니다. 최신 값이 필요하면 페이지를 새로고침하세요.
- **투자 판단**: 본 도구는 교육·참고용이며 투자 권유가 아닙니다. 가정과 데이터 오류에 따라
  결과가 크게 달라질 수 있습니다.
"""
        )
        st.divider()
        st.caption(
            "계산식과 기본값은 `main.py`·`valuation.py`의 구현과 함께 유지됩니다."
        )

