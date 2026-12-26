"""AI / External Scenario (DCF · RIM · EV/EBITDA) & Sensitivity page renderer."""
from __future__ import annotations

from dataclasses import replace
import json
import os
import re
from typing import Any

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st

import data_sources as ds
import valuation as val
from ..defaults import (
    compute_defaults,
    default_dcf_inputs,
    default_ev_inputs,
    default_rim_inputs,
    industry_label,
)
from ..formatting import (
    _set_currency,
    _usd,
    fmt_market_cap,
    fmt_pct,
    fmt_price,
    price_number_format,
    unit_label,
    unit_scale,
)

_SCENARIO_ORDER = [
    ("conservative", "보수 (Bear)"),
    ("neutral", "중립 (Base)"),
    ("optimistic", "낙관 (Bull)"),
]

_GEMINI_MODELS = ("gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-2.5-pro")
_LS_STORAGE_KEY = "stock_valuation_gemini_api_key"

_LOCAL_STORAGE_JS = """
export default function(component) {
    const { data, setStateValue } = component;
    if (!data || !data.storage_key) return;
    try {
        if (data.action === "write") {
            window.localStorage.setItem(data.storage_key, data.value || "");
            setStateValue("api_key", data.value || "");
        } else if (data.action === "delete") {
            window.localStorage.removeItem(data.storage_key);
            setStateValue("api_key", "");
        } else if (data.action === "read") {
            const saved = window.localStorage.getItem(data.storage_key) || "";
            setStateValue("api_key", saved);
        }
    } catch (e) {
        // Ignore storage access errors in restricted/private browser contexts
    }
}
"""

_LOCAL_STORAGE_BRIDGE = st.components.v2.component(
    "stock_val_local_storage",
    js=_LOCAL_STORAGE_JS,
)

_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "확률(%)": ("확률", "probability", "prob", "비중", "가중치"),
    "매출성장률(%)": ("매출성장률", "연평균매출성장률", "성장률", "cagr", "growth_rate", "revenue_growth"),
    "정상화마진(%)": ("정상화마진", "정상화영업이익률", "영업이익률", "마진", "normalized_margin", "op_margin", "margin"),
    "WACC(%)": ("wacc", "가중평균자본비용", "할인율"),
    "영구성장률(%)": ("영구성장률", "terminal_growth", "g"),
    "자기자본비용 Ke(%)": ("자기자본비용", "ke", "cost_of_equity"),
    "목표 ROE(%)": ("목표roe", "지속roe", "roe", "roe_terminal", "target_roe"),
    "배당성향(%)": ("배당성향", "payout", "payout_ratio"),
    "목표 EV/EBITDA(배)": ("목표ev/ebitda", "ev/ebitda", "목표배수", "멀티플", "ev_multiple", "multiple"),
    "EBITDA 배율": ("ebitda배율", "ebitda수준", "ebitda_multiplier", "ebitda_scale"),
}


def _sync_browser_api_key() -> None:
    """Mount browser localStorage bridge and sync per-device Gemini API key."""
    pending = st.session_state.pop("_gemini_ls_pending", None)
    if pending is not None:
        action, value = pending
    else:
        action, value = "read", ""

    result = _LOCAL_STORAGE_BRIDGE(
        data={"action": action, "storage_key": _LS_STORAGE_KEY, "value": value},
        on_api_key_change=lambda: None,
        key="gemini_ls_bridge",
    )
    browser_key = str(getattr(result, "api_key", "") or "").strip()

    if action == "delete":
        st.session_state["user_gemini_api_key"] = ""
        st.session_state["gemini_api_key_input"] = ""
        return

    if action == "write":
        st.session_state["user_gemini_api_key"] = value
        st.session_state["gemini_api_key_input"] = value
        return

    if "user_gemini_api_key" not in st.session_state:
        init_key = browser_key or os.environ.get("GEMINI_API_KEY", "").strip()
        st.session_state["user_gemini_api_key"] = init_key
        st.session_state.setdefault("gemini_api_key_input", init_key)
    elif browser_key and not st.session_state["user_gemini_api_key"]:
        st.session_state["user_gemini_api_key"] = browser_key
        st.session_state["gemini_api_key_input"] = browser_key
    else:
        st.session_state.setdefault("gemini_api_key_input", st.session_state["user_gemini_api_key"])


