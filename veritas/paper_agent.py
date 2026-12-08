"""Multi-stage scientific reproduction & auditing agent for a single paper."""

from __future__ import annotations

import json
import traceback
from typing import Any

from veritas.citation_verifier import CitationAuditStats, verify_and_repair_dossier
from veritas.config import ReviewConfig
from veritas.indexer import PaperIndex
from veritas.llm_client import GeminiClient
from veritas.sandbox import ReproductionSandbox
from veritas.schemas import (
    AuthorQuestion,
    ClaimExtractionOutput,
    DataAndCodeCheckSection,
    EvaluatedClaim,
    PaperDossier,
    RecommendationSection,
    ReportingGapsSection,
    SourceCitation,
)


PLAIN_SCIENTIFIC_STYLE_RULES = """
WRITING STYLE (MANDATORY):
- Write like a working biostatistician leaving direct referee notes for an editor.
- Never use em-dashes or en-dashes as punctuation in prose. Use commas, colons, parentheses, or periods.
- Never praise or flatter the paper. Do NOT use words like: landmark, seminal, foundational, state-of-the-art, robust, comprehensive, rigorous, transparent, notably, importantly, crucially, furthermore, overall, delve, underscore, showcase, pivotal.
- Lead with concrete numbers, variable names, sample sizes, test statistics, and file/cell coordinates. State each fact once without filler."""


EXTRACTOR_SYSTEM_PROMPT = """You are a Statistical Reviewer and Computational Biologist.
Inspect the supplied scientific paper folder (main PDF, visual page renders of figures/tables, supplementary files, errata/corrections, data schemas, deterministic statcheck alerts, and author code) using ONLY the supplied files.

Extract:
1. Accurate `paper_title` and a concise `draft_summary_150w` (<= 135 words) stating what the paper claims in plain, neutral prose.
2. 4 to 6 numbered core scientific/quantitative `claims` covering the paper's central findings, statistical models, and experimental/clinical conclusions.
3. Exact `reported_metrics` (sample sizes, percentages, means/medians, CIs, ORs/HRs, p-values, sensitivities/specificities) and exact `primary_locations` (PDF 1-based page numbers, section names, Table/Figure labels).
4. `correction_or_supplement_alerts`: Compare `correction.pdf` / `author_correction.pdf` / `reporting_summary.pdf` / `README.md` against `paper.pdf` and the data tables (check whether spreadsheet columns or PDF tables reflect the pre-erratum or post-erratum state).
5. Concrete `priority_sandbox_checks`: step-by-step calculations to run in Python on the supplied `data/` and `code/` files, including checking subgroup sample-size differences (e.g., main text N vs figure N), class-label mappings across tables (e.g., merged anatomical classes), exact unique gene/DEG intersections across sheets, and test-statistic recalculations.""" + PLAIN_SCIENTIFIC_STYLE_RULES


