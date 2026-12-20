# AGENTS.md — Stock Valuation 유지보수 컨텍스트 (ver.21)

## 1. 프로젝트 개요 및 불변 원칙
- 대상: 한·미 주식 재무/기술적 분석 및 DCF·RIM·EV/EBITDA 밸류에이션 Streamlit 앱 (`ver20` 빌드 소스, 차기 `ver.21` 작업 기준 / `D:\PythonProject2`).
- 관련 문서: [`PROGRAM_STRUCTURE.md`](PROGRAM_STRUCTURE.md), `docs/manual.html`, `docs/StockValuation_사용자매뉴얼*.pdf`
- **모듈 분리 및 계층 불변 규칙**
  - `valuation.py`: Streamlit import 금지, 순수 계산(`DCFInputs`/`RIMInputs`/`EVEBITDAInputs` 및 `run_*`, `*_sensitivity`)만 유지.
  - `data_sources.py`: Streamlit 의존 금지(`_fnguide_overview_html`, `_fnguide_band_payload` 외 캐시는 `main.py` `@st.cache_data` 담당).
  - `main.py` (~260줄): `st.set_page_config`, `apply_metric_css()` 호출, `@st.cache_data` 래퍼(`load_*`), `main()` 라우팅만 유지. re-export 금지.
  - `ui/formatting.py`: 통화/단위/숫자 포맷·색상·메트릭 카드 CSS. 페이지 모듈 import 금지.
  - `ui/technical.py`: RSI·OBV·MFI·ATR·이동평균 배열·추세선·지지/저항·매수 구간.
  - `ui/report_builder.py`: `_chart_cache`, `_report_cache`, `_show_chart`, `_report_*`, `_render_report_ui` (HTML 리포트 조립).
  - `ui/defaults.py`: `compute_defaults`, `default_*_inputs`, 업종 분류, PEGR, DDM, 대체 배수.
  - `ui/components.py`: `Loaders`, `render_sidebar`, `get_bundle`, `render_buffett_indicator`, `_render_footer`.
  - `ui/pages/*.py`: `dashboard`, `technical_analysis`, `company_overview`, `financials`, `valuation`, `methodology`, `screener` 페이지 렌더러.
  - `run_app.py`: PyInstaller onefile 런처 (`STREAMLIT_PORT`, `STREAMLIT_HEADLESS`).

## 2. 모듈 맵 & 탐색 순서 (토큰 절약)
- **캐시 로더 주입**: 페이지·컴포넌트는 `main.py`를 import하지 않습니다. `ui/components.py`의 `Loaders` dataclass를 통해 `load_listing`, `load_bundle`, `load_investor_flow` 등을 전달받습니다.
1. **계산 로직 변경**: `valuation.py` → `ui/defaults.py`(`compute_defaults`, `default_*_inputs`) → `ui/pages/valuation.py`(탭·시나리오·종합 비교·리포트 빌더).
2. **외부 API·파싱·폴백 변경**: `data_sources.py`(`StockBundle`, `fetch_*`, `build_bundle`, `build_valuation_*`) → `main.py`의 `@st.cache_data` TTL/`Loaders` 필드 → 사용 페이지.
3. **화면·차트·리포트 변경**: `ui/pages/<page>.py`에서 `render_*`/리포트 빌더 검색, 공통은 `ui/formatting.py`, `ui/technical.py`, `ui/report_builder.py`, `ui/components.py` 확인.
4. **배포·빌드 변경**: `build_exe.ps1` ↔ `StockValuation.spec` ↔ `.streamlit/config.toml` 대조 후 `dist\StockValuation.exe` → `StockValuation_verXX.exe` 명명. `build_exe.ps1`의 `--add-data "ui;ui"`와 `StockValuation.spec`의 `('ui', 'ui')`를 반드시 유지.

## 3. 코드 ↔ 매뉴얼 동기화 매핑 (`docs/manual.html`, `docs/StockValuation_사용자매뉴얼*.pdf`)
| 변경 대상 | 함께 점검·갱신할 매뉴얼 섹션 |
|---|---|
| `ui/pages/*.py`, `ui/components.py` 사이드바/페이지/탭 | 화면 구성·메뉴 네비게이션·사용법 |
| `ui/report_builder.py` `_render_report_ui` 항목 수/구성(대시보드 9, 기술적 7, 밸류에이션 5) | 결과 문서(HTML) 저장 및 PDF 인쇄 안내 (9.6) |
| `ui/components.py` `render_buffett_indicator` / `_BUFFETT_GDP_FALLBACK` / `data_sources.snapshot_market_cap` | 버핏 지수 산식·출처·오프라인/실패 안내 (05, 10.1, 12) |
| `data_sources.py` 출처·스냅샷(`data/krx_listing.csv`, `data/us_listing.csv`)·TTL | 데이터 출처·캐시/폴백·지원 시장 설명 (12) |
| `valuation.py`, `ui/defaults.py` 입력/출력/민감도/경고 | 밸류에이션 가정·한계·계산기준 (`methodology.py`, 매뉴얼 09/10) |
| `run_app.py`, `build_exe.ps1`, `.streamlit/config.toml` | 실행파일 실행법·포트/헤드리스 환경변수·빌드 절차 |

## 4. 작업 프로토콜 (버그 수정 / 기능 추가)
1. **범위 고정**: `main.py`와 대상 `ui/` 모듈 전체를 무작정 읽지 말고, `rg`로 심볼/섹션 라인 범위만 발췌해 이동·수정. 기존 호출부만 교체하고 re-export 금지.
2. **세션·리포트 키 고정**: `report_{prefix}_{key}`, `download_{prefix}`, `_report_chart_cache`, `_report_data_cache` 문자열과 리포트 항목 수(대시보드 9, 기술적 7, 밸류에이션 5) 유지.
3. **구현 & 검증**: `python -m py_compile`, `streamlit.testing.v1.AppTest`로 한국/미국 주요 페이지(대시보드·기술적 분석·기업 개요·스크리닝·재무·밸류에이션·계산기준) 예외 확인 → `git diff` 검토.
4. **문서 동기화**: 위 표에 해당하는 매뉴얼 변경 포인트를 요약(PDF 재생성 필요 여부 포함). 새 모듈 경로 변경 시 `PROGRAM_STRUCTURE.md`와 이 파일 갱신.
5. **커밋 분리**: 1커밋=1모듈 원칙(코드/설정 커밋과 `docs/` 매뉴얼·빌드 산출물 커밋 분리).
6. **미러 저장소 동기화**: `D:\PythonProject2`에서 코드·테스트·설정·문서 변경 작업이 끝나면 커밋 미러 저장소(`D:\GitHub\stock_valuation`)로 변경/삭제 내역을 반드시 동기화한다.

## 5. 로컬 작업 메모
- 작업 폴더: `D:\PythonProject2` (git 저장소 아님)
- 커밋 미러 저장소: `D:\GitHub\stock_valuation` (`main.py`, `ui/`, `data_sources.py`, `valuation.py` 등 코드 관리)
- 빌드 스크립트는 `build_exe.ps1`을 사용하며, 빌드 완료 후 `dist\StockValuation.exe`를 `dist\StockValuation_verXX.exe`로 이동한다.
- 매뉴얼 PDF는 `docs\manual.html`을 Edge headless로 인쇄해 생성하고, 최신본을 `docs\StockValuation_사용자매뉴얼.pdf`에도 복사한다.
- 새 UI 모듈 추가 시 별도 `--hidden-import` 없이 `--add-data "ui;ui"` 디렉터리 포함으로 번들된다.