def call_gemini_generate_with_meta(
    api_key: str,
    prompt: str,
    model: str = "gemini-3.5-flash-lite",
    use_search: bool = False,
    timeout: int = 60,
) -> tuple[str, dict[str, Any]]:
    """Call Google Gemini REST API and return (text, search_metadata)."""
    key = api_key.strip()
    if not key:
        raise ValueError("Gemini API 키가 비어 있습니다.")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def _post(with_search: bool) -> requests.Response:
        body: dict[str, Any] = {"contents": [{"parts": [{"text": prompt}]}]}
        if with_search:
            body["tools"] = [{"google_search": {}}]
        return requests.post(url, params={"key": key}, json=body, timeout=timeout)

    fallback_reason = ""
    search_used = use_search
    resp = _post(use_search)
    if resp.status_code != 200 and use_search:
        try:
            fallback_reason = str(resp.json().get("error", {}).get("message", resp.text))
        except Exception:
            fallback_reason = resp.text
        search_used = False
        resp = _post(False)

    if resp.status_code != 200:
        try:
            err_msg = resp.json().get("error", {}).get("message", resp.text)
        except Exception:
            err_msg = resp.text
        raise RuntimeError(f"Gemini API 오류 ({resp.status_code}): {err_msg}")
    payload = resp.json()
    candidates = payload.get("candidates") or []
    if not candidates:
        raise RuntimeError("Gemini API 응답에 결과가 없습니다.")
    parts = candidates[0].get("content", {}).get("parts") or []
    text = "\n".join(str(p.get("text", "")) for p in parts if p.get("text"))
    if not text.strip():
        raise RuntimeError("Gemini API가 빈 응답을 반환했습니다.")

    grounding = candidates[0].get("groundingMetadata") or {}
    queries = [str(q) for q in (grounding.get("webSearchQueries") or []) if q]
    sources = []
    for chunk in grounding.get("groundingChunks") or []:
        web = chunk.get("web") or {}
        if web.get("uri"):
            sources.append({"title": str(web.get("title") or web["uri"]), "uri": str(web["uri"])})

    meta = {
        "search_requested": use_search,
        "search_used": search_used and bool(queries or sources or grounding),
        "fallback_reason": fallback_reason,
        "queries": queries,
        "sources": sources[:6],
    }
    return text.strip(), meta


def call_gemini_generate(
    api_key: str,
    prompt: str,
    model: str = "gemini-3.5-flash-lite",
    use_search: bool = False,
    timeout: int = 60,
) -> str:
    """Call Google Gemini REST API directly with the user's own API key."""
    text, _ = call_gemini_generate_with_meta(
        api_key, prompt, model=model, use_search=use_search, timeout=timeout
    )
    return text


def _default_scenario_frame(
    dcf_base: val.DCFInputs,
    rim_base: val.RIMInputs | None,
    ev_base: val.EVEBITDAInputs | None,
) -> pd.DataFrame:
    """Build default conservative / neutral / optimistic scenario table."""
    base_mult = float(ev_base.multiple) if ev_base is not None else 10.0
    base_wacc = float(dcf_base.wacc) * 100.0
    base_tg = float(dcf_base.terminal_growth) * 100.0
    base_growth = float(dcf_base.growth_start) * 100.0
    raw_margin = (
        dcf_base.normalized_margin
        if dcf_base.normalized_margin is not None
        else dcf_base.ebit_margin
    )
    base_margin = float(raw_margin) * 100.0
    base_ke = float(rim_base.cost_of_equity) * 100.0 if rim_base is not None else base_wacc + 1.0
    base_roe = float(rim_base.roe_terminal) * 100.0 if rim_base is not None else 12.0
    base_payout = float(rim_base.payout_ratio) * 100.0 if rim_base is not None else 30.0

    rows = [
        {
            "구분": "보수 (Bear)",
            "확률(%)": 25.0,
            "매출성장률(%)": round(base_growth - 4.0, 2),
            "정상화마진(%)": round(max(1.0, base_margin - 2.5), 2),
            "WACC(%)": round(min(25.0, base_wacc + 1.0), 2),
            "영구성장률(%)": round(max(0.0, base_tg - 0.5), 2),
            "자기자본비용 Ke(%)": round(min(25.0, base_ke + 1.0), 2),
            "목표 ROE(%)": round(max(1.0, base_roe - 2.5), 2),
            "배당성향(%)": round(base_payout, 2),
            "목표 EV/EBITDA(배)": round(max(2.0, base_mult * 0.85), 2),
            "EBITDA 배율": 0.85,
        },
        {
            "구분": "중립 (Base)",
            "확률(%)": 50.0,
            "매출성장률(%)": round(base_growth, 2),
            "정상화마진(%)": round(base_margin, 2),
            "WACC(%)": round(base_wacc, 2),
            "영구성장률(%)": round(base_tg, 2),
            "자기자본비용 Ke(%)": round(base_ke, 2),
            "목표 ROE(%)": round(base_roe, 2),
            "배당성향(%)": round(base_payout, 2),
            "목표 EV/EBITDA(배)": round(base_mult, 2),
            "EBITDA 배율": 1.00,
        },
        {
            "구분": "낙관 (Bull)",
            "확률(%)": 25.0,
            "매출성장률(%)": round(base_growth + 4.0, 2),
            "정상화마진(%)": round(base_margin + 2.5, 2),
            "WACC(%)": round(max(3.0, base_wacc - 1.0), 2),
            "영구성장률(%)": round(min(6.0, base_tg + 0.5), 2),
            "자기자본비용 Ke(%)": round(max(3.0, base_ke - 1.0), 2),
            "목표 ROE(%)": round(base_roe + 2.5, 2),
            "배당성향(%)": round(base_payout, 2),
            "목표 EV/EBITDA(배)": round(base_mult * 1.15, 2),
            "EBITDA 배율": 1.15,
        },
    ]
    return pd.DataFrame(rows)


def _build_primary_query(profile: ds.StockProfile) -> str:
    """Build the primary Google/Gemini query without anchoring financials."""
    return f"{profile.name} ({profile.code}) DCF / RIM / 멀티플(EV/EBITDA) 민감도 시나리오(보수·중립·낙관) 계산"