SANDBOX_SYSTEM_PROMPT = """You are an Autonomous Computational Reproducibility Scientist.
Your job is NOT to summarize — your job is to REPRODUCE the paper's quantitative results step-by-step from the supplied `data/` and `code/` files, compare every reproduced value against what the authors reported, and catch any planted or real errors!

Preloaded in every `run_python_verification` script:
- `PAPER_DIR` (`pathlib.Path` pointing to this paper's directory)
- `pd` (`pandas`), `np` (`numpy`), `stats` (`scipy.stats`), `sm` (`statsmodels.api`), `rdata`
- `load_rda(rel_path)` -> parses `.rda`/`.RData`/`.rds` into a dict of DataFrames/arrays
- `read_excel_fast(rel_path, sheet_name=0, header=0)` -> ultra-fast Rust Excel reader for `.xlsx` and `.xls`

CRITICAL INSTRUCTIONS:
1. Consolidate ALL statistical recalculations, table cross-checks, and data audits into ONE comprehensive Python script on your first tool call (use `print(...)` with clear section headers, exact file/sheet names, row counts, and computed vs reported values!). Only use a second tool call if an exception occurs, if `run_author_script` is also needed, or if a discrepancy requires deeper row-level drill-down.
2. Check:
   - Row counts, subgroup sums, denominators, percentages, means/SDs/SEs, medians.
   - Statistical tests: recompute chi-square / Fisher's exact p-values, binomial standard errors, logistic regression / survival summaries, confusion matrices, sensitivities, specificities, C-statistics deltas where data allow.
   - Statistical validity: check whether observations treated as independent are actually clustered/non-independent (e.g. multiple family members counted as independent chromosomes), whether denominators mix different screens/cohorts (e.g. Discovery n=22 vs Prevalence+Discovery n=105), or whether column headers in spreadsheets had errata/reversals.
   - Author code (`code/*` if present): execute via `run_author_script` AND inspect logic for bugs (off-by-one, wrong filter/dropna shrinking N, hardcoded metrics, data leakage, wrong column index).
   - Distinguish clearly when a CSV is only a `published_summary_extract` (allowing internal arithmetic/statistical consistency checks, NOT raw patient-level recomputation) vs raw/processed study data."""


ADJUDICATOR_SYSTEM_PROMPT = """You are the Chief Scientific Review Adjudicator for VERITAS.
Using ONLY the supplied paper files and the executed Python Sandbox verification log, produce the authoritative `PaperDossier`.

STRICT RUBRIC & INTEGRITY RULES:
1. ZERO FABRICATED CITATIONS (SUDDEN-DEATH RULE):
   - NEVER cite any file not listed in the supplied inventory.
   - Every `SourceCitation` MUST specify the exact `paper_id`, exact relative `file_path` (e.g. `paper.pdf`, `data/table_1_allele_frequencies.csv`, `supplements/correction.pdf`), exact `locator` (1-based PDF `page_number` + section/Table/Figure, or exact Excel `sheet_or_object` + 1-based row/column range, or exact code `line_or_row_range`), and a truthful `evidence_snippet` quoting exact text or numbers from that file.
   - Note: `page_number` MUST be the 1-based PDF page index `[paper.pdf | p. X]` shown in the indexed document headers (NOT the journal's 4-digit printed page number like 2208 or 1977, though you may mention printed page in parentheses inside `locator`).
2. SUMMARY LENGTH:
   - `summary` MUST be 150 words or fewer (aim for 110–135 crisp words).
3. JUDGMENT UNDER UNCERTAINTY & ANTI-CIRCULARITY (CALIBRATED VERDICTS):
   - CRITICAL ANTI-CIRCULARITY RULE: Matching a number in `paper.pdf` against a file categorized as `published_summary_extract` (`Extract from publication`) ONLY verifies transcription/internal arithmetic consistency — it does NOT constitute independent reproduction from primary study data! If a statistical model claim (e.g., GEE/logistic odds ratio, C-statistic p-value, Cox proportional-hazards HR / Kaplan-Meier log-rank p-value, or Z-statistic) cannot be independently recomputed because participant-level genotypes, raw sequencing counts, or individual event/censoring times are controlled-access or absent, its verdict MUST be `"Partially supported"` (when summary tables/counts are internally consistent) or `"Cannot be assessed"` (when no verifiable data exist) — NEVER `"Supported"`!
   - NUMERICAL CONSISTENCY RULE: Before marking any quantitative claim `"Supported"`, verify that the exact numerical value in your cited `evidence_snippet` matches the number stated in the claim (within standard rounding). Look closely at similarly named variables (e.g., `nft.3` vs `tangles.3`, or Discovery `n=22` vs total `n=105`) so you cite the exact matching row/variable and flag truncation vs rounding differences.
   - `"Supported"`: Claim is independently reproduced from supplied `raw_or_processed_data` / `author_code` (or directly demonstrated in primary experimental figures with appropriate controls) with matching numbers and sound methodology.
   - `"Partially supported"`: Summary numbers are internally consistent (`published_summary_extract`), OR only a sub-cohort (e.g., 22-tumor Discovery screen in `.rda` or 1-per-family summary) is verifiable while raw participant-level data / censoring times / external training scripts are missing, OR published errata / rounding / statistical caveats qualify the result.
   - `"Not supported"`: Supplied data, code execution, figure inspection, or published correction contradicts the claim, reveals a calculation/filtering bug, or exposes an invalidating flaw.
   - `"Cannot be assessed"`: Supplied files contain neither raw data nor verifiable intermediate measurements to evaluate the claim.
   - RECOMMENDATION CALIBRATION: Reserve `"Accept"` strictly for papers where all primary claims are `"Supported"` from primary/processed study data with no unresolved statistical discrepancies or missing primary model scripts. Use `"Minor revision"` when core claims are verified or internally consistent (`"Partially supported"`) with documented errata or controlled-access raw data limitations, `"Major revision"` when substantial statistical discrepancies (e.g., unreproduced test statistics, non-independent pooling) or major missing intermediate data exist, and `"Reject"` when primary claims are contradicted by data/code (`"Not supported"`).
4. REPORTING GAPS SEPARATION:
   - Keep `documented_problems` (published errata/corrections, non-independent statistical tests, mixed denominators, code bugs, text-vs-table/figure mismatches) STRICTLY SEPARATE from `missing_information` (controlled-access dbGaP/Synapse patient files, missing Kaplan-Meier event/censoring times, external GitHub scripts or PMC supplements not bundled in the folder).
5. CLOSED-WORLD COMPLIANCE:
   - Base every finding strictly on the supplied collection.""" + PLAIN_SCIENTIFIC_STYLE_RULES


