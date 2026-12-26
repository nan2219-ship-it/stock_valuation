# Stock Valuation 프로그램 구조

> 한국·미국 주식의 재무정보와 DCF · RIM · EV/EBITDA 밸류에이션을 제공하는 Streamlit 앱의 모듈 구조 문서입니다.  
> 기준 소스: 2026-12-19 모듈 분리 리팩터링 후 (**ver.21** 빌드 기준)

---

## 1. 한눈에 보기

`main.py`는 **진입점·캐시 로더·라우팅**만 담당하고, 나머지 UI/계산/리포트 코드는 `ui/` 패키지로 분리되어 있습니다.

```mermaid
flowchart TD
    U[브라우저] --> R[run_app.py<br/>또는 streamlit run main.py]
    R --> M[main.py<br/>page config · @st.cache_data loaders · routing]
    M -->|Loaders 객체 전달| S[ui.components<br/>sidebar · get_bundle · Buffett · footer]
    M --> P[ui.pages.*<br/>dashboard · technical · company_overview<br/>financials · valuation · methodology · screener]
    P --> F[ui.formatting]
    P --> T[ui.technical]
    P --> D[ui.defaults]
    P --> B[ui.report_builder]
    P --> S
    D --> V[valuation.py<br/>pure DCF/RIM/EV]
    S --> DS[data_sources.py<br/>수집·조립·폴백]
    P --> DS
    DS --> EXT[(FinanceDataReader · Naver · FnGuide<br/>Yahoo · World Bank · Wikipedia)]
    DS --> SNP[(data/*.csv 내장 스냅샷)]
```

### 계층 및 의존성 원칙

| 계층 | 위치 | 책임 |
|---|---|---|
| 실행 진입점 | `run_app.py` | PyInstaller onefile 런처 |
| 앱 진입점 | `main.py` | `st.set_page_config`, `@st.cache_data` 래퍼 10개, `main()` 라우팅 |
| 공통 UI | `ui/formatting.py`, `ui/components.py`, `ui/report_builder.py`, `ui/technical.py` | 포맷팅·카드, 사이드바·버핏·번들 조회, HTML 리포트, 기술적 지표 |
| 기본 가정 | `ui/defaults.py` | `compute_defaults`, `default_*_inputs`, 업종·PEGR·DDM·대체 배수 |
| 페이지 | `ui/pages/*.py` | 페이지별 렌더링과 페이지 전용 헬퍼 |
| 계산 | `valuation.py` | Streamlit 미의존 순수 DCF·RIM·EV/EBITDA 계산 |
| 데이터 | `data_sources.py` | Streamlit 미의존 외부 API 수집·파싱·스냅샷 폴백·`StockBundle` |
| 빌드 | `build_exe.ps1`, `StockValuation.spec` | PyInstaller onefile 빌드 |

- `valuation.py`와 `data_sources.py`는 **Streamlit을 import하지 않습니다.**
- `@st.cache_data`는 모두 `main.py`에 있습니다. 페이지/컴포넌트는 `main.py`가 만든 `Loaders` 객체로 캐시 함수를 전달받아 호출합니다(순환 import 방지).
- `ui/formatting.py`는 페이지 모듈을 import하지 않습니다.

### 디렉터리 구성

