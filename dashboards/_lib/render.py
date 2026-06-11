"""HTML/Chart.js rendering helpers for self-contained dashboard pages.

Two surfaces are exported:

1. Legacy static helpers (`page`, `kpi_card`, `chart_card`, `table_card`,
   `grouped_bar_datasets`) — single-shot, baked-at-build-time cards. Used by
   ad-hoc one-off pages.

2. Interactive helpers (`interactive_page`, `kpi_row_html`,
   `dynamic_chart_html`, `dynamic_table_html`, `detail_table_html`,
   `filter_bar_html`, `range_bar_html`) — paired with the JS module emitted by
   `interactive_page()` to produce a single self-contained page where
   client-side filters re-aggregate embedded row-level data.
"""

from __future__ import annotations

import html
import json
from typing import Any


PALETTE = [
    "#2563eb",  # MeshAgent blue
    "#10a37f",  # OpenAI green
    "#d97757",  # Claude/Anthropic warm orange
    "#111827",  # Cursor black
    "#dc2626",  # red
    "#7c3aed",  # purple
    "#db2777",  # pink
    "#0891b2",  # cyan
    "#65a30d",  # lime
    "#475569",  # slate
]


PROVIDER_COLORS = {
    "openai": "#10a37f",
    "anthropic": "#d97757",
    "meshagent": "#2563eb",
}

CLIENT_COLORS = {
    "codex": "#10a37f",
    "claude_code": "#d97757",
    "meshagent_sdk": "#2563eb",
    "external_sdk": "#64748b",
    "cursor": "#111827",
    "unknown": "#475569",
}

STATUS_COLORS = {
    "complete": "#84cc16",
    "priced": "#4f46e5",
    "partial_priced": "#7c3aed",
    "usage_missing": "#f59e0b",
    "utility_endpoint": "#06b6d4",
    "usage_not_applicable": "#06b6d4",
    "no_billable_usage": "#78716c",
    "incomplete": "#ec4899",
    "unsupported_api_path": "#334155",
    "pricing_unavailable": "#dc2626",
    "unknown": "#475569",
}


def _color(idx: int) -> str:
    return PALETTE[idx % len(PALETTE)]


def _esc(value: Any) -> str:
    return html.escape(str(value)) if value is not None else "—"


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if abs(value) < 0.0001 and value != 0:
            return f"{value:.6f}"
        if abs(value) < 1:
            return f"{value:.4f}"
        return f"{value:,.2f}"
    if isinstance(value, int):
        return f"{value:,}"
    return str(value)


# ─────────────────────────────────────────────────────────────────────────────
# LEGACY STATIC HELPERS — kept for backward compatibility.
# ─────────────────────────────────────────────────────────────────────────────


def page(*, title: str, subtitle: str, sections: list[str]) -> str:
    """Wrap a list of section HTML strings into a styled standalone page."""
    body = "\n".join(sections)
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>{_esc(title)}</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>
<style>{_BASE_CSS}</style></head><body>
<h1>{_esc(title)}</h1>
<div class="subtitle">{_esc(subtitle)}</div>
<div class="grid">
{body}
</div>
</body></html>"""


def kpi_card(*, title: str, value: str, hint: str | None = None) -> str:
    hint_html = f'<div class="hint">{_esc(hint)}</div>' if hint else ""
    return f"""<div class="card"><h2>{_esc(title)}</h2>
<div class="kpi-value">{_esc(value)}</div>
{hint_html}</div>"""


def chart_card(
    *,
    chart_id: str,
    title: str,
    hint: str,
    chart_type: str,
    labels: list[str],
    datasets: list[dict[str, Any]],
    full_width: bool = False,
    stacked: bool = False,
) -> str:
    cls = "card full" if full_width else "card"
    cfg = {
        "type": chart_type,
        "data": {"labels": labels, "datasets": datasets},
        "options": {
            "responsive": True,
            "maintainAspectRatio": False,
            "plugins": {
                "legend": {
                    "position": "top",
                    "labels": {"boxWidth": 12, "font": {"size": 11}},
                }
            },
            "scales": {
                "x": {"stacked": stacked, "grid": {"display": False}},
                "y": {
                    "stacked": stacked,
                    "beginAtZero": True,
                    "grid": {"color": "#f3f4f6"},
                },
            },
        },
    }
    return f"""<div class="{cls}"><h2>{_esc(title)}</h2>
<div class="hint">{_esc(hint)}</div>
<div class="chart-wrap"><canvas id="{chart_id}"></canvas></div>
<script>new Chart(document.getElementById('{chart_id}'), {json.dumps(cfg)});</script>
</div>"""


def table_card(
    *,
    title: str,
    hint: str,
    columns: list[tuple[str, str]],
    rows: list[dict[str, Any]],
    full_width: bool = False,
    numeric_columns: set[str] | None = None,
    badge_columns: set[str] | None = None,
) -> str:
    cls = "card full" if full_width else "card"
    numeric_columns = numeric_columns or set()
    badge_columns = badge_columns or set()
    head = "".join(f"<th>{_esc(label)}</th>" for _, label in columns)
    body_rows = []
    for row in rows:
        cells = []
        for name, _ in columns:
            v = row.get(name)
            if name in badge_columns and isinstance(v, str):
                cells.append(f'<td><span class="badge {_esc(v)}">{_esc(v)}</span></td>')
            else:
                td_cls = ' class="num"' if name in numeric_columns else ""
                cells.append(f"<td{td_cls}>{_esc(_fmt(v))}</td>")
        body_rows.append(f"<tr>{''.join(cells)}</tr>")
    return f"""<div class="{cls}"><h2>{_esc(title)}</h2>
<div class="hint">{_esc(hint)}</div>
<table><thead><tr>{head}</tr></thead><tbody>{"".join(body_rows)}</tbody></table>
</div>"""


def grouped_bar_datasets(
    *,
    series_key: str,
    value_key: str,
    rows: list[dict[str, Any]],
    series_order: list[str] | None = None,
    color_map: dict[str, str] | None = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    color_map = color_map or {}
    labels: list[str] = []
    seen_labels: set[str] = set()
    series_values: dict[str, dict[str, float]] = {}
    series_seen_order: list[str] = []

    for row in rows:
        label = str(row.get("__label", ""))
        if label not in seen_labels:
            seen_labels.add(label)
            labels.append(label)
        series = str(row.get(series_key, ""))
        if series not in series_values:
            series_values[series] = {}
            series_seen_order.append(series)
        series_values[series][label] = float(row.get(value_key) or 0)

    if series_order:
        series_seen_order = [s for s in series_order if s in series_values] + [
            s for s in series_seen_order if s not in series_order
        ]

    datasets = []
    for i, series in enumerate(series_seen_order):
        color = color_map.get(series, _color(i))
        datasets.append(
            {
                "label": series,
                "data": [series_values[series].get(label, 0) for label in labels],
                "backgroundColor": color,
                "borderColor": color,
            }
        )
    return labels, datasets


# ─────────────────────────────────────────────────────────────────────────────
# INTERACTIVE HELPERS — paired with the JS module emitted by interactive_page().
# ─────────────────────────────────────────────────────────────────────────────


def kpi_row_html(kpis: list[dict[str, str]]) -> str:
    """A strip of KPI cards. Each KPI re-aggregates from the filtered rows.

    Each kpi: {id, title, hint?}. The JS module fills the value into
    `#<id>-value`.
    """
    cards = []
    for kpi in kpis:
        hint = f'<div class="hint" id="{_esc(kpi["id"])}-hint">{_esc(kpi.get("hint", ""))}</div>'
        cards.append(
            f"""<div class="card kpi"><h2>{_esc(kpi["title"])}</h2>
<div class="kpi-value" id="{_esc(kpi["id"])}-value">—</div>
{hint}</div>"""
        )
    return f'<div class="grid kpi-grid">{"".join(cards)}</div>'


def range_bar_html(
    *,
    date_range: dict[str, Any] | None = None,
    server_side_ranges: bool = False,
) -> str:
    """The date-range button strip."""
    active = str((date_range or {}).get("range") or "30d")
    start_value = _esc((date_range or {}).get("start") or "")
    end_value = _esc((date_range or {}).get("end") or "")

    def button(key: str, label: str) -> str:
        active_class = " active" if active == key else ""
        server_attr = f' data-server-range="{key}"' if server_side_ranges else ""
        return (
            f'<button class="rangebtn{active_class}" data-range="{key}"'
            f"{server_attr}>{_esc(label)}</button>"
        )

    mode_label = "Loaded range (UTC):" if server_side_ranges else "Range (UTC):"
    return f"""<div class="rangebar">
<span class="rangelabel" id="range-label">{mode_label}</span>
{button("today", "today")}
{button("7d", "7d")}
{button("30d", "30d")}
{button("90d", "90d")}
{button("all", "all time")}
<span class="range-sep">·</span>
<label>custom <input type="date" id="range-start" value="{start_value}" /> → <input type="date" id="range-end" value="{end_value}" /></label>
<button id="range-apply">apply</button>
<span class="range-sep">·</span>
<span class="rangelabel">Timezone:</span>
<button class="tzbtn active" data-timezone="utc">UTC</button>
<button class="tzbtn" data-timezone="local">Local</button>
</div>"""


def filter_bar_html(dimensions: list[dict[str, str]]) -> str:
    """Dropdown filters + active-chip strip.

    Each dimension: {key, label}. Options are populated by JS from the data.
    """
    selects = []
    for dim in dimensions:
        selects.append(
            f"""<label class="filter-select">{_esc(dim["label"])}
<select data-dim="{_esc(dim["key"])}"><option value="">all</option></select></label>"""
        )
    return f"""<div class="filterbar">