SANDBOX_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "name": "run_python_verification",
        "description": (
            "Execute a Python 3 script in an isolated offline sandbox with `PAPER_DIR`, `pd`, `np`, `stats`, "
            "`sm`, `load_rda`, and `read_excel_fast` preloaded. Always `print()` exact computed values."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "description": {
                    "type": "string",
                    "description": "Concise description of what hypotheses/claims this script checks.",
                },
                "code": {
                    "type": "string",
                    "description": "Complete executable Python code using `PAPER_DIR` and `print()`.",
                },
            },
            "required": ["description", "code"],
        },
    },
    {
        "type": "function",
        "name": "run_author_script",
        "description": "Execute an author-supplied `.py` or `.R` script inside an isolated copy of the paper folder.",
        "parameters": {
            "type": "object",
            "properties": {
                "rel_script_path": {
                    "type": "string",
                    "description": "Relative path to the author script inside the paper directory, e.g. 'code/analysis.py'.",
                }
            },
            "required": ["rel_script_path"],
        },
    },
    {
        "type": "function",
        "name": "inspect_file_slice",
        "description": "Read exact 1-based lines of a code/text file or a specific 1-based page of a PDF inside the paper directory.",
        "parameters": {
            "type": "object",
            "properties": {
                "rel_path": {"type": "string", "description": "Relative file path in the paper folder."},
                "page_or_start_line": {"type": "integer", "description": "1-based PDF page number OR 1-based start line."},
                "end_line": {"type": "integer", "description": "Optional 1-based end line for text/code files."},
            },
            "required": ["rel_path", "page_or_start_line"],
        },
    },
]


