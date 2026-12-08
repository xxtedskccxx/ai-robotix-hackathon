"""Universal deterministic indexer for scientific PDFs, spreadsheets, R data, and code."""

from __future__ import annotations

import ast
import csv
import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import numpy as np
import pandas as pd
import pymupdf
import rdata

from veritas.schemas import MaterialCategory
from veritas.stats_forensics import (
    PaperStatForensics,
    StatForensicAlert,
    scan_dataframe_anomalies,
    scan_pdf_text_statistics,
)


CODE_EXTENSIONS = {".py", ".r", ".rmd", ".sh", ".bash", ".sql", ".m", ".jl", ".ipynb"}
DOC_EXTENSIONS = {".md", ".txt", ".rd", ".rst", ".tex", ".yaml", ".yml", ".toml", ".cfg", ".ini"}
TABULAR_EXTENSIONS = {".csv", ".tsv", ".tab", ".xlsx", ".xls", ".ods", ".parquet", ".json", ".jsonl", ".sqlite", ".db"}
RDATA_EXTENSIONS = {".rda", ".rdata", ".rds"}


@dataclass
class IndexedPage:
    page_number: int  # 1-based
    text: str
    lines: list[str]
    detected_headings: list[str]
    has_visual_elements: bool
    mentions_figure_or_table: bool


@dataclass
class IndexedTableSheet:
    name: str  # sheet name, object name, or 'main'
    row_count: int
    col_count: int
    header_row_1based: int
    data_start_row_1based: int
    data_end_row_1based: int
    columns: list[str]
    summary_markdown: str
    row_hashes: set[str] = field(default_factory=set, repr=False)
    sample_identifiers: set[str] = field(default_factory=set, repr=False)
    column_distribution_hashes: dict[str, str] = field(default_factory=dict, repr=False)


@dataclass
class IndexedFile:
    rel_path: str  # POSIX relative path inside paper folder
    abs_path: Path
    size_bytes: int
    sha256: str
    category: MaterialCategory
    manifest_type: Optional[str] = None
    manifest_description: Optional[str] = None
    # PDF fields
    num_pages: Optional[int] = None
    pages: list[IndexedPage] = field(default_factory=list, repr=False)
    # Tabular / RData fields
    sheets: list[IndexedTableSheet] = field(default_factory=list, repr=False)
    # Code / Doc fields
    numbered_lines: list[str] = field(default_factory=list, repr=False)
    raw_text: str = field(default="", repr=False)
    static_code_notes: list[str] = field(default_factory=list)
    stat_forensics: Optional[PaperStatForensics] = field(default=None, repr=False)
    table_anomalies: list[StatForensicAlert] = field(default_factory=list, repr=False)
    parse_error: Optional[str] = None


