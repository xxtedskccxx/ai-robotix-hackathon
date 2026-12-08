"""Deterministic cross-paper data forensics: detects shared datasets, overlapping IDs, and cohorts."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import combinations

from veritas.indexer import PaperIndex


KNOWN_COHORT_PATTERNS: dict[str, re.Pattern[str]] = {
    "Framingham Heart Study / Offspring Cohort": re.compile(r"\bFramingham\s+(?:Heart\s+Study|Offspring)\b", re.I),
    "ROSMAP (Religious Orders Study / Memory and Aging Project)": re.compile(
        r"\b(?:ROSMAP|Religious\s+Orders\s+Study|Rush\s+Memory\s+and\s+Aging\s+Project)\b", re.I
    ),
    "TCGA (The Cancer Genome Atlas)": re.compile(r"\b(?:TCGA|The\s+Cancer\s+Genome\s+Atlas)\b", re.I),
    "UK Biobank": re.compile(r"\bUK\s+Biobank\b", re.I),
    "ADNI (Alzheimer's Disease Neuroimaging Initiative)": re.compile(
        r"\b(?:ADNI|Alzheimer'?s\s+Disease\s+Neuroimaging\s+Initiative)\b", re.I
    ),
    "NHANES": re.compile(r"\bNHANES\b"),
    "MIMIC-III / MIMIC-IV": re.compile(r"\bMIMIC-(?:III|IV|3|4)\b", re.I),
    "1000 Genomes / HapMap": re.compile(r"\b(?:1000\s+Genomes|HapMap)\b", re.I),
}


@dataclass
class CrossPaperMatch:
    paper_a: str
    paper_b: str
    match_kind: str  # sha256_exact | row_overlap | sample_id_overlap | column_schema_overlap | named_cohort_overlap
    evidence_summary: str
    locator_a: str
    locator_b: str


@dataclass
class CollectionForensicsReport:
    matches: list[CrossPaperMatch] = field(default_factory=list)
    cohorts_by_paper: dict[str, list[str]] = field(default_factory=dict)

    def to_prompt_text(self) -> str:
        lines = ["=== DETERMINISTIC CROSS-PAPER DATA & COHORT FORENSICS REPORT ==="]
        if self.cohorts_by_paper:
            lines.append("Detected Named Cohorts / Registries per Paper:")
            for pid, cohorts in sorted(self.cohorts_by_paper.items()):
                lines.append(f"  - `{pid}`: {', '.join(cohorts) if cohorts else '(no standard named registry matched)'}")

        if not self.matches:
            lines.append(
                "\nDeterministic File/Row/ID Overlap Scan: ZERO identical data files, ZERO overlapping data row hashes, "
                "and ZERO shared patient/sample IDs were detected across the supplied paper folders."
            )
        else:
            lines.append(f"\nDeterministic Overlap Matches Detected ({len(self.matches)}):")
            for m in self.matches:
                lines.append(
                    f"  * [{m.match_kind}] `{m.paper_a}` ({m.locator_a}) <-> `{m.paper_b}` ({m.locator_b}): {m.evidence_summary}"
                )
        return "\n".join(lines)


def run_collection_forensics(paper_indices: list[PaperIndex]) -> CollectionForensicsReport:
    """Compare all files, spreadsheets, sample IDs, and cohorts across every pair of papers."""
    report = CollectionForensicsReport()

    # 1. Detect named cohorts per paper with exact page locators
    cohort_locators: dict[tuple[str, str], str] = {}
    for p_idx in paper_indices:
        found_cohorts: list[str] = []
        for rel, finfo in p_idx.files.items():
            if finfo.pages:
                for pg in finfo.pages:
                    for cname, creg in KNOWN_COHORT_PATTERNS.items():
                        if creg.search(pg.text):
                            if cname not in found_cohorts:
                                found_cohorts.append(cname)
                                cohort_locators[(p_idx.paper_id, cname)] = f"{rel} (p. {pg.page_number})"
            elif finfo.raw_text:
                for cname, creg in KNOWN_COHORT_PATTERNS.items():
                    if creg.search(finfo.raw_text) and cname not in found_cohorts:
                        found_cohorts.append(cname)
                        cohort_locators[(p_idx.paper_id, cname)] = f"{rel}"
        report.cohorts_by_paper[p_idx.paper_id] = found_cohorts

    # 2. Pairwise file SHA-256, row-hash overlap, sample ID overlap, and cohort overlap
    for pa, pb in combinations(paper_indices, 2):
        # 2a. Exact file SHA-256 match (excluding tiny empty files)
        for rel_a, fa in pa.files.items():
            if fa.size_bytes < 32 or fa.category == "documentation_or_readme":
                continue
            for rel_b, fb in pb.files.items():
                if fb.size_bytes < 32 or fb.category == "documentation_or_readme":
                    continue
                if fa.sha256 == fb.sha256:
                    report.matches.append(
                        CrossPaperMatch(
                            paper_a=pa.paper_id,
                            paper_b=pb.paper_id,
                            match_kind="sha256_exact",
                            evidence_summary=f"Byte-identical file SHA-256 ({fa.sha256[:12]}..., {fa.size_bytes:,} bytes).",
                            locator_a=rel_a,
                            locator_b=rel_b,
                        )
                    )

        # 2b. Tabular row-hash containment/Jaccard & sample identifier overlap
        for rel_a, fa in pa.files.items():
            for sh_a in fa.sheets:
                for rel_b, fb in pb.files.items():
                    for sh_b in fb.sheets:
                        # Row-hash overlap
                        if len(sh_a.row_hashes) >= 3 and len(sh_b.row_hashes) >= 3:
                            shared_rows = sh_a.row_hashes & sh_b.row_hashes
                            min_len = min(len(sh_a.row_hashes), len(sh_b.row_hashes))
                            containment = len(shared_rows) / min_len
                            if len(shared_rows) >= 3 and containment >= 0.15:
                                report.matches.append(
                                    CrossPaperMatch(
                                        paper_a=pa.paper_id,
                                        paper_b=pb.paper_id,
                                        match_kind="row_overlap",
                                        evidence_summary=(
                                            f"{len(shared_rows)} identical data rows shared "
                                            f"({containment:.1%} of smaller table; {sh_a.row_count} vs {sh_b.row_count} rows)."
                                        ),
                                        locator_a=f"{rel_a} [{sh_a.name}]",
                                        locator_b=f"{rel_b} [{sh_b.name}]",
                                    )
                                )

                        # Sample / Patient ID overlap
                        if len(sh_a.sample_identifiers) >= 3 and len(sh_b.sample_identifiers) >= 3:
                            shared_ids = sorted(sh_a.sample_identifiers & sh_b.sample_identifiers)
                            # Ignore pure small integers '1','2','3' unless columns & schemas also match
                            non_trivial_ids = [x for x in shared_ids if not x.isdigit()]
                            shared_cols = set(c.lower() for c in sh_a.columns) & set(c.lower() for c in sh_b.columns)
                            if len(non_trivial_ids) >= 3 or (len(shared_ids) >= 10 and len(shared_cols) >= 3):
                                preview_ids = ", ".join(shared_ids[:6])
                                report.matches.append(
                                    CrossPaperMatch(
                                        paper_a=pa.paper_id,
                                        paper_b=pb.paper_id,
                                        match_kind="sample_id_overlap",
                                        evidence_summary=(
                                            f"{len(shared_ids)} overlapping sample/patient identifiers "
                                            f"(e.g. {preview_ids})."
                                        ),
                                        locator_a=f"{rel_a} [{sh_a.name}]",
                                        locator_b=f"{rel_b} [{sh_b.name}]",
                                    )
                                )

                        # Renamed / Reordered / Subsetted Column Distribution Overlap
                        if sh_a.column_distribution_hashes and sh_b.column_distribution_hashes:
                            inv_b = {h: col_b for col_b, h in sh_b.column_distribution_hashes.items()}
                            matched_pairs = [
                                (col_a, inv_b[h])
                                for col_a, h in sh_a.column_distribution_hashes.items()
                                if h in inv_b
                            ]
                            if len(matched_pairs) >= 2:
                                pair_desc = ", ".join(f"`{ca}`==`{cb}`" for ca, cb in matched_pairs[:4])
                                report.matches.append(
                                    CrossPaperMatch(
                                        paper_a=pa.paper_id,
                                        paper_b=pb.paper_id,
                                        match_kind="renamed_column_distribution_overlap",
                                        evidence_summary=(
                                            f"{len(matched_pairs)} numeric columns have identical rounded value distributions "
                                            f"even across potentially renamed/subsetted schemas ({pair_desc})."
                                        ),
                                        locator_a=f"{rel_a} [{sh_a.name}]",
                                        locator_b=f"{rel_b} [{sh_b.name}]",
                                    )
                                )

        # 2c. Named cohort overlap
        shared_cohorts = set(report.cohorts_by_paper.get(pa.paper_id, [])) & set(
            report.cohorts_by_paper.get(pb.paper_id, [])
        )
        for cname in sorted(shared_cohorts):
            report.matches.append(
                CrossPaperMatch(
                    paper_a=pa.paper_id,
                    paper_b=pb.paper_id,
                    match_kind="named_cohort_overlap",
                    evidence_summary=f"Both studies reference cohort/registry '{cname}'.",
                    locator_a=cohort_locators.get((pa.paper_id, cname), "paper.pdf"),
                    locator_b=cohort_locators.get((pb.paper_id, cname), "paper.pdf"),
                )
            )

    return report