<div class="filterselects">{"".join(selects)}</div>
<div class="filterchips" id="filter-chips"></div>
<button id="filter-clear">clear all</button>
</div>"""


def dynamic_chart_html(
    *,
    chart_id: str,
    title: str,
    hint: str,
    group_by: str,
    value_key: str | None = None,
    value_keys: list[dict[str, str]] | None = None,
    op: str = "sum",
    chart_type: str = "bar",
    color_by: str | None = None,
    stacked: bool = False,
    full_width: bool = False,
    color_map: dict[str, str] | None = None,
    click_to_filter: bool = True,
    time_axis: bool = False,
    time_grain: str | None = None,
    tooltip_total: bool = False,
    tooltip_format: str = "int",
    pre_filter_key: str | None = None,
    horizontal: bool = False,
    value_label: str | None = None,
    axis_label_mode: str | None = None,
) -> str:
    """Emit a Chart.js canvas wrapped in a card; JS reads from `state` and
    recomputes on filter change. The chart spec is registered into the global
    CHART_SPECS array so the JS module can render it.
    """
    cls = "card full" if full_width else "card"
    spec = {
        "id": chart_id,
        "groupBy": group_by,
        "valueKey": value_key,
        "valueKeys": value_keys or [],
        "op": op,
        "chartType": chart_type,
        "colorBy": color_by,
        "stacked": stacked,
        "colorMap": color_map or {},
        "clickToFilter": click_to_filter,
        "timeAxis": time_axis,
        "timeGrain": time_grain,
        "tooltipTotal": tooltip_total,
        "tooltipFormat": tooltip_format,
        "preFilterKey": pre_filter_key,
        "indexAxis": "y" if horizontal else "x",
        "valueLabel": value_label,
        "axisLabelMode": axis_label_mode,
    }
    return f"""<div class="{cls}"><h2>{_esc(title)}</h2>
<div class="hint">{_esc(hint)}</div>
<div class="chart-wrap"><canvas id="{chart_id}"></canvas></div>
<script>CHART_SPECS.push({json.dumps(spec)});</script>
</div>"""


def dynamic_table_html(
    *,
    table_id: str,
    title: str,
    hint: str,
    group_by: list[str] | str,
    columns: list[dict[str, Any]],
    sort_by: str | None = None,
    sort_desc: bool = True,
    limit: int = 50,
    full_width: bool = False,
    click_to_filter: bool = True,
    badge_columns: set[str] | None = None,
    pre_filter_key: str | None = None,
) -> str:
    """Emit a sortable, optionally click-to-filter aggregation table.

    Each column: {key, label, agg?: 'sum'|'count'|'avg'|'group'|'rate'|'computed', ...}
    `pre_filter_key` — if set, only rows where row[pre_filter_key] is truthy are aggregated.
    """
    cls = "card full" if full_width else "card"
    if isinstance(group_by, str):
        group_by = [group_by]
    spec = {
        "id": table_id,
        "groupBy": group_by,
        "columns": columns,
        "sortBy": sort_by or (columns[-1]["key"] if columns else None),
        "sortDesc": sort_desc,
        "limit": limit,
        "clickToFilter": click_to_filter,
        "badgeColumns": list(badge_columns or set()),
        "preFilterKey": pre_filter_key,
    }
    head = "".join(
        f'<th data-key="{_esc(c["key"])}">{_esc(c["label"])}</th>' for c in columns
    )
    return f"""<div class="{cls}"><h2>{_esc(title)}</h2>
<div class="hint">{_esc(hint)}</div>
<div class="tablewrap"><table id="{table_id}" class="sortable"><thead><tr>{head}</tr></thead><tbody></tbody></table></div>
<script>TABLE_SPECS.push({json.dumps(spec)});</script>
</div>"""


def detail_table_html(
    *,
    table_id: str = "detail",
    title: str = "Requests in current filter",
    hint: str = "top 50 by cost; click a row to copy request_id",
    columns: list[dict[str, Any]] | None = None,
    limit: int = 50,
    pre_filter_key: str | None = None,
    sort_by: str = "total_cost_usd",
    sort_desc: bool = True,
) -> str:
    """Row-level detail table — shows individual requests (not aggregates)
    matching the current filter, sorted by cost desc by default.
    `pre_filter_key` — if set, only rows where row[pre_filter_key] is truthy are shown.
    """
    columns = columns or [
        {"key": "request_at", "label": "when", "format": "datetime"},
        {"key": "provider", "label": "provider", "badge": True},
        {"key": "client_family", "label": "client", "badge": True},
        {"key": "model", "label": "model"},
        {"key": "participant_name", "label": "participant"},
        {"key": "total_cost_usd", "label": "$", "format": "money"},
        {"key": "total_input_tokens", "label": "in tok", "format": "int"},
        {"key": "total_output_tokens", "label": "out tok", "format": "int"},
        {"key": "cost_status", "label": "status", "badge": True},
    ]
    spec = {
        "id": table_id,
        "columns": columns,
        "limit": limit,
        "preFilterKey": pre_filter_key,
        "sortBy": sort_by,
        "sortDesc": sort_desc,
    }
    head = "".join(
        f'<th data-key="{_esc(c["key"])}">{_esc(c["label"])}</th>' for c in columns
    )
    return f"""<div class="card full"><h2>{_esc(title)}</h2>
<div class="hint">{_esc(hint)}</div>
<div class="tablewrap"><table id="{table_id}" class="sortable detail"><thead><tr>{head}</tr></thead><tbody></tbody></table></div>
<script>DETAIL_SPECS.push({json.dumps(spec)});</script>
</div>"""


def interactive_page(
    *,
    title: str,
    subtitle: str,
    data_rows: list[dict[str, Any]],
    detail_rows: list[dict[str, Any]] | None = None,
    sections: list[str],
    filter_dimensions: list[dict[str, str]],
    auto_refresh_seconds: int = 0,
    generated_at_iso: str,
    date_range: dict[str, Any] | None = None,
    server_side_ranges: bool = False,
) -> str:
    """Compose the full interactive page.

    `data_rows` is embedded as JSON in a `<script id="data" type="application/json">`
    block. The JS module reads it at startup and re-aggregates on every state
    change. When `auto_refresh_seconds` is greater than zero, the page emits a
    browser-level meta refresh; the room-hosted dashboard should leave this at
    zero so users control reloads.
    """
    body = "\n".join(sections)
    data_json = _columnar_json(data_rows)
    detail_json = _columnar_json(detail_rows or [])
    meta_refresh = (
        f'<meta http-equiv="refresh" content="{auto_refresh_seconds}">'
        if auto_refresh_seconds > 0
        else ""
    )
    filter_bar = filter_bar_html(filter_dimensions)
    range_bar = range_bar_html(
        date_range=date_range,
        server_side_ranges=server_side_ranges,
    )
    refresh_note = (
        f"page auto-refreshes every {auto_refresh_seconds}s"
        if auto_refresh_seconds > 0
        else "reload the page to refresh"
    )
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8">
{meta_refresh}
<title>{_esc(title)}</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>
<style>{_BASE_CSS}{_INTERACTIVE_CSS}</style>
<script>
const CHART_SPECS = [];
const TABLE_SPECS = [];
const DETAIL_SPECS = [];
const PALETTE = {json.dumps(PALETTE)};
const PROVIDER_COLORS = {json.dumps(PROVIDER_COLORS)};
const CLIENT_COLORS = {json.dumps(CLIENT_COLORS)};
const STATUS_COLORS = {json.dumps(STATUS_COLORS)};
const SERVER_SIDE_RANGES = {json.dumps(server_side_ranges)};
const INITIAL_DATE_RANGE = {json.dumps(date_range or {})};
</script>
</head><body>
<header class="topbar">
  <div><h1>{_esc(title)}</h1><div class="subtitle">{_esc(subtitle)} · generated {_esc(generated_at_iso)} ({_esc(refresh_note)})</div></div>
</header>
{range_bar}
{filter_bar}
{body}
<script id="data" type="application/json">{data_json.replace("</", "<\\/")}</script>
<script id="detail-data" type="application/json">{detail_json.replace("</", "<\\/")}</script>
<script>
{_JS_MODULE}
</script>
{_assistant_chat_html()}
<script type="module">
{_ASSISTANT_JS_MODULE}
</script>
</body></html>"""


def _columnar_json(rows: list[dict[str, Any]]) -> str:
    """Serialize row dictionaries without repeating field names for every row."""

    columns: list[str] = []
    seen: set[str] = set()
    for row in rows:
        for key in row:
            if key not in seen:
                seen.add(key)
                columns.append(key)
    values = [[row.get(column) for column in columns] for row in rows]
    return json.dumps(
        {"columns": columns, "values": values},
        default=str,
        separators=(",", ":"),
    )


# ─────────────────────────────────────────────────────────────────────────────
# CSS
# ─────────────────────────────────────────────────────────────────────────────


_BASE_CSS = """
body { font: 13px/1.5 -apple-system, system-ui, sans-serif; margin: 0; padding: 0 24px 24px; color: #1f2937; background: #f9fafb; }
h1 { margin: 0; font-size: 22px; }
.subtitle { color: #6b7280; font-size: 12px; margin-top: 2px; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(360px, 1fr)); gap: 12px; margin-top: 12px; }
.card { background: white; border: 1px solid #e5e7eb; border-radius: 8px; padding: 12px 14px; }
.card.full { grid-column: 1 / -1; }
.card h2 { margin: 0 0 4px; font-size: 13px; font-weight: 600; color: #111827; }
.card .hint { color: #6b7280; font-size: 11px; margin-bottom: 8px; }
.chart-wrap { position: relative; height: 240px; }
.kpi-value { font-size: 28px; font-weight: 700; color: #111827; }
table { width: 100%; border-collapse: collapse; font-size: 12px; }
th, td { padding: 5px 8px; text-align: left; border-bottom: 1px solid #f3f4f6; }
th { background: #f9fafb; font-weight: 600; color: #374151; cursor: pointer; user-select: none; white-space: nowrap; }
th.sortable-asc::after { content: " ▲"; opacity: 0.6; }
th.sortable-desc::after { content: " ▼"; opacity: 0.6; }
td.num { text-align: right; font-variant-numeric: tabular-nums; }
td.mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 11px; }
td.nowrap { white-space: nowrap; }
tbody tr:hover { background: #f9fafb; }
tbody tr.clickable { cursor: pointer; }
.badge { display: inline-block; padding: 1px 8px; border-radius: 12px; font-size: 11px; font-weight: 600; }
.badge.openai { background: #d1fae5; color: #065f46; }
.badge.anthropic { background: #ffedd5; color: #9a3412; }
.badge.meshagent { background: #dbeafe; color: #1e40af; }
.badge.codex { background: #d1fae5; color: #065f46; }
.badge.claude_code { background: #ffedd5; color: #9a3412; }
.badge.meshagent_sdk { background: #dbeafe; color: #1e40af; }
.badge.external_sdk { background: #e2e8f0; color: #334155; }
.badge.cursor { background: #e5e7eb; color: #111827; }
.badge.unknown { background: #e5e7eb; color: #374151; }
.badge.complete { background: #ecfccb; color: #3f6212; }
.badge.priced { background: #e0e7ff; color: #3730a3; }
.badge.partial_priced { background: #ede9fe; color: #5b21b6; }
.badge.usage_missing { background: #fef3c7; color: #92400e; }
.badge.utility_endpoint { background: #cffafe; color: #155e75; }
.badge.usage_not_applicable { background: #cffafe; color: #155e75; }
.badge.no_billable_usage { background: #e7e5e4; color: #44403c; }
.badge.incomplete { background: #fce7f3; color: #9d174d; }
.badge.unsupported_api_path { background: #e5e7eb; color: #1f2937; }
.badge.pricing_unavailable { background: #fee2e2; color: #991b1b; }
.badge.true { background: #d1fae5; color: #065f46; }
.badge.false { background: #fee2e2; color: #991b1b; }
.badge.expected_pending { background: #dbeafe; color: #1e40af; }
.badge.problem_stale { background: #fee2e2; color: #991b1b; }
.badge.unknown_no_insight_run { background: #f3f4f6; color: #374151; }
.badge.succeeded, .badge.submitted { background: #d1fae5; color: #065f46; }
.badge.failed, .badge.completed_with_failures { background: #fee2e2; color: #991b1b; }
.badge.pending, .badge.submitting, .badge.retrying { background: #fef3c7; color: #92400e; }
.tablewrap { max-height: 360px; overflow: auto; }
"""

