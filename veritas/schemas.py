"""Pydantic v2 data models for strict structured outputs, citations, and dossiers."""

from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, Field


ClaimVerdict = Literal[
    "Supported",
    "Partially supported",
    "Not supported",
    "Cannot be assessed",
]

RecommendationChoice = Literal[
    "Accept",
    "Minor revision",
    "Major revision",
    "Reject",
]

ConfidenceLevel = Literal["High", "Moderate", "Low"]

MaterialCategory = Literal[
    "main_paper_pdf",
    "correction_or_erratum",
    "supplement_pdf",
    "raw_or_processed_data",
    "published_summary_extract",
    "author_code",
    "documentation_or_readme",
    "other",
]


class SourceCitation(BaseModel):
    """Exact, verifiable source location inside a paper's directory."""

    paper_id: str = Field(description="Folder identifier of the paper, e.g. '01_Meigs_2008_Type_2_Diabetes'.")
    file_path: str = Field(
        description="Relative path inside the paper folder, e.g. 'paper.pdf', 'data/table_1.csv', 'code/run.py', or '[Sandbox Verification]'."
    )
    locator: str = Field(
        description=(
            "Exact location in the file: e.g. 'p. 4, Section Results, Table 2', "
            "'p. 6, Figure 1B', 'sheet Table S4, rows 4-1820, col CancerSEEK Test Result', "
            "or 'lines 42-58'."
        )
    )
    page_number: Optional[int] = Field(
        default=None,
        description="1-based page number when file_path is a PDF; null otherwise.",
    )
    sheet_or_object: Optional[str] = Field(
        default=None,
        description="Worksheet name (for Excel) or object name (for .rda/.rds) if applicable.",
    )
    line_or_row_range: Optional[str] = Field(
        default=None,
        description="1-based line range (for code/text) or row range (for CSV/Excel) if applicable, e.g. '2-4' or '42-55'.",
    )
    evidence_snippet: str = Field(
        description="Short verbatim quote, exact table cell values, or exact computed reproduction numbers from this location."
    )
    verified: bool = Field(
        default=False,
        description="Populated deterministically by CitationVerifier after checking the index.",
    )
    verification_note: Optional[str] = Field(
        default=None,
        description="Deterministic verification status or auto-correction audit note.",
    )


class ExtractedClaim(BaseModel):
    """Initial structured claim extracted in Stage 2 to guide sandbox reproduction."""

    claim_number: int = Field(description="1-based sequential claim number.")
    claim_text: str = Field(description="Clear statement of a core scientific/quantitative claim made by the paper.")
    claim_type: Literal["quantitative_result", "methodological", "comparative_or_clinical", "mechanistic"] = Field(
        description="Category of claim."
    )
    reported_metrics: list[str] = Field(
        default_factory=list,
        description="Exact numbers, p-values, CIs, sample sizes, or effect sizes stated for this claim.",
    )
    primary_locations: list[str] = Field(
        default_factory=list,
        description="Where this claim appears in paper.pdf (e.g. 'p. 1 Abstract; p. 4 Table 2').",
    )
    verification_plan: str = Field(
        description="Concrete step-by-step plan to recompute or audit this claim using supplied data, code, figures, or supplements."
    )


class ClaimExtractionOutput(BaseModel):
    """Stage 2 structured output: paper overview, claims, and sandbox tasks."""

    paper_title: str
    draft_summary_150w: str = Field(description="Concise summary of what the paper claims in <= 140 words.")
    claims: list[ExtractedClaim] = Field(min_length=4, max_length=8)
    correction_or_supplement_alerts: list[str] = Field(
        default_factory=list,
        description="Any discrepancies or amendments noted in correction.pdf, author_correction.pdf, reporting_summary.pdf, or README.md.",
    )
    priority_sandbox_checks: list[str] = Field(
        default_factory=list,
        description="Specific statistical recalculations, code executions, or table cross-checks to run in Python.",
    )


