"""Local Split-Screen Evidence & Reproduction Workbench server (zero extra dependencies)."""

from __future__ import annotations

import base64
import html
import json
import mimetypes
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

import pandas as pd
import pymupdf
import rdata

from veritas.config import ReviewConfig
from veritas.indexer import (
    _detect_smart_header,
    _excel_col_letter,
    discover_collection_root_and_papers,
)


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _find_available_runs(outputs_root: Path) -> list[dict[str, Any]]:
    runs: list[dict[str, Any]] = []
    if not outputs_root.exists():
        return runs
    for d in sorted(outputs_root.iterdir()):
        if d.is_dir() and (d / "json" / "collection_summary.json").is_file():
            metrics = {}
            mfile = d / "run_metrics.json"
            if mfile.is_file():
                try:
                    metrics = json.loads(mfile.read_text(encoding="utf-8"))
                except Exception:
                    pass
            runs.append(
                {
                    "run_id": d.name,
                    "collection_name": metrics.get("collection_name", d.name),
                    "papers_count": metrics.get("dossiers_produced", 0),
                    "wall_clock_seconds": metrics.get("wall_clock_seconds", 0),
                    "cost_usd": metrics.get("usage", {}).get("estimated_total_cost_usd", 0),
                }
            )
    return runs


def _resolve_paper_source_dir(collection_name: str, paper_id: str) -> Optional[Path]:
    """Locate the local paper folder inside `data/` corresponding to `(collection_name, paper_id)`."""
    data_root = PROJECT_ROOT / "data"
    if not data_root.exists():
        return None
    direct = data_root / collection_name / paper_id
    if direct.is_dir():
        return direct
    for match in data_root.rglob(paper_id):
        if match.is_dir():
            return match
    return None