_INTERACTIVE_CSS = """
.topbar { padding: 16px 0 0; }
.notice { background: #fffbeb; border: 1px solid #fde68a; color: #78350f; border-radius: 8px; padding: 10px 12px; margin-top: 12px; font-size: 12px; }
.debug-legend { display: flex; align-items: center; gap: 8px; color: #4b5563; font-size: 12px; margin: 6px 0 10px; }
.legend-studio, .legend-feed { display: inline-block; width: 16px; height: 8px; border-radius: 999px; }
.legend-studio { background: #2563eb; }
.legend-feed { background: #059669; }
.debug-bars { display: grid; gap: 8px; }
.debug-bar-row { display: grid; grid-template-columns: 92px minmax(140px, 1fr) minmax(140px, 1fr) minmax(240px, 320px); align-items: center; gap: 10px; }
.debug-day { color: #374151; font-variant-numeric: tabular-nums; font-weight: 600; }
.debug-bar-track { height: 12px; background: #f3f4f6; border-radius: 999px; overflow: hidden; }
.debug-bar { display: block; height: 100%; border-radius: 999px; }
.debug-bar.studio { background: #2563eb; }
.debug-bar.feed { background: #059669; }
.debug-values { color: #374151; font-size: 12px; font-variant-numeric: tabular-nums; white-space: nowrap; }
.debug-total td { font-weight: 700; background: #f9fafb; }
.debug-detail { max-height: 520px; }
.rangebar, .filterbar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; padding: 8px 12px; background: white; border: 1px solid #e5e7eb; border-radius: 8px; margin-top: 8px; font-size: 12px; }
.rangebar .rangelabel, .filterbar .filterlabel { font-weight: 600; color: #374151; margin-right: 4px; }
.rangebar .range-sep { color: #9ca3af; }
.rangebtn, .tzbtn, #range-apply, #filter-clear { background: #f3f4f6; border: 1px solid #e5e7eb; color: #1f2937; padding: 4px 10px; border-radius: 6px; cursor: pointer; font: inherit; }
.rangebtn.active, .tzbtn.active { background: #2563eb; color: white; border-color: #2563eb; }
.rangebtn:hover, .tzbtn:hover, #range-apply:hover, #filter-clear:hover { background: #e5e7eb; }
.rangebtn.active:hover, .tzbtn.active:hover { background: #1d4ed8; }
.rangebar input[type="date"] { font: inherit; padding: 3px 6px; border: 1px solid #d1d5db; border-radius: 4px; }
.filterselects { display: flex; flex-wrap: wrap; gap: 8px; }
.filter-select { display: flex; align-items: center; gap: 4px; font-size: 12px; color: #374151; }
.filter-select select { font: inherit; padding: 3px 6px; border: 1px solid #d1d5db; border-radius: 4px; background: white; min-width: 120px; }
.filterchips { display: flex; flex-wrap: wrap; gap: 4px; margin-left: 8px; }
.filterchip { background: #ede9fe; color: #5b21b6; padding: 2px 8px; border-radius: 12px; font-size: 11px; cursor: pointer; display: inline-flex; align-items: center; gap: 4px; }
.filterchip::after { content: "×"; font-weight: 700; }
.filterchip:hover { background: #ddd6fe; }
.kpi-grid { grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); }
.kpi-grid .card { padding: 10px 14px; border-top: 3px solid #d1d5db; }
.kpi-grid .card:nth-child(1) { border-top-color: #059669; }
.kpi-grid .card:nth-child(2) { border-top-color: #2563eb; }
.kpi-grid .card:nth-child(3) { border-top-color: #7c3aed; }
.kpi-grid .card:nth-child(4) { border-top-color: #0891b2; }
.kpi-grid .card:nth-child(5) { border-top-color: #dc2626; }
.kpi-grid .card:nth-child(6) { border-top-color: #d97706; }
.kpi-grid .kpi-value { font-size: 22px; line-height: 1.2; overflow-wrap: anywhere; }
.kpi-grid .kpi-value:empty { display: none; }
.kpi-grid .hint { overflow-wrap: anywhere; white-space: pre-line; }
.kpi-list { display: grid; gap: 4px; margin-top: 2px; }
.kpi-list-row { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; padding: 2px 0; border-bottom: 1px solid #f3f4f6; }
.kpi-list-row:last-child { border-bottom: none; }
.kpi-list-label { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: #374151; }
.kpi-list-value { color: #111827; font-weight: 700; font-variant-numeric: tabular-nums; white-space: nowrap; }
.kpi-mini { display: grid; gap: 8px; margin-top: 2px; color: #374151; }
.kpi-mini-row { display: grid; gap: 4px; padding-top: 2px; }
.kpi-mini-row + .kpi-mini-row { border-top: 1px solid #f3f4f6; padding-top: 8px; }
.kpi-mini-label { color: #6b7280; font-size: 10px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.04em; }
.kpi-mini-model { min-width: 0; color: #111827; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.kpi-mini-metrics { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.kpi-mini-metric { display: grid; gap: 1px; padding: 5px 7px; background: #f9fafb; border: 1px solid #e5e7eb; border-radius: 6px; color: #374151; font-size: 11px; min-width: 0; }
.kpi-mini-metric span { color: #6b7280; font-size: 10px; text-transform: uppercase; letter-spacing: 0.04em; }
.kpi-mini-metric strong { color: #111827; font-weight: 700; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.section-h { margin: 16px 0 4px; font-size: 14px; font-weight: 600; color: #111827; text-transform: uppercase; letter-spacing: 0.06em; }
.hidden { display: none !important; }
.tabs { display: flex; gap: 2px; border-bottom: 2px solid #e5e7eb; margin: 12px 0 0; }
.tab { background: none; border: 1px solid transparent; border-bottom: none; padding: 8px 18px; border-radius: 6px 6px 0 0; cursor: pointer; font: inherit; font-size: 13px; font-weight: 500; color: #6b7280; margin-bottom: -2px; }
.tab:hover { background: #f3f4f6; color: #374151; }
.tab.active { background: white; color: #2563eb; border-color: #e5e7eb; border-bottom-color: white; }
.tab-content { padding-top: 12px; }
"""


_ASSISTANT_CSS = """
.assistant-launcher { position: fixed; right: 22px; bottom: 22px; z-index: 50; width: 48px; height: 48px; border: 1px solid #d1d5db; border-radius: 999px; background: #111827; color: #fff; font: 700 18px/1 system-ui, sans-serif; box-shadow: 0 12px 28px rgba(17,24,39,0.18); cursor: pointer; }
.assistant-launcher:hover { background: #1f2937; }
.assistant-panel { position: fixed; right: 22px; bottom: 82px; z-index: 50; width: min(380px, calc(100vw - 32px)); height: min(560px, calc(100vh - 110px)); background: #fff; border: 1px solid #d1d5db; border-radius: 8px; box-shadow: 0 18px 45px rgba(17,24,39,0.2); display: grid; grid-template-rows: auto 1fr auto; overflow: hidden; }
.assistant-panel.hidden { display: none; }
.assistant-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 10px 12px; border-bottom: 1px solid #e5e7eb; background: #f9fafb; }
.assistant-title { font-size: 13px; font-weight: 700; color: #111827; }
.assistant-status { display: inline-flex; align-items: center; gap: 6px; color: #6b7280; font-size: 11px; }
.assistant-status-dot { width: 7px; height: 7px; border-radius: 999px; background: #9ca3af; }
.assistant-status.connected .assistant-status-dot { background: #059669; }
.assistant-status.working .assistant-status-dot { background: #d97706; }
.assistant-close { width: 26px; height: 26px; border: 1px solid #e5e7eb; border-radius: 6px; background: #fff; cursor: pointer; color: #374151; font-size: 18px; line-height: 1; }
.assistant-messages { min-height: 0; overflow: auto; padding: 12px; display: grid; align-content: start; gap: 8px; background: #fff; }
.assistant-empty { color: #6b7280; font-size: 12px; border: 1px dashed #d1d5db; border-radius: 8px; padding: 10px; }
.assistant-msg { max-width: 88%; border-radius: 8px; padding: 8px 10px; white-space: pre-wrap; overflow-wrap: anywhere; font-size: 12px; line-height: 1.45; }
.assistant-msg.user { justify-self: end; background: #2563eb; color: #fff; }
.assistant-msg.assistant { justify-self: start; background: #f3f4f6; color: #111827; }
.assistant-msg.assistant code { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 11px; background: #e5e7eb; border-radius: 4px; padding: 1px 3px; }
.assistant-msg.assistant a { color: #1d4ed8; text-decoration: underline; }
.assistant-form { display: grid; grid-template-columns: 1fr auto; gap: 8px; padding: 10px; border-top: 1px solid #e5e7eb; background: #f9fafb; }
.assistant-input { min-height: 38px; max-height: 110px; resize: vertical; border: 1px solid #d1d5db; border-radius: 6px; padding: 8px; font: 12px/1.4 -apple-system, system-ui, sans-serif; }
.assistant-send { align-self: end; height: 38px; border: 1px solid #111827; border-radius: 6px; background: #111827; color: #fff; padding: 0 12px; font: 600 12px/1 -apple-system, system-ui, sans-serif; cursor: pointer; }
.assistant-send:disabled { opacity: 0.45; cursor: not-allowed; }
"""