```text
D:\PythonProject2
├─ main.py                    # page config · 캐시 로더 · 라우팅 (~263줄)
├─ data_sources.py            # 외부 수집·StockBundle·이력/밴드
├─ valuation.py               # DCF·RIM·EV/EBITDA 순수 계산
├─ run_app.py                 # 실행파일용 Streamlit 런처
├─ build_exe.ps1              # PyInstaller onefile 빌드 (ui 포함)
├─ StockValuation.spec        # PyInstaller 빌드 스펙
├─ requirements.txt / requirements-build.txt
├─ .streamlit/config.toml     # Streamlit 서버 기본 설정 (실제 적용 경로)
├─ AGENTS.md                  # 유지보수 작업 규칙·문서 동기화 매핑
├─ PROGRAM_STRUCTURE.md       # 이 구조 문서
├─ ui/
│  ├─ __init__.py
│  ├─ formatting.py           # 통화/단위/숫자 포맷, 색상, 메트릭 카드, 지표 CSS
│  ├─ technical.py            # RSI·OBV·MFI·ATR·크로스·추세선·지지저항·매수구간
│  ├─ report_builder.py       # HTML 리포트 조립, 차트/리포트 세션 캐시
│  ├─ defaults.py             # 기본 가정·업종분류·PEGR·DDM·대체 배수
│  ├─ components.py           # Loaders, 사이드바, 번들 조회, 버핏 지수, 푸터
│  └─ pages/
│     ├─ dashboard.py
│     ├─ technical_analysis.py
│     ├─ company_overview.py
│     ├─ financials.py
│     ├─ valuation.py
│     ├─ valuation_tabs/        # dcf · rim · ev_ebitda · scenario · summary · reports
│     ├─ ai_scenario.py         # 구글/Gemini 추천 조건 붙여넣기 · 시나리오 · 민감도
│     ├─ methodology.py
│     └─ screener.py
├─ data/                      # krx_listing.csv · us_listing.csv (오프라인 폴백)
├─ docs/                      # 사용자 매뉴얼 HTML/PDF, 이미지
├─ dist/                      # StockValuation_verXX.exe 빌드 산출물
└─ build/                     # PyInstaller 중간 산출물
```

---

## 2. 데이터·로더 흐름

```text
① main.py
   - @st.cache_data로 load_listing / load_bundle / load_* 래퍼 정의
   - main()에서 Loaders(listing=..., bundle=..., investor_flow=..., ...) 생성
        │
        ▼
② render_sidebar(loaders)
   - loaders.listing(region)으로 종목 목록 조회
   - 선택 결과 (page, code, market) 반환
        │
        ▼
③ get_bundle(loaders, code, market)
   - loaders.listing(region)으로 행 조회
   - loaders.bundle(...) → ds.build_bundle(...) → StockBundle
        │
        ▼
④ 페이지 렌더러
   - render_dashboard(bundle, loaders)
   - render_chart_analysis(bundle, loaders)
   - render_company_overview(bundle, loaders)
   - render_financials(bundle)
   - render_valuation(bundle)
   - render_screener(loaders)
   - render_methodology()
        │
        ├─ compute_defaults(bundle) → default_*_inputs → valuation.run_*
        ├─ 페이지에서 만든 Plotly Figure를 _show_chart로 세션 캐시에 기록
        └─ 하단 _render_report_ui()가 같은 Figure·데이터를 HTML로 조립
```

### `Loaders` 주입

`main.py`는 페이지/컴포넌트에 캐시 로더를 `Loaders` dataclass로 묶어 전달합니다.

| 필드 | main.py 로더 | 사용처 |
|---|---|---|
| `listing` | `load_listing` | 사이드바, 번들 조회, 버핏 지수 |
| `bundle` | `load_bundle` | `get_bundle` |
| `nominal_gdp` | `load_nominal_gdp` | 버핏 지수 |
| `buffett_history` | `load_buffett_history` | 버핏 지수 차트 |
| `investor_flow` | `load_investor_flow` | 기술적 분석 수급 |
| `company_overview` | `load_company_overview` | 기업 개요 |
| `company_consensus` | `load_company_consensus` | 기업 개요 컨센서스 |
| `screening_data` | `load_screening_data` | 종목 스크리닝(KR) |
| `us_screening_basics` | `load_us_screening_basics` | 종목 스크리닝(US 1단계) |
| `us_screening_details` | `load_us_screening_details` | 종목 스크리닝(US 2단계) |

`Loaders` 정의는 `ui/components.py`에 있습니다.

---

## 3. 파일별 상세

## 3.1 `main.py` (~263줄)

| 구성 | 내용 |
|---|---|
| `st.set_page_config(...)` | 페이지 제목·아이콘·와이드 레이아웃 |
| `apply_metric_css()` | `ui.formatting`의 지표 폰트 CSS 호출 |
| `@st.cache_data` 로더 10개 | `load_listing`(1h), `load_nominal_gdp`(24h), `load_buffett_history`(24h), `load_bundle`(1h), `load_us_screening_basics`(1h), `load_us_screening_details`(24h), `load_screening_data`(1h), `load_investor_flow`(1h), `load_company_overview`(1h), `load_company_consensus`(1h) |
| `main()` | `Loaders` 생성 → `render_sidebar` → 페이지 라우팅 → `_render_footer()` |
| 페이지 라우팅 | 종목 스크리닝·계산기준은 번들 없이 렌더, 나머지는 `get_bundle` 후 해당 렌더러 호출 |