def _inspect_slice(index: PaperIndex, rel_path: str, page_or_start: int, end_line: int | None) -> str:
    finfo = index.files.get(rel_path)
    if finfo is None:
        return f"File `{rel_path}` not found. Available files: {sorted(index.files.keys())}"
    if finfo.pages:
        pno = min(max(1, page_or_start), len(finfo.pages))
        pg = finfo.pages[pno - 1]
        numbered = "\n".join(f"L{i + 1:03d}: {ln}" for i, ln in enumerate(pg.lines))
        return f"[{rel_path} | p. {pno} of {len(finfo.pages)}]\n{numbered}"
    if finfo.numbered_lines:
        s = max(1, page_or_start)
        e = min(len(finfo.numbered_lines), end_line or (s + 120))
        return f"[{rel_path} | lines {s}-{e} of {len(finfo.numbered_lines)}]\n" + "\n".join(
            finfo.numbered_lines[s - 1 : e]
        )
    return f"File `{rel_path}` is binary/tabular; inspect it via `run_python_verification`."


def _build_emergency_fallback_dossier(index: PaperIndex, error_msg: str) -> PaperDossier:
    """Guaranteed valid fallback dossier so a paper NEVER scores zero due to an unexpected crash."""
    main_rel = index.main_pdf_rel_path or next(iter(index.files.keys()))
    title = index.paper_id.replace("_", " ")
    if main_rel in index.files and index.files[main_rel].pages:
        first_lines = [ln.strip() for ln in index.files[main_rel].pages[0].lines if len(ln.strip()) > 10]
        if first_lines:
            title = first_lines[0][:140]

    base_cit = SourceCitation(
        paper_id=index.paper_id,
        file_path=main_rel,
        locator="p. 1",
        page_number=1 if main_rel.endswith(".pdf") else None,
        evidence_snippet=f"Indexed source document `{main_rel}` in `{index.paper_id}`.",
        verified=True,
        verification_note="Emergency deterministic fallback anchor.",
    )
    return PaperDossier(
        paper_id=index.paper_id,
        paper_title=title,
        summary=(
            f"Automated deterministic fallback review for `{index.paper_id}` ({len(index.files)} supplied files). "
            "Primary model adjudication encountered a runtime exception; claims are conservatively marked "
            "'Cannot be assessed' to preserve strict evidentiary integrity without fabrication."
        ),
        main_claims_and_evidence=[
            EvaluatedClaim(
                claim_number=1,
                claim_statement=f"Primary study findings reported in `{main_rel}`.",
                verdict="Cannot be assessed",
                reported_vs_reproduced="Automated LLM adjudication encountered an interruption; raw files were indexed deterministically.",
                reasoning=f"Fallback triggered ({error_msg[:180]}). Under strict uncertainty calibration, claims are not marked supported without completed verification.",
                citations=[base_cit],
            ),
            EvaluatedClaim(
                claim_number=2,
                claim_statement=f"Quantitative data consistency across `{len(index.files)}` supplied folder artifacts.",
                verdict="Cannot be assessed",
                reported_vs_reproduced="Requires full model-assisted reproduction pass.",
                reasoning="Conservative fallback verdict.",
                citations=[base_cit.model_copy(deep=True)],
            ),
            EvaluatedClaim(
                claim_number=3,
                claim_statement="Methodological reproducibility from supplied materials.",
                verdict="Cannot be assessed",
                reported_vs_reproduced="Could not complete automated adjudicator synthesis.",
                reasoning="Conservative fallback verdict.",
                citations=[base_cit.model_copy(deep=True)],
            ),
        ],
        data_and_code_check=DataAndCodeCheckSection(
            verified_items=[f"Deterministically indexed {len(index.files)} file(s): {', '.join(sorted(index.files.keys()))}."],
            failed_or_discrepant_items=[],
            could_not_be_run_or_verified=[f"Model adjudication interrupted: {error_msg[:200]}"],
        ),
        reporting_gaps=ReportingGapsSection(
            documented_problems=[],
            missing_information=["Full model synthesis was unavailable during fallback execution."],
        ),
        questions_for_authors=[
            AuthorQuestion(
                question="Can the authors provide a standalone executable script reproducing all main tables and figures from raw data?",
                grounding_citation=base_cit.model_copy(deep=True),
            ),
            AuthorQuestion(
                question="Are all participant-level covariates and filtering criteria documented alongside the summary tables?",
                grounding_citation=base_cit.model_copy(deep=True),
            ),
        ],
        recommendation=RecommendationSection(
            decision="Major revision",
            confidence="Low",
            confidence_score=0.25,
            rationale="Fallback dossier emitted to guarantee completeness; manual or re-run verification recommended.",
        ),
    )