def _assistant_chat_html() -> str:
    return """<button class="assistant-launcher" id="assistant-launcher" aria-label="Open dashboard assistant">?</button>
<section class="assistant-panel hidden" id="assistant-panel" aria-label="Dashboard assistant">
  <div class="assistant-head">
    <div>
      <div class="assistant-title">Dashboard assistant</div>
      <div class="assistant-status" id="assistant-status"><span class="assistant-status-dot"></span><span id="assistant-status-text">Disconnected</span></div>
    </div>
    <button class="assistant-close" id="assistant-close" aria-label="Close assistant">×</button>
  </div>
  <div class="assistant-messages" id="assistant-messages">
    <div class="assistant-empty" id="assistant-empty">Ask about the LLM feed and request insights tables.</div>
  </div>
  <form class="assistant-form" id="assistant-form">
    <textarea class="assistant-input" id="assistant-input" rows="2" placeholder="Ask about requests, usage, cost, models, or data quality"></textarea>
    <button class="assistant-send" id="assistant-send" type="submit" disabled>Send</button>
  </form>
</section>"""


_INTERACTIVE_CSS = _INTERACTIVE_CSS + _ASSISTANT_CSS


_ASSISTANT_JS_MODULE = r"""
import { decode, encode } from "https://cdn.jsdelivr.net/npm/@msgpack/msgpack@3.0.0/+esm";

const THREAD_START = "meshagent.agent.thread.start";
const TURN_START = "meshagent.agent.turn.start";
const THREAD_STARTED = "meshagent.agent.thread.started";
const TURN_STARTED = "meshagent.agent.turn.started";
const TURN_ENDED = "meshagent.agent.turn.ended";
const TURN_START_REJECTED = "meshagent.agent.turn.start.rejected";
const TEXT_DELTA = "meshagent.agent.text_content.delta";
const THREAD_STATUS = "meshagent.agent.thread.status";
const CONNECTION_STATUS = "meshagent.agent.connection.status";

const panel = document.getElementById("assistant-panel");
const launcher = document.getElementById("assistant-launcher");
const closeButton = document.getElementById("assistant-close");
const messagesEl = document.getElementById("assistant-messages");
const emptyEl = document.getElementById("assistant-empty");
const form = document.getElementById("assistant-form");
const input = document.getElementById("assistant-input");
const sendButton = document.getElementById("assistant-send");
const statusEl = document.getElementById("assistant-status");
const statusText = document.getElementById("assistant-status-text");

let socket = null;
let threadId = null;
let activeTurnId = null;
let pendingAssistantEl = null;
let reconnectTimer = null;
let reconnectAttempt = 0;

function makeId(prefix) {
  if (window.crypto && "randomUUID" in window.crypto) {
    return `${prefix}-${window.crypto.randomUUID()}`;
  }
  return `${prefix}-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function messagesUrl() {
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${protocol}//${window.location.host}/messages`;
}

function setStatus(text, kind) {
  statusText.textContent = text;
  statusEl.classList.toggle("connected", kind === "connected");
  statusEl.classList.toggle("working", kind === "working");
}

function updateSendState() {
  const ready = socket && socket.readyState === WebSocket.OPEN;
  sendButton.disabled = !ready || activeTurnId !== null || input.value.trim() === "";
}

function connect() {
  if (socket || window.location.protocol === "file:") {
    if (window.location.protocol === "file:") {
      setStatus("Open deployed dashboard to chat", "disconnected");
    }
    updateSendState();
    return;
  }
  setStatus(reconnectAttempt === 0 ? "Connecting" : "Reconnecting", "working");
  socket = new WebSocket(messagesUrl(), ["meshagent-msgpack"]);
  socket.binaryType = "arraybuffer";

  socket.addEventListener("open", () => {
    reconnectAttempt = 0;
    setStatus("Connected", "connected");
    updateSendState();
  });

  socket.addEventListener("close", () => {
    socket = null;
    activeTurnId = null;
    pendingAssistantEl = null;
    updateSendState();
    reconnectAttempt += 1;
    setStatus("Reconnecting", "working");
    const delay = Math.min(5000, 500 * reconnectAttempt);
    reconnectTimer = window.setTimeout(connect, delay);
  });

  socket.addEventListener("error", () => {
    setStatus("Connection interrupted", "disconnected");
  });

  socket.addEventListener("message", (event) => {
    if (!(event.data instanceof ArrayBuffer)) return;
    handleAgentMessage(decode(new Uint8Array(event.data)));
  });
}

function sendAgentMessage(message) {
  if (!socket || socket.readyState !== WebSocket.OPEN) {
    setStatus("Disconnected", "disconnected");
    updateSendState();
    return;
  }
  socket.send(encode(message));
}

function messageText(message) {
  if (typeof message.text === "string") return message.text;
  if (!Array.isArray(message.content)) return "";
  return message.content
    .map((part) => part && part.type === "text" && typeof part.text === "string" ? part.text : "")
    .join("");
}

function escapeHtml(value) {
  return String(value || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function renderInlineMarkdown(text) {
  return escapeHtml(text)
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/\*([^*]+)\*/g, "<em>$1</em>")
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
}

function renderAssistantMessage(el) {
  el.innerHTML = renderInlineMarkdown(el.dataset.rawText || "");
}

function handleAgentMessage(message) {
  if (message.type === CONNECTION_STATUS) {
    setStatus(message.status || "Connected", "connected");
    return;
  }
  if (message.type === THREAD_STARTED && typeof message.thread_id === "string") {
    threadId = message.thread_id;
    return;
  }
  if (message.type === TURN_STARTED && typeof message.turn_id === "string") {
    activeTurnId = message.turn_id;
    setStatus("Working", "working");
    updateSendState();
    return;
  }
  if (message.type === THREAD_STATUS) {
    setStatus(message.status || "Working", "working");
    return;
  }
  if (message.type === TEXT_DELTA) {
    appendAssistantText(messageText(message));
    return;
  }
  if (message.type === TURN_START_REJECTED) {
    appendAssistantText((message.error && message.error.message) || "The assistant rejected the turn.");
    activeTurnId = null;
    setStatus("Connected", "connected");
    updateSendState();
    return;
  }
  if (message.type === TURN_ENDED) {
    if (message.error && message.error.message) appendAssistantText(message.error.message);
    activeTurnId = null;
    pendingAssistantEl = null;
    setStatus("Connected", "connected");
    updateSendState();
  }
}

function appendMessage(role, text) {
  if (emptyEl) emptyEl.remove();
  const el = document.createElement("div");
  el.className = `assistant-msg ${role}`;
  if (role === "assistant") {
    el.dataset.rawText = text;
    renderAssistantMessage(el);
  } else {
    el.textContent = text;
  }
  messagesEl.appendChild(el);
  messagesEl.scrollTop = messagesEl.scrollHeight;
  return el;
}

function appendAssistantText(text) {
  if (!text) return;
  if (!pendingAssistantEl) {
    pendingAssistantEl = appendMessage("assistant", "");
  }
  pendingAssistantEl.dataset.rawText = (pendingAssistantEl.dataset.rawText || "") + text;
  renderAssistantMessage(pendingAssistantEl);
  messagesEl.scrollTop = messagesEl.scrollHeight;
}

function submitMessage() {
  const text = input.value.trim();
  if (!text || !socket || socket.readyState !== WebSocket.OPEN || activeTurnId !== null) return;

  const messageId = makeId("message");
  const content = [{ type: "text", text }];
  pendingAssistantEl = null;
  appendMessage("user", text);
  input.value = "";
  activeTurnId = "pending";
  setStatus("Starting", "working");
  updateSendState();

  if (!threadId) {
    sendAgentMessage({
      type: THREAD_START,
      message_id: messageId,
      content,
      name: text.slice(0, 80),
    });
    return;
  }

  sendAgentMessage({
    type: TURN_START,
    message_id: messageId,
    thread_id: threadId,
    content,
  });
}

launcher.addEventListener("click", () => {
  panel.classList.toggle("hidden");
  if (!panel.classList.contains("hidden")) {
    connect();
    input.focus();
  }
});
closeButton.addEventListener("click", () => panel.classList.add("hidden"));
input.addEventListener("input", updateSendState);
input.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    submitMessage();
  }
});
form.addEventListener("submit", (event) => {
  event.preventDefault();
  submitMessage();
});
window.addEventListener("beforeunload", () => {
  if (reconnectTimer) window.clearTimeout(reconnectTimer);
  if (socket) socket.close();
});
"""


# ─────────────────────────────────────────────────────────────────────────────
# Client-side JS module. Reads embedded row-level data, applies filters,
# re-renders every chart/table on state change.
# ─────────────────────────────────────────────────────────────────────────────


