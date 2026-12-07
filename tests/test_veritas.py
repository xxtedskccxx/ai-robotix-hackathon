"""Automated tests verifying indexing, airgapped sandbox, zero-fabrication citation gatekeeper, and data forensics."""

from __future__ import annotations

from pathlib import Path
import pandas as pd
import pytest

from veritas.citation_verifier import (
    CitationAuditStats,
    enforce_word_limit,
    verify_and_repair_dossier,
    verify_single_citation,
)
from veritas.forensics import run_collection_forensics
from veritas.indexer import (
    discover_collection_root_and_papers,
    index_paper_directory,
    load_manifest_lookup,
)
from veritas.sandbox import ReproductionSandbox
from veritas.schemas import (
    AuthorQuestion,
    DataAndCodeCheckSection,
    EvaluatedClaim,
    PaperDossier,
    RecommendationSection,
    ReportingGapsSection,
    SourceCitation,
)

SAMPLE_DIR = Path(__file__).resolve().parent.parent / "data" / "sample_collection"


@pytest.mark.skipif(not SAMPLE_DIR.exists(), reason="Local sample_collection not staged")
def test_sample_collection_indexing_all_formats() -> None:
    root, papers = discover_collection_root_and_papers(SAMPLE_DIR)
    assert len(papers) == 5
    manifest = load_manifest_lookup(root)

    # Check Paper 02 smart Excel header detection (Table S4 header is row 3)
    p2 = index_paper_directory(papers[1], root, manifest, max_figure_pages=2)
    xlsx_info = p2.files["data/supplementary_tables_S1_to_S11.xlsx"]
    assert xlsx_info.parse_error is None
    s4 = next(s for s in xlsx_info.sheets if s.name == "Table S4")
    assert s4.header_row_1based == 3
    assert "Patient ID #" in s4.columns
    assert "CancerSEEK Test Result" in s4.columns

    # Check Paper 04 R binary .rda parsing without R installed
    p4 = index_paper_directory(papers[3], root, manifest, max_figure_pages=2)
    rda_info = p4.files["data/ParsonsGBM08.rda"]
    assert rda_info.parse_error is None
    obj_names = {s.name for s in rda_info.sheets}
    assert {"BackRatesGBM", "GeneAlterGBM", "GeneCovGBM", "GeneSampGBM"} <= obj_names

    # Check Paper 05 24MB .xlsx + legacy .xls parsing
    p5 = index_paper_directory(papers[4], root, manifest, max_figure_pages=2)
    assert p5.files["data/supplementary_table_08.xls"].parse_error is None
    assert p5.files["supplements/author_correction.pdf"].category == "correction_or_erratum"


def test_sandbox_network_airgap_and_secret_stripping(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "super_secret_do_not_leak")
    (tmp_path / "data").mkdir()
    pd.DataFrame({"group": ["A", "B"], "cases": [30, 15], "total": [60, 182]}).to_csv(
        tmp_path / "data" / "counts.csv", index=False
    )

    sbx = ReproductionSandbox(tmp_path, timeout_sec=20)

    # 1. Verify statistical computation succeeds
    res_ok = sbx.run_python(
        "df = pd.read_csv(PAPER_DIR / 'data/counts.csv')\n"
        "odds, pval = stats.fisher_exact([[30, 30], [15, 167]])\n"
        "print(f'OR={odds:.2f}, p={pval:.3e}')",
        description="Fisher exact check",
    )
    assert res_ok.exit_code == 0
    assert "OR=11.13" in res_ok.stdout

    # 2. Verify outbound network calls are blocked inside sandbox (Rule 6.b)
    res_net = sbx.run_python(
        "import urllib.request\nurllib.request.urlopen('https://example.com', timeout=2)",
        description="Attempt forbidden external network call",
    )
    assert res_net.exit_code != 0
    assert "External network access is disabled" in res_net.stderr

    # 3. Verify API keys are stripped from child environment (Rule 9.d)
    res_env = sbx.run_python(
        "import os\nprint('KEY_PRESENT:', 'GEMINI_API_KEY' in os.environ)",
        description="Check secret isolation",
    )
    assert "KEY_PRESENT: False" in res_env.stdout