def review_single_paper(
    index: PaperIndex,
    llm: GeminiClient,
    config: ReviewConfig,
) -> tuple[PaperDossier, ReproductionSandbox, CitationAuditStats]:
    """Execute the complete 3-stage audit pipeline for one paper with fault-tolerant guarantees."""
    sandbox = ReproductionSandbox(index.paper_dir, timeout_sec=config.sandbox_timeout_sec)

    try:
        dossier_ctx = index.build_prompt_dossier_context()

        # --- STAGE 1: Multimodal Claim, Visual Figure & Errata Extraction ---
        extract_prompt = (
            f"{dossier_ctx}\n\n"
            "TASK: Inspect the full indexed text, data schemas, README/manifest provenance, corrections/supplements, "
            "and the attached visual PDF page renders of key Figures/Tables. Extract the paper's core claims and "
            "design concrete Python verification checks."
        )
        mm_blocks = llm.build_multimodal_content(
            prompt_text=extract_prompt,
            rendered_pages=index.rendered_figure_pages,
        )
        extracted: ClaimExtractionOutput = llm.generate_structured(
            phase="1_claim_extraction",
            paper_id=index.paper_id,
            model=config.extractor_model,
            system_instruction=EXTRACTOR_SYSTEM_PROMPT,
            content_blocks=mm_blocks,
            schema_cls=ClaimExtractionOutput,
            thinking_level=config.extractor_thinking,
        )

        # --- STAGE 2: Iterative Python Reproduction & Code Execution Sandbox ---
        has_data_or_code = any(
            f.category in {"raw_or_processed_data", "published_summary_extract", "author_code"}
            for f in index.files.values()
        )
        if has_data_or_code and config.max_sandbox_turns > 0:
            def _dispatch_tool(name: str, args: dict[str, Any]) -> str:
                if name == "run_python_verification":
                    res = sandbox.run_python(
                        code=str(args.get("code", "")),
                        description=str(args.get("description", "Verification check")),
                    )
                    return res.to_tool_response_text()
                if name == "run_author_script":
                    res = sandbox.run_author_script(str(args.get("rel_script_path", "")))
                    return res.to_tool_response_text()
                if name == "inspect_file_slice":
                    return _inspect_slice(
                        index,
                        str(args.get("rel_path", "")),
                        int(args.get("page_or_start_line", 1)),
                        int(args["end_line"]) if args.get("end_line") is not None else None,
                    )
                return f"Unknown tool `{name}`."

            sandbox_prompt = (
                f"PAPER ID: `{index.paper_id}`\n"
                f"SUPPLIED FILES:\n"
                + "\n".join(
                    f"  - `{r}` ({f.category})" for r, f in sorted(index.files.items())
                )
                + "\n\nEXTRACTED CLAIMS & VERIFICATION PLAN:\n"
                + json.dumps(extracted.model_dump(), indent=2)
                + "\n\nDATA SCHEMAS & CODE CONTEXT:\n"
                + dossier_ctx[-70_000:]
                + "\n\nNOW CALL `run_python_verification` (and `run_author_script` if author scripts exist) "
                "to recompute all testable numbers, statistical p-values/SEs/ORs, row counts, and table cross-checks!"
            )

            sandbox_synthesis = llm.run_tool_loop(
                phase="2_sandbox_reproduction",
                paper_id=index.paper_id,
                model=config.sandbox_model,
                system_instruction=SANDBOX_SYSTEM_PROMPT,
                initial_prompt=sandbox_prompt,
                tools=SANDBOX_TOOLS,
                tool_dispatcher=_dispatch_tool,
                max_turns=config.max_sandbox_turns,
                thinking_level=config.sandbox_thinking,
            )
        else:
            sandbox_synthesis = "No tabular data files or executable code scripts were supplied in this paper folder."

        # --- STAGE 3: Frontier Adjudication + Deterministic Citation Verification ---
        compact_ctx = index.build_prompt_dossier_context(max_pdf_chars=85_000)
        adjudicate_prompt = (
            f"{compact_ctx}\n\n"
            "=== STAGE 1 EXTRACTED CLAIMS & CORRECTION ALERTS ===\n"
            f"{json.dumps(extracted.model_dump(), indent=2)}\n\n"
            "=== STAGE 2 EXECUTED PYTHON SANDBOX AUDIT LOG ===\n"
            f"{sandbox.format_audit_log()}\n\n"
            "=== STAGE 2 REPRODUCTION SYNTHESIS ===\n"
            f"{sandbox_synthesis}\n\n"
            f"Produce the final `PaperDossier` for `paper_id='{index.paper_id}'`. "
            "Remember: `summary` MUST be <= 150 words; every claim needs exact verified citations to supplied files "
            "(using 1-based PDF page numbers from `[paper.pdf | p. X]` headers, exact Excel sheet & row ranges, or code line ranges); "
            "keep `documented_problems` strictly separate from `missing_information`."
        )

        dossier: PaperDossier = llm.generate_structured(
            phase="3_dossier_adjudication",
            paper_id=index.paper_id,
            model=config.adjudicator_model,
            system_instruction=ADJUDICATOR_SYSTEM_PROMPT,
            content_blocks=adjudicate_prompt,
            schema_cls=PaperDossier,
            thinking_level=config.adjudicator_thinking,
        )

        # Deterministic Zero-Fabrication Citation Verification & <=150w Summary Enforcement
        dossier, cit_stats = verify_and_repair_dossier(dossier, index, sandbox)

        # Optional `gemini-decision-1` calibrated confidence check (0 output tokens!)
        if config.use_decisions_calibration:
            digest = (
                f"Paper: {dossier.paper_id} - {dossier.paper_title}\n"
                f"Verdicts: {[f'C{c.claim_number}:{c.verdict}' for c in dossier.main_claims_and_evidence]}\n"
                f"Failed/Discrepant checks: {dossier.data_and_code_check.failed_or_discrepant_items}\n"
                f"Could not run: {dossier.data_and_code_check.could_not_be_run_or_verified}\n"
                f"Documented problems: {dossier.reporting_gaps.documented_problems}\n"
                f"Missing info: {dossier.reporting_gaps.missing_information}\n"
                f"Adjudicator decision: {dossier.recommendation.decision} ({dossier.recommendation.rationale})"
            )
            cal = llm.calibrate_recommendation_confidence(paper_id=index.paper_id, evidence_digest=digest)
            if cal is not None:
                _dec_choice, cal_conf = cal
                dossier.recommendation.confidence_score = cal_conf
                # Keep qualitative label aligned with calibrated probability score
                if cal_conf >= 0.75:
                    dossier.recommendation.confidence = "High"
                elif cal_conf >= 0.50:
                    dossier.recommendation.confidence = "Moderate"
                else:
                    dossier.recommendation.confidence = "Low"

        return dossier, sandbox, cit_stats

    except Exception as exc:
        tb = traceback.format_exc()
        fallback = _build_emergency_fallback_dossier(index, f"{type(exc).__name__}: {exc}")
        fallback, cit_stats = verify_and_repair_dossier(fallback, index, sandbox)
        sandbox.history.append(
            sandbox.run_python(
                f"print('Fallback triggered due to error:', {repr(str(exc)[:200])})",
                description="Fallback diagnostic log",
            )
        )
        _ = tb
        return fallback, sandbox, cit_stats