- 스크리닝 캐시 로더가 사용하는 행 계산 헬퍼(`_screen_kr_row`, `_screen_us_basic`, `_screen_us_detail`, `_screen_us_row`)는 `ui/pages/screener.py`에서 import합니다.
- 페이지 렌더러는 `from ui.pages.* import ...`로 가져옵니다.

---

## 3.2 `ui/formatting.py` (~213줄)

통화·단위·숫자 포맷과 색상·카드 UI. 페이지 모듈을 import하지 않습니다.

| 함수 | 역할 |
|---|---|
| `apply_metric_css` | 전역 Streamlit metric 폰트 CSS 주입 |
| `_currency`, `_set_currency`, `_usd` | 세션 통화(KRW/USD) 상태 |
| `unit_label`, `unit_scale`, `price_number_format` | 입력·표시 단위(억원/백만 달러 등) |
| `fmt_eok`, `fmt_won`, `fmt_price`, `fmt_market_cap`, `fmt_pct`, `fmt_multiple` | 표시 숫자 포맷 |
| `_upside_color`, `_recommendation_color`, `_heat_color` | 상승여력·투자의견·밸류에이션 히트 색상 |
| `metric_color_style`, `render_metric_card` | 색상 강조 metric·커스텀 카드 |

---

## 3.3 `ui/technical.py` (~685줄)

기술적 지표 계산과 기술적 분석 페이지 보조 UI.

| 함수 | 역할 |
|---|---|
| `_rsi`, `_obv`, `_mfi`, `_atr` | RSI·OBV·MFI·ATR |
| `_mfi_zone`, `_rsi_zone`, `_band_zone` | 구간별 해석 라벨 |
| `_fmt_shares`, `_net_buy_streak` | 주식 수 표시, 연속 순매수/순매도 일수 |
| `_last_cross`, `_ma_alignment` | 골든/데드크로스, 정배열/역배열 |
| `_pivot_points`, `_cluster_zones`, `_best_trendline`, `_trendline_value` | 변곡점·지지/저항 군집·자동 추세선 |
| `_technical_buy_zone`, `_technical_level_data` | 매수 참고 구간, 기간별 지지/저항·추세선 데이터 |
| `_render_buy_zone` | 매수 참고 구간 카드 렌더링 |

의존: `numpy`, `pandas`, `streamlit`, `data_sources`, `ui.formatting`.

---

## 3.4 `ui/report_builder.py` (~202줄)

HTML 결과 문서 생성과 세션 캐시. **키 문자열은 고정**입니다.

| 함수/키 | 역할 |
|---|---|
| `_chart_cache`, `_report_cache` | `st.session_state`의 `_report_chart_cache`, `_report_data_cache` |
| `_show_chart`, `_cached_chart` | 차트 렌더링 + Figure 캐시 저장/조회 |
| `_report_table`, `_report_metrics`, `_report_sensitivity` | 표·지표 카드·민감도 HTML |
| `_report_chart` | Plotly Figure HTML 변환 (`plotly-graph-div`) |
| `_report_caption`, `_report_note` | 설명 주석·박스 HTML |
| `_report_document` | 문서 조립. 차트가 있으면 `get_plotlyjs()` 1회 내장 |
| `_render_report_ui` | 체크박스(`report_{prefix}_{key}`, 기본 전체 선택) + 다운로드 버튼(`download_{prefix}`) |

의존: `pandas`, `plotly`, `streamlit`, `ui.formatting.fmt_price`.

---

## 3.5 `ui/defaults.py` (~1,104줄)

밸류에이션 기본 입력값과 파생 지표 계산.