def _build_secondary_table_prompt(
    profile: ds.StockProfile,
    primary_context: str = "",
) -> str:
    """Build the secondary prompt requesting a filled Markdown table of assumptions."""
    sector = industry_label(profile.industry)
    industry = profile.industry.strip() if profile.industry else "미상"
    ctx_block = f"\n[1차 분석 내용]\n{primary_context[:4000]}\n\n" if primary_context.strip() else "\n"

    return (
        f"위 {profile.name} ({profile.code}, 시장: {profile.market}, 업종: {industry}/{sector}, "
        f"현재가: {fmt_price(profile.price)}, 시가총액: {fmt_market_cap(profile.market_cap)}) 분석을 바탕으로, "
        f"업종 특성과 리스크를 반영한 **추천 가정값**(WACC, 영구성장률, 자기자본비용 Ke, 목표 ROE, "
        f"목표 EV/EBITDA 배수 등)으로 아래 마크다운 표의 빈칸을 채워줘. "
        f"범위가 아닌 단일 숫자로 채워주고, 표 외 설명은 최소화해줘."
        f"{ctx_block}"
        f"| 항목 | 보수 (Bear) | 중립 (Base) | 낙관 (Bull) |\n"
        f"|---|---|---|---|\n"
        f"| 확률 (%) | 25 | 50 | 25 |\n"
        f"| 연평균 매출성장률 (%) | | | |\n"
        f"| 정상화 영업이익률 (%) | | | |\n"
        f"| WACC (%) | | | |\n"
        f"| 영구성장률 (%) | | | |\n"
        f"| 자기자본비용 Ke (%) | | | |\n"
        f"| 목표 ROE (%) | | | |\n"
        f"| 배당성향 (%) | | | |\n"
        f"| 목표 EV/EBITDA 배수 (배) | | | |\n"
        f"| EBITDA 배율 (기준=1.0) | 0.85 | 1.00 | 1.15 |"
    )


def _norm_key(text: str) -> str:
    return re.sub(r"[\s_\-()%\[\]배]+", "", text.lower())


def _match_field_name(raw_label: str) -> str | None:
    norm = _norm_key(raw_label)
    if not norm:
        return None
    for col_name, aliases in _FIELD_ALIASES.items():
        if norm == _norm_key(col_name) or any(norm == _norm_key(a) for a in aliases):
            return col_name
    best_col: str | None = None
    best_len = 0
    for col_name, aliases in _FIELD_ALIASES.items():
        for alias in aliases:
            a_norm = _norm_key(alias)
            if a_norm and (a_norm in norm or norm in a_norm) and len(a_norm) > best_len:
                best_col = col_name
                best_len = len(a_norm)
    return best_col


def _match_scenario_index(raw_label: str) -> int | None:
    low = raw_label.lower()
    if any(k in low for k in ("보수", "bear", "conservative", "하단")):
        return 0
    if any(k in low for k in ("중립", "base", "neutral", "기본", "기준")):
        return 1
    if any(k in low for k in ("낙관", "bull", "optimistic", "상단")):
        return 2
    return None


def _parse_cell_number(raw: str, fallback: float) -> float:
    """Parse a number or range (e.g. '8.5~9.5%', '12.0배') from a table cell."""
    cleaned = str(raw).replace(",", "").strip()
    if not cleaned or cleaned in ("-", "N/A", "na", "없음"):
        return fallback
    range_m = re.search(r"([\-+]?\d+(?:\.\d+)?)\s*[~\-–]\s*([\-+]?\d+(?:\.\d+)?)", cleaned)
    if range_m:
        low_v, high_v = float(range_m.group(1)), float(range_m.group(2))
        return round((low_v + high_v) / 2.0, 2)
    num_m = re.search(r"([\-+]?\d+(?:\.\d+)?)", cleaned)
    if num_m:
        return round(float(num_m.group(1)), 2)
    return fallback


def _parse_markdown_table(text: str, base_frame: pd.DataFrame) -> tuple[pd.DataFrame, list[str]] | None:
    """Parse either row-oriented (항목 | 보수 | 중립 | 낙관) or column-oriented Markdown tables."""
    lines = [ln.strip() for ln in text.splitlines() if "|" in ln]
    if len(lines) < 3:
        return None

    rows: list[list[str]] = []
    for ln in lines:
        cells = [c.strip() for c in ln.strip("|").split("|")]
        if all(re.fullmatch(r":?-+:?", c.replace(" ", "")) or c == "" for c in cells):
            continue
        rows.append(cells)

    if len(rows) < 2:
        return None

    header = rows[0]
    frame = base_frame.copy()
    matched_count = 0

    # Case A: Columns are scenarios (항목 | 보수 | 중립 | 낙관)
    scen_col_map: dict[int, int] = {}
    for col_idx, h in enumerate(header):
        s_idx = _match_scenario_index(h)
        if s_idx is not None:
            scen_col_map[col_idx] = s_idx

    if len(scen_col_map) >= 2:
        for r in rows[1:]:
            if not r:
                continue
            field_name = _match_field_name(r[0])
            if field_name is None:
                continue
            for col_idx, s_idx in scen_col_map.items():
                if col_idx < len(r):
                    cur_val = float(frame.loc[s_idx, field_name])
                    frame.loc[s_idx, field_name] = _parse_cell_number(r[col_idx], cur_val)
                    matched_count += 1
        if matched_count > 0:
            return frame, []

    # Case B: Rows are scenarios (구분 | 확률 | WACC | ...)
    field_col_map: dict[int, str] = {}
    for col_idx, h in enumerate(header):
        fname = _match_field_name(h)
        if fname is not None:
            field_col_map[col_idx] = fname

    if field_col_map:
        for r in rows[1:]:
            if not r:
                continue
            s_idx = _match_scenario_index(r[0])
            if s_idx is None:
                continue
            for col_idx, fname in field_col_map.items():
                if col_idx < len(r):
                    cur_val = float(frame.loc[s_idx, fname])
                    frame.loc[s_idx, fname] = _parse_cell_number(r[col_idx], cur_val)
                    matched_count += 1
        if matched_count > 0:
            return frame, []

    return None