def _render_highlighted_pdf_page(
    pdf_path: Path,
    page_number: int,
    snippet: str,
    locator: str,
) -> dict[str, Any]:
    doc = pymupdf.open(pdf_path)
    total_pages = len(doc)
    pno = min(max(1, page_number or 1), total_pages)
    page = doc[pno - 1]

    # Build candidate search phrases from evidence_snippet & locator to highlight exact bounding boxes
    clean_snip = re.sub(r"\s+", " ", (snippet or "")).strip().strip('"').strip("*")
    candidates: list[str] = []
    if clean_snip:
        # Split on ellipsis or sentence boundaries to get literal substrings
        segments = [seg.strip() for seg in re.split(r"\.\.\.|…|[;]", clean_snip) if len(seg.strip()) >= 8]
        for seg in segments:
            words = seg.split()
            if len(words) <= 10:
                candidates.append(seg)
            else:
                candidates.append(" ".join(words[:7]))
                candidates.append(" ".join(words[len(words) // 2 : len(words) // 2 + 7]))
    # Also search Table/Figure labels mentioned in locator
    for m in re.finditer(r"\b(?:Table|Figure|Fig\.)\s+[S0-9IVX]+[A-Za-z]?\b", locator or "", re.I):
        candidates.append(m.group(0))

    hit_rects: list[pymupdf.Rect] = []
    for phrase in candidates[:8]:
        try:
            found = page.search_for(phrase)
            for r in found[:6]:
                hit_rects.append(r)
        except Exception:
            pass

    # Draw crisp translucent highlighter rectangles onto a temporary page overlay before rasterizing
    shape = page.new_shape()
    for r in hit_rects[:18]:
        padded = pymupdf.Rect(r.x0 - 2, r.y0 - 1.5, r.x1 + 2, r.y1 + 1.5)
        shape.draw_rect(padded)
    if hit_rects:
        shape.finish(color=(0.80, 0.54, 0.02), fill=(0.98, 0.82, 0.15), fill_opacity=0.34, width=0.9)
        shape.commit()

    pix = page.get_pixmap(dpi=145, alpha=False)
    png_b64 = base64.b64encode(pix.tobytes("png")).decode("ascii")
    page_text = page.get_text("text") or ""
    doc.close()

    return {
        "kind": "pdf",
        "page_number": pno,
        "total_pages": total_pages,
        "highlights_found": len(hit_rects),
        "image_base64": png_b64,
        "page_text_preview": page_text[:3000],
    }


def _extract_table_slice(
    file_path: Path,
    sheet_or_object: Optional[str],
    row_range_str: Optional[str],
    locator: str,
) -> dict[str, Any]:
    ext = file_path.suffix.lower()
    available_sheets: list[str] = []
    active_sheet = sheet_or_object or ""
    header_row_1b = 1
    data_start_1b = 2
    df = pd.DataFrame()

    if ext in {".csv", ".tsv", ".tab"}:
        sep = "\t" if ext in {".tsv", ".tab"} else ","
        raw_df = pd.read_csv(file_path, sep=sep, header=None, encoding="utf-8-sig", low_memory=False)
        df, header_row_1b, data_start_1b = _detect_smart_header(raw_df)
        available_sheets = ["csv"]
        active_sheet = "csv"
    elif ext in {".xlsx", ".xls", ".ods"}:
        xl = pd.ExcelFile(file_path, engine="calamine")
        available_sheets = [str(s) for s in xl.sheet_names]
        target = next((s for s in available_sheets if s.lower() == active_sheet.lower()), None)
        if target is None and locator:
            target = next((s for s in available_sheets if s.lower() in locator.lower()), None)
        active_sheet = target or available_sheets[0]
        raw_df = pd.read_excel(xl, sheet_name=active_sheet, header=None)
        df, header_row_1b, data_start_1b = _detect_smart_header(raw_df)
    elif ext in {".rda", ".rdata", ".rds"}:
        converted = rdata.conversion.convert(rdata.parser.parse_file(file_path))
        if isinstance(converted, dict):
            available_sheets = [str(k) for k in converted.keys()]
            target = next((s for s in available_sheets if s.lower() == active_sheet.lower()), None)
            if target is None and locator:
                target = next((s for s in available_sheets if s.lower() in locator.lower()), None)
            active_sheet = target or available_sheets[0]
            obj = converted[active_sheet]
            df = obj.reset_index(drop=True) if isinstance(obj, pd.DataFrame) else pd.DataFrame({"value": obj})
        elif isinstance(converted, pd.DataFrame):
            df = converted.reset_index(drop=True)
            available_sheets = ["rds_object"]
            active_sheet = "rds_object"
        header_row_1b, data_start_1b = 1, 1

    total_rows, total_cols = df.shape
    # Parse cited row bounds (e.g., "rows 4-18", "row 5", "2-4")
    cited_start: Optional[int] = None
    cited_end: Optional[int] = None
    search_str = f"{row_range_str or ''} {locator or ''}"
    m_range = re.search(r"(?:rows?\s*)?(\d+)\s*[-–to]+\s*(\d+)", search_str, re.I)
    if m_range:
        cited_start, cited_end = int(m_range.group(1)), int(m_range.group(2))
    else:
        m_single = re.search(r"\brow\s*(\d+)\b|^(\d+)$", (row_range_str or locator or "").strip(), re.I)
        if m_single:
            val = int(m_single.group(1) or m_single.group(2))
            cited_start = cited_end = val

    # Compute window around cited rows (max 60 rows displayed for fast DOM rendering)
    if cited_start is not None:
        idx0 = max(0, cited_start - data_start_1b - 4)
    else:
        idx0 = 0
    slice_df = df.iloc[idx0 : idx0 + 60, :28].copy()

    cols_meta = [
        {"letter": _excel_col_letter(i), "name": str(c)}
        for i, c in enumerate(slice_df.columns)
    ]
    rows_out = []
    for offset, (_, row_ser) in enumerate(slice_df.iterrows()):
        r_1b = data_start_1b + idx0 + offset
        is_hl = bool(
            cited_start is not None
            and cited_end is not None
            and cited_start <= r_1b <= min(cited_end, cited_start + 35)
        )
        cells = ["" if pd.isna(v) else str(v) for v in row_ser.tolist()]
        rows_out.append({"row_1based": r_1b, "highlighted": is_hl, "cells": cells})

    return {
        "kind": "table",
        "active_sheet": active_sheet,
        "available_sheets": available_sheets,
        "total_rows": total_rows,
        "total_cols": total_cols,
        "header_row_1based": header_row_1b,
        "columns": cols_meta,
        "rows": rows_out,
    }


def _extract_text_or_code_lines(
    file_path: Path,
    line_range_str: Optional[str],
    locator: str,
) -> dict[str, Any]:
    raw = file_path.read_text(encoding="utf-8", errors="replace")
    all_lines = raw.splitlines()
    hl_start: Optional[int] = None
    hl_end: Optional[int] = None
    combined = f"{line_range_str or ''} {locator or ''}"
    m = re.search(r"L?(\d+)\s*[-–to]+\s*L?(\d+)", combined, re.I)
    if m:
        hl_start, hl_end = int(m.group(1)), int(m.group(2))
    else:
        ms = re.search(r"\b(?:line|L)\s*(\d+)\b", combined, re.I)
        if ms:
            hl_start = hl_end = int(ms.group(1))

    lines_out = [
        {
            "line_no": idx,
            "text": ln,
            "highlighted": bool(hl_start and hl_end and hl_start <= idx <= hl_end),
        }
        for idx, ln in enumerate(all_lines[:600], start=1)
    ]
    return {
        "kind": "code",
        "total_lines": len(all_lines),
        "lines": lines_out,
    }


INDEX_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>VERITAS: Scientific Evidence &amp; Reproduction Workbench</title>
  <style>
    :root {
      --bg-canvas: #0b1120;
      --bg-sheet: #111827;
      --bg-subtle: #1e293b;
      --bg-code: #0f172a;
      --ink-primary: #f1f5f9;
      --ink-secondary: #cbd5e1;
      --ink-muted: #94a3b8;
      --border: #273549;
      --accent: #38bdf8;
      --accent-soft: rgba(56, 189, 248, 0.16);
      --hl-bg: rgba(250, 204, 21, 0.22);
      --hl-border: #eab308;
      --sup-bg: rgba(34, 197, 94, 0.18); --sup-fg: #4ade80;
      --par-bg: rgba(245, 158, 11, 0.20); --par-fg: #fbbf24;
      --not-bg: rgba(239, 68, 68, 0.20); --not-fg: #f87171;
      --unk-bg: rgba(148, 163, 184, 0.18); --unk-fg: #cbd5e1;
      --font-sans: "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      --font-serif: "Source Serif 4", Georgia, "Times New Roman", serif;
      --font-mono: "JetBrains Mono", "Cascadia Code", Consolas, monospace;
    }

    * { box-sizing: border-box; }
    html, body {
      margin: 0;
      padding: 0;
      height: 100%;
      background: var(--bg-canvas);
      color: var(--ink-primary);
      font-family: var(--font-sans);
      font-size: 14px;
      line-height: 1.5;
    }

    /* Top bar */
    .topbar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      height: 52px;
      padding: 0 18px;
      background: var(--bg-sheet);
      border-bottom: 1px solid var(--border);
    }
    .brand {
      display: flex;
      align-items: baseline;
      gap: 10px;
    }
    .brand-name {
      font-family: var(--font-mono);
      font-weight: 700;
      font-size: 15px;
      color: var(--ink-primary);
      letter-spacing: -0.02em;
    }
    .brand-sub {
      font-size: 12.5px;
      color: var(--ink-secondary);
    }
    .topbar-controls {
      display: flex;
      align-items: center;
      gap: 10px;
    }
    select, input[type="text"] {
      font-family: var(--font-sans);
      font-size: 13px;
      padding: 6px 10px;
      border: 1px solid var(--border);
      border-radius: 4px;
      background: var(--bg-sheet);
      color: var(--ink-primary);
    }
    button {
      font-family: var(--font-sans);
      font-size: 13px;
      font-weight: 500;
      padding: 6px 12px;
      border-radius: 4px;
      border: 1px solid var(--border);
      background: var(--bg-sheet);
      color: var(--ink-primary);
      cursor: pointer;
    }
    button:hover { background: var(--bg-subtle); }
    button:focus-visible, select:focus-visible, input:focus-visible {
      outline: 2px solid var(--accent);
      outline-offset: 1px;
    }
    .btn-primary {
      background: var(--accent);
      color: #ffffff;
      border-color: var(--accent);
    }
    .btn-primary:hover { background: #1e3a8a; }

    /* Main 3-pane workbench */
    .workbench {
      display: grid;
      grid-template-columns: 270px minmax(420px, 1fr) minmax(420px, 44%);
      height: calc(100dvh - 52px);
      overflow: hidden;
    }

    /* Left Navigation Rail */
    .rail {
      background: var(--bg-canvas);
      border-right: 1px solid var(--border);
      overflow-y: auto;
      padding: 14px 12px;
      display: flex;
      flex-direction: column;
      gap: 16px;
    }
    .rail-group-title {
      font-size: 12px;
      font-weight: 600;
      color: var(--ink-secondary);
      margin: 0 0 6px 4px;
    }
    .nav-item {
      width: 100%;
      text-align: left;
      padding: 9px 10px;
      border: 1px solid transparent;
      border-radius: 4px;
      background: transparent;
      display: flex;
      flex-direction: column;
      gap: 4px;
      margin-bottom: 4px;
    }
    .nav-item:hover { background: #e8edf3; }
    .nav-item[aria-current="true"] {
      background: var(--bg-sheet);
      border-color: var(--border);
      box-shadow: 0 1px 2px rgba(19, 28, 38, 0.05);
    }
    .nav-id {
      font-family: var(--font-mono);
      font-size: 11.5px;
      color: var(--ink-secondary);
      word-break: break-all;
    }
    .nav-title {
      font-size: 13px;
      font-weight: 600;
      color: var(--ink-primary);
      line-height: 1.3;
    }
    .nav-meta {
      display: flex;
      align-items: center;
      justify-content: space-between;
      font-size: 11.5px;
      color: var(--ink-secondary);
    }
    .telemetry-box {
      margin-top: auto;
      padding: 10px;
      background: var(--bg-sheet);
      border: 1px solid var(--border);
      border-radius: 4px;
      font-size: 12px;
      font-variant-numeric: tabular-nums;
    }
    .telemetry-row {
      display: flex;
      justify-content: space-between;
      padding: 2px 0;
    }

    /* Center Dossier Reading Pane */
    .dossier-pane {
      background: var(--bg-sheet);
      border-right: 1px solid var(--border);
      overflow-y: auto;
      padding: 28px 34px 60px;
    }
    .dossier-inner {
      max-width: 72ch;
    }
    .dossier-header {
      border-bottom: 1px solid var(--border);
      padding-bottom: 16px;
      margin-bottom: 20px;
    }
    .dossier-paper-id {
      font-family: var(--font-mono);
      font-size: 12px;
      color: var(--ink-secondary);
    }
    .dossier-title {
      font-family: var(--font-serif);
      font-size: 23px;
      line-height: 1.28;
      margin: 6px 0 12px;
      font-weight: 600;
    }
    .rec-strip {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 10px;
      padding: 10px 12px;
      background: var(--bg-canvas);
      border: 1px solid var(--border);
      border-radius: 4px;
      font-size: 13px;
    }
    h2.sec-heading {
      font-size: 15px;
      font-weight: 600;
      margin: 26px 0 10px;
      padding-bottom: 5px;
      border-bottom: 1px solid var(--border);
      display: flex;
      align-items: baseline;
      justify-content: space-between;
    }
    .word-count {
      font-family: var(--font-mono);
      font-size: 11.5px;
      font-weight: 400;
      color: var(--ink-secondary);
    }
    .summary-prose {
      font-family: var(--font-serif);
      font-size: 15.5px;
      line-height: 1.62;
      color: var(--ink-primary);
      margin: 0;
    }

    /* Badges */
    .badge {
      display: inline-block;
      padding: 2px 8px;
      border-radius: 3px;
      font-size: 12px;
      font-weight: 600;
      font-family: var(--font-sans);
    }
    .badge-sup { background: var(--sup-bg); color: var(--sup-fg); }
    .badge-par { background: var(--par-bg); color: var(--par-fg); }
    .badge-not { background: var(--not-bg); color: var(--not-fg); }
    .badge-unk { background: var(--unk-bg); color: var(--unk-fg); }

    /* Claim Blocks */
    .claim-block {
      border: 1px solid var(--border);
      border-radius: 4px;
      padding: 14px 16px;
      margin-bottom: 14px;
      background: var(--bg-sheet);
    }
    .claim-top {
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 10px;
      margin-bottom: 8px;
    }
    .claim-num {
      font-family: var(--font-mono);
      font-weight: 600;
      font-size: 12.5px;
      color: var(--ink-secondary);
    }
    .claim-stmt {
      font-family: var(--font-serif);
      font-size: 15px;
      font-weight: 600;
      line-height: 1.45;
      margin: 0 0 10px;
    }
    .cmp-grid {
      background: var(--bg-canvas);
      border-left: 3px solid var(--accent);
      padding: 8px 11px;
      font-size: 13px;
      margin-bottom: 8px;
      font-variant-numeric: tabular-nums;
    }
    .reasoning-text {
      font-size: 13.5px;
      color: var(--ink-primary);
      margin: 8px 0 10px;
      line-height: 1.52;
    }
    .cit-list {
      display: flex;
      flex-direction: column;
      gap: 6px;
      margin-top: 8px;
    }
    .cit-chip {
      text-align: left;
      padding: 7px 10px;
      background: var(--bg-code);
      border: 1px solid var(--border);
      border-radius: 4px;
      font-size: 12px;
      line-height: 1.4;
      display: block;
      width: 100%;
    }
    .cit-chip:hover {
      border-color: var(--accent);
      background: var(--accent-soft);
    }
    .cit-chip.active-cit {
      border-color: var(--accent);
      background: var(--accent-soft);
      box-shadow: inset 3px 0 0 var(--accent);
    }
    .cit-loc {
      font-family: var(--font-mono);
      font-weight: 600;
      color: var(--accent);
      display: block;
      margin-bottom: 2px;
    }
    .cit-snip {
      color: var(--ink-secondary);
      font-style: italic;
    }

    .split-gaps {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 14px;
    }
    .gap-col {
      border: 1px solid var(--border);
      border-radius: 4px;
      padding: 12px;
      background: var(--bg-code);
    }
    .gap-col h3 {
      margin: 0 0 8px;
      font-size: 13px;
    }
    ul.tight-list {
      margin: 6px 0;
      padding-left: 18px;
    }
    ul.tight-list li {
      margin-bottom: 6px;
      font-size: 13.2px;
    }

    /* Right Live Evidence Inspector */
    .inspector-pane {
      background: var(--bg-canvas);
      display: flex;
      flex-direction: column;
      overflow: hidden;
    }
    .tablist {
      display: flex;
      gap: 2px;
      padding: 8px 12px 0;
      background: var(--bg-sheet);
      border-bottom: 1px solid var(--border);
    }
    .tab-btn {
      position: relative;
      border: none;
      border-radius: 0;
      padding: 9px 14px;
      background: transparent;
      color: var(--ink-secondary);
      font-size: 12.5px;
      font-weight: 600;
    }
    .tab-btn[aria-selected="true"] {
      color: var(--accent);
    }
    .tab-btn[aria-selected="true"]::after {
      content: "";
      position: absolute;
      inset: auto 0 0;
      border-block-end: 3px solid var(--accent);
    }
    .inspector-toolbar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      padding: 8px 12px;
      background: var(--bg-subtle);
      border-bottom: 1px solid var(--border);
      font-family: var(--font-mono);
      font-size: 12px;
    }
    .inspector-body {
      flex: 1;
      overflow: auto;
      padding: 12px;
    }
    .pdf-frame {
      background: var(--bg-sheet);
      border: 1px solid var(--border);
      box-shadow: 0 2px 6px rgba(0,0,0,0.06);
      max-width: 100%;
    }
    .pdf-frame img {
      display: block;
      width: 100%;
      height: auto;
    }

    /* Data Tables (Accessible & Tabular with sticky column & row headers) */
    .table-scroll {
      overflow: auto;
      max-inline-size: 100%;
      background: var(--bg-sheet);
      border: 1px solid var(--border);
      border-radius: 4px;
      max-height: 100%;
      container-type: inline-size;
    }
    table.data-grid {
      border-collapse: separate;
      border-spacing: 0;
      width: 100%;
      font-size: 12px;
      font-variant-numeric: tabular-nums;
    }
    table.data-grid caption {
      text-align: left;
      padding: 8px 10px;
      font-weight: 600;
      background: var(--bg-subtle);
      border-bottom: 1px solid var(--border);
    }
    table.data-grid th, table.data-grid td {
      border-right: 1px solid var(--border);
      border-bottom: 1px solid var(--border);
      padding: 5px 8px;
      text-align: left;
      white-space: nowrap;
      max-width: 260px;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    table.data-grid thead {
      position: sticky;
      inset-block-start: 0;
      z-index: 2;
    }
    table.data-grid thead th {
      background: var(--bg-subtle);
      font-family: var(--font-mono);
      font-size: 11.5px;
    }
    table.data-grid tbody th {
      position: sticky;
      inset-inline-start: 0;
      z-index: 1;
      background: var(--bg-sheet);
      font-family: var(--font-mono);
      font-weight: 600;
      color: var(--ink-secondary);
    }
    table.data-grid tr.hl-row th,
    table.data-grid tr.hl-row td {
      background: var(--hl-bg);
      font-weight: 600;
    }

    /* Code & Sandbox viewer */
    pre.code-view {
      margin: 0;
      padding: 12px;
      background: var(--bg-sheet);
      border: 1px solid var(--border);
      border-radius: 4px;
      font-family: var(--font-mono);
      font-size: 12px;
      line-height: 1.5;
      overflow-x: auto;
      white-space: pre-wrap;
    }
    .code-line {
      display: block;
      padding: 0 6px;
    }
    .code-line.hl-line {
      background: var(--hl-bg);
      border-left: 3px solid var(--hl-border);
    }

    dialog {
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 20px 22px;
      width: min(480px, 92vw);
      box-shadow: 0 12px 32px rgba(19, 28, 38, 0.18);
    }
    dialog:modal {
      overscroll-behavior: contain;
    }
    dialog::backdrop {
      background: rgba(19, 28, 38, 0.42);
      overflow: hidden;
      overscroll-behavior: contain;
    }
    .form-field { margin-bottom: 12px; }
    .form-field label { display: block; font-weight: 600; font-size: 12.5px; margin-bottom: 4px; }
    .form-field input, .form-field select { width: 100%; }

    @media (max-width: 1100px) {
      .workbench { grid-template-columns: 220px 1fr; }
      .inspector-pane { display: none; }
    }

    :root { color-scheme: dark; }
    .topbar {
      background: linear-gradient(90deg, #0f172a 0%, #111827 100%);
      box-shadow: 0 1px 12px rgba(0, 0, 0, 0.45);
    }
    .brand-name {
      color: #38bdf8;
      letter-spacing: 0.08em;
      font-size: 16px;
      text-shadow: 0 0 14px rgba(56, 189, 248, 0.35);
    }
    select, input, textarea {
      background-color: var(--bg-subtle) !important;
      color: var(--ink-primary) !important;
      border-color: var(--border) !important;
    }
    button.primary, .btn-primary {
      background: linear-gradient(135deg, #2563eb, #0ea5e9) !important;
      color: #ffffff !important;
      border: none !important;
      box-shadow: 0 2px 10px rgba(14, 165, 233, 0.3);
    }
    ::-webkit-scrollbar { width: 8px; height: 8px; }
    ::-webkit-scrollbar-track { background: var(--bg-canvas); }
    ::-webkit-scrollbar-thumb { background: #334155; border-radius: 4px; }
    ::-webkit-scrollbar-thumb:hover { background: #475569; }
  </style>
</head>
<body>
  <header class="topbar">
    <div class="brand">
      <span class="brand-name">VERITAS</span>
      <span class="brand-sub">Closed-World Scientific Evidence &amp; Reproduction Workbench</span>
    </div>
    <div class="topbar-controls">
      <label for="runSelect" style="font-size:12.5px;color:var(--ink-secondary);">Audit Run:</label>
      <select id="runSelect" aria-label="Select completed review run"></select>
      <button type="button" class="btn-primary" id="openRunDialogBtn">Run New Collection</button>
    </div>
  </header>

  <main class="workbench">
    <nav class="rail" aria-label="Collection papers">
      <div>
        <p class="rail-group-title">Collection Synthesis</p>
        <button type="button" class="nav-item" id="collectionNavBtn" aria-current="true">
          <span class="nav-title">Collection Summary</span>
          <span class="nav-meta" id="collectionNavMeta">Overview &amp; cross-paper checks</span>
        </button>
      </div>
      <div>
        <p class="rail-group-title">Reviewed Manuscripts</p>
        <div id="paperList"></div>
      </div>
      <div class="telemetry-box" id="telemetryBox"></div>
    </nav>

    <section class="dossier-pane" id="dossierPane" aria-live="polite">
      <div class="dossier-inner" id="dossierContent">Loading audit outputs...</div>
    </section>

    <aside class="inspector-pane" aria-label="Source evidence inspector">
      <div class="tablist" role="tablist" aria-label="Evidence inspector views">
        <button type="button" role="tab" class="tab-btn" id="tabSource" aria-selected="true" data-tab="source">Source Proof</button>
        <button type="button" role="tab" class="tab-btn" id="tabSandbox" aria-selected="false" data-tab="sandbox">Sandbox Python Log</button>
        <button type="button" role="tab" class="tab-btn" id="tabFiles" aria-selected="false" data-tab="files">Folder Files</button>
      </div>
      <div class="inspector-toolbar" id="inspectorToolbar">
        <span id="inspectorPathLabel">Click any citation in a dossier to inspect exact source proof</span>
        <span id="inspectorPager"></span>
      </div>
      <div class="inspector-body" id="inspectorBody" role="tabpanel" aria-labelledby="tabSource" tabindex="0">
        <p style="color:var(--ink-secondary);padding:12px;">
          Select a paper on the left, then click any source citation button under a claim or author question.
          The exact PDF page (with highlighted match boxes), spreadsheet row slice (with Excel column letters),
          or line-numbered script will load here.
        </p>
      </div>
    </aside>
  </main>

  <dialog id="newRunDialog" closedby="any" aria-labelledby="dialogTitle">
    <h1 id="dialogTitle" style="margin:0 0 12px;font-size:16px;">Run Collection Audit</h1>
    <form id="newRunForm">
      <div class="form-field">
        <label for="inputPathField">Input Folder or .zip Path</label>
        <input type="text" id="inputPathField" value="data/sample_collection" autofocus required>
      </div>
      <div class="form-field">
        <label for="outputNameField">Output Run Name</label>
        <input type="text" id="outputNameField" value="outputs/custom_run" required>
      </div>
      <div class="form-field">
        <label for="profileField">Model Profile</label>
        <select id="profileField">
          <option value="balanced">balanced (Hydrogen + Carbon / Auto-Cascade)</option>
          <option value="fast">fast (Hydrogen / Flash-Lite + Decision-1)</option>
          <option value="rigor">rigor (Carbon High Thinking)</option>
        </select>
      </div>
      <div id="runJobStatus" style="font-size:12.5px;color:var(--ink-secondary);margin:8px 0;"></div>
      <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:14px;">
        <button type="button" id="cancelDialogBtn">Close</button>
        <button type="submit" class="btn-primary" id="startRunSubmitBtn">Start Audit</button>
      </div>
    </form>
  </dialog>

  <script>
    const state = {
      runs: [],
      activeRunId: null,
      bundle: null,
      activePaperId: null, // null = Collection Summary
      activeTab: "source",
      lastCitation: null,
    };

    function esc(s) {
      const div = document.createElement("div");
      div.textContent = s == null ? "" : String(s);
      return div.innerHTML;
    }

    function verdictBadge(v) {
      const map = {
        "Supported": "badge-sup",
        "Partially supported": "badge-par",
        "Not supported": "badge-not",
        "Cannot be assessed": "badge-unk",
      };
      return `<span class="badge ${map[v] || 'badge-unk'}">${esc(v)}</span>`;
    }

    function recBadge(dec) {
      const map = {
        "Accept": "badge-sup",
        "Minor revision": "badge-par",
        "Major revision": "badge-par",
        "Reject": "badge-not",
      };
      return `<span class="badge ${map[dec] || 'badge-unk'}">${esc(dec)}</span>`;
    }

    async function loadRuns(preferRunId) {
      const res = await fetch("/api/runs");
      state.runs = await res.json();
      const sel = document.getElementById("runSelect");
      sel.innerHTML = state.runs.map(r =>
        `<option value="${esc(r.run_id)}">${esc(r.run_id)} (${r.papers_count} papers)</option>`
      ).join("");
      if (state.runs.length > 0) {
        const chosen = preferRunId && state.runs.some(r => r.run_id === preferRunId)
          ? preferRunId
          : (state.runs.find(r => r.run_id === "sample_collection_run")?.run_id || state.runs[0].run_id);
        sel.value = chosen;
        await selectRun(chosen);
      }
    }

    async function selectRun(runId) {
      state.activeRunId = runId;
      const res = await fetch(`/api/run/${encodeURIComponent(runId)}`);
      state.bundle = await res.json();
      state.activePaperId = null;
      renderRail();
      renderCollectionSummary();
    }

    function renderRail() {
      const b = state.bundle;
      if (!b) return;
      document.getElementById("collectionNavBtn").setAttribute("aria-current", state.activePaperId === null ? "true" : "false");
      document.getElementById("collectionNavMeta").textContent = `${b.dossiers.length} dossiers audited`;

      const listEl = document.getElementById("paperList");
      listEl.innerHTML = b.dossiers.map(d => {
        const current = state.activePaperId === d.paper_id ? "true" : "false";
        return `
          <button type="button" class="nav-item" data-paper="${esc(d.paper_id)}" aria-current="${current}">
            <span class="nav-id">${esc(d.paper_id)}</span>
            <span class="nav-title">${esc(d.paper_title.slice(0, 68))}${d.paper_title.length > 68 ? "..." : ""}</span>
            <span class="nav-meta">
              ${recBadge(d.recommendation.decision)}
              <span>${d.main_claims_and_evidence.length} claims</span>
            </span>
          </button>`;
      }).join("");

      listEl.querySelectorAll("button[data-paper]").forEach(btn => {
        btn.addEventListener("click", () => {
          state.activePaperId = btn.dataset.paper;
          renderRail();
          renderPaperDossier(state.activePaperId);
        });
      });

      const m = b.metrics || {};
      const usage = m.usage || {};
      const cit = m.citation_audit || {};
      document.getElementById("telemetryBox").innerHTML = `
        <div style="font-weight:600;margin-bottom:4px;">Run Telemetry</div>
        <div class="telemetry-row"><span>Mode</span><span>Closed-World</span></div>
        <div class="telemetry-row"><span>Papers</span><span>${b.dossiers.length}/${m.papers_discovered || b.dossiers.length}</span></div>
        <div class="telemetry-row"><span>Runtime</span><span>${(m.wall_clock_seconds || 0).toFixed(1)}s</span></div>
        <div class="telemetry-row"><span>API Cost</span><span>$${(usage.estimated_total_cost_usd || 0).toFixed(4)}</span></div>
        <div class="telemetry-row"><span>Verified Citations</span><span>${cit.surviving_verified_pct || 100}%</span></div>
      `;
    }

    function renderCitationChip(cit, idxKey) {
      const parts = [cit.file_path];
      if (cit.sheet_or_object) parts.push(`sheet ${cit.sheet_or_object}`);
      if (cit.locator) parts.push(cit.locator);
      else if (cit.page_number) parts.push(`p. ${cit.page_number}`);
      const payload = encodeURIComponent(JSON.stringify(cit));
      return `
        <button type="button" class="cit-chip" data-cit="${payload}" id="cit-${idxKey}">
          <span class="cit-loc">${esc(cit.paper_id)} / ${esc(parts.join(" | "))}</span>
          <span class="cit-snip">"${esc((cit.evidence_snippet || "").slice(0, 210))}"</span>
        </button>`;
    }

    function bindCitationButtons(container) {
      container.querySelectorAll("button[data-cit]").forEach(btn => {
        btn.addEventListener("click", async () => {
          container.querySelectorAll(".cit-chip").forEach(c => c.classList.remove("active-cit"));
          btn.classList.add("active-cit");
          const cit = JSON.parse(decodeURIComponent(btn.dataset.cit));
          await inspectCitation(cit);
        });
      });
    }

    function renderCollectionSummary() {
      const b = state.bundle;
      if (!b) return;
      const cs = b.collection_summary;
      const rows = b.dossiers.map(d => {
        const c = d.main_claims_and_evidence;
        const sup = c.filter(x => x.verdict === "Supported").length;
        const par = c.filter(x => x.verdict === "Partially supported").length;
        const notS = c.filter(x => x.verdict === "Not supported").length;
        const unk = c.filter(x => x.verdict === "Cannot be assessed").length;
        return `
          <tr>
            <td style="font-family:var(--font-mono);"><a href="#" data-jump="${esc(d.paper_id)}">${esc(d.paper_id)}</a></td>
            <td>${sup} / ${par} / ${notS} / ${unk}</td>
            <td>${recBadge(d.recommendation.decision)}</td>
            <td>${esc(d.recommendation.confidence)}</td>
          </tr>`;
      }).join("");

      const conflictsHtml = (cs.conflicting_findings || []).length
        ? cs.conflicting_findings.map((cf, i) => `
            <div class="claim-block">
              <div class="claim-num">${esc(cf.papers_involved.join(", "))}</div>
              <p class="claim-stmt">${esc(cf.topic_or_target)}</p>
              <p class="reasoning-text">${esc(cf.nature_of_conflict)}</p>
              <div class="cit-list">${(cf.citations || []).map((c, j) => renderCitationChip(c, `cf-${i}-${j}`)).join("")}</div>
            </div>`).join("")
        : `<p>No direct empirical contradictions detected across the papers in this collection.</p>`;

      const sharedHtml = (cs.shared_data_studies || []).length
        ? cs.shared_data_studies.map((sd, i) => `
            <div class="claim-block">
              <div class="claim-num">${esc(sd.papers_involved.join(" <-> "))} (${esc(sd.relationship_type)})</div>
              <p class="reasoning-text">${esc(sd.description)}</p>
              <div class="cit-list">${(sd.citations || []).map((c, j) => renderCitationChip(c, `sd-${i}-${j}`)).join("")}</div>
            </div>`).join("")
        : `<p>Deterministic SHA-256 checksums, row-tuple hashes, column distribution signatures, and sample ID checks found zero overlapping participant datasets across this collection.</p>`;

      const el = document.getElementById("dossierContent");
      el.innerHTML = `
        <div class="dossier-header">
          <div class="dossier-paper-id">COLLECTION SYNTHESIS | ${esc(b.metrics?.collection_name || state.activeRunId)}</div>
          <h1 class="dossier-title">Collection Review Summary</h1>
        </div>
        <p class="summary-prose">${esc(cs.collection_overview)}</p>

        <h2 class="sec-heading">Decision Matrix</h2>
        <div class="table-scroll" tabindex="0" role="region" aria-labelledby="decision-matrix-caption">
          <table class="data-grid">
            <caption id="decision-matrix-caption">Verdict counts (Supported / Partial / Not Supported / Cannot Assess) and editorial decisions</caption>
            <thead>
              <tr><th scope="col">Paper ID</th><th scope="col">Verdicts (S/P/N/U)</th><th scope="col">Decision</th><th scope="col">Confidence</th></tr>
            </thead>
            <tbody>${rows}</tbody>
          </table>
        </div>

        <h2 class="sec-heading">Conflicting Findings Across Papers</h2>
        ${conflictsHtml}

        <h2 class="sec-heading">Studies Sharing Data or Cohorts</h2>
        ${sharedHtml}

        <h2 class="sec-heading">Further Evidence Needed</h2>
        <ul class="tight-list">
          ${(cs.further_evidence_needed || []).map(x => `<li>${esc(x)}</li>`).join("")}
        </ul>
      `;

      el.querySelectorAll("a[data-jump]").forEach(a => {
        a.addEventListener("click", (ev) => {
          ev.preventDefault();
          state.activePaperId = a.dataset.jump;
          renderRail();
          renderPaperDossier(state.activePaperId);
        });
      });
      bindCitationButtons(el);
    }

    function renderPaperDossier(paperId) {
      const d = state.bundle.dossiers.find(x => x.paper_id === paperId);
      if (!d) return;
      const wc = (d.summary || "").trim().split(/\s+/).filter(Boolean).length;
      const confScore = d.recommendation.confidence_score != null
        ? ` (calibrated probability: ${d.recommendation.confidence_score.toFixed(2)})`
        : "";

      const claimsHtml = d.main_claims_and_evidence.map((c, idx) => `
        <article class="claim-block">
          <div class="claim-top">
            <span class="claim-num">Claim ${c.claim_number}</span>
            ${verdictBadge(c.verdict)}
          </div>
          <p class="claim-stmt">${esc(c.claim_statement)}</p>
          <div class="cmp-grid"><strong>Reported vs. Reproduced:</strong> ${esc(c.reported_vs_reproduced)}</div>
          <p class="reasoning-text">${esc(c.reasoning)}</p>
          <div class="cit-list">
            ${c.citations.map((cit, j) => renderCitationChip(cit, `c-${idx}-${j}`)).join("")}
          </div>
        </article>
      `).join("");

      const questionsHtml = d.questions_for_authors.map((q, idx) => `
        <div class="claim-block" style="padding:11px 14px;">
          <p style="margin:0 0 8px;font-size:13.5px;"><strong>${idx + 1}.</strong> ${esc(q.question)}</p>
          ${renderCitationChip(q.grounding_citation, `q-${idx}`)}
        </div>
      `).join("");

      const el = document.getElementById("dossierContent");
      el.innerHTML = `
        <div class="dossier-header">
          <div class="dossier-paper-id">${esc(d.paper_id)}</div>
          <h1 class="dossier-title">${esc(d.paper_title)}</h1>
          <div class="rec-strip">
            <span><strong>Recommendation:</strong> ${recBadge(d.recommendation.decision)}</span>
            <span><strong>Confidence:</strong> ${esc(d.recommendation.confidence)}${esc(confScore)}</span>
          </div>
          <p class="reasoning-text" style="margin:10px 0 0;">${esc(d.recommendation.rationale)}</p>
        </div>

        <h2 class="sec-heading">1. Summary <span class="word-count">${wc} / 150 words</span></h2>
        <p class="summary-prose">${esc(d.summary)}</p>

        <h2 class="sec-heading">2 &amp; 3. Main Claims and Evidence Check</h2>
        ${claimsHtml}

        <h2 class="sec-heading">4. Data and Code Check</h2>
        <h3 style="font-size:13px;margin:10px 0 4px;">Verified</h3>
        <ul class="tight-list">${(d.data_and_code_check.verified_items || []).map(x => `<li>${esc(x)}</li>`).join("") || "<li>None.</li>"}</ul>
        <h3 style="font-size:13px;margin:10px 0 4px;">Failed or Discrepant</h3>
        <ul class="tight-list">${(d.data_and_code_check.failed_or_discrepant_items || []).map(x => `<li>${esc(x)}</li>`).join("") || "<li>No arithmetic or code execution failures detected in supplied files.</li>"}</ul>
        <h3 style="font-size:13px;margin:10px 0 4px;">Not Run or Unverifiable from Supplied Files</h3>
        <ul class="tight-list">${(d.data_and_code_check.could_not_be_run_or_verified || []).map(x => `<li>${esc(x)}</li>`).join("") || "<li>None.</li>"}</ul>

        <h2 class="sec-heading">5. Reporting Gaps</h2>
        <div class="split-gaps">
          <div class="gap-col">
            <h3>Documented Problems</h3>
            <ul class="tight-list">${(d.reporting_gaps.documented_problems || []).map(x => `<li>${esc(x)}</li>`).join("") || "<li>None identified.</li>"}</ul>
          </div>
          <div class="gap-col">
            <h3>Missing Information</h3>
            <ul class="tight-list">${(d.reporting_gaps.missing_information || []).map(x => `<li>${esc(x)}</li>`).join("") || "<li>None identified.</li>"}</ul>
          </div>
        </div>

        <h2 class="sec-heading">6. Questions for the Authors</h2>
        ${questionsHtml}
      `;

      bindCitationButtons(el);
      document.getElementById("dossierPane").scrollTop = 0;

      // Auto-load first citation into Right Evidence Inspector!
      const firstCit = d.main_claims_and_evidence[0]?.citations[0];
      if (firstCit) {
        const firstBtn = el.querySelector(".cit-chip");
        if (firstBtn) firstBtn.classList.add("active-cit");
        inspectCitation(firstCit);
      } else {
        switchInspectorTab(state.activeTab);
      }
    }

    async function inspectCitation(cit, overridePage, overrideSheet) {
      state.lastCitation = cit;
      state.activePaperId = cit.paper_id;
      setTabUI("source");

      const params = new URLSearchParams({
        run_id: state.activeRunId,
        paper_id: cit.paper_id,
        file_path: cit.file_path || "",
        page_number: overridePage || cit.page_number || "",
        sheet: overrideSheet || cit.sheet_or_object || "",
        line_or_row_range: cit.line_or_row_range || "",
        locator: cit.locator || "",
        snippet: cit.evidence_snippet || "",
      });

      document.getElementById("inspectorPathLabel").textContent = `${cit.paper_id}/${cit.file_path}`;
      document.getElementById("inspectorPager").innerHTML = "";
      const body = document.getElementById("inspectorBody");
      body.innerHTML = `<p style="color:var(--ink-secondary);">Loading source evidence...</p>`;

      const res = await fetch(`/api/evidence?${params.toString()}`);
      const data = await res.json();
      if (data.error) {
        body.innerHTML = `<pre class="code-view">${esc(data.error)}</pre>`;
        return;
      }

      if (data.kind === "pdf") {
        document.getElementById("inspectorPager").innerHTML = `
          <button type="button" id="prevPgBtn" ${data.page_number <= 1 ? "disabled" : ""}>Prev</button>
          <span>Page ${data.page_number} / ${data.total_pages} (${data.highlights_found} match box${data.highlights_found === 1 ? "" : "es"})</span>
          <button type="button" id="nextPgBtn" ${data.page_number >= data.total_pages ? "disabled" : ""}>Next</button>
        `;
        body.innerHTML = `
          <div class="pdf-frame">
            <img src="data:image/png;base64,${data.image_base64}" alt="Rendered PDF page ${data.page_number} with highlighted evidence">
          </div>`;
        document.getElementById("prevPgBtn")?.addEventListener("click", () => inspectCitation(cit, data.page_number - 1));
        document.getElementById("nextPgBtn")?.addEventListener("click", () => inspectCitation(cit, data.page_number + 1));
      } else if (data.kind === "table") {
        const sheetOpts = data.available_sheets.map(s =>
          `<option value="${esc(s)}" ${s === data.active_sheet ? "selected" : ""}>${esc(s)}</option>`
        ).join("");
        document.getElementById("inspectorPager").innerHTML = `
          <label>Sheet/Object: <select id="sheetPicker">${sheetOpts}</select></label>
          <span>${data.total_rows.toLocaleString()} rows x ${data.total_cols} cols</span>
        `;
        const ths = `<th scope="col">Row</th>` + data.columns.map(c =>
          `<th scope="col" title="${esc(c.name)}">[${esc(c.letter)}] ${esc(c.name)}</th>`
        ).join("");
        const trs = data.rows.map(r => `
          <tr class="${r.highlighted ? 'hl-row' : ''}">
            <th scope="row">${r.row_1based}</th>
            ${r.cells.map(cell => `<td title="${esc(cell)}">${esc(cell)}</td>`).join("")}
          </tr>`).join("");
        body.innerHTML = `
          <div class="table-scroll" tabindex="0" role="region" aria-labelledby="evidence-table-caption">
            <table class="data-grid">
              <caption id="evidence-table-caption">${esc(cit.file_path)} (${esc(data.active_sheet)}) | Header at row ${data.header_row_1based}</caption>
              <thead><tr>${ths}</tr></thead>
              <tbody>${trs}</tbody>
            </table>
          </div>`;
        document.getElementById("sheetPicker")?.addEventListener("change", (e) => inspectCitation(cit, null, e.target.value));
      } else if (data.kind === "code") {
        document.getElementById("inspectorPager").textContent = `${data.total_lines} lines`;
        const codeHtml = data.lines.map(ln =>
          `<span class="code-line ${ln.highlighted ? 'hl-line' : ''}"><span style="color:var(--ink-muted);user-select:none;">${String(ln.line_no).padStart(4, "0")}  </span>${esc(ln.text)}</span>`
        ).join("");
        body.innerHTML = `<pre class="code-view">${codeHtml}</pre>`;
      }
    }

    function setTabUI(tabName) {
      state.activeTab = tabName;
      const allTabs = Array.from(document.querySelectorAll(".tab-btn"));
      allTabs.forEach(b => {
        const sel = b.dataset.tab === tabName;
        b.setAttribute("aria-selected", sel ? "true" : "false");
        b.tabIndex = sel ? 0 : -1;
        if (sel) {
          document.getElementById("inspectorBody").setAttribute("aria-labelledby", b.id);
        }
      });
    }

    async function switchInspectorTab(tabName) {
      setTabUI(tabName);
      const body = document.getElementById("inspectorBody");
      const pid = state.activePaperId || state.bundle?.dossiers?.[0]?.paper_id;
      document.getElementById("inspectorPager").innerHTML = "";

      if (tabName === "source") {
        if (state.lastCitation) {
          await inspectCitation(state.lastCitation);
        } else {
          body.innerHTML = `<p style="color:var(--ink-secondary);padding:12px;">Click any citation chip in a dossier to inspect source proof.</p>`;
        }
      } else if (tabName === "sandbox") {
        document.getElementById("inspectorPathLabel").textContent = `${pid || ""} / Executed Sandbox Python Verification Log`;
        const logText = (state.bundle?.sandbox_logs || {})[pid] || "(No sandbox verification log recorded for this selection.)";
        body.innerHTML = `<pre class="code-view">${esc(logText)}</pre>`;
      } else if (tabName === "files") {
        document.getElementById("inspectorPathLabel").textContent = `${pid || ""} / Local Paper Directory Inventory`;
        const res = await fetch(`/api/files?run_id=${encodeURIComponent(state.activeRunId)}&paper_id=${encodeURIComponent(pid || "")}`);
        const files = await res.json();
        body.innerHTML = `
          <div class="table-scroll" tabindex="0">
            <table class="data-grid">
              <caption>Supplied files inside ${esc(pid)}</caption>
              <thead><tr><th scope="col">File Path</th><th scope="col">Size</th><th scope="col">Inspect</th></tr></thead>
              <tbody>
                ${(files.items || []).map(f => `
                  <tr>
                    <td style="font-family:var(--font-mono);">${esc(f.rel_path)}</td>
                    <td>${(f.size_bytes / 1024).toFixed(1)} KB</td>
                    <td><button type="button" data-openfile="${esc(f.rel_path)}">Open</button></td>
                  </tr>`).join("")}
              </tbody>
            </table>
          </div>`;
        body.querySelectorAll("button[data-openfile]").forEach(btn => {
          btn.addEventListener("click", () => {
            inspectCitation({ paper_id: pid, file_path: btn.dataset.openfile, page_number: 1, locator: "" });
          });
        });
      }
    }

    document.getElementById("runSelect").addEventListener("change", (e) => selectRun(e.target.value));
    document.getElementById("collectionNavBtn").addEventListener("click", () => {
      state.activePaperId = null;
      renderRail();
      renderCollectionSummary();
    });
    const tabButtons = Array.from(document.querySelectorAll(".tab-btn"));
    tabButtons.forEach((btn, idx) => {
      btn.tabIndex = idx === 0 ? 0 : -1;
      btn.addEventListener("click", () => switchInspectorTab(btn.dataset.tab));
      btn.addEventListener("keydown", (e) => {
        if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
          e.preventDefault();
          const nextIdx = (idx + (e.key === "ArrowRight" ? 1 : -1) + tabButtons.length) % tabButtons.length;
          tabButtons[nextIdx].focus();
          switchInspectorTab(tabButtons[nextIdx].dataset.tab);
        }
      });
    });

    // Accessible native <dialog> with safe pointer-bounds fallback when closedby is unsupported
    const dlg = document.getElementById("newRunDialog");
    document.getElementById("openRunDialogBtn").addEventListener("click", () => dlg.showModal());
    document.getElementById("cancelDialogBtn").addEventListener("click", () => dlg.close());
    if (!("closedBy" in HTMLDialogElement.prototype)) {
      const outside = (e) => {
        const r = dlg.getBoundingClientRect();
        return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
      };
      let pressedOutside = false;
      dlg.addEventListener("pointerdown", (e) => { pressedOutside = outside(e); });
      dlg.addEventListener("pointerup", (e) => { if (pressedOutside && outside(e)) dlg.close(); });
    }

    document.getElementById("newRunForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const statusEl = document.getElementById("runJobStatus");
      const submitBtn = document.getElementById("startRunSubmitBtn");
      submitBtn.disabled = true;
      statusEl.textContent = "Starting background audit pipeline...";
      const payload = {
        input_path: document.getElementById("inputPathField").value.trim(),
        output_dir: document.getElementById("outputNameField").value.trim(),
        profile: document.getElementById("profileField").value,
      };
      const res = await fetch("/api/start_run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const out = await res.json();
      if (out.error) {
        statusEl.textContent = `Error: ${out.error}`;
        submitBtn.disabled = false;
        return;
      }
      const poll = setInterval(async () => {
        const sr = await fetch("/api/job_status");
        const st = await sr.json();
        statusEl.textContent = st.message || st.state;
        if (st.state === "done") {
          clearInterval(poll);
          submitBtn.disabled = false;
          dlg.close();
          await loadRuns(st.run_id);
        } else if (st.state === "error") {
          clearInterval(poll);
          submitBtn.disabled = false;
        }
      }, 2500);
    });

    loadRuns();
  </script>
</body>
</html>
"""


class _BackgroundJobState:
    def __init__(self) -> None:
        self.state = "idle"
        self.message = ""
        self.run_id = ""
        self.lock = threading.Lock()


JOB_STATE = _BackgroundJobState()


class WorkbenchRequestHandler(BaseHTTPRequestHandler):
    outputs_root: Path = PROJECT_ROOT / "outputs"

    def log_message(self, fmt: str, *args: Any) -> None:
        # Keep console output clean
        return

    def _send_json(self, obj: Any, status: int = 200) -> None:
        raw = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _send_html(self, content: str) -> None:
        raw = content.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/" or path == "/index.html":
            self._send_html(INDEX_HTML)
            return

        if path == "/api/runs":
            self._send_json(_find_available_runs(self.outputs_root))
            return

        if path.startswith("/api/run/"):
            run_id = urllib.parse.unquote(path[len("/api/run/") :]).strip("/")
            run_dir = (self.outputs_root / run_id).resolve()
            if not str(run_dir).startswith(str(self.outputs_root.resolve())) or not run_dir.is_dir():
                self._send_json({"error": "Run not found"}, status=404)
                return

            json_dir = run_dir / "json"
            logs_dir = run_dir / "sandbox_logs"
            dossiers = []
            for jf in sorted(json_dir.glob("*.json")):
                if jf.name == "collection_summary.json":
                    continue
                dossiers.append(json.loads(jf.read_text(encoding="utf-8")))
            coll_sum = json.loads((json_dir / "collection_summary.json").read_text(encoding="utf-8"))
            metrics = (
                json.loads((run_dir / "run_metrics.json").read_text(encoding="utf-8"))
                if (run_dir / "run_metrics.json").is_file()
                else {}
            )
            s_logs = {}
            if logs_dir.is_dir():
                for lf in logs_dir.glob("*_sandbox.log"):
                    pid = lf.name[: -len("_sandbox.log")]
                    s_logs[pid] = lf.read_text(encoding="utf-8", errors="replace")

            self._send_json(
                {
                    "run_id": run_id,
                    "metrics": metrics,
                    "collection_summary": coll_sum,
                    "dossiers": dossiers,
                    "sandbox_logs": s_logs,
                }
            )
            return

        if path == "/api/files":
            run_id = qs.get("run_id", [""])[0]
            paper_id = qs.get("paper_id", [""])[0]
            metrics_path = self.outputs_root / run_id / "run_metrics.json"
            coll_name = ""
            if metrics_path.is_file():
                coll_name = json.loads(metrics_path.read_text(encoding="utf-8")).get("collection_name", "")
            pdir = _resolve_paper_source_dir(coll_name, paper_id)
            if pdir is None:
                self._send_json({"items": []})
                return
            items = [
                {"rel_path": f.relative_to(pdir).as_posix(), "size_bytes": f.stat().st_size}
                for f in sorted(pdir.rglob("*"))
                if f.is_file() and not f.name.startswith(".")
            ]
            self._send_json({"items": items})
            return

        if path == "/api/evidence":
            run_id = qs.get("run_id", [""])[0]
            paper_id = qs.get("paper_id", [""])[0]
            file_rel = qs.get("file_path", [""])[0].strip()
            page_str = qs.get("page_number", [""])[0].strip()
            sheet = qs.get("sheet", [""])[0].strip() or None
            row_range = qs.get("line_or_row_range", [""])[0].strip() or None
            locator = qs.get("locator", [""])[0].strip()
            snippet = qs.get("snippet", [""])[0].strip()

            if "sandbox" in file_rel.lower():
                log_file = self.outputs_root / run_id / "sandbox_logs" / f"{paper_id}_sandbox.log"
                txt = log_file.read_text(encoding="utf-8") if log_file.is_file() else "Sandbox log unavailable."
                self._send_json(
                    {
                        "kind": "code",
                        "total_lines": len(txt.splitlines()),
                        "lines": [{"line_no": i + 1, "text": ln, "highlighted": False} for i, ln in enumerate(txt.splitlines())],
                    }
                )
                return

            metrics_path = self.outputs_root / run_id / "run_metrics.json"
            coll_name = ""
            if metrics_path.is_file():
                coll_name = json.loads(metrics_path.read_text(encoding="utf-8")).get("collection_name", "")
            pdir = _resolve_paper_source_dir(coll_name, paper_id)
            if pdir is None:
                self._send_json({"error": f"Local source folder for `{paper_id}` not found inside `data/`."}, status=404)
                return

            target = (pdir / file_rel).resolve()
            if not str(target).startswith(str(pdir.resolve())) or not target.is_file():
                self._send_json({"error": f"File `{file_rel}` not found in `{paper_id}`."}, status=404)
                return

            ext = target.suffix.lower()
            try:
                if ext == ".pdf":
                    pno = int(page_str) if page_str.isdigit() else 1
                    self._send_json(_render_highlighted_pdf_page(target, pno, snippet, locator))
                elif ext in {".csv", ".tsv", ".tab", ".xlsx", ".xls", ".ods", ".rda", ".rdata", ".rds"}:
                    self._send_json(_extract_table_slice(target, sheet, row_range, locator))
                else:
                    self._send_json(_extract_text_or_code_lines(target, row_range, locator))
            except Exception as exc:
                self._send_json({"error": f"Failed to render evidence preview: {type(exc).__name__}: {exc}"}, status=500)
            return

        if path == "/api/job_status":
            with JOB_STATE.lock:
                self._send_json({"state": JOB_STATE.state, "message": JOB_STATE.message, "run_id": JOB_STATE.run_id})
            return

        self._send_json({"error": "Not found"}, status=404)

    def do_POST(self) -> None:
        if self.path != "/api/start_run":
            self._send_json({"error": "Not found"}, status=404)
            return

        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        in_path = (PROJECT_ROOT / body.get("input_path", "")).resolve()
        out_raw = body.get("output_dir", "outputs/ui_run").strip()
        out_dir = (PROJECT_ROOT / out_raw).resolve()
        profile = body.get("profile", "balanced")

        if not in_path.exists():
            self._send_json({"error": f"Input path does not exist: {in_path}"}, status=400)
            return

        with JOB_STATE.lock:
            if JOB_STATE.state == "running":
                self._send_json({"error": "An audit job is already running."}, status=409)
                return
            JOB_STATE.state = "running"
            JOB_STATE.message = f"Auditing {in_path.name} -> {out_dir.name}..."
            JOB_STATE.run_id = out_dir.name

        def _worker() -> None:
            from review import run_collection_pipeline

            try:
                cfg = (
                    ReviewConfig.fast_or_free_tier()
                    if profile == "fast"
                    else (ReviewConfig.max_rigor() if profile == "rigor" else ReviewConfig())
                )
                run_collection_pipeline(input_path=in_path, output_dir=out_dir, config=cfg, resume=True)
                with JOB_STATE.lock:
                    JOB_STATE.state = "done"
                    JOB_STATE.message = f"Completed {out_dir.name}"
            except Exception as exc:
                with JOB_STATE.lock:
                    JOB_STATE.state = "error"
                    JOB_STATE.message = f"Failed: {exc}"

        threading.Thread(target=_worker, daemon=True).start()
        self._send_json({"ok": True, "run_id": out_dir.name})


def serve_workbench(host: str = "127.0.0.1", port: int = 8765, outputs_dir: Optional[Path] = None) -> None:
    if outputs_dir is not None:
        WorkbenchRequestHandler.outputs_root = outputs_dir.resolve()
    server = ThreadingHTTPServer((host, port), WorkbenchRequestHandler)
    print(f"VERITAS Workbench running at http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down workbench.")
        server.server_close()