| 함수/상수 | 역할 |
|---|---|
| `CURRENT_YEAR` | 현재 연도 기준값 |
| `_latest`, `_latest_any`, `_status_multiple` | 최신 재무값 추출, N/M 사유 포맷 |
| `classify_industry`, `FINANCIAL_KEYWORDS`, `REIT_KEYWORDS`, `BIOTECH_KEYWORDS`, `CYCLICAL_KEYWORDS` | 업종 분류 |
| `SECTOR_EBITDA_BANDS`, `ebitda_cycle_default`, `ebitda_volatility`, `_clip` | 업종별 EBITDA 사이클·변동성 보조 |
| `tangible_equity`, `ddm_reference` | 유형자기자본, 금융주 DDM 참고가 |
| `forward_metrics`, `alternative_multiples`, `ALTERNATIVE_HELP`, `PER_ALT_REASONS`, `PBR_ALT_REASONS`, `EV_ALT_REASONS` | 포워드 지표·대체 배수 |
| `_series`, `_ebitda_series` | 재무 시계열 추출, EBITDA 보완 |
| `_naver_actual`, `_naver_consensus_value` | 네이버 실적·컨센서스 값 |
| `compute_defaults` | DCF·RIM·EV/EBITDA 기본 가정 계산의 중심 |
| `_annual_growth_points`, `compute_pegr` | 성장률 포인트, PEGR |
| `default_dcf_inputs`, `default_rim_inputs`, `default_ev_inputs` | `defaults` → 각 모델 Inputs 변환 |

의존: `numpy`, `pandas`, `valuation`, `ui.formatting.fmt_multiple`.

---

## 3.6 `ui/components.py` (~383줄)

| 구성 | 역할 |
|---|---|
| `Loaders` | `@dataclass(frozen=True)` 캐시 로더 묶음. 페이지에 주입 |
| `_clear_selection` | 종목 선택 상태 초기화 |
| `render_sidebar(loaders)` | 시장 선택·종목 검색·선택·조회, 사이드바 경고·출처 표시 |
| `get_bundle(loaders, code, market)` | 종목 행 조회·피어 목록 구성 후 `loaders.bundle` 호출 |
| `_BUFFETT_GDP_FALLBACK`, `_buffett_region`, `render_buffett_indicator(loaders, region)` | 버핏 지수 계산·폴백·카드·장기 추이 차트 |
| `_render_footer` | 공통 면책·출처 푸터 |

의존: `pandas`, `plotly`, `streamlit`, `data_sources`, `ui.formatting`, `ui.report_builder`.

### 버핏 지수 폴백

- 시가총액: `loaders.listing(region)` 합계 → 실패/0이면 `ds.snapshot_market_cap(region)`.
- GDP: `loaders.nominal_gdp(region)` → 실패 시 `_BUFFETT_GDP_FALLBACK`(US 30.77조 달러, KR 2,663.3조 원, 2025).
- 실패 시 섹션을 숨기지 않고 경고 표시. 스냅샷/GDP 폴백 사용 시 안내 문구 표시.
- 결과는 `_report_cache()["buffett"]`에 저장.

---

## 3.7 `ui/pages/*.py`

| 파일 | 줄 수 | 주요 함수 | 로더 사용 |
|---|---:|---|---|
| `dashboard.py` | ~1,126 | `render_dashboard(bundle, loaders)`, `render_price_chart`, `render_alternative_metrics`, `render_valuation_history`, `render_valuation_bands`, `_valuation_axis_upper`, `_BAND_COLORS` | `loaders` → `render_buffett_indicator` |
| `technical_analysis.py` | ~1,652 | `render_chart_analysis(bundle, loaders)` | `loaders.investor_flow` |
| `company_overview.py` | ~220 | `render_company_overview(bundle, loaders)`, `_clean_company_summary`, `_recommendation_label`, `_open_company_overview` | `loaders.company_overview`, `loaders.company_consensus` |
| `financials.py` | ~314 | `render_financials(bundle)`, `statement_table`, `ratio_table`, `format_ratio_table`, `naver_display`, `yoy`, `_format_period`, `INCOME_ROWS`, `BALANCE_ROWS`, `CASHFLOW_ROWS`, `NAVER_*` | 없음 |
| `valuation.py` | ~111 | `render_valuation(bundle)`, `render_scenario_chart` (탭 렌더러는 `ui/pages/valuation_tabs/`로 분리) | 없음 |
| `ai_scenario.py` | ~455 | `render_ai_scenario(bundle)`, `parse_external_recommendation` | 없음 |
| `methodology.py` | ~1,333 | `render_methodology()` | 없음 |
| `screener.py` | ~574 | `render_screener(loaders)`, `_screen_kr_row`, `_screen_us_basic`, `_screen_us_detail`, `_screen_us_row`, `_screen_latest_actual`, `_eps_cagr`, `_open_screener_selection`, `_reset_screen_filters` | `loaders.us_screening_basics`, `loaders.us_screening_details`, `loaders.screening_data` |