@dataclass
class PaperIndex:
    paper_id: str
    paper_dir: Path
    files: dict[str, IndexedFile]  # keyed by POSIX rel_path
    main_pdf_rel_path: Optional[str]
    rendered_figure_pages: list[tuple[str, int, bytes]] = field(default_factory=list, repr=False)

    def build_prompt_dossier_context(self, max_pdf_chars: int = 160_000) -> str:
        """Build a rich, exact-locator text context of all indexed artifacts for LLM consumption."""
        parts: list[str] = [
            f"=== PAPER FOLDER: {self.paper_id} ===",
            "INVENTORY OF SUPPLIED FILES (ONLY THESE FILES EXIST — NEVER CITE ANY OTHER FILE):",
        ]
        for rel, info in sorted(self.files.items()):
            desc = f" | Manifest: {info.manifest_type} — {info.manifest_description}" if info.manifest_type else ""
            pages_str = f", {info.num_pages} pages" if info.num_pages else ""
            sheets_str = f", {len(info.sheets)} table(s)/object(s)" if info.sheets else ""
            lines_str = f", {len(info.numbered_lines)} lines" if info.numbered_lines else ""
            err_str = f" [PARSE WARNING: {info.parse_error}]" if info.parse_error else ""
            parts.append(
                f"  - `{rel}` (category={info.category}, size={info.size_bytes:,} B{pages_str}{sheets_str}{lines_str}){desc}{err_str}"
            )

        # 1. READMEs and Documentation first
        for rel, info in sorted(self.files.items()):
            if info.category == "documentation_or_readme" and info.numbered_lines:
                parts.append(f"\n--- FILE: `{rel}` (Documentation / Metadata) ---")
                parts.append("\n".join(info.numbered_lines[:250]))

        # 1.5 Deterministic Biostatistical & Tabular Forensics Pre-Scan
        for rel, info in sorted(self.files.items()):
            if info.stat_forensics and info.stat_forensics.stats_checked_count > 0:
                parts.append("\n" + info.stat_forensics.to_prompt_block())
            if info.table_anomalies:
                parts.append(f"\n--- TABULAR INTEGRITY ALERTS FOR `{rel}` ---")
                for al in info.table_anomalies[:15]:
                    parts.append(
                        f"  * [{al.severity} | {al.kind}] {al.location}: {al.recomputed} ({al.detail})"
                    )

        # 2. Corrections & Errata PDFs (critical priority!)
        for rel, info in sorted(self.files.items()):
            if info.category == "correction_or_erratum" and info.pages:
                parts.append(f"\n--- FILE: `{rel}` (PUBLISHED CORRECTION / ERRATUM — CHECK CAREFULLY!) ---")
                for pg in info.pages:
                    parts.append(f"[{rel} | p. {pg.page_number}]\n{pg.text}")

        # 3. Main Paper PDF with exact page & line anchors
        if self.main_pdf_rel_path and self.main_pdf_rel_path in self.files:
            mp = self.files[self.main_pdf_rel_path]
            parts.append(f"\n--- MAIN ARTICLE PDF: `{mp.rel_path}` ({mp.num_pages} pages) ---")
            used_chars = 0
            for pg in mp.pages:
                numbered_pg = "\n".join(
                    f"L{idx + 1:03d}: {line}" for idx, line in enumerate(pg.lines) if line.strip()
                )
                header_tag = f" | Headings: {', '.join(pg.detected_headings)}" if pg.detected_headings else ""
                block = f"\n[{mp.rel_path} | p. {pg.page_number}{header_tag}]\n{numbered_pg}"
                if used_chars + len(block) > max_pdf_chars:
                    parts.append(
                        f"\n[{mp.rel_path} | p. {pg.page_number}] (Truncated due to size; query via Python sandbox if needed)\n"
                        + numbered_pg[:4000]
                    )
                else:
                    parts.append(block)
                    used_chars += len(block)

        # 4. Supplementary PDFs
        for rel, info in sorted(self.files.items()):
            if info.category == "supplement_pdf" and info.pages:
                parts.append(f"\n--- SUPPLEMENT PDF: `{rel}` ({info.num_pages} pages) ---")
                supp_chars = 0
                for pg in info.pages:
                    numbered_pg = "\n".join(
                        f"L{idx + 1:03d}: {line}" for idx, line in enumerate(pg.lines) if line.strip()
                    )
                    block = f"\n[{rel} | p. {pg.page_number}]\n{numbered_pg}"
                    if supp_chars + len(block) <= 45_000:
                        parts.append(block)
                        supp_chars += len(block)
                    else:
                        parts.append(
                            f"\n[{rel} | p. {pg.page_number}] (Summary snippet)\n" + numbered_pg[:1200]
                        )

        # 5. Author Code files (with exact 1-based line numbers + static audit hints)
        for rel, info in sorted(self.files.items()):
            if info.category == "author_code":
                parts.append(f"\n--- AUTHOR CODE FILE: `{rel}` ({len(info.numbered_lines)} lines) ---")
                if info.static_code_notes:
                    parts.append("Static Analysis Alerts:\n  * " + "\n  * ".join(info.static_code_notes))
                parts.append("\n".join(info.numbered_lines[:500]))
                if len(info.numbered_lines) > 500:
                    parts.append(f"... ({len(info.numbered_lines) - 500} additional lines inspectable in sandbox)")

        # 6. Data & Spreadsheet Profiles (compact tail if workbook has >10 sheets)
        for rel, info in sorted(self.files.items()):
            if info.sheets:
                parts.append(
                    f"\n--- DATA FILE: `{rel}` (Provenance category: `{info.category}`, {len(info.sheets)} sheet(s)/object(s)) ---"
                )
                for s_idx, sh in enumerate(info.sheets):
                    if s_idx < 10 or len(info.sheets) <= 12:
                        parts.append(sh.summary_markdown)
                    else:
                        col_str = ", ".join(f"`{c}`" for c in sh.columns[:10])
                        parts.append(
                            f"#### `{rel}` -> Sheet `{sh.name}`: {sh.row_count:,} rows × {sh.col_count} cols "
                            f"(Header row {sh.header_row_1based}, data rows {sh.data_start_row_1based}–{sh.data_end_row_1based}; cols: {col_str})"
                        )

        return "\n".join(parts)


