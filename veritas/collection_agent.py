"""Cross-collection synthesis agent: detects conflicting findings, shared datasets, and evidence gaps."""

from __future__ import annotations

import json

from veritas.citation_verifier import CitationAuditStats, verify_collection_summary_citations
from veritas.config import ReviewConfig
from veritas.forensics import CollectionForensicsReport
from veritas.indexer import PaperIndex
from veritas.llm_client import GeminiClient
from veritas.schemas import CollectionSummary, PaperDossier


COLLECTION_SYSTEM_PROMPT = """You are the Chair of a Scientific Peer-Review Panel synthesizing audit dossiers across an entire collection of papers.

Your task is to produce a rigorous, evidence-grounded `CollectionSummary` covering:
1. `collection_overview`: Executive overview of the collection, scope, and verdict distribution.
2. `conflicting_findings`:
   - Identify any direct empirical contradictions across papers (e.g. opposing effect directions, conflicting biomarker accuracies, incompatible gene/allele associations, or methodological standards where one paper flags a pitfall committed by another).
   - If the papers address distinct clinical questions without direct empirical contradiction, explicitly state that no direct empirical contradictions exist while highlighting substantive methodological/thematic tensions across overlapping genes/pathways/diseases (e.g. APOE in Alzheimer's across genetics vs single-cell transcriptomics, or somatic cancer mutations across tissue vs liquid biopsy), grounded with exact citations.
3. `shared_data_studies`:
   - Report ALL studies that share identical files, overlapping data rows, overlapping patient/sample IDs, shared underlying cohorts/registries, or shared reference datasets — strictly grounded in the Deterministic Cross-Paper Forensics Report and paper dossiers.
   - Do NOT invent shared datasets if the deterministic scan found zero file/row/ID/cohort overlap; report exact verified findings honestly.
4. `further_evidence_needed`:
   - Concrete, actionable list of raw datasets (e.g., controlled-access participant genotypes/survival censoring times), independent prospective validations, and reproducible analysis scripts needed across the collection.

CRITICAL RULE: Every `SourceCitation` MUST use an exact `paper_id` and `file_path` from the supplied collection. Never fabricate citations.
WRITING STYLE: Write dry, direct technical referee notes. Never use em-dashes in prose. Never use promotional adjectives (landmark, seminal, foundational, state-of-the-art, robust, comprehensive, rigorous, notably, furthermore, overall). Name exact files, variables, sample sizes, and statistics."""


def synthesize_collection_summary(
    dossiers: list[PaperDossier],
    indices: list[PaperIndex],
    forensics: CollectionForensicsReport,
    llm: GeminiClient,
    config: ReviewConfig,
) -> tuple[CollectionSummary, CitationAuditStats]:
    """Generate and deterministically citation-verify the cross-paper `CollectionSummary`."""
    indices_by_id = {ix.paper_id: ix for ix in indices}

    dossier_digests = []
    for d in dossiers:
        ix = indices_by_id.get(d.paper_id)
        avail_files = sorted(ix.files.keys()) if ix else []
        dossier_digests.append(
            {
                "paper_id": d.paper_id,
                "paper_title": d.paper_title,
                "available_files": avail_files,
                "summary": d.summary,
                "claims": [
                    {
                        "claim_number": c.claim_number,
                        "claim_statement": c.claim_statement,
                        "verdict": c.verdict,
                        "reported_vs_reproduced": c.reported_vs_reproduced,
                        "citations": [cit.model_dump() for cit in c.citations[:2]],
                    }
                    for c in d.main_claims_and_evidence
                ],
                "data_and_code_check": d.data_and_code_check.model_dump(),
                "reporting_gaps": d.reporting_gaps.model_dump(),
                "recommendation": d.recommendation.model_dump(),
            }
        )

    prompt = (
        f"{forensics.to_prompt_text()}\n\n"
        "=== COMPLETED INDIVIDUAL PAPER DOSSIERS ===\n"
        f"{json.dumps(dossier_digests, indent=2)}\n\n"
        "Synthesize the `CollectionSummary` strictly grounded in the dossiers and deterministic forensics report above."
    )

    try:
        summary = llm.generate_structured(
            phase="4_collection_synthesis",
            paper_id="COLLECTION",
            model=config.collection_model,
            system_instruction=COLLECTION_SYSTEM_PROMPT,
            content_blocks=prompt,
            schema_cls=CollectionSummary,
            thinking_level=config.collection_thinking,
        )
    except Exception as exc:
        summary = CollectionSummary(
            collection_overview=(
                f"Reviewed {len(dossiers)} papers across the collection: "
                + ", ".join(f"`{d.paper_id}` ({d.recommendation.decision})" for d in dossiers)
                + f". (Fallback collection synthesis due to: {exc})"
            ),
            conflicting_findings=[],
            shared_data_studies=[],
            further_evidence_needed=[
                "Provide open or containerized raw participant-level datasets and end-to-end analysis scripts for independent reproduction."
            ],
        )

    return verify_collection_summary_citations(summary, indices_by_id)