@pytest.mark.skipif(not SAMPLE_DIR.exists(), reason="Local sample_collection not staged")
def test_citation_verifier_drops_fabrications_and_snaps_journal_folios() -> None:
    root, papers = discover_collection_root_and_papers(SAMPLE_DIR)
    manifest = load_manifest_lookup(root)
    p1 = index_paper_directory(papers[0], root, manifest, max_figure_pages=0)
    stats = CitationAuditStats()

    # 1. Fabricated nonexistent file MUST be rejected (returns None)
    fake = SourceCitation(
        paper_id=p1.paper_id,
        file_path="data/nonexistent_fabricated_raw_patients.csv",
        locator="rows 1-2000",
        evidence_snippet="Fabricated raw genotypes",
    )
    assert verify_single_citation(fake, p1, None, stats) is None
    assert stats.dropped_unverified == 1

    # 2. Journal folio page 2210 for rs864745 MUST snap to actual 1-based PDF page 3
    folio_cit = SourceCitation(
        paper_id=p1.paper_id,
        file_path="paper.pdf",
        locator="p. 2210, Table 2",
        page_number=2210,
        evidence_snippet="rs864745 JAZF1 Intron 1 1.10 4.6×10−5 Zeggini",
    )
    snapped = verify_single_citation(folio_cit, p1, None, stats)
    assert snapped is not None
    assert snapped.verified is True
    assert snapped.page_number == 3

    # 3. Basename `correction.pdf` canonicalizes to `supplements/correction.pdf`
    short_cit = SourceCitation(
        paper_id=p1.paper_id,
        file_path="correction.pdf",
        locator="p. 1",
        page_number=1,
        evidence_snippet="rs864745 Published P Value should read 4.6×10−5",
    )
    canon = verify_single_citation(short_cit, p1, None, stats)
    assert canon is not None
    assert canon.file_path == "supplements/correction.pdf"

    # 4. Word count enforcer strictly caps summary at <= 150 words
    long_summary = " ".join([f"word{i}." if i % 15 == 0 else f"word{i}" for i in range(1, 210)])
    trimmed = enforce_word_limit(long_summary, max_words=150)
    assert len(trimmed.split()) <= 150


def test_cross_paper_forensics_catches_hidden_shared_data(tmp_path: Path) -> None:
    """Verify forensics engine catches overlapping patient rows and sample IDs even when filenames differ."""
    p_a = tmp_path / "Study_Alpha"
    p_b = tmp_path / "Study_Beta"
    (p_a / "data").mkdir(parents=True)
    (p_b / "data").mkdir(parents=True)
    (p_a / "README.md").write_text("Cohort A analysis", encoding="utf-8")
    (p_b / "README.md").write_text("Cohort B analysis", encoding="utf-8")

    shared_df = pd.DataFrame(
        {
            "patient_id": [f"PT_{i:04d}" for i in range(1, 21)],
            "age": [50 + (i % 15) for i in range(1, 21)],
            "biomarker": [round(1.25 * i, 2) for i in range(1, 21)],
        }
    )
    shared_df.to_csv(p_a / "data" / "discovery_cohort.csv", index=False)
    # Study Beta reuses 15 of the exact same 20 patients plus 5 new ones under a different filename!
    beta_df = pd.concat(
        [
            shared_df.iloc[:15],
            pd.DataFrame(
                {
                    "patient_id": [f"PT_9{i:03d}" for i in range(1, 6)],
                    "age": [61, 62, 63, 64, 65],
                    "biomarker": [0.5, 0.7, 0.9, 1.1, 1.3],
                }
            ),
        ],
        ignore_index=True,
    )
    beta_df.to_csv(p_b / "data" / "validation_set_renamed.csv", index=False)

    ix_a = index_paper_directory(p_a, tmp_path, {}, max_figure_pages=0)
    ix_b = index_paper_directory(p_b, tmp_path, {}, max_figure_pages=0)
    report = run_collection_forensics([ix_a, ix_b])

    kinds = {m.match_kind for m in report.matches}
    assert "row_overlap" in kinds
    assert "sample_id_overlap" in kinds