class EvaluatedClaim(BaseModel):
    """Final adjudicated claim with verdict, quantitative comparison, and verified citations."""

    claim_number: int
    claim_statement: str = Field(description="The numbered key claim made by the paper.")
    verdict: ClaimVerdict
    reported_vs_reproduced: str = Field(
        description=(
            "Explicit comparison of what the authors reported vs what step-by-step data/code/table "
            "reproduction yielded (or why independent calculation is impossible from supplied files)."
        )
    )
    reasoning: str = Field(
        description="Detailed methodological and evidentiary justification matching evidence strength."
    )
    citations: list[SourceCitation] = Field(
        min_length=1,
        description="Exact verified citations supporting this verdict.",
    )


class DataAndCodeCheckSection(BaseModel):
    """Structured breakdown of Data and Code verification."""

    verified_items: list[str] = Field(
        description="Calculations, counts, statistics, tables, or scripts successfully reproduced/verified, each citing exact files/locations and numbers."
    )
    failed_or_discrepant_items: list[str] = Field(
        description="Discrepancies, statistical flaws, code bugs, errata mismatches, or contradictions found, with exact citations (empty list if none)."
    )
    could_not_be_run_or_verified: list[str] = Field(
        description="Analyses, raw pipelines, or external code/controlled datasets that could not be executed or independently verified from supplied files, with exact citations."
    )


class ReportingGapsSection(BaseModel):
    """Reporting gaps strictly separating documented problems from missing information."""

    documented_problems: list[str] = Field(
        description="Concrete problems, methodological flaws, published corrections, non-independent tests, or inconsistencies documented in the supplied files (with exact citations)."
    )
    missing_information: list[str] = Field(
        description="Unavailable raw participant data, missing censoring times, absent supplementary methods/code, or unreported parameters (kept strictly separate from documented problems)."
    )


class AuthorQuestion(BaseModel):
    """Targeted question for the authors grounded in a specific finding."""

    question: str
    grounding_citation: SourceCitation


class RecommendationSection(BaseModel):
    """ Editorial recommendation and calibrated confidence."""

    decision: RecommendationChoice
    confidence: ConfidenceLevel
    confidence_score: Optional[float] = Field(
        default=None,
        description="Calibrated numerical confidence between 0.0 and 1.0.",
    )
    rationale: str = Field(
        description="Concise synthesis explaining how the evidence verdicts, data/code checks, and reporting gaps justify this decision and confidence."
    )


class PaperDossier(BaseModel):
    """Complete review dossier for a single paper matching all competition requirements."""

    paper_id: str
    paper_title: str
    summary: str = Field(
        description="What the paper claims, strictly in 150 words or fewer."
    )
    main_claims_and_evidence: list[EvaluatedClaim] = Field(
        min_length=3,
        description="Numbered main claims paired with Evidence Check verdicts and exact citations.",
    )
    data_and_code_check: DataAndCodeCheckSection
    reporting_gaps: ReportingGapsSection
    questions_for_authors: list[AuthorQuestion] = Field(min_length=2)
    recommendation: RecommendationSection


class SharedDataFinding(BaseModel):
    """Evidence of shared/overlapping datasets or cohorts across papers."""

    papers_involved: list[str]
    relationship_type: Literal[
        "identical_or_subset_data_files",
        "overlapping_sample_or_patient_ids",
        "shared_underlying_cohort_or_reference_data",
    ]
    description: str
    citations: list[SourceCitation]


class ConflictingFinding(BaseModel):
    """Conflicting or contrasting scientific/methodological findings across papers."""

    papers_involved: list[str]
    topic_or_target: str
    nature_of_conflict: str
    citations: list[SourceCitation]


class CollectionSummary(BaseModel):
    """Cross-collection synthesis produced after all individual paper dossiers complete."""

    collection_overview: str = Field(
        description="Concise executive synthesis of the reviewed paper collection and verdict distribution."
    )
    conflicting_findings: list[ConflictingFinding] = Field(
        description="Conflicting findings, contradictory effect estimates, or methodological tensions across papers (explicitly state if none are direct contradictions vs contrasting standards)."
    )
    shared_data_studies: list[SharedDataFinding] = Field(
        description="Studies that share exact data rows, sample IDs, cohorts, or reference datasets."
    )
    further_evidence_needed: list[str] = Field(
        description="Concrete, prioritized evidence, raw datasets, prospective validations, and code artifacts needed across the collection."
    )