### 페이지별 리포트 저장

| 페이지 | 항목 수 | 주요 내용 |
|---|---:|---|
| 대시보드 | 9 | 핵심 지표, 주가 추이, 버핏 지수, PEGR·업종 배수, 밸류에이션 추이, PER·PBR 밴드, 최근 연간 실적, 연도별 컨센서스, 기본 가정 밸류에이션 |
| 기술적 분석 | 7 | 요약 카드, 매수 참고 구간, 이동평균선, RSI·볼린저, 추세선·지지/저항, 수급·거래량, 현재 지표 요약 |
| 밸류에이션 | 5 | DCF (FCFF), RIM, EV/EBITDA, 시나리오, 종합 비교 |

- 리포트 빌더는 페이지 함수 내부에 중첩되어 있으며 `ui.report_builder._render_report_ui`를 호출합니다.
- 대시보드의 `render_valuation_history`/`render_valuation_bands`는 대시보드 전용이므로 `dashboard.py`에 함께 있습니다.
- `financials.py`의 `naver_display`, `yoy`는 대시보드에서도 import해 사용합니다.

---

## 3.8 `data_sources.py` (~2,538줄)

Streamlit 미의존 데이터 계층.

### 데이터 구조

| 클래스/필드 | 내용 |
|---|---|
| `StockProfile` | `code`, `name`, `market`, `yahoo_symbol`, `price`, `market_cap`, `shares`, `high_52w`, `low_52w`, `currency`, `industry`, `reuters_code` |
| `StockBundle` | 한 종목의 모든 분석 데이터 | 
| `annual` / `quarterly` | Yahoo 상세 연간·분기 재무제표 (Naver 데이터 병합) |
| `naver_annual` / `naver_quarterly` | 네이버 실적 요약 |
| `naver_consensus` / `naver_quarterly_consensus` | 컨센서스 표시 기간 집합 |
| `metrics` | PER·PBR·EPS·BPS·배당·52주가 등 |
| `naver_us_financials` | 미국 종목 Yahoo 누락 보완용 네이버 스냅샷 |
| `prices` | 일별 OHLCV |
| `trailing_eps` | 최근 4개 분기/TTM EPS |
| `consensus` / `consensus_estimates` | 현재 연도·연도별 컨센서스 |
| `industry_per` / `industry_pbr` | 동일 업종 피어 PER/PBR 중앙값 |

### 외부 출처와 주요 함수

| 출처 | 주요 함수 | 용도 |
|---|---|---|
| FinanceDataReader | `get_krx_listing`, `fetch_prices` | KRX 목록, 주가(미국 폴백 포함) |
| Naver Finance | `fetch_naver_metrics`, `fetch_naver_finance`, `fetch_naver_industry_peers`, `fetch_naver_investor_flow`, `fetch_naver_us_*`, `fetch_naver_*_consensus`, `fetch_naver_*_overview` | 지표·실적·피어·수급·미국 보완·개요·컨센서스 |
| FnGuide (Naver 경유) | `fetch_fnguide_consensus`, `fetch_fnguide_bands`, `fetch_naver_kr_overview` | 연도별 컨센서스, PER/PBR 밴드, 한국 기업 개요 |
| Yahoo Finance | `fetch_yahoo_fundamentals`, `fetch_yahoo_quote`, `fetch_yahoo_trailing_eps`, `fetch_yahoo_peer_metrics` | 상세 재무제표, 시세·컨센서스, TTM EPS |
| World Bank | `fetch_nominal_gdp`, `fetch_buffett_history`, `snapshot_market_cap` | 버핏 지수 |
| Wikipedia | `_fetch_sp500_listing` | S&P500 구성종목 |
| 내장 CSV | `_load_snapshot`, `data/krx_listing.csv`, `data/us_listing.csv` | 목록·스냅샷 폴백 |

### 종목 목록·검색