def _extract_json_block(text: str) -> dict[str, Any] | None:
    """Extract and parse JSON from a fenced block or raw JSON text."""
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    candidates = [fenced.group(1)] if fenced else []
    brace_match = re.search(r"(\{.*\})", text, flags=re.DOTALL)
    if brace_match:
        candidates.append(brace_match.group(1))
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue
    return None


def parse_external_recommendation(
    raw_text: str,
    base_frame: pd.DataFrame,
) -> tuple[pd.DataFrame, str, list[str]]:
    """Parse pasted Markdown table or JSON into scenario table + rationale."""
    text = raw_text.strip()
    if not text:
        raise ValueError("붙여넣은 내용이 비어 있습니다.")

    md_parsed = _parse_markdown_table(text, base_frame)
    if md_parsed is not None:
        frame, warnings = md_parsed
        return frame, "", warnings

    data = _extract_json_block(text)
    if data is not None:
        rationale = str(data.get("rationale", "") or "").strip()
        scenarios = data.get("scenarios")
        if not isinstance(scenarios, dict):
            scenarios = {"neutral": data.get("base", data)}
        frame = base_frame.copy()
        aliases = {
            "conservative": ("conservative", "bear", "보수"),
            "neutral": ("neutral", "base", "중립"),
            "optimistic": ("optimistic", "bull", "낙관"),
        }
        key_map = {
            "확률(%)": ("probability",),
            "매출성장률(%)": ("growth_rate", "growth"),
            "정상화마진(%)": ("normalized_margin", "margin"),
            "WACC(%)": ("wacc",),
            "영구성장률(%)": ("terminal_growth", "g"),
            "자기자본비용 Ke(%)": ("ke", "cost_of_equity"),
            "목표 ROE(%)": ("roe_terminal", "target_roe", "roe"),
            "배당성향(%)": ("payout_ratio", "payout"),
            "목표 EV/EBITDA(배)": ("ev_multiple", "multiple"),
            "EBITDA 배율": ("ebitda_multiplier", "ebitda_scale"),
        }
        for row_idx, (canon_key, _) in enumerate(_SCENARIO_ORDER):
            entry = next(
                (scenarios[a] for a in aliases[canon_key] if isinstance(scenarios.get(a), dict)),
                None,
            )
            if entry is None:
                continue
            for col_name, json_keys in key_map.items():
                raw_v = next((entry[k] for k in json_keys if k in entry and entry[k] is not None), None)
                if raw_v is not None:
                    cur = float(frame.loc[row_idx, col_name])
                    val_f = _parse_cell_number(str(raw_v), cur)
                    if "%" in col_name and 0 < abs(val_f) < 1.0 and abs(cur) >= 1.0:
                        val_f = round(val_f * 100.0, 2)
                    frame.loc[row_idx, col_name] = val_f
        return frame, rationale, []

    raise ValueError("마크다운 표(| 항목 | 보수 | 중립 | 낙관 |) 또는 JSON 형식을 인식하지 못했습니다.")


def _render_scenario_bar_chart(
    rows: list[dict[str, Any]],
    current_price: float,
    key: str,
) -> None:
    """Render grouped horizontal bar chart comparing DCF, RIM, and EV/EBITDA."""
    labels = [r["label"] for r in rows]
    fig = go.Figure()
    series_specs = [
        ("DCF", "dcf_price", "#3b82f6"),
        ("RIM", "rim_price", "#8b5cf6"),
        ("EV/EBITDA", "ev_price", "#10b981"),
    ]
    for name, field, color in series_specs:
        vals = [r[field] for r in rows]
        fig.add_trace(
            go.Bar(
                name=name,
                y=labels,
                x=vals,
                orientation="h",
                marker_color=color,
                text=[fmt_price(v) if pd.notna(v) else "-" for v in vals],
                textposition="outside",
            )
        )
    if pd.notna(current_price) and current_price > 0:
        fig.add_vline(
            x=current_price,
            line_dash="dash",
            line_color="#111827",
            annotation_text="현재가",
            annotation_position="top",
        )
    fig.update_layout(
        barmode="group",
        height=380,
        margin=dict(l=10, r=50, t=35, b=10),
        xaxis_title=f"적정주가 ({'달러' if _usd() else '원'})",
        yaxis=dict(categoryorder="array", categoryarray=list(reversed(labels))),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
    )
    st.plotly_chart(fig, width="stretch", key=key)