def discover_collection_root_and_papers(input_path: Path) -> tuple[Path, list[Path]]:
    """Locate the actual collection root and return sorted paper directories.

    Handles both direct layouts (`collection/paper_01/...`) and single-folder
    ZIP wrapper layouts (`zip_extracted/AI_Robotix_Hackathon_Papers/01_...`).
    """
    root = input_path.resolve()
    if not root.exists():
        raise FileNotFoundError(f"Input path does not exist: {root}")

    def _is_paper_dir(d: Path) -> bool:
        if not d.is_dir() or d.name.startswith(".") or d.name in {"__MACOSX", "__pycache__"}:
            return False
        has_pdf = any(f.suffix.lower() == ".pdf" for f in d.iterdir() if f.is_file())
        has_sub = any((d / sub).exists() for sub in ("data", "supplements", "code", "README.md"))
        return has_pdf or has_sub

    subdirs = sorted([d for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")], key=lambda p: p.name)

    # Check if root has a single wrapper directory containing the actual paper folders
    if len(subdirs) == 1 and not any(f.suffix.lower() == ".pdf" for f in root.iterdir() if f.is_file()):
        candidate = subdirs[0]
        nested = sorted([d for d in candidate.iterdir() if _is_paper_dir(d)], key=lambda p: p.name)
        if nested:
            return candidate, nested

    paper_dirs = [d for d in subdirs if _is_paper_dir(d)]
    if not paper_dirs and any(f.suffix.lower() == ".pdf" for f in root.iterdir() if f.is_file()):
        # Single-paper directory passed directly
        return root.parent, [root]

    return root, paper_dirs


def load_manifest_lookup(collection_root: Path) -> dict[str, tuple[str, str]]:
    """Read optional `sources.csv` manifest mapping relative file path -> (material_type, description)."""
    manifest_map: dict[str, tuple[str, str]] = {}
    for candidate_name in ("sources.csv", "manifest.csv"):
        mpath = collection_root / candidate_name
        if mpath.is_file():
            try:
                with mpath.open("r", encoding="utf-8-sig", errors="replace") as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        fpath = (row.get("file") or row.get("path") or "").strip().replace("\\", "/")
                        mtype = (row.get("material_type") or row.get("type") or "").strip()
                        desc = (row.get("description") or row.get("notes") or "").strip()
                        if fpath:
                            manifest_map[fpath] = (mtype, desc)
            except Exception:
                pass
    return manifest_map


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _classify_file(
    rel_posix: str,
    abs_path: Path,
    is_main_pdf: bool,
    manifest_entry: Optional[tuple[str, str]],
) -> MaterialCategory:
    ext = abs_path.suffix.lower()
    lower_rel = rel_posix.lower()
    mtype_lower = (manifest_entry[0].lower() if manifest_entry else "")
    mdesc_lower = (manifest_entry[1].lower() if manifest_entry else "")

    if is_main_pdf:
        return "main_paper_pdf"
    if ext == ".pdf":
        if any(k in lower_rel or k in mtype_lower for k in ("correction", "errat", "retract", "amendment")):
            return "correction_or_erratum"
        return "supplement_pdf"
    if ext in CODE_EXTENSIONS or lower_rel.startswith("code/") or lower_rel.startswith("scripts/"):
        if ext not in DOC_EXTENSIONS and ext != ".pdf":
            return "author_code"
    if ext in DOC_EXTENSIONS or abs_path.name in {"DESCRIPTION", "LICENSE", "README", "Makefile"}:
        return "documentation_or_readme"
    if ext in TABULAR_EXTENSIONS or ext in RDATA_EXTENSIONS:
        if "extract from publication" in mtype_lower or "extract" in mdesc_lower:
            return "published_summary_extract"
        if any(
            pat in abs_path.name.lower()
            for pat in ("reported_", "extract", "summary_counts")
        ) and abs_path.stat().st_size < 2048:
            return "published_summary_extract"
        return "raw_or_processed_data"
    return "other"


HEADING_RE = re.compile(
    r"^(?:(?:\d+(?:\.\d+)*\.?\s+)|)(Abstract|Introduction|Background|Methods|Materials and Methods|"
    r"Patients and Methods|Statistical Analysis|Results|Discussion|Conclusions?|Limitations|"
    r"References|Acknowledgements?|Supplementary|Online Methods|Table\s+\d+|Figure\s+\d+|Fig\.\s*\d+)\b",
    re.IGNORECASE,
)


def _excel_col_letter(idx_0based: int) -> str:
    """Convert 0-based column index to Excel column letters (0->A, 24->Y, 25->Z, 26->AA)."""
    res = ""
    n = idx_0based + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        res = chr(65 + rem) + res
    return res


def _index_pdf(
    info: IndexedFile,
    render_figures: bool,
    max_rendered_pages: int,
) -> list[tuple[str, int, bytes]]:
    rendered: list[tuple[str, int, bytes]] = []
    # Verify %PDF- magic header first (catches HTML paywall / verification pages saved as .pdf)
    try:
        with info.abs_path.open("rb") as fh:
            head_bytes = fh.read(1024)
        if b"%PDF-" not in head_bytes:
            snippet = head_bytes[:160].decode("utf-8", errors="replace").strip().replace("\n", " ")
            info.parse_error = f"Not a valid PDF binary (missing %PDF- header; starts with: {snippet[:90]})"
            return rendered
    except Exception as exc:
        info.parse_error = f"Unreadable PDF file: {exc}"
        return rendered

    doc = pymupdf.open(info.abs_path)
    info.num_pages = len(doc)
    candidate_visual_pages: list[tuple[int, int]] = []  # (score, 0-based page idx)

    for idx in range(len(doc)):
        page = doc[idx]
        txt = page.get_text("text") or ""
        lines = [ln.rstrip() for ln in txt.splitlines()]
        headings: list[str] = []
        for ln in lines:
            s = ln.strip()
            if 3 <= len(s) <= 90 and HEADING_RE.search(s):
                headings.append(s)

        imgs = page.get_images(full=False)
        mentions_ft = bool(re.search(r"\b(Figure|Fig\.|Table)\s+[S0-9IVX]+", txt, re.IGNORECASE))
        has_vis = bool(imgs) or mentions_ft
        if not has_vis and render_figures and info.size_bytes < 5_000_000:
            has_vis = len(page.get_drawings()) > 25

        info.pages.append(
            IndexedPage(
                page_number=idx + 1,
                text=txt,
                lines=lines,
                detected_headings=headings[:8],
                has_visual_elements=has_vis,
                mentions_figure_or_table=mentions_ft,
            )
        )

        if render_figures and (has_vis or mentions_ft):
            score = (3 if mentions_ft else 0) + (3 if imgs else 0) + (1 if has_vis else 0)
            # Prioritize main body pages over trailing reference pages
            if any("reference" in h.lower() for h in headings):
                score -= 2
            candidate_visual_pages.append((score, idx))

    if render_figures and candidate_visual_pages and max_rendered_pages > 0:
        # Select highest-scoring visual/table pages in page order
        top_indices = sorted(
            idx
            for _, idx in sorted(candidate_visual_pages, key=lambda x: (-x[0], x[1]))[:max_rendered_pages]
        )
        for idx in top_indices:
            try:
                pix = doc[idx].get_pixmap(dpi=135, alpha=False)
                rendered.append((info.rel_path, idx + 1, pix.tobytes("png")))
            except Exception:
                pass

    doc.close()
    if info.pages:
        info.stat_forensics = scan_pdf_text_statistics(
            info.rel_path, [(p.page_number, p.text) for p in info.pages]
        )
    return rendered


def _detect_smart_header(raw_df: pd.DataFrame) -> tuple[pd.DataFrame, int, int]:
    """Detect title/banner rows and multi-row headers in messy scientific spreadsheets.

    Returns `(clean_df, header_row_1based, data_start_row_1based)`.
    """
    if raw_df.empty:
        return raw_df, 1, 2

    n_rows, n_cols = raw_df.shape
    scan_limit = min(8, n_rows)

    best_header_idx = 0
    for r in range(scan_limit):
        row_vals = raw_df.iloc[r]
        non_null = [str(v).strip() for v in row_vals if pd.notna(v) and str(v).strip() != ""]
        fill_ratio = len(non_null) / max(1, n_cols)
        # Skip title rows (1-2 cells filled across a wide table) or blank rows
        if len(non_null) == 0:
            continue
        if n_cols >= 3 and len(non_null) == 1 and r + 1 < scan_limit:
            continue
        # Check if NEXT row is an even denser sub-header (like Mathys Table S2!)
        if r + 1 < scan_limit and fill_ratio < 0.45:
            next_vals = raw_df.iloc[r + 1]
            next_non_null = [str(v).strip() for v in next_vals if pd.notna(v) and str(v).strip() != ""]
            next_alpha = sum(1 for s in next_non_null if re.search(r"[A-Za-z]", s))
            if len(next_non_null) > len(non_null) and next_alpha >= max(2, int(0.6 * len(next_non_null))):
                # Combine group header on row r (forward-filled) with sub-header on row r+1!
                group_labels: list[str] = []
                last_grp = ""
                for val in row_vals:
                    s = str(val).strip() if pd.notna(val) and str(val).strip() else ""
                    if s and not s.lower().startswith("unnamed"):
                        last_grp = s
                    group_labels.append(last_grp)
                cols: list[str] = []
                seen: dict[str, int] = {}
                for c_idx, sub_val in enumerate(next_vals):
                    sub_s = str(sub_val).strip() if pd.notna(sub_val) and str(sub_val).strip() else f"col_{c_idx + 1}"
                    grp = group_labels[c_idx]
                    combined = f"{grp} :: {sub_s}" if grp and grp != sub_s else sub_s
                    cnt = seen.get(combined, 0)
                    seen[combined] = cnt + 1
                    cols.append(f"{combined}_{cnt + 1}" if cnt > 0 else combined)
                clean = raw_df.iloc[r + 2 :].copy()
                clean.columns = cols
                clean = clean.dropna(how="all")
                return clean, r + 2, r + 3

        best_header_idx = r
        break

    header_vals = raw_df.iloc[best_header_idx]
    cols = []
    seen = {}
    for c_idx, val in enumerate(header_vals):
        name = str(val).strip() if pd.notna(val) and str(val).strip() != "" else f"col_{c_idx + 1}"
        cnt = seen.get(name, 0)
        seen[name] = cnt + 1
        cols.append(f"{name}_{cnt + 1}" if cnt > 0 else name)

    clean = raw_df.iloc[best_header_idx + 1 :].copy()
    clean.columns = cols
    clean = clean.dropna(how="all")
    # Infer numeric columns cleanly where possible
    for col in clean.columns:
        try:
            converted = pd.to_numeric(clean[col])
            clean[col] = converted
        except (ValueError, TypeError):
            pass

    return clean, best_header_idx + 1, best_header_idx + 2


ID_COL_RE = re.compile(r"(patient|sample|subject|participant|donor|projid|individual|tumor|case).*id|^id$", re.I)


def _summarize_dataframe(
    df: pd.DataFrame,
    rel_path: str,
    sheet_name: str,
    header_row_1based: int,
    data_start_row_1based: int,
    banner_notes: Optional[list[str]] = None,
) -> IndexedTableSheet:
    n_rows, n_cols = df.shape
    data_end_row = data_start_row_1based + max(0, n_rows - 1)
    cols = [str(c) for c in df.columns]

    lines: list[str] = [
        f"#### `{rel_path}` -> Sheet/Object `{sheet_name}`",
        f"- Dimensions: **{n_rows:,} data rows × {n_cols} columns** "
        f"(Header at row {header_row_1based}; data rows {data_start_row_1based}–{data_end_row})",
    ]
    if banner_notes:
        lines.append(f"- Title/Notes above header: {' | '.join(banner_notes[:3])}")

    col_preview = ", ".join(f"`[{_excel_col_letter(i)}] {c}`" for i, c in enumerate(cols[:35]))
    if len(cols) > 35:
        col_preview += f", ... (+{len(cols) - 35} more columns)"
    lines.append(f"- Columns (with Excel letters): {col_preview}")

    # Key summary stats for numeric & low-cardinality categorical columns
    stat_bullets: list[str] = []
    for c in cols[:20]:
        ser = df[c]
        non_na = int(ser.notna().sum())
        if non_na == 0:
            continue
        if pd.api.types.is_numeric_dtype(ser) and not pd.api.types.is_bool_dtype(ser):
            s_num = pd.to_numeric(ser, errors="coerce").dropna()
            if not s_num.empty:
                stat_bullets.append(
                    f"`{c}` (n={len(s_num)}, min={s_num.min():.4g}, median={s_num.median():.4g}, "
                    f"mean={s_num.mean():.4g}, max={s_num.max():.4g}, sum={s_num.sum():.6g})"
                )
        else:
            vc = ser.dropna().astype(str).value_counts()
            if 1 <= len(vc) <= 12:
                top_str = ", ".join(f"{k}:{v}" for k, v in vc.head(8).items())
                stat_bullets.append(f"`{c}` (unique={len(vc)} -> {top_str})")
            else:
                stat_bullets.append(f"`{c}` (non-null={non_na}, unique={len(vc)})")

    if stat_bullets:
        lines.append("- Column stats: " + "; ".join(stat_bullets[:14]))

    # Render exact row-numbered preview (all rows if small summary table <= 25 rows, else head + tail)
    if n_rows > 0:
        preview_cols = cols[:14]
        if n_rows <= 25:
            sub = df[preview_cols].copy()
            sub.insert(0, "_row_1based", [data_start_row_1based + i for i in range(len(sub))])
            lines.append("Complete table rows (with exact 1-based row numbers):")
            lines.append(sub.to_markdown(index=False))
        else:
            head_df = df[preview_cols].head(8).copy()
            head_df.insert(0, "_row_1based", [data_start_row_1based + i for i in range(len(head_df))])
            lines.append("Sample rows (first 8 with exact 1-based row numbers):")
            lines.append(head_df.to_markdown(index=False))

    # Row hashes & sample ID extraction for deterministic cross-paper data-sharing forensics
    row_hashes: set[str] = set()
    sample_ids: set[str] = set()
    if n_rows > 0:
        sample_slice = df.head(1200)
        for row_tuple in sample_slice.itertuples(index=False, name=None):
            norm = "|".join("" if pd.isna(v) else str(v).strip() for v in row_tuple[:20])
            if norm.replace("|", ""):
                row_hashes.add(hashlib.md5(norm.encode("utf-8", errors="ignore")).hexdigest())

        for c in cols:
            if ID_COL_RE.search(c):
                vals = (
                    df[c]
                    .dropna()
                    .head(2500)
                    .astype(str)
                    .map(str.strip)
                )
                for v in vals:
                    if len(v) >= 3 and v.lower() not in {"nan", "none", "na", "control", "normal"}:
                        sample_ids.add(f"{v}")

    # Column-level rounded distribution signatures (catches shared data even when columns are renamed/dropped/reordered!)
    col_dist_hashes: dict[str, str] = {}
    if n_rows >= 12:
        for c in cols[:30]:
            s_num = pd.to_numeric(df[c], errors="coerce").dropna()
            if len(s_num) >= 12 and s_num.nunique() >= 6:
                # Skip trivial sequential index columns (1, 2, 3, ..., N)
                diffs = np.diff(np.sort(s_num.to_numpy()[:200]))
                if len(diffs) > 0 and np.all(diffs == 1):
                    continue
                rounded_sorted = "|".join(f"{float(x):.2f}" for x in np.sort(s_num.to_numpy()[:1000]))
                col_dist_hashes[c] = hashlib.md5(rounded_sorted.encode("ascii", errors="ignore")).hexdigest()

    return IndexedTableSheet(
        name=sheet_name,
        row_count=n_rows,
        col_count=n_cols,
        header_row_1based=header_row_1based,
        data_start_row_1based=data_start_row_1based,
        data_end_row_1based=data_end_row,
        columns=cols,
        summary_markdown="\n".join(lines),
        row_hashes=row_hashes,
        sample_identifiers=sample_ids,
        column_distribution_hashes=col_dist_hashes,
    )


def _index_tabular_or_rdata(info: IndexedFile) -> None:
    ext = info.abs_path.suffix.lower()
    try:
        if ext in {".csv", ".tsv", ".tab"}:
            sep = "\t" if ext in {".tsv", ".tab"} else ","
            raw_df = None
            for enc in ("utf-8-sig", "utf-8", "latin-1"):
                try:
                    raw_df = pd.read_csv(info.abs_path, sep=sep, header=None, encoding=enc, low_memory=False)
                    break
                except Exception:
                    continue
            if raw_df is None:
                raw_df = pd.read_csv(info.abs_path, sep=None, engine="python", header=None, encoding="latin-1")
            clean_df, h_row, d_start = _detect_smart_header(raw_df)
            info.sheets.append(_summarize_dataframe(clean_df, info.rel_path, "csv", h_row, d_start))
            info.table_anomalies.extend(scan_dataframe_anomalies(clean_df, info.rel_path, "csv", d_start))

        elif ext in {".xlsx", ".xls", ".ods"}:
            xl = pd.ExcelFile(info.abs_path, engine="calamine")
            for sheet_name in xl.sheet_names:
                raw_df = pd.read_excel(xl, sheet_name=sheet_name, header=None)
                if raw_df.empty:
                    continue
                banner: list[str] = []
                if raw_df.shape[0] > 1:
                    r0 = [str(v).strip() for v in raw_df.iloc[0] if pd.notna(v) and str(val := v).strip()]
                    if len(r0) == 1:
                        banner.append(r0[0])
                clean_df, h_row, d_start = _detect_smart_header(raw_df)
                info.sheets.append(
                    _summarize_dataframe(clean_df, info.rel_path, str(sheet_name), h_row, d_start, banner)
                )
                info.table_anomalies.extend(
                    scan_dataframe_anomalies(clean_df, info.rel_path, str(sheet_name), d_start)
                )

        elif ext in RDATA_EXTENSIONS:
            parsed = rdata.parser.parse_file(info.abs_path)
            converted = rdata.conversion.convert(parsed)
            if isinstance(converted, dict):
                for obj_name, obj_val in converted.items():
                    if isinstance(obj_val, pd.DataFrame):
                        info.sheets.append(
                            _summarize_dataframe(obj_val.reset_index(drop=True), info.rel_path, str(obj_name), 1, 1)
                        )
                    else:
                        arr_df = pd.DataFrame({"value": np.asarray(obj_val).ravel()[:5000]})
                        info.sheets.append(_summarize_dataframe(arr_df, info.rel_path, str(obj_name), 1, 1))
            elif isinstance(converted, pd.DataFrame):
                info.sheets.append(
                    _summarize_dataframe(converted.reset_index(drop=True), info.rel_path, "rds_object", 1, 1)
                )

        elif ext == ".parquet":
            df = pd.read_parquet(info.abs_path)
            info.sheets.append(_summarize_dataframe(df, info.rel_path, "parquet", 1, 2))

        elif ext in {".json", ".jsonl"}:
            if ext == ".jsonl":
                df = pd.read_json(info.abs_path, lines=True)
                info.sheets.append(_summarize_dataframe(df, info.rel_path, "jsonl", 1, 1))
            else:
                raw_txt = info.abs_path.read_text(encoding="utf-8", errors="replace")
                info.raw_text = raw_txt
                info.numbered_lines = [f"L{i + 1:04d}: {ln}" for i, ln in enumerate(raw_txt.splitlines()[:1000])]
                try:
                    data = json.loads(raw_txt)
                    if isinstance(data, list) and data and isinstance(data[0], dict):
                        df = pd.DataFrame(data)
                        info.sheets.append(_summarize_dataframe(df, info.rel_path, "json_records", 1, 1))
                except Exception:
                    pass

        elif ext in {".sqlite", ".db"}:
            conn = sqlite3.connect(f"file:{info.abs_path}?mode=ro", uri=True)
            try:
                tables = pd.read_sql_query("SELECT name FROM sqlite_master WHERE type='table'", conn)["name"].tolist()
                for tname in tables:
                    df = pd.read_sql_query(f'SELECT * FROM "{tname}" LIMIT 10000', conn)
                    info.sheets.append(_summarize_dataframe(df, info.rel_path, str(tname), 1, 1))
            finally:
                conn.close()

    except Exception as exc:
        info.parse_error = f"{type(exc).__name__}: {exc}"


def _audit_code_statically(rel_path: str, text: str, ext: str) -> list[str]:
    """Fast deterministic static inspection for potential planted bugs or reproducibility hazards."""
    notes: list[str] = []
    lines = text.splitlines()

    if ext == ".py":
        try:
            ast.parse(text)
        except SyntaxError as syn:
            notes.append(f"SYNTAX ERROR at line {syn.lineno}: {syn.msg}")

    # Common reproducibility / planted-error patterns in scientific Python & R scripts
    patterns = [
        (r"\.dropna\s*\(", "Drops rows with missing values (`.dropna()`); verify sample size matches reported N."),
        (r"na\.omit\s*\(", "Drops incomplete cases (`na.omit()`); verify sample size matches reported N."),
        (r"\b(fit_transform)\b.*train", None),
        (r"StandardScaler\(\)\.fit_transform\(", "Potential preprocessing across full dataset before train/test split (check for data leakage)."),
        (r"\b(head|iloc\[:|slice)\b", "Subsets rows via `.head()` / slicing; check whether full dataset was analyzed."),
        (r"(!=|==|>|<)\s*[-+]?\d+", None),
        (r"(p_val|pval|p\.value)\s*=\s*0\.\d+", "Hardcoded p-value assignment detected in code!"),
        (r"random\.seed|np\.random\.seed|set\.seed|random_state", "Explicit random seed call present."),
    ]
    found_seed = False
    for idx, ln in enumerate(lines, start=1):
        stripped = ln.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if re.search(r"random\.seed|np\.random\.seed|set\.seed|random_state", stripped):
            found_seed = True
        if re.search(r"(p_val|pval|pvalue|accuracy|auc)\s*=\s*[0-9]+\.[0-9]+", stripped, re.I):
            notes.append(f"Line {idx}: Hardcoded statistical metric assignment (`{stripped[:80]}`).")
        if re.search(r"\.drop_duplicates\(", stripped):
            notes.append(f"Line {idx}: Deduplication call (`{stripped[:80]}`); check row count impact.")
        if re.search(r"\.dropna\(|na\.omit\(", stripped):
            notes.append(f"Line {idx}: Missing-data filtering (`{stripped[:80]}`); check if N shrinks silently.")

    if any(k in text for k in ("RandomForest", "LogisticRegression", "KFold", "sample(", "rnorm(")) and not found_seed:
        notes.append("Stochastic modeling/sampling detected without an explicit random seed (`random_state` / `set.seed`).")

    return notes[:10]


def _index_code_or_doc(info: IndexedFile) -> None:
    ext = info.abs_path.suffix.lower()
    try:
        raw = None
        for enc in ("utf-8-sig", "utf-8", "latin-1"):
            try:
                raw = info.abs_path.read_text(encoding=enc)
                break
            except UnicodeDecodeError:
                continue
        if raw is None:
            raw = info.abs_path.read_text(encoding="utf-8", errors="replace")

        if ext == ".ipynb":
            nb = json.loads(raw)
            rendered_lines: list[str] = []
            code_accum: list[str] = []
            line_counter = 1
            for c_idx, cell in enumerate(nb.get("cells", []), start=1):
                ctype = cell.get("cell_type", "unknown")
                src = "".join(cell.get("source", []))
                rendered_lines.append(f"L{line_counter:04d}: # --- Notebook Cell {c_idx} [{ctype}] ---")
                line_counter += 1
                for sln in src.splitlines():
                    rendered_lines.append(f"L{line_counter:04d}: {sln}")
                    line_counter += 1
                if ctype == "code":
                    code_accum.append(src)
                    for out in cell.get("outputs", [])[:3]:
                        otxt = "".join(out.get("text", []) or out.get("data", {}).get("text/plain", []))
                        if otxt:
                            for oln in otxt.splitlines()[:15]:
                                rendered_lines.append(f"L{line_counter:04d}: # [CELL OUTPUT] {oln}")
                                line_counter += 1
            info.raw_text = "\n".join(code_accum)
            info.numbered_lines = rendered_lines
            info.static_code_notes = _audit_code_statically(info.rel_path, info.raw_text, ".py")
        else:
            info.raw_text = raw
            info.numbered_lines = [f"L{i + 1:04d}: {ln}" for i, ln in enumerate(raw.splitlines())]
            if info.category == "author_code":
                info.static_code_notes = _audit_code_statically(info.rel_path, raw, ext)
    except Exception as exc:
        info.parse_error = f"{type(exc).__name__}: {exc}"


def index_paper_directory(
    paper_dir: Path,
    collection_root: Path,
    manifest_lookup: dict[str, tuple[str, str]],
    max_figure_pages: int = 8,
) -> PaperIndex:
    """Deterministically index every file inside a single paper's directory."""
    paper_id = paper_dir.name
    all_files = sorted([p for p in paper_dir.rglob("*") if p.is_file() and not p.name.startswith(".")])

    # Identify main article PDF (prefer `paper.pdf`, else root-level PDF not named supplement/correction)
    main_pdf_rel: Optional[str] = None
    pdf_candidates = [p for p in all_files if p.suffix.lower() == ".pdf"]
    for p in pdf_candidates:
        if p.parent == paper_dir and p.name.lower() in {"paper.pdf", "manuscript.pdf", "article.pdf", "main.pdf"}:
            main_pdf_rel = p.relative_to(paper_dir).as_posix()
            break
    if main_pdf_rel is None:
        root_pdfs = [
            p for p in pdf_candidates
            if p.parent == paper_dir and not any(k in p.name.lower() for k in ("supp", "correction", "errat"))
        ]
        if root_pdfs:
            main_pdf_rel = root_pdfs[0].relative_to(paper_dir).as_posix()
        elif pdf_candidates:
            main_pdf_rel = pdf_candidates[0].relative_to(paper_dir).as_posix()

    indexed_files: dict[str, IndexedFile] = {}
    rendered_pages: list[tuple[str, int, bytes]] = []

    for fpath in all_files:
        rel_in_paper = fpath.relative_to(paper_dir).as_posix()
        try:
            rel_in_coll = fpath.relative_to(collection_root).as_posix()
        except ValueError:
            rel_in_coll = f"{paper_id}/{rel_in_paper}"

        m_entry = manifest_lookup.get(rel_in_coll) or manifest_lookup.get(rel_in_paper)
        is_main = rel_in_paper == main_pdf_rel
        category = _classify_file(rel_in_paper, fpath, is_main, m_entry)

        info = IndexedFile(
            rel_path=rel_in_paper,
            abs_path=fpath,
            size_bytes=fpath.stat().st_size,
            sha256=_sha256_file(fpath),
            category=category,
            manifest_type=m_entry[0] if m_entry else None,
            manifest_description=m_entry[1] if m_entry else None,
        )

        ext = fpath.suffix.lower()
        if ext == ".pdf":
            budget = max_figure_pages if is_main else (2 if category == "correction_or_erratum" else 0)
            rendered = _index_pdf(info, render_figures=(budget > 0), max_rendered_pages=budget)
            rendered_pages.extend(rendered)
        elif ext in TABULAR_EXTENSIONS or ext in RDATA_EXTENSIONS:
            _index_tabular_or_rdata(info)
        else:
            _index_code_or_doc(info)

        indexed_files[rel_in_paper] = info

    return PaperIndex(
        paper_id=paper_id,
        paper_dir=paper_dir,
        files=indexed_files,
        main_pdf_rel_path=main_pdf_rel,
        rendered_figure_pages=rendered_pages,
    )