- **한국**: `fdr.StockListing("KRX")` → 실패 시 GitHub 공개 스냅샷을 최대 14일 역탐색 → 내장 `krx_listing.csv`.
- **미국**: S&P500(Wikipedia) + NASDAQ/NYSE(네이버) → 실패 시장 및 누락 필드(`Close`·`Marcap`·`ReutersCode`)를 `us_listing.csv`로 보완. `_to_number_series`로 쉼표·`$` 파싱. `attrs["listing_source"]`에 `live`/`mixed`/`snapshot` 기록.
- `search_stocks`: 종목명·코드 부분일치 최대 50개.
- `snapshot_market_cap`: 실시간 목록 실패 시 버핏 지수용 스냅샷 시가총액 합계.

### `build_bundle` 조립

- **미국**: Yahoo 상세 재무 + 네이버 미국 재무 병합 → quote 병합·누락 보완 → TTM EPS·52주 고저·USD → Yahoo `0y/+1y` 컨센서스 → 피어 PER/PBR.
- **한국**: 네이버 metrics·실적 요약 → Yahoo 상세 재무 병합 → FnGuide 컨센서스 + 부족분 Yahoo 보완 → 네이버 업종 피어 PER/PBR → KRW.
- 참고: `fetch_fnguide_consensus` 자체는 2026E~2028E를 파싱하지만, `compute_defaults`는 당해년도(2026E)를 Naver/Yahoo 값으로 먼저 채우고 2027E~2028E에 FnGuide 값을 반영합니다.

### 밸류에이션 이력·밴드

- `build_valuation_history(bundle, years=5)`: 연간 실적은 회계연도 종료 90일 후, 분기 실적은 45일 후 반영. PER·PBR·P/S 시계열 계산. Yahoo TTM EPS 우선.
- `build_valuation_bands(bundle, metric, years=5)`: 한국은 FnGuide 밴드 우선, 없으면 과거 배수 분위(10·30·70·90%)에 컨센서스 EPS/BPS 적용.

---

## 3.9 `valuation.py` (~644줄)

Streamlit 미의존 순수 계산 모듈. 입력·출력은 호출자가 넘긴 통화 단위를 그대로 사용합니다(KRW/USD).

| 모델 | Inputs | Result | 실행 | 민감도 |
|---|---|---|---|---|
| DCF (FCFF) | `DCFInputs` | `DCFResult` | `run_dcf` | `dcf_sensitivity` |
| RIM | `RIMInputs` | `RIMResult` | `run_rim` | `rim_sensitivity` |
| EV/EBITDA | `EVEBITDAInputs` | `EVEBITDAResult` | `run_ev_ebitda` | `ev_ebitda_sensitivity` |

보조: `implied_ev_ebitda`, `upside`, `_growth_path`.

---

## 3.10 `run_app.py` (~92줄) — 실행파일 런처

1. `sys._MEIPASS`(압축 해제 번들 경로) 확인.
2. 번들 안의 `main.py` 경로를 `sys.path`에 추가.
3. `STREAMLIT_PORT`(기본 8501)부터 최대 20개 포트 탐색.
4. `STREAMLIT_HEADLESS`가 `1/true/yes/on`이면 브라우저 자동 오픈 비활성화.
5. `streamlit.web.cli.main()` 호출 (`--global.developmentMode false`, `--server.port`, `--server.headless`, `--server.fileWatcherType none`, `--browser.gatherUsageStats false`).

| 환경변수 | 기본값 | 의미 |
|---|---|---|
| `STREAMLIT_PORT` | `8501` | 시작 포트 |
| `STREAMLIT_HEADLESS` | `false` | `true`면 브라우저 자동 오픈 안 함 |

---

## 3.11 빌드·설정

### `build_exe.ps1`

- `python -m PyInstaller --onefile --name StockValuation ... run_app.py`
- 데이터로 포함: `main.py`, `data_sources.py`, `valuation.py`, **`ui/` 전체**, `data/krx_listing.csv`, `data/us_listing.csv`
- `streamlit`, `plotly`, `altair`, `FinanceDataReader`는 `--collect-all`, 주요 패키지는 `--copy-metadata`.
- hidden imports: `streamlit.web.cli`, `streamlit.runtime.scriptrunner.magic_funcs`.
- 제외: PyQt5/PyQt6/PySide2/PySide6.
- 결과: `dist\StockValuation.exe` → 배포 시 `StockValuation_verXX.exe`로 이동.
- **`ui/` 패키지는 `--add-data "ui;ui"`로 반드시 포함**해야 합니다(`main.py`는 데이터로 추가되어 PyInstaller 정적 분석 대상이 아니므로 `ui`를 자동 발견하지 못함).