def render_ai_scenario(bundle: ds.StockBundle) -> None:
    """Render the Gemini API auto-run + manual fallback DCF/RIM/EV/EBITDA scenario page."""
    profile = bundle.profile
    _set_currency(profile.currency)
    defaults = compute_defaults(bundle)
    code = profile.code

    st.title("🤖 AI 시나리오 & 민감도 분석")
    sector_text = industry_label(profile.industry)
    industry_text = profile.industry.strip() if profile.industry else "업종 정보 없음"
    st.caption(
        f"{profile.name} ({code}) · 현재가 {fmt_price(profile.price)} · "
        f"업종: {industry_text} ({sector_text})"
    )

    if defaults["shares"] is None or pd.isna(defaults["shares"]) or defaults["shares"] <= 0:
        st.error("발행주식수를 확인할 수 없어 밸류에이션을 계산할 수 없습니다.")
        return

    dcf_base = default_dcf_inputs(defaults, consensus_mode=True)
    rim_base = (
        default_rim_inputs(defaults, consensus_mode=True)
        if pd.notna(defaults.get("rim_book_value")) and defaults["rim_book_value"] > 0
        else None
    )
    ev_base = default_ev_inputs(defaults) if pd.notna(defaults.get("ebitda_ltm")) else None
    default_frame = _default_scenario_frame(dcf_base, rim_base, ev_base)

    table_key = f"ai_scenario_table_{code}"
    editor_key = f"ai_scenario_editor_{code}"
    notice_key = f"ai_scenario_notice_{code}"
    primary_paste_key = f"ai_primary_paste_{code}"
    primary_saved_key = f"ai_primary_saved_{code}"
    primary_meta_key = f"ai_primary_meta_{code}"
    secondary_paste_key = f"ai_secondary_paste_{code}"

    _sync_browser_api_key()

    # Auto mode: per-user Gemini API key + one-click execution
    with st.container(border=True):
        st.markdown("**1단계: 개인 Gemini API 키 입력 및 원클릭 자동 분석**")
        st.caption(
            "각 사용자의 개인 Gemini API 키를 사용합니다(서버 저장 없음 · 공용 키 미사용). "
            "저장을 누르면 **현재 접속한 PC·모바일 브라우저(`localStorage`)에만** 안전하게 보관됩니다."
        )
        k_col1, k_col2, k_col3, k_col4 = st.columns([3, 1.3, 1.2, 1.1], vertical_alignment="bottom")
        api_key_input = k_col1.text_input(
            "개인 Gemini API 키",
            type="password",
            placeholder="AIza... (Google AI Studio에서 개인 키 발급)",
            key="gemini_api_key_input",
        )
        st.session_state["user_gemini_api_key"] = api_key_input.strip()
        model_choice = k_col2.selectbox("모델", _GEMINI_MODELS, index=0, key="gemini_model_select")
        use_search = st.checkbox(
            "🌐 구글 실시간 검색(Google Search) 반영 — 최신 시세·리포트 검색 후 분석",
            value=True,
            key="gemini_use_search",
        )
        if k_col3.button("이 브라우저에 저장", width="stretch", key="save_gemini_key"):
            if api_key_input.strip():
                st.session_state["_gemini_ls_pending"] = ("write", api_key_input.strip())
                st.session_state[notice_key] = ("success", "현재 브라우저(PC/모바일)에 개인 API 키를 저장했습니다.", [])
                st.rerun()
            else:
                st.warning("저장할 API 키를 먼저 입력하세요.")
        if k_col4.button("저장된 키 삭제", width="stretch", key="del_gemini_key"):
            st.session_state["_gemini_ls_pending"] = ("delete", "")
            st.session_state[notice_key] = ("info", "현재 브라우저에 저장된 API 키를 삭제했습니다.", [])
            st.rerun()

        with st.expander("🔑 Gemini API 키 무료 발급 방법 (1분 안내)", expanded=False):
            st.markdown(
                """
1. **Google AI Studio 접속**: [https://aistudio.google.com/apikey](https://aistudio.google.com/apikey) 에 접속해 구글 계정으로 로그인합니다.
2. **API 키 생성**: 오른쪽 상단 또는 중앙의 **`Create API key`** (또는 **`API 키 만들기`**) 버튼을 누릅니다.
3. **프로젝트 선택 후 발급**: 기본 프로젝트를 선택(또는 새로 만들기)한 뒤 **`Create API key in existing project`** 를 누르면 `AIza...`로 시작하는 키가 생성됩니다.
4. **복사 및 입력**: 생성된 키를 복사해 위 **`개인 Gemini API 키`** 칸에 붙여넣고, 계속 쓰려면 **`이 브라우저에 저장`** 을 누르세요.

> 💡 **참고**: Google AI Studio의 무료 등급(`gemini-3.5-flash-lite`)만으로도 개인 분석 용도로 충분히 사용할 수 있으며, 입력한 키는 서버에 남지 않고 **현재 사용 중인 PC/모바일 브라우저에만** 저장됩니다.
"""
            )

        run_col, reset_col = st.columns([2, 1])
        if run_col.button(
            "✨ AI 자동 분석 및 적용 (1차 결과 + 2차 표 자동 파싱)",
            type="primary",
            width="stretch",
            key=f"auto_run_ai_{code}",
        ):
            if not api_key_input.strip():
                st.error("개인 Gemini API 키를 먼저 입력하거나 아래 수동 붙여넣기를 이용하세요.")
            else:
                try:
                    with st.spinner("1차 DCF·RIM·멀티플(EV/EBITDA) 분석을 생성하는 중..."):
                        q1 = _build_primary_query(profile)
                        primary_resp, search_meta = call_gemini_generate_with_meta(
                            api_key_input, q1, model=model_choice, use_search=use_search
                        )
                        st.session_state[primary_saved_key] = primary_resp
                        st.session_state[primary_meta_key] = search_meta
                    with st.spinner("2차 추천 가정값 표를 추출·적용하는 중..."):
                        q2 = _build_secondary_table_prompt(profile, primary_resp)
                        table_resp, _ = call_gemini_generate_with_meta(
                            api_key_input, q2, model=model_choice, use_search=False
                        )
                        parsed_df, _, parse_warnings = parse_external_recommendation(
                            table_resp, default_frame
                        )
                        st.session_state[table_key] = parsed_df
                        st.session_state.pop(editor_key, None)
                        st.session_state[notice_key] = (
                            "success",
                            f"{model_choice} 응답으로 1차 분석 표시 및 2차 가정값 표 적용을 완료했습니다.",
                            parse_warnings,
                        )
                    st.rerun()
                except Exception as exc:
                    st.error(f"자동 실행 실패: {exc}")

        if reset_col.button("앱 기본값으로 초기화", width="stretch", key=f"reset_ai_{code}"):
            st.session_state[table_key] = default_frame.copy()
            st.session_state.pop(editor_key, None)
            st.session_state[notice_key] = ("info", "앱 기본 시나리오 값으로 초기화했습니다.", [])
            st.rerun()

    # Display 1st-step analysis result verbatim
    saved_primary = st.session_state.get(primary_saved_key, "")
    if saved_primary:
        with st.expander("1차 검색/AI 분석 결과 (원문 디스플레이)", expanded=True):
            meta = st.session_state.get(primary_meta_key) or {}
            if meta.get("search_used"):
                q_list = ", ".join(meta.get("queries") or [])
                st.success(f"🌐 구글 실시간 검색 반영됨{f' (검색어: {q_list})' if q_list else ''}")
                if meta.get("sources"):
                    links = " · ".join(f"[{s['title']}]({s['uri']})" for s in meta["sources"])
                    st.caption(f"참고 출처: {links}")
            elif meta.get("fallback_reason"):
                st.warning(f"구글 실시간 검색이 지원되지 않아 일반 모드로 실행됨: {meta['fallback_reason']}")
            st.markdown(saved_primary)

    # Manual fallback (collapsed by default)
    with st.expander("수동 모드 (API 키 없이 구글/Gemini 웹 결과 직접 복사·붙여넣기)", expanded=False):
        st.caption(
            "API 키가 없을 때는 아래 1차 질문과 2차 표 프롬프트를 복사해 구글/Gemini 웹에 입력한 뒤 결과를 붙여넣으세요."
        )
        col_q, col_a = st.columns([1, 1], gap="medium")
        with col_q:
            st.markdown("**1차 검색어 / 질문**")
            st.code(_build_primary_query(profile), language="text")
        with col_a:
            st.markdown("**1차 결과 붙여넣기**")
            primary_raw = st.text_area(
                "1차 검색 결과",
                height=140,
                placeholder="구글/Gemini 웹 답변 전체를 붙여넣으세요...",
                key=primary_paste_key,
                label_visibility="collapsed",
            )
            c_show, c_clear = st.columns(2)
            if c_show.button("1차 결과 표시", width="stretch", key=f"show_primary_{code}"):
                st.session_state[primary_saved_key] = primary_raw.strip()
                st.rerun()
            if c_clear.button("1차 결과 지우기", width="stretch", key=f"clear_primary_{code}"):
                st.session_state.pop(primary_saved_key, None)
                st.rerun()

        st.divider()
        col_p2, col_i2 = st.columns([1, 1], gap="medium")
        with col_p2:
            st.markdown("**2차 표 요청 프롬프트**")
            st.code(_build_secondary_table_prompt(profile), language="markdown")
        with col_i2:
            st.markdown("**채워진 가정값 표 붙여넣기**")
            raw_table_paste = st.text_area(
                "2차 가정값 표",
                height=200,
                placeholder="AI가 채워준 마크다운 표(| 항목 | 보수 | 중립 | 낙관 |)를 붙여넣으세요...",
                key=secondary_paste_key,
                label_visibility="collapsed",
            )
            if st.button("표 파싱 및 적용", type="primary", width="stretch", key=f"apply_ai_{code}"):
                try:
                    parsed_df, _, parse_warnings = parse_external_recommendation(
                        raw_table_paste, default_frame
                    )
                    st.session_state[table_key] = parsed_df
                    st.session_state.pop(editor_key, None)
                    st.session_state[notice_key] = (
                        "success",
                        "표에서 추천 가정값을 추출해 아래 시나리오 조건에 적용했습니다.",
                        parse_warnings,
                    )
                    st.rerun()
                except ValueError as exc:
                    st.error(f"파싱 실패: {exc}")

    notice = st.session_state.pop(notice_key, None)
    if notice:
        kind, msg, warn_list = notice
        if kind == "success":
            st.success(msg)
        else:
            st.info(msg)
        for w in warn_list:
            st.warning(w)

    # Step 2: Editable scenario parameters
    st.subheader("2단계: 보수 · 중립 · 낙관 시나리오 가정 (직접 수정 가능)")
    active_frame = st.session_state.get(table_key)
    if not isinstance(active_frame, pd.DataFrame) or active_frame.empty:
        active_frame = default_frame.copy()
        st.session_state[table_key] = active_frame

    edited_df = st.data_editor(
        active_frame,
        hide_index=True,
        width="stretch",
        num_rows="fixed",
        key=editor_key,
        column_config={
            "구분": st.column_config.TextColumn("구분", disabled=True),
            "확률(%)": st.column_config.NumberColumn("확률(%)", min_value=0.0, max_value=100.0, step=5.0, format="%.0f"),
            "매출성장률(%)": st.column_config.NumberColumn("매출성장률(%)", min_value=-50.0, max_value=100.0, step=0.5, format="%.2f"),
            "정상화마진(%)": st.column_config.NumberColumn("정상화마진(%)", min_value=0.5, max_value=80.0, step=0.5, format="%.2f"),
            "WACC(%)": st.column_config.NumberColumn("WACC(%)", min_value=2.0, max_value=30.0, step=0.25, format="%.2f"),
            "영구성장률(%)": st.column_config.NumberColumn("영구성장률(%)", min_value=-2.0, max_value=10.0, step=0.25, format="%.2f"),
            "자기자본비용 Ke(%)": st.column_config.NumberColumn("자기자본비용 Ke(%)", min_value=2.0, max_value=30.0, step=0.25, format="%.2f"),
            "목표 ROE(%)": st.column_config.NumberColumn("목표 ROE(%)", min_value=0.5, max_value=80.0, step=0.5, format="%.2f"),
            "배당성향(%)": st.column_config.NumberColumn("배당성향(%)", min_value=0.0, max_value=100.0, step=5.0, format="%.1f"),
            "목표 EV/EBITDA(배)": st.column_config.NumberColumn("목표 EV/EBITDA(배)", min_value=1.0, max_value=60.0, step=0.5, format="%.2f"),
            "EBITDA 배율": st.column_config.NumberColumn("EBITDA 배율", min_value=0.2, max_value=3.0, step=0.05, format="%.2f"),
        },
    )

    # Step 3: Calculate DCF, RIM, and EV/EBITDA scenarios
    scenario_rows: list[dict[str, Any]] = []
    neutral_dcf_inputs: val.DCFInputs | None = None
    neutral_rim_inputs: val.RIMInputs | None = None
    neutral_ev_inputs: val.EVEBITDAInputs | None = None

    for idx, row in edited_df.iterrows():
        label = str(row["구분"])
        prob = float(row["확률(%)"])
        growth = float(row["매출성장률(%)"]) / 100.0
        margin = float(row["정상화마진(%)"]) / 100.0
        wacc = float(row["WACC(%)"]) / 100.0
        tg = float(row["영구성장률(%)"]) / 100.0
        ke = float(row["자기자본비용 Ke(%)"]) / 100.0
        roe = float(row["목표 ROE(%)"]) / 100.0
        payout = float(row["배당성향(%)"]) / 100.0
        mult = float(row["목표 EV/EBITDA(배)"])
        ebitda_scale = float(row["EBITDA 배율"])

        dcf_res: val.DCFResult | None = None
        dcf_err: str | None = None
        try:
            s_dcf = replace(
                dcf_base,
                growth_start=growth,
                normalized_margin=margin,
                wacc=wacc,
                terminal_growth=tg,
            )
            dcf_res = val.run_dcf(s_dcf)
            if idx == 1:
                neutral_dcf_inputs = s_dcf
        except ValueError as exc:
            dcf_err = str(exc)

        rim_res: val.RIMResult | None = None
        rim_err: str | None = None
        if rim_base is not None:
            try:
                s_rim = replace(
                    rim_base,
                    roe_start=roe,
                    roe_terminal=roe,
                    payout_ratio=payout,
                    cost_of_equity=ke,
                    terminal_growth=tg,
                    consensus_net_incomes=None,
                    consensus_payout_ratios=None,
                )
                rim_res = val.run_rim(s_rim)
                if idx == 1:
                    neutral_rim_inputs = s_rim
            except ValueError as exc:
                rim_err = str(exc)

        ev_res: val.EVEBITDAResult | None = None
        if ev_base is not None and ev_base.ebitda > 0:
            try:
                s_ev = replace(
                    ev_base,
                    ebitda=ev_base.ebitda * ebitda_scale,
                    multiple=mult,
                )
                ev_res = val.run_ev_ebitda(s_ev)
                if idx == 1:
                    neutral_ev_inputs = s_ev
            except ValueError:
                ev_res = None

        dcf_price = dcf_res.value_per_share if dcf_res is not None else float("nan")
        rim_price = rim_res.value_per_share if rim_res is not None else float("nan")
        ev_price = ev_res.value_per_share if ev_res is not None else float("nan")
        valid_prices = [p for p in (dcf_price, rim_price, ev_price) if pd.notna(p)]
        avg_price = sum(valid_prices) / len(valid_prices) if valid_prices else float("nan")

        scenario_rows.append(
            {
                "label": label,
                "prob": prob,
                "dcf_price": dcf_price,
                "rim_price": rim_price,
                "ev_price": ev_price,
                "avg_price": avg_price,
                "terminal_share": dcf_res.terminal_share if dcf_res is not None else float("nan"),
                "dcf_err": dcf_err,
                "rim_err": rim_err,
            }
        )

    prob_sum = sum(max(0.0, r["prob"]) for r in scenario_rows)
    weights = [
        (max(0.0, r["prob"]) / prob_sum) if prob_sum > 0 else (1.0 / len(scenario_rows))
        for r in scenario_rows
    ]
    weighted_avg = sum(
        w * r["avg_price"] for w, r in zip(weights, scenario_rows) if pd.notna(r["avg_price"])
    )
    valid_w = sum(w for w, r in zip(weights, scenario_rows) if pd.notna(r["avg_price"]))
    weighted_price = weighted_avg / valid_w if valid_w > 0 else float("nan")

    st.divider()
    st.subheader("3단계: DCF · RIM · EV/EBITDA 시나리오 결과")
    metric_cols = st.columns(4)
    for col, r in zip(metric_cols[:3], scenario_rows):
        p = r["avg_price"]
        col.metric(
            f"{r['label']} 3모델 평균",
            fmt_price(p) if pd.notna(p) else "-",
            delta=fmt_pct(val.upside(p, profile.price), signed=True) if pd.notna(p) else None,
            border=True,
        )
    metric_cols[3].metric(
        "확률가중 평균",
        fmt_price(weighted_price) if pd.notna(weighted_price) else "-",
        delta=fmt_pct(val.upside(weighted_price, profile.price), signed=True) if pd.notna(weighted_price) else None,
        border=True,
    )

    for r in scenario_rows:
        if r["dcf_err"]:
            st.warning(f"{r['label']} DCF 계산 불가: {r['dcf_err']}")
        if r["rim_err"]:
            st.warning(f"{r['label']} RIM 계산 불가: {r['rim_err']}")

    summary_table = []
    for r, w in zip(scenario_rows, weights):
        summary_table.append(
            {
                "시나리오": r["label"],
                "확률": f"{r['prob']:.0f}% (가중 {w * 100:.0f}%)",
                "DCF 적정주가": fmt_price(r["dcf_price"]) if pd.notna(r["dcf_price"]) else "-",
                "RIM 적정주가": fmt_price(r["rim_price"]) if pd.notna(r["rim_price"]) else "-",
                "EV/EBITDA 적정주가": fmt_price(r["ev_price"]) if pd.notna(r["ev_price"]) else "-",
                "3모델 평균": fmt_price(r["avg_price"]) if pd.notna(r["avg_price"]) else "-",
                "현재가 대비": fmt_pct(val.upside(r["avg_price"], profile.price), signed=True) if pd.notna(r["avg_price"]) else "-",
                "DCF 계속가치 비중": fmt_pct(r["terminal_share"]) if pd.notna(r["terminal_share"]) else "-",
            }
        )
    st.dataframe(pd.DataFrame(summary_table), hide_index=True, width="stretch")
    _render_scenario_bar_chart(scenario_rows, profile.price, key=f"ai_scen_bar_{code}")

    # Step 4: Sensitivity matrices around Neutral (Base)
    st.divider()
    st.subheader(f"4단계: 중립(Base) 기준 민감도 분석 (적정주가, {'달러' if _usd() else '원'})")
    sens_col1, sens_col2 = st.columns(2, gap="medium")

    with sens_col1:
        st.markdown("**DCF 민감도 (WACC × 영구성장률)**")
        if neutral_dcf_inputs is None:
            st.info("중립(Base) DCF 입력이 유효하지 않아 민감도를 표시할 수 없습니다.")
        else:
            wacc_vals = [neutral_dcf_inputs.wacc + s for s in np.arange(-0.02, 0.0201, 0.005)]
            g_vals = [neutral_dcf_inputs.terminal_growth + s for s in np.arange(-0.01, 0.0101, 0.005)]
            dcf_sens = val.dcf_sensitivity(neutral_dcf_inputs, wacc_vals, g_vals)
            dcf_sens.columns = [f"{v * 100:.2f}%" for v in dcf_sens.columns]
            dcf_sens.index = [f"{v * 100:.2f}%" for v in dcf_sens.index]
            st.dataframe(dcf_sens.style.format(price_number_format(), na_rep="-"), width="stretch")

    with sens_col2:
        st.markdown("**RIM 민감도 (자기자본비용 Ke × 영구성장률)**")
        if neutral_rim_inputs is None:
            st.info("중립(Base) RIM 입력이 유효하지 않아 민감도를 표시할 수 없습니다.")
        else:
            ke_vals = [neutral_rim_inputs.cost_of_equity + s for s in np.arange(-0.02, 0.0201, 0.005)]
            g_vals_rim = [neutral_rim_inputs.terminal_growth + s for s in np.arange(-0.01, 0.0101, 0.005)]
            rim_sens = val.rim_sensitivity(neutral_rim_inputs, ke_vals, g_vals_rim)
            rim_sens.columns = [f"{v * 100:.2f}%" for v in rim_sens.columns]
            rim_sens.index = [f"{v * 100:.2f}%" for v in rim_sens.index]
            st.dataframe(rim_sens.style.format(price_number_format(), na_rep="-"), width="stretch")

    st.markdown("**EV/EBITDA 민감도 (목표배수 × EBITDA 수준)**")
    if neutral_ev_inputs is None:
        st.info("EBITDA가 0 이하이거나 데이터가 없어 EV/EBITDA 민감도를 표시할 수 없습니다.")
    else:
        mult_vals = [neutral_ev_inputs.multiple + s for s in np.arange(-2.0, 2.01, 0.5)]
        mult_vals = [v for v in mult_vals if v > 0]
        ebitda_vals = [neutral_ev_inputs.ebitda * f for f in (0.8, 0.9, 1.0, 1.1, 1.2)]
        ev_sens = val.ev_ebitda_sensitivity(neutral_ev_inputs, mult_vals, ebitda_vals)
        if _usd():
            ev_sens.columns = [f"${v / 1e6:,.1f}M" for v in ev_sens.columns]
        else:
            ev_sens.columns = [f"{v / 1e8:,.1f}억" for v in ev_sens.columns]
        ev_sens.index = [f"{v:.1f}배" for v in ev_sens.index]
        st.dataframe(ev_sens.style.format(price_number_format(), na_rep="-"), width="stretch")