_JS_MODULE = r"""
(function() {
  const STATE = {
    dateRange: 'all',  // 'today' | '7d' | '30d' | '90d' | 'all' | {start, end}
    timezone: 'utc',   // 'utc' | 'local'
    filters: {},
    rows: [],
    detailRows: [],
  };
  const CHART_INSTANCES = {};
  const TABLE_SORT_STATE = {};  // tableId -> {key, desc}

  function init() {
    const initialRange = INITIAL_DATE_RANGE.range || 'all';
    if (SERVER_SIDE_RANGES) {
      STATE.dateRange = 'all';
    } else if (initialRange === 'custom' && INITIAL_DATE_RANGE.start && INITIAL_DATE_RANGE.end) {
      STATE.dateRange = {
        start: INITIAL_DATE_RANGE.start,
        end: INITIAL_DATE_RANGE.end,
      };
    } else {
      STATE.dateRange = initialRange;
    }
    const dataEl = document.getElementById('data');
    try { STATE.rows = decodeRows(JSON.parse(dataEl.textContent)); }
    catch (e) {
      console.error('failed to parse embedded data', e);
      STATE.rows = [];
    }
    const detailEl = document.getElementById('detail-data');
    try { STATE.detailRows = detailEl ? decodeRows(JSON.parse(detailEl.textContent)) : []; }
    catch (e) {
      console.error('failed to parse embedded detail data', e);
      STATE.detailRows = [];
    }
    populateFilterDropdowns();
    wireRangeButtons();
    wireTimezoneButtons();
    wireFilterDropdowns();
    wireClearFilters();
    wireRangeApply();
    wireSortHandlers();
    wireTabs();
    renderAll();
    installDetailCopyHandlers();
  }

  function decodeRows(payload) {
    if (Array.isArray(payload)) return payload;
    if (!payload || !Array.isArray(payload.columns) || !Array.isArray(payload.values)) return [];
    const columns = payload.columns;
    return payload.values.map(values => {
      const row = {};
      for (let i = 0; i < columns.length; i++) row[columns[i]] = values[i];
      return row;
    });
  }

  function getDateBounds() {
    const r = STATE.dateRange;
    if (r === 'all') return [null, null];
    const now = new Date();
    const utcMode = STATE.timezone === 'utc';
    const todayStart = utcMode
      ? new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate()))
      : new Date(now.getFullYear(), now.getMonth(), now.getDate());
    if (r === 'today') return [todayStart, addDays(todayStart, 1)];
    if (r === '7d') return [addDays(todayStart, -6), addDays(todayStart, 1)];
    if (r === '30d') return [addDays(todayStart, -29), addDays(todayStart, 1)];
    if (r === '90d') return [addDays(todayStart, -89), addDays(todayStart, 1)];
    if (typeof r === 'object' && r.start && r.end) {
      if (utcMode) {
        return [new Date(r.start + 'T00:00:00Z'), new Date(r.end + 'T23:59:59.999Z')];
      }
      return [localDateStart(r.start), localDateEnd(r.end)];
    }
    return [null, null];
  }

  function applyFilters(rows) {
    const [start, end] = getDateBounds();
    const fEntries = Object.entries(STATE.filters);
    return rows.filter(row => {
      if (start || end) {
        const t = parseRequestDate(row.request_at);
        if (!t) return false;
        if (start && t < start) return false;
        if (end && t > end) return false;
      }
      for (const [k, v] of fEntries) {
        if (String(row[k] ?? '') !== String(v)) return false;
      }
      return true;
    });
  }

  function addDays(date, days) {
    const next = new Date(date);
    next.setDate(next.getDate() + days);
    return next;
  }
  function localDateStart(yyyyMmDd) {
    const [y, m, d] = yyyyMmDd.split('-').map(Number);
    return new Date(y, m - 1, d, 0, 0, 0, 0);
  }
  function localDateEnd(yyyyMmDd) {
    const [y, m, d] = yyyyMmDd.split('-').map(Number);
    return new Date(y, m - 1, d, 23, 59, 59, 999);
  }
  function parseRequestDate(value) {
    if (!value) return null;
    const text = String(value);
    if (/[zZ]$|[+-]\d\d:?\d\d$/.test(text)) return new Date(text);
    return new Date(text.replace(' ', 'T') + 'Z');
  }
  function localDayKey(date) {
    const y = date.getFullYear();
    const m = String(date.getMonth() + 1).padStart(2, '0');
    const d = String(date.getDate()).padStart(2, '0');
    return `${y}-${m}-${d}`;
  }
  function utcDayKey(date) {
    const y = date.getUTCFullYear();
    const m = String(date.getUTCMonth() + 1).padStart(2, '0');
    const d = String(date.getUTCDate()).padStart(2, '0');
    return `${y}-${m}-${d}`;
  }
  function localMonthKey(date) {
    const y = date.getFullYear();
    const m = String(date.getMonth() + 1).padStart(2, '0');
    return `${y}-${m}`;
  }
  function utcMonthKey(date) {
    const y = date.getUTCFullYear();
    const m = String(date.getUTCMonth() + 1).padStart(2, '0');
    return `${y}-${m}`;
  }
  function hourKey(date) {
    const source = STATE.timezone === 'local' ? date : new Date(date.getTime());
    if (STATE.timezone === 'local') {
      const y = source.getFullYear();
      const m = String(source.getMonth() + 1).padStart(2, '0');
      const d = String(source.getDate()).padStart(2, '0');
      const h = String(source.getHours()).padStart(2, '0');
      return `${y}-${m}-${d} ${h}:00`;
    }
    return date.toISOString().slice(0, 13).replace('T', ' ') + ':00Z';
  }
  function activeDateGrain(spec) {
    if (!spec.timeAxis) return null;
    if (SERVER_SIDE_RANGES || STATE.dateRange === 'all') return spec.timeGrain || 'day';
    const r = STATE.dateRange;
    if (r === 'today') return 'hour';
    if (r === '7d' || r === '30d' || r === '90d') return 'day';
    if (typeof r === 'object' && r.start && r.end) {
      const start = new Date(r.start + 'T00:00:00Z');
      const end = new Date(r.end + 'T00:00:00Z');
      const spanDays = Math.round((end - start) / 86400000) + 1;
      return spanDays > 90 ? 'month' : 'day';
    }
    return spec.timeGrain || 'day';
  }
  function formatMonthYear(value) {
    const match = String(value || '').match(/^(\d{4})-(\d{2})$/);
    if (!match) return value;
    const date = new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, 1));
    return date.toLocaleString('en-US', { month: 'short', year: 'numeric', timeZone: 'UTC' });
  }
  function formatAxisLabel(value, spec) {
    if (activeDateGrain(spec) === 'month') return formatMonthYear(value);
    if (spec.axisLabelMode === 'model') return abbreviateModelLabel(value);
    return value;
  }
  function formatTooltipTitle(value, spec) {
    if (activeDateGrain(spec) === 'month') return formatMonthYear(value);
    return value;
  }
  function abbreviateModelLabel(value) {
    const label = String(value || '');
    const stripped = label
      .replace(/-\d{8}$/g, '')
      .replace(/-\d{4}-\d{2}-\d{2}$/g, '');
    if (stripped.length <= 28) return stripped;
    return stripped.slice(0, 25) + '...';
  }
  function setRangeFromTimeLabel(label, spec) {
    const raw = String(label || '');
    const grain = activeDateGrain(spec);
    if (grain === 'month') {
      const match = raw.match(/^(\d{4})-(\d{2})$/);
      if (!match) return;
      const year = Number(match[1]);
      const month = Number(match[2]);
      const start = `${match[1]}-${match[2]}-01`;
      const lastDay = new Date(Date.UTC(year, month, 0)).getUTCDate();
      const end = `${match[1]}-${match[2]}-${String(lastDay).padStart(2, '0')}`;
      setCustomRange(start, end);
      return;
    }
    const dayMatch = raw.match(/^(\d{4}-\d{2}-\d{2})/);
    if (dayMatch) setCustomRange(dayMatch[1], dayMatch[1]);
  }
  function chartGroupValue(row, spec) {
    if (spec.timeAxis) {
      const raw = row[spec.groupBy] ?? row.request_at;
      const d = parseRequestDate(raw);
      if (!d) return raw ?? '—';
      const grain = activeDateGrain(spec);
      if (grain === 'hour') return hourKey(d);
      if (grain === 'month') return STATE.timezone === 'local' ? localMonthKey(d) : utcMonthKey(d);
      if (grain === 'day') return STATE.timezone === 'local' ? localDayKey(d) : utcDayKey(d);
    }
    return row[spec.groupBy];
  }

  function aggregate(rows, groupKeys, valueKey, op) {
    if (!Array.isArray(groupKeys)) groupKeys = [groupKeys];
    op = op || 'sum';
    const buckets = new Map();
    for (const row of rows) {
      const key = groupKeys.map(k => String(row[k] ?? '—')).join('|');
      let b = buckets.get(key);
      if (!b) {
        b = { __key: key, __values: {} };
        for (let i = 0; i < groupKeys.length; i++) b[groupKeys[i]] = row[groupKeys[i]] ?? '—';
        b._count = 0;
        b._sum = 0;
        buckets.set(key, b);
      }
      const weight = Number(row._count ?? row.requests ?? 1) || 1;
      b._count += weight;
      const v = Number(row[valueKey] || 0);
      if (!isNaN(v)) b._sum += v;
    }
    const out = Array.from(buckets.values());
    for (const b of out) {
      b._value = (op === 'count') ? b._count : (op === 'avg') ? (b._count ? b._sum / b._count : 0) : b._sum;
    }
    return out;
  }

  function aggregateMulti(rows, columns, groupKeys) {
    if (!Array.isArray(groupKeys)) groupKeys = [groupKeys];
    const buckets = new Map();
    for (const row of rows) {
      const key = groupKeys.map(k => String(row[k] ?? '—')).join('|');
      let b = buckets.get(key);
      if (!b) {
        b = { __key: key };
        for (const gk of groupKeys) b[gk] = row[gk] ?? null;
        for (const col of columns) {
          if (col.agg === 'computed') {
            b['_num_' + col.key] = 0;
            b['_den_' + col.key] = 0;
            continue;
          }
          if (col.agg === 'sum' || col.agg === 'avg' || col.agg === 'avg_all') b['_sum_' + col.key] = 0;
          if (col.agg === 'count' || col.agg === 'avg' || col.agg === 'avg_all') b['_count_' + col.key] = 0;
          if (col.agg === 'rate') {
            b['_num_' + col.key] = 0;
            b['_den_' + col.key] = 0;
          }
        }
        b._count = 0;
        buckets.set(key, b);
      }
      const weight = Number(row._count ?? row.requests ?? 1) || 1;
      b._count += weight;
      for (const col of columns) {
        if (col.agg === 'group') continue;
        const vKey = col.valueKey || col.key;
        const v = Number(row[vKey] || 0);
        if (col.agg === 'computed') {
          const n = Number(row[col.numerator] || 0);
          let d = Number(row[col.denominator] || 0);
          if (!d && col.denominator === 'requests') d = weight;
          b['_num_' + col.key] += isNaN(n) ? 0 : n;
          b['_den_' + col.key] += isNaN(d) ? 0 : d;
        }
        else if (col.agg === 'sum') b['_sum_' + col.key] += isNaN(v) ? 0 : v;
        else if (col.agg === 'count') {
          // count of rows where row[vKey] is truthy/present
          if (col.condition === 'truthy' ? row[vKey] : row[vKey] != null) b['_count_' + col.key] += weight;
          else if (col.condition === undefined) b['_count_' + col.key] += weight;
        }
        else if (col.agg === 'avg') {
          if (!isNaN(v) && v !== 0) {
            b['_sum_' + col.key] += v * weight;
            b['_count_' + col.key] += weight;
          }
        }
        else if (col.agg === 'avg_all') {
          b['_sum_' + col.key] += isNaN(v) ? 0 : v * weight;
          b['_count_' + col.key] += weight;
        }
        else if (col.agg === 'rate') {
          // numerator = count of rows where row[col.numerator] truthy/condition
          // denominator = total count
          const nField = col.numerator;
          if (row[nField]) b['_num_' + col.key] += weight;
          b['_den_' + col.key] += weight;
        }
      }
    }
    // finalize values
    const out = Array.from(buckets.values());
    for (const b of out) {
      for (const col of columns) {
        if (col.agg === 'group') {
          b[col.key] = b[col.key];
        } else if (col.agg === 'sum') {
          b[col.key] = b['_sum_' + col.key];
        } else if (col.agg === 'count') {
          b[col.key] = b['_count_' + col.key];
        } else if (col.agg === 'avg' || col.agg === 'avg_all') {
          b[col.key] = b['_count_' + col.key] ? b['_sum_' + col.key] / b['_count_' + col.key] : 0;
        } else if (col.agg === 'rate') {
          b[col.key] = b['_den_' + col.key] ? b['_num_' + col.key] / b['_den_' + col.key] : 0;
        }
      }
      // second pass: computed columns divide two already-finalized keys
      for (const col of columns) {
        if (col.agg === 'computed') {
          const n = b['_num_' + col.key] || b[col.numerator];
          const d = b['_den_' + col.key] || b[col.denominator];
          b[col.key] = (d && !isNaN(n) && !isNaN(d) && d !== 0) ? n / d : 0;
        }
      }
    }
    return out;
  }

  function fmtMoney(n) {
    if (n == null || isNaN(n)) return '—';
    if (Math.abs(n) >= 1) return '$' + n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    if (Math.abs(n) < 0.005) return '$' + n.toFixed(6);
    return '$' + n.toFixed(4);
  }
  function fmtInt(n) { if (n == null || isNaN(n)) return '—'; return Number(n).toLocaleString('en-US'); }
  function fmtPct(n) { if (n == null || isNaN(n)) return '—'; return (n * 100).toFixed(1) + '%'; }
  function fmtText(v) { return v == null ? '—' : String(v); }
  function fmtDatetime(s) {
    if (!s) return '—';
    try {
      const d = parseRequestDate(s);
      if (!d || isNaN(d.getTime())) return String(s);
      if (STATE.timezone === 'local') {
        return d.toLocaleString(undefined, {
          year: 'numeric',
          month: '2-digit',
          day: '2-digit',
          hour: '2-digit',
          minute: '2-digit',
          second: '2-digit',
          timeZoneName: 'short',
        });
      }
      return d.toISOString().replace('T', ' ').slice(0, 19) + 'Z';
    } catch (e) { return String(s); }
  }
  function fmtCell(value, format) {
    if (format === 'money') return fmtMoney(value);
    if (format === 'int') return fmtInt(value);
    if (format === 'pct') return fmtPct(value);
    if (format === 'datetime') return fmtDatetime(value);
    return fmtText(value);
  }

  function shortNum(n) {
    if (n == null || isNaN(n)) return '0';
    const abs = Math.abs(n);
    if (abs >= 1e9) return (n / 1e9).toFixed(1) + 'B';
    if (abs >= 1e6) return (n / 1e6).toFixed(1) + 'M';
    if (abs >= 1e3) return (n / 1e3).toFixed(1) + 'k';
    return String(Math.round(n));
  }

  function percentile(sortedArr, p) {
    if (!sortedArr.length) return 0;
    const idx = Math.ceil(sortedArr.length * p / 100) - 1;
    return sortedArr[Math.max(0, idx)];
  }

  function colorFor(series, colorMap) {
    if (colorMap && colorMap[series]) return colorMap[series];
    // hash series name into palette
    let h = 0;
    for (let i = 0; i < series.length; i++) h = (h * 31 + series.charCodeAt(i)) | 0;
    return PALETTE[Math.abs(h) % PALETTE.length];
  }

  // ─── KPIs ────────────────────────────────────────────────────────────────
  function renderKpis(rows) {
    const rowWeight = r => Number(r._count ?? r.requests ?? 1) || 1;
    const rollupCount = (r, key, fallbackStatus) => {
      if (r[key] !== undefined && r[key] !== null) return Number(r[key]) || 0;
      return r.cost_status === fallbackStatus ? rowWeight(r) : 0;
    };
    const pricedCountValue = r => {
      if (r.kpi_priced_requests !== undefined && r.kpi_priced_requests !== null) return Number(r.kpi_priced_requests) || 0;
      if (r.priced_requests !== undefined && r.priced_requests !== null) return Number(r.priced_requests) || 0;
      if (r.cost_status !== undefined && r.cost_status !== null) return ['priced', 'partial_priced'].includes(r.cost_status) ? rowWeight(r) : 0;
      return rowWeight(r);
    };
    const pricedMetricValue = (r, kpiKey, fallbackKey) => {
      if (r[kpiKey] !== undefined && r[kpiKey] !== null) return Number(r[kpiKey]) || 0;
      if (r.cost_status !== undefined && r.cost_status !== null && !['priced', 'partial_priced'].includes(r.cost_status)) return 0;
      return Number(r[fallbackKey]) || 0;
    };
    const spendValue = r => pricedMetricValue(r, 'kpi_total_cost_usd', 'total_cost_usd');
    const inputTokenValue = r => pricedMetricValue(r, 'kpi_total_input_tokens', 'total_input_tokens');
    const outputTokenValue = r => pricedMetricValue(r, 'kpi_total_output_tokens', 'total_output_tokens');
    const totalCost = rows.reduce((s, r) => s + spendValue(r), 0);
    const totalInput = rows.reduce((s, r) => s + inputTokenValue(r), 0);
    const totalOutput = rows.reduce((s, r) => s + outputTokenValue(r), 0);
    const totalReqs = rows.reduce((s, r) => s + rowWeight(r), 0);
    const priced = rows.reduce((s, r) => s + pricedCountValue(r), 0);
    const usageMissing = rows.reduce((s, r) => s + rollupCount(r, 'usage_missing_requests', 'usage_missing'), 0);
    const noBillableUsage = rows.reduce((s, r) => s + rollupCount(r, 'no_billable_usage_requests', 'no_billable_usage'), 0);
    const utility = rows.reduce((s, r) => {
      if (r.utility_requests !== undefined && r.utility_requests !== null) return s + (Number(r.utility_requests) || 0);
      return s + (Number(r.usage_not_applicable_requests) || rollupCount(r, 'utility_requests', 'utility_endpoint'));
    }, 0);
    const unsupported = rows.reduce((s, r) => s + rollupCount(r, 'unsupported_requests', 'unsupported_api_path'), 0);
    const pricingUnavailable = rows.reduce((s, r) => s + rollupCount(r, 'pricing_unavailable_requests', 'pricing_unavailable'), 0);
    const errors = rows.reduce((s, r) => s + (r.error_requests !== undefined ? (Number(r.error_requests) || 0) : (r.had_error ? rowWeight(r) : 0)), 0);
    const pricingExpectedReqs = priced + usageMissing + pricingUnavailable;
    const pricedPct = pricingExpectedReqs ? (priced / pricingExpectedReqs * 100).toFixed(0) : '0';

    // Rollup rows keep latency as sums/counts, so the KPI reports a weighted average.
    const latencySum = rows.reduce((s, r) => s + (Number(r.latency_ms_sum) || 0), 0);
    const latencyCount = rows.reduce((s, r) => s + (Number(r.latency_ms_count) || 0), 0);
    const avgLatency = latencyCount ? latencySum / latencyCount : 0;
    const fmtMs = ms => ms >= 1000 ? (ms/1000).toFixed(1)+'s' : Math.round(ms)+'ms';

    // Top model
    const modelCost = {}, modelReqs = {};
    for (const r of rows) {
      const m = r.model || r.billing_model || 'unknown';
      modelCost[m] = (modelCost[m] || 0) + spendValue(r);
      modelReqs[m] = (modelReqs[m] || 0) + pricedCountValue(r);
    }
    const topMC = Object.entries(modelCost).sort((a,b) => b[1]-a[1])[0] || ['—', 0];
    const topMR = Object.entries(modelReqs).sort((a,b) => b[1]-a[1])[0] || ['—', 0];
    const topMCReqs = modelReqs[topMC[0]] || 0;
    const topMRCost = modelCost[topMR[0]] || 0;

    const clientCost = {};
    for (const r of rows) {
      const c = r.client_family || 'unknown';
      clientCost[c] = (clientCost[c] || 0) + spendValue(r);
    }
    const topClients = Object.entries(clientCost)
      .filter(([, cost]) => cost > 0)
      .sort((a,b) => b[1]-a[1])
      .slice(0, 3);
    const topClientHint = topClients.length
      ? kpiListHtml(topClients.map(([client, cost]) => [client, fmtMoney(cost)]))
      : 'no priced client spend';

    // Top agent (room_name for room traffic, participant_name for direct API)
    const agentCost = {}, agentReqs = {};
    for (const r of rows) {
      const a = r.room_name || r.participant_name || 'direct';
      agentCost[a] = (agentCost[a] || 0) + spendValue(r);
      agentReqs[a] = (agentReqs[a] || 0) + rowWeight(r);
    }
    const topAC = Object.entries(agentCost).sort((a,b) => b[1]-a[1])[0] || ['—', 0];
    const topAR = Object.entries(agentReqs).sort((a,b) => b[1]-a[1])[0] || ['—', 0];

    set('kpi-spend-value', fmtMoney(totalCost));
    setHtml('kpi-spend-hint', topClientHint);
    set('kpi-reqs-value', fmtInt(totalReqs));
    setHtml('kpi-reqs-hint', kpiListHtml([
      ['Priced', fmtInt(priced) + ' (' + pricedPct + '% expected)'],
      ['Missing usage', fmtInt(usageMissing)],
      ['No billable usage', fmtInt(noBillableUsage)],
      ['Utility/no usage expected', fmtInt(utility)],
      ['Unsupported or unpriced', fmtInt(unsupported + pricingUnavailable)],
    ]));
    set('kpi-tokens-value', shortNum(totalInput + totalOutput));
    set('kpi-tokens-hint', shortNum(totalInput) + ' in · ' + shortNum(totalOutput) + ' out');
    set('kpi-latency-value', avgLatency ? fmtMs(avgLatency) : '—');
    set('kpi-latency-hint', latencyCount ? 'weighted average' : '');
    set('kpi-errors-value', fmtInt(errors));
    set('kpi-errors-hint', (totalReqs ? (errors / totalReqs * 100).toFixed(1) : '0') + '% error rate');
    set('kpi-top-model-cost-value', '');
    setHtml('kpi-top-model-cost-hint',
      '<div class="kpi-mini">' +
        '<div class="kpi-mini-row">' +
          '<div class="kpi-mini-label">Spend leader</div>' +
          '<div class="kpi-mini-model" title="' + escapeHtml(topMC[0]) + '">' + escapeHtml(topMC[0]) + '</div>' +
          '<div class="kpi-mini-metrics">' +
            '<span class="kpi-mini-metric"><span>Spend</span><strong>' + fmtMoney(topMC[1]) + '</strong></span>' +
            '<span class="kpi-mini-metric"><span>Requests</span><strong>' + fmtInt(topMCReqs) + '</strong></span>' +
          '</div>' +
        '</div>' +
        '<div class="kpi-mini-row">' +
          '<div class="kpi-mini-label">Volume leader</div>' +
          '<div class="kpi-mini-model" title="' + escapeHtml(topMR[0]) + '">' + escapeHtml(topMR[0]) + '</div>' +
          '<div class="kpi-mini-metrics">' +
            '<span class="kpi-mini-metric"><span>Spend</span><strong>' + fmtMoney(topMRCost) + '</strong></span>' +
            '<span class="kpi-mini-metric"><span>Requests</span><strong>' + fmtInt(topMR[1]) + '</strong></span>' +
          '</div>' +
        '</div>' +
      '</div>'
    );
    set('kpi-top-agent-cost-value', topAC[0]);
    set('kpi-top-agent-cost-hint', fmtMoney(topAC[1]) + ' total');
    set('kpi-top-agent-reqs-value', topAR[0]);
    set('kpi-top-agent-reqs-hint', fmtInt(topAR[1]) + ' requests');
  }
  function set(id, v) { const el = document.getElementById(id); if (el) el.textContent = v; }
  function setHtml(id, v) { const el = document.getElementById(id); if (el) el.innerHTML = v; }
  function kpiListHtml(items) {
    return '<div class="kpi-list">' + items.map(([label, value]) =>
      '<div class="kpi-list-row">' +
        '<span class="kpi-list-label" title="' + escapeHtml(label) + '">' + escapeHtml(label) + '</span>' +
        '<span class="kpi-list-value">' + escapeHtml(value) + '</span>' +
      '</div>'
    ).join('') + '</div>';
  }

  // ─── Charts ──────────────────────────────────────────────────────────────
  function renderChart(spec, rows) {
    const canvas = document.getElementById(spec.id);
    if (!canvas) return;
    const chartRows = spec.preFilterKey ? rows.filter(r => r[spec.preFilterKey]) : rows;
    let labels, datasets;
    if (spec.valueKeys && spec.valueKeys.length) {
      const xs = Array.from(new Set(chartRows.map(r => String(chartGroupValue(r, spec) ?? '—')))).sort();
      const bySeries = {};
      const countBySeries = {};
      for (const series of spec.valueKeys) bySeries[series.key] = {};
      for (const series of spec.valueKeys) countBySeries[series.key] = {};
      for (const r of chartRows) {
        const x = String(chartGroupValue(r, spec) ?? '—');
        const weight = Number(r._count ?? r.requests ?? 1) || 1;
        for (const series of spec.valueKeys) {
          const v = Number(r[series.key] || 0);
          bySeries[series.key][x] = (bySeries[series.key][x] || 0) + (isNaN(v) ? 0 : v);
          countBySeries[series.key][x] = (countBySeries[series.key][x] || 0) + weight;
        }
      }
      labels = xs;
      datasets = spec.valueKeys.map((series, idx) => ({
        label: series.label || series.key,
        data: xs.map(x => spec.op === 'avg' ? ((countBySeries[series.key][x] || 0) ? (bySeries[series.key][x] || 0) / countBySeries[series.key][x] : 0) : (bySeries[series.key][x] || 0)),
        backgroundColor: series.color || colorFor(series.label || series.key, spec.colorMap || {}),
        borderColor: series.color || colorFor(series.label || series.key, spec.colorMap || {}),
      }));
    } else if (spec.colorBy) {
      // grouped/stacked: x = groupBy, series = colorBy
      const sKey = spec.colorBy;
      const xs = Array.from(new Set(chartRows.map(r => String(chartGroupValue(r, spec) ?? '—')))).sort();
      const seriesNames = Array.from(new Set(chartRows.map(r => String(r[sKey] ?? '—'))));
      const map = {};
      for (const s of seriesNames) map[s] = {};
      for (const r of chartRows) {
        const x = String(chartGroupValue(r, spec) ?? '—');
        const s = String(r[sKey] ?? '—');
        const v = spec.valueKey === '_count'
          ? (Number(r._count ?? r.requests ?? 1) || 1)
          : Number(r[spec.valueKey] || 0);
        map[s][x] = (map[s][x] || 0) + (isNaN(v) ? 0 : v);
      }
      labels = xs;
      datasets = seriesNames.map(s => ({
        label: s,
        data: xs.map(x => map[s][x] || 0),
        backgroundColor: colorFor(s, spec.colorMap),
        borderColor: colorFor(s, spec.colorMap),
      }));
    } else {
      const rowsForChart = spec.timeAxis && spec.groupBy === 'day'
        ? chartRows.map(r => ({ ...r, day: chartGroupValue(r, spec) }))
        : chartRows;
      const agg = aggregate(rowsForChart, spec.groupBy, spec.valueKey, spec.op);
      agg.sort((a, b) => spec.timeAxis ? String(a[spec.groupBy]).localeCompare(String(b[spec.groupBy])) : b._value - a._value);
      labels = agg.map(b => String(b[spec.groupBy] ?? '—'));
      datasets = [{
        label: spec.valueKey || 'count',
        data: agg.map(b => b._value),
        backgroundColor: agg.map((b, i) => colorFor(String(b[spec.groupBy] ?? '—'), spec.colorMap)),
      }];
    }
    const config = {
      type: spec.chartType,
      data: { labels, datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        indexAxis: spec.indexAxis || 'x',
        interaction: { mode: 'index', intersect: false, axis: spec.indexAxis === 'y' ? 'y' : 'x' },
        plugins: {
          legend: { display: !!spec.colorBy || !!(spec.valueKeys && spec.valueKeys.length), position: 'top', labels: { boxWidth: 12, font: { size: 11 } } },
          tooltip: {
            mode: 'index',
            intersect: false,
            callbacks: {
              title: (items) => items.length ? formatTooltipTitle(items[0].label, spec) : '',
              ...(spec.tooltipTotal ? {
              footer: (items) => {
                const total = items.reduce((s, i) => s + (spec.indexAxis === 'y' ? (i.parsed.x || 0) : (i.parsed.y || 0)), 0);
                return 'Total: ' + (spec.tooltipFormat === 'money' ? fmtMoney(total) : fmtInt(total));
              },
              } : {}),
            },
          },
        },
        scales: spec.chartType === 'doughnut' || spec.chartType === 'pie' ? {} : {
          x: {
            stacked: !!spec.stacked,
            beginAtZero: spec.indexAxis === 'y',
            grid: { display: spec.indexAxis === 'y', color: '#f3f4f6' },
            ticks: { autoSkip: spec.indexAxis !== 'y', maxRotation: 0, font: { size: 10 }, callback: function(value) { return formatAxisLabel(this.getLabelForValue(value), spec); } },
            title: { display: !!spec.valueLabel && spec.indexAxis === 'y', text: spec.valueLabel, font: { size: 11 } },
          },
          y: {
            stacked: !!spec.stacked,
            beginAtZero: spec.indexAxis !== 'y',
            grid: { display: spec.indexAxis !== 'y', color: '#f3f4f6' },
            ticks: { autoSkip: false, font: { size: 10 }, callback: function(value) { return formatAxisLabel(this.getLabelForValue(value), spec); } },
            title: { display: !!spec.valueLabel && spec.indexAxis !== 'y', text: spec.valueLabel, font: { size: 11 } },
          },
        },
        onClick: spec.clickToFilter ? (evt, els, chart) => {
          if (!els.length) return;
          const el = els[0];
          const label = chart.data.labels[el.index];
          if (!label || label === '—') return;
          if (spec.timeAxis) setRangeFromTimeLabel(label, spec);
          else setFilter(spec.groupBy, label);
        } : undefined,
      },
    };
    if (CHART_INSTANCES[spec.id]) {
      CHART_INSTANCES[spec.id].data = config.data;
      CHART_INSTANCES[spec.id].options = config.options;
      CHART_INSTANCES[spec.id].update('none');
    } else {
      CHART_INSTANCES[spec.id] = new Chart(canvas, config);
    }
  }

  // ─── Tables ──────────────────────────────────────────────────────────────
  function renderTable(spec, rows) {
    const tableEl = document.getElementById(spec.id);
    if (!tableEl) return;
    const tbody = tableEl.querySelector('tbody');
    const tableRows = spec.preFilterKey ? rows.filter(r => r[spec.preFilterKey]) : rows;
    const agg = aggregateMulti(tableRows, spec.columns, spec.groupBy);
    const sortKey = (TABLE_SORT_STATE[spec.id] && TABLE_SORT_STATE[spec.id].key) || spec.sortBy;
    const sortDesc = TABLE_SORT_STATE[spec.id] ? TABLE_SORT_STATE[spec.id].desc : spec.sortDesc;
    agg.sort((a, b) => {
      const av = a[sortKey];
      const bv = b[sortKey];
      if (typeof av === 'number' && typeof bv === 'number') return sortDesc ? bv - av : av - bv;
      return sortDesc ? String(bv).localeCompare(String(av)) : String(av).localeCompare(String(bv));
    });
    const limited = agg.slice(0, spec.limit || 50);
    const badgeCols = new Set(spec.badgeColumns || []);
    tbody.innerHTML = limited.map(row => {
      const cells = spec.columns.map(col => {
        const v = row[col.key];
        if (badgeCols.has(col.key) && typeof v === 'string') {
          return `<td><span class="badge ${escapeHtml(v)}">${escapeHtml(v)}</span></td>`;
        }
        const num = col.format === 'money' || col.format === 'int' || col.format === 'pct';
        return `<td${num ? ' class="num"' : ''}>${escapeHtml(fmtCell(v, col.format))}</td>`;
      }).join('');
      const clickable = spec.clickToFilter ? ' class="clickable" data-filter="' + escapeHtml(JSON.stringify(spec.groupBy.map(g => [g, row[g]]))) + '"' : '';
      return `<tr${clickable}>${cells}</tr>`;
    }).join('');
    // update sort arrows
    tableEl.querySelectorAll('th').forEach(th => {
      th.classList.remove('sortable-asc', 'sortable-desc');
      if (th.dataset.key === sortKey) th.classList.add(sortDesc ? 'sortable-desc' : 'sortable-asc');
    });
  }

  function renderDetail(spec, rows) {
    const tableEl = document.getElementById(spec.id);
    if (!tableEl) return;
    const tbody = tableEl.querySelector('tbody');
    const detailRows = spec.preFilterKey ? rows.filter(r => r[spec.preFilterKey]) : rows;
    const sortKey = (TABLE_SORT_STATE[spec.id] && TABLE_SORT_STATE[spec.id].key) || spec.sortBy || 'total_cost_usd';
    const sortDesc = TABLE_SORT_STATE[spec.id] ? TABLE_SORT_STATE[spec.id].desc : (spec.sortDesc !== false);
    const sorted = detailRows.slice().sort((a, b) => {
      const av = a[sortKey];
      const bv = b[sortKey];
      if (typeof av === 'number' && typeof bv === 'number') return sortDesc ? bv - av : av - bv;
      return sortDesc ? String(bv ?? '').localeCompare(String(av ?? '')) : String(av ?? '').localeCompare(String(bv ?? ''));
    });
    const limited = sorted.slice(0, spec.limit || 50);
    tbody.innerHTML = limited.map(row => {
      const cells = spec.columns.map(col => {
        const v = row[col.key];
        if (col.badge && typeof v === 'string') {
          return `<td><span class="badge ${escapeHtml(v)}">${escapeHtml(v)}</span></td>`;
        }
        const num = col.format === 'money' || col.format === 'int' || col.format === 'pct';
        return `<td${num ? ' class="num"' : ''}>${escapeHtml(fmtCell(v, col.format))}</td>`;
      }).join('');
      return `<tr class="copyable-request" data-request-id="${escapeHtml(row.request_id || '')}" title="click to copy request_id">${cells}</tr>`;
    }).join('');
    tableEl.querySelectorAll('th').forEach(th => {
      th.classList.remove('sortable-asc', 'sortable-desc');
      if (th.dataset.key === sortKey) th.classList.add(sortDesc ? 'sortable-desc' : 'sortable-asc');
    });
  }

  function installDetailCopyHandlers() {
    document.querySelectorAll('table.detail tbody').forEach(tbody => {
      if (tbody.dataset.copyHandlerInstalled === 'true') return;
      tbody.dataset.copyHandlerInstalled = 'true';
      tbody.addEventListener('click', event => {
        const row = event.target.closest('tr.copyable-request');
        if (!row || !row.dataset.requestId) return;
        if (!navigator.clipboard || !navigator.clipboard.writeText) return;
        navigator.clipboard.writeText(row.dataset.requestId).catch(() => {});
      });
    });
  }

  function escapeHtml(s) {
    if (s == null) return '';
    return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  // ─── State mutations ─────────────────────────────────────────────────────
  function setRange(r) {
    if (SERVER_SIDE_RANGES) {
      navigateToServerRange(r);
      return;
    }
    STATE.dateRange = r;
    document.querySelectorAll('.rangebtn').forEach(b => b.classList.toggle('active', b.dataset.range === r));
    renderAll();
  }
  function setTimezone(tz) {
    STATE.timezone = tz === 'local' ? 'local' : 'utc';
    document.querySelectorAll('.tzbtn').forEach(b => b.classList.toggle('active', b.dataset.timezone === STATE.timezone));
    const label = document.getElementById('range-label');
    if (label) {
      const prefix = SERVER_SIDE_RANGES ? 'Loaded range' : 'Range';
      label.textContent = STATE.timezone === 'utc' ? prefix + ' (UTC):' : prefix + ' (local):';
    }
    renderAll();
  }
  function setCustomRange(start, end) {
    if (SERVER_SIDE_RANGES) {
      navigateToServerRange('custom', start, end);
      return;
    }
    STATE.dateRange = { start, end };
    document.querySelectorAll('.rangebtn').forEach(b => b.classList.remove('active'));
    renderAll();
  }
  function navigateToServerRange(range, start, end) {
    const url = new URL(window.location.href);
    url.searchParams.delete('days');
    url.searchParams.set('range', range);
    if (range === 'custom') {
      url.searchParams.set('start', start);
      url.searchParams.set('end', end);
    } else {
      url.searchParams.delete('start');
      url.searchParams.delete('end');
    }
    window.location.href = url.toString();
  }
  function setFilter(dim, value) {
    STATE.filters[dim] = value;
    syncDropdowns();
    renderAll();
  }
  function clearFilter(dim) {
    delete STATE.filters[dim];
    syncDropdowns();
    renderAll();
  }
  function clearAllFilters() {
    STATE.filters = {};
    syncDropdowns();
    renderAll();
  }
  function syncDropdowns() {
    document.querySelectorAll('select[data-dim]').forEach(sel => {
      const dim = sel.dataset.dim;
      sel.value = STATE.filters[dim] || '';
    });
  }
  function renderChips() {
    const container = document.getElementById('filter-chips');
    container.innerHTML = '';
    for (const [k, v] of Object.entries(STATE.filters)) {
      const chip = document.createElement('span');
      chip.className = 'filterchip';
      chip.textContent = `${k}=${v}`;
      chip.addEventListener('click', () => clearFilter(k));
      container.appendChild(chip);
    }
  }

  // ─── Event wiring ────────────────────────────────────────────────────────
  function populateFilterDropdowns() {
    document.querySelectorAll('select[data-dim]').forEach(sel => {
      const dim = sel.dataset.dim;
      const values = Array.from(new Set(STATE.rows.map(r => r[dim]).filter(v => v != null && v !== ''))).sort();
      for (const v of values) {
        const opt = document.createElement('option');
        opt.value = v;
        opt.textContent = v;
        sel.appendChild(opt);
      }
    });
  }
  function wireRangeButtons() {
    document.querySelectorAll('.rangebtn').forEach(b => b.addEventListener('click', () => setRange(b.dataset.range)));
  }
  function wireTimezoneButtons() {
    document.querySelectorAll('.tzbtn').forEach(b => b.addEventListener('click', () => setTimezone(b.dataset.timezone)));
  }
  function wireRangeApply() {
    const btn = document.getElementById('range-apply');
    if (!btn) return;
    btn.addEventListener('click', () => {
      const s = document.getElementById('range-start').value;
      const e = document.getElementById('range-end').value;
      if (s && e) setCustomRange(s, e);
    });
  }
  function wireFilterDropdowns() {
    document.querySelectorAll('select[data-dim]').forEach(sel => {
      sel.addEventListener('change', () => {
        if (sel.value) setFilter(sel.dataset.dim, sel.value);
        else clearFilter(sel.dataset.dim);
      });
    });
  }
  function wireClearFilters() {
    const btn = document.getElementById('filter-clear');
    if (btn) btn.addEventListener('click', clearAllFilters);
  }
  function wireSortHandlers() {
    document.addEventListener('click', e => {
      if (e.target.tagName === 'TH' && e.target.dataset.key) {
        const table = e.target.closest('table');
        if (!table || !table.id) return;
        const key = e.target.dataset.key;
        const prev = TABLE_SORT_STATE[table.id] || {};
        const desc = prev.key === key ? !prev.desc : true;
        TABLE_SORT_STATE[table.id] = { key, desc };
        renderAll();
      }
      if (e.target.closest('tr.clickable')) {
        const tr = e.target.closest('tr.clickable');
        try {
          const filters = JSON.parse(tr.dataset.filter);
          for (const [k, v] of filters) {
            if (v != null && v !== '') STATE.filters[k] = v;
          }
          syncDropdowns();
          renderAll();
        } catch (err) { /* ignore */ }
      }
    });
  }

  // ─── Tab switching ───────────────────────────────────────────────────────
  function wireTabs() {
    document.querySelectorAll('.tab[data-tab]').forEach(btn => {
      btn.addEventListener('click', () => {
        document.querySelectorAll('.tab').forEach(b => b.classList.remove('active'));
        document.querySelectorAll('.tab-content').forEach(c => c.classList.add('hidden'));
        btn.classList.add('active');
        const content = document.getElementById('tab-' + btn.dataset.tab);
        if (content) {
          content.classList.remove('hidden');
          requestAnimationFrame(() => {
            const rows = applyFilters(STATE.rows);
            for (const spec of CHART_SPECS) renderChart(spec, rows);
          });
        }
      });
    });
  }

  // ─── Render loop ─────────────────────────────────────────────────────────
  function renderAll() {
    const rows = applyFilters(STATE.rows);
    const detailRows = applyFilters(STATE.detailRows);
    renderKpis(rows);
    for (const spec of CHART_SPECS) renderChart(spec, rows);
    for (const spec of TABLE_SPECS) renderTable(spec, rows);
    for (const spec of DETAIL_SPECS) renderDetail(spec, detailRows);
    renderChips();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
"""
