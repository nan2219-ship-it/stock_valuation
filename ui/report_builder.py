"""HTML result-report builders and shared chart/report caches."""
from __future__ import annotations

import html

import pandas as pd
import plotly.graph_objects as go
from plotly.offline import get_plotlyjs
import streamlit as st

from .formatting import fmt_price


def _report_table(frame: pd.DataFrame | None) -> str:
    if frame is None or frame.empty:
        return "<p class='meta'>데이터 없음</p>"
    return frame.to_html(index=False, border=0, classes="rpt", escape=True)



def _report_metrics(items: list[tuple[str, str]]) -> str:
    cells = "".join(
        "<div class='metric'>"
        f"<div class='l'>{html.escape(str(label))}</div>"
        f"<div class='v'>{html.escape(str(value))}</div>"
        "</div>"
        for label, value in items
    )
    return f"<div class='metrics'>{cells}</div>"



def _chart_cache() -> dict[str, go.Figure]:
    cache = st.session_state.get("_report_chart_cache")
    if not isinstance(cache, dict):
        cache = {}
        st.session_state["_report_chart_cache"] = cache
    return cache



def _report_cache() -> dict[str, object]:
    cache = st.session_state.get("_report_data_cache")
    if not isinstance(cache, dict):
        cache = {}
        st.session_state["_report_data_cache"] = cache
    return cache



def _show_chart(figure: go.Figure, key: str | None = None, **kwargs) -> None:
    if key:
        _chart_cache()[key] = figure
    st.plotly_chart(figure, **kwargs)



def _cached_chart(key: str) -> go.Figure | None:
    figure = _chart_cache().get(key)
    return figure if isinstance(figure, go.Figure) else None



def _report_chart(
    figure: go.Figure | None,
    caption: str | None = None,
) -> str:
    if figure is None:
        return ""
    try:
        chart_html = figure.to_html(
            full_html=False,
            include_plotlyjs=False,
            config={"displayModeBar": False, "responsive": True},
            default_width="100%",
        )
    except Exception:
        return ""
    note = (
        f"<p class='note'>{html.escape(str(caption))}</p>"
        if caption
        else ""
    )
    return f"<div class='chart'>{chart_html}</div>{note}"



def _report_caption(text: str) -> str:
    return f"<p class='note'>{html.escape(str(text))}</p>"



def _report_note(title: str, lines: list[str]) -> str:
    items = "".join(f"<li>{html.escape(str(line))}</li>" for line in lines)
    return (
        f"<div class='note-box'><b>{html.escape(title)}</b>"
        f"<ul>{items}</ul></div>"
    )



def _report_sensitivity(frame: pd.DataFrame, index_label: str = "") -> str:
    if frame is None or frame.empty:
        return "<p class='meta'>민감도 분석 결과가 없습니다.</p>"
    display = frame.copy()
    for column in display.columns:
        display[column] = display[column].map(
            lambda value: fmt_price(value) if pd.notna(value) else "-"
        )
    display.insert(0, index_label or "구분", display.index)
    return _report_table(display.reset_index(drop=True))



def _report_document(
    title: str,
    subtitle: str,
    sections: list[tuple[str, str]],
) -> str:
    stamp = pd.Timestamp.now().strftime("%Y-%m-%d %H:%M")
    body = "".join(
        f"<section><h2>{html.escape(name)}</h2>{content}</section>"
        for name, content in sections
    )
    plotly_script = (
        f"<script>{get_plotlyjs()}</script>"
        if "plotly-graph-div" in body
        else ""
    )
    return f"""<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8">
<title>{html.escape(title)}</title>
<style>
body{{font-family:'Malgun Gothic','Apple SD Gothic Neo',sans-serif;max-width:1100px;margin:24px auto;padding:0 18px;color:#111827;line-height:1.55;}}
h1{{font-size:26px;margin:0 0 4px;border-bottom:3px solid #8b1e2d;padding-bottom:10px;}}
h2{{font-size:19px;color:#8b1e2d;margin:30px 0 10px;border-bottom:1px solid #e5e7eb;padding-bottom:6px;}}
h3{{font-size:14px;color:#374151;margin:18px 0 6px;}}
.meta{{color:#6b7280;font-size:12px;}}
.metrics{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin:12px 0 18px;}}
.metric{{border:1px solid #e5e7eb;border-radius:6px;padding:10px 12px;background:#fafafa;}}
.metric .l{{font-size:11px;color:#6b7280;margin-bottom:4px;}}
.metric .v{{font-size:17px;font-weight:700;}}
table.rpt{{width:100%;border-collapse:collapse;font-size:12px;margin:8px 0 18px;}}
table.rpt th{{background:#f3f4f6;border:1px solid #d1d5db;padding:6px 8px;text-align:left;}}
table.rpt td{{border:1px solid #e5e7eb;padding:6px 8px;vertical-align:top;}}
table.rpt tr:nth-child(even) td{{background:#fafafa;}}
.chart{{width:100%;margin:10px 0 4px;}}
.note{{color:#4b5563;font-size:12px;line-height:1.55;margin:4px 0 14px;}}
.note-box{{background:#f9fafb;border-left:3px solid #8b1e2d;padding:10px 14px;margin:10px 0 16px;font-size:12.5px;}}
.note-box ul{{margin:6px 0 0 18px;padding:0;}}
.note-box li{{margin:2px 0;}}
@media print{{body{{margin:0;max-width:none;padding:0;}} h2{{page-break-after:avoid;}} table.rpt{{page-break-inside:avoid;}} .chart{{page-break-inside:avoid;}}}}
</style>{plotly_script}</head><body>
<h1>{html.escape(title)}</h1>
<div class="meta">{html.escape(subtitle)} · 생성 {stamp}</div>
{body}
</body></html>"""



def _render_report_ui(
    prefix: str,
    title: str,
    subtitle: str,
    specs: list[dict[str, object]],
) -> None:
    st.divider()
    with st.expander("📄 결과 문서로 저장 (HTML)"):
        st.caption(
            "저장할 항목을 선택하세요. 기본값은 전체 선택입니다. "
            "차트와 설명 주석이 함께 포함되며, 내려받은 HTML을 브라우저에서 열고 "
            "인쇄 → PDF 저장을 선택하면 PDF로도 보관할 수 있습니다."
        )
        selected: list[dict[str, object]] = []
        columns = st.columns(3)
        for index, spec in enumerate(specs):
            with columns[index % 3]:
                if st.checkbox(
                    str(spec["label"]),
                    value=True,
                    key=f"report_{prefix}_{spec['key']}",
                ):
                    selected.append(spec)
        if not selected:
            st.info("저장할 항목을 하나 이상 선택하세요.")
            return

        selected_specs = list(selected)

        def _build_html_bytes() -> bytes:
            sections: list[tuple[str, str]] = []
            for spec in selected_specs:
                try:
                    content = spec["builder"]()  # type: ignore[operator]
                except Exception as exc:
                    content = (
                        f"<p class='meta'>생성 오류: {html.escape(str(exc))}</p>"
                    )
                sections.append((str(spec["label"]), str(content)))
            return _report_document(title, subtitle, sections).encode("utf-8")

        st.download_button(
            "HTML 다운로드",
            data=_build_html_bytes,
            file_name=f"{prefix}_report_{pd.Timestamp.now():%Y%m%d_%H%M}.html",
            mime="text/html",
            key=f"download_{prefix}",
        )