### `StockValuation.spec`

- 최근 빌드에서 생성된 스펙. `datas`에 `('ui', 'ui')`를 포함합니다. `build_exe.ps1` CLI 옵션과 동일한 datas·collect_all·hiddenimports 구성을 기록합니다.

### `.streamlit/config.toml`

- `server.headless = true`, `address = "0.0.0.0"`, `port = 8501`, `fileWatcherType = "none"`, `browser.gatherUsageStats = false`.
- 실행파일은 이 파일을 번들하지 않고 `run_app.py`가 CLI 인자로 동일 설정을 전달합니다.

### 기타 파일

- `requirements.txt`: `streamlit==1.67.0`, `pandas==3.1.1`, `numpy==2.4.6`, `plotly==7.1.0`, `finance-datareader==0.9.202`, `requests==2.34.2`, `beautifulsoup4==4.15.0`
- `requirements-build.txt`: `pyinstaller>=6.10`
- `data/krx_listing.csv` (약 162KB), `data/us_listing.csv` (약 624KB): 오프라인 폴백 스냅샷
- `docs/`: `manual.html`, `StockValuation_사용자매뉴얼.pdf`, 버전별 PDF, `manual_assets/`

---

## 4. 캐시·폴백 정리

### Streamlit 캐시 (`main.py`)

| 로더 | TTL |
|---|---:|
| `load_listing`, `load_bundle`, `load_us_screening_basics`, `load_screening_data`, `load_investor_flow`, `load_company_overview`, `load_company_consensus` | 1시간 |
| `load_nominal_gdp`, `load_buffett_history`, `load_us_screening_details` | 24시간 |

### 네트워크 실패 폴백

1. **KRX 목록**: FDR 현재 스냅샷 → GitHub 공개 스냅샷 날짜 역탐색 → 내장 `krx_listing.csv`
2. **미국 목록**: Wikipedia + Naver → 실패 시장·누락 필드 스냅샷 보완 → 내장 `us_listing.csv`
3. **버핏 지수**: 시가총액 실패 시 `snapshot_market_cap`, GDP 실패 시 내장 2025 값. 둘 다 불가 시 경고 표시(섹션 숨김 없음)
4. **재무·시세**: Yahoo ↔ Naver 월드스톡 교차 보완
5. **컨센서스**: FnGuide(2027E~2028E) + Naver/Yahoo(당해년도) 보완
6. **리포트 캐시**: `_report_chart_cache`, `_report_data_cache`는 각 페이지 렌더 시작 시 `.clear()`

---

## 5. 확장 시 참고

- **새 페이지**: `ui/pages/<name>.py`에 `render_...` 작성 → `main.py`의 `main()` 라우트에 추가(필요 시 `Loaders` 필드/캐시 로더 추가) → `build_exe.ps1`의 `ui` add-data는 디렉터리 전체 포함이므로 추가 작업 불필요.
- **새 데이터 소스·캐시**: `data_sources.py`에 fetch 함수 → `main.py`에 `@st.cache_data` 래퍼 → `ui/components.py`의 `Loaders` 필드 추가 → `main()`에서 주입 → 사용 페이지에서 `loaders.<field>` 호출.
- **새 계산 모델**: `valuation.py`에 Inputs/Result/run/민감도 추가 → `ui/defaults.py`의 `default_*_inputs`·`compute_defaults` → `ui/pages/valuation.py`의 탭·시나리오·종합 비교·리포트 빌더 연결.
- **새 리포트 항목**: 해당 `ui/pages/<page>.py`의 `_render_report_ui` specs에 `{key, label, builder}` 추가. 차트는 `_show_chart`로 캐시된 Figure를 `_report_chart`로 감싸면 됩니다. 항목 수 변경 시 매뉴얼 9.6과 `AGENTS.md` 매핑도 함께 갱신.
- **포맷/색상/카드**: `ui/formatting.py`. **기술적 지표**: `ui/technical.py`. **리포트 공통**: `ui/report_builder.py`.
- **빌드**: `powershell -ExecutionPolicy Bypass -File .\build_exe.ps1` → `dist\StockValuation.exe` → `dist\StockValuation_verXX.exe`로 이동.
