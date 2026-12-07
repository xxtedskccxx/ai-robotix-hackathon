# VERITAS: Autonomous Computational Reproduction & Zero-Fabrication Evidence Tracing for Scientific Peer Review

## 1. Problem & Core Philosophy: Reproduction Over Summarization

Peer reviewers rarely have time to re-execute analysis scripts, recompute contingency tables across multi-sheet workbooks, verify whether published errata were applied to supplementary spreadsheets, or check if multiple manuscripts reuse overlapping patient records. Standard LLM-based PDF reviewers fail at scientific auditing for three predictable reasons:
1. **Passive Summarization:** They repeat reported $p$-values and percentages without recomputing them from raw/processed data or executing author code.
2. **Circular Verification:** They treat summary numbers transcribed from a table as "independent data confirmation," over-claiming confidence when participant-level data are missing.
3. **Citation Hallucination:** They confuse printed journal page numbers with PDF page indices or invent plausible-sounding table rows.

We built **VERITAS** (*Verified Evidence, Reproduction & Integrity Tracing for Auditing Science*) around a single principle: **never trust a number that can be recomputed, never trust a citation that hasn't been deterministically verified, and never claim certainty when primary evidence is missing.**

---

## 2. System Architecture (6-Stage Closed-World Pipeline)

VERITAS operates strictly in **Closed-World Mode** (Competition Rule 6.b: zero web search, zero URL fetching, and OS-level socket blocking inside the code sandbox):

### Stage 1 — Universal Deterministic Scientific Indexer (`veritas/indexer.py`)
In ~15 seconds for the entire 45.3 MB (36-file) starter collection, VERITAS indexes every artifact into an immutable ground-truth ledger:
- **PDFs & Visual Figures (`PyMuPDF`):** Extracts 1-based page and line-numbered text (`[paper.pdf | p. 3 | L001..L085]`) and renders high-density figure/table pages to PNG images for native multimodal inspection of plots, axes, and immunoblots.
- **High-Speed Multi-Header Spreadsheets (`python-calamine` in Rust):** Loads 23.5 MB `.xlsx` workbooks (`Mathys 2019` Table S2) and legacy `.xls` files (Table S8) in `<0.2s`. A custom `_detect_smart_header` algorithm detects title banners and multi-row group headers (e.g., `CancerSEEK` row-3 headers and `Mathys` two-tier differential expression headers) while recording exact **1-based Excel row numbers**.
- **Pure-Python R Binary Reader (`rdata`):** Parses Bioconductor/R `.rda`, `.RData`, and `.rds` files (`ParsonsGBM08.rda` → `GeneAlterGBM`, `GeneSampGBM`, `GeneCovGBM`, `BackRatesGBM`) directly into `pandas.DataFrame`s without requiring R installed on the judge's machine.
- **Author Code Static Scanner:** Line-numbers `.py`, `.R`, and `.ipynb` notebooks and performs AST/pattern checks for syntax errors, silent row-dropping (`.dropna()`/`na.omit()`), hardcoded $p$-values, and missing random seeds.
- **Evidentiary Provenance Tiering:** Categorizes every file into `raw_or_processed_data`, `published_summary_extract`, `author_code`, `correction_or_erratum`, `supplement_pdf`, or `documentation_or_readme`.

### Stage 2 — Deterministic Cross-Paper Data Forensics (`veritas/forensics.py`)
Before LLM synthesis, VERITAS performs pairwise mathematical forensics across all papers in the collection:
- Exact file SHA-256 checksum matching.
- **MD5 Row-Tuple Containment & Jaccard Overlap** across all tables (detecting shared patient rows even when files are renamed or extended).
- **Sample/Patient Identifier Intersection** (`patient_id`, `sample_id`, `donor`, `projid`) and **Cohort Registry Matching** (Framingham, ROSMAP, TCGA, ADNI, UK Biobank).

### Stage 3 — Multimodal Claim, Figure & Errata Extraction (`veritas/paper_agent.py`)
Using `gemini-4-hydrogen` (`thinking_level="low"`), VERITAS inspects the indexed text alongside rendered figure/table page images and any `correction.pdf` / `author_correction.pdf` files to extract 5–7 core quantitative/methodological claims and design targeted Python verification plans.

### Stage 4 — Air-Gapped Statistical Reproduction Sandbox (`veritas/sandbox.py`)
An autonomous Computational Reproducibility Agent writes and executes Python scripts (`pandas`, `numpy`, `scipy.stats`, `statsmodels`, `rdata`) and executes supplied author scripts (`run_author_script`) in an isolated temporary directory:
- **Hard Security & Rule 6.b Airgap:** Injects a socket-layer guard blocking all non-loopback network connections and strips all `*API_KEY*`/`*SECRET*`/`*TOKEN*` environment variables from child processes (Rule 9.d).
- **Step-by-Step Recalculation:** Recomputes contingency tables, Fisher's exact / $\chi^2$ / $t$ / Mann-Whitney tests, binomial standard errors, sensitivity/specificity by tumor stage, and mutation counts, logging exact `Reported vs. Reproduced` numbers.

### Stage 5 — Anti-Circularity Adjudication, Confidence Calibration & Zero-Fabrication Verifier
- **Anti-Circularity Calibration:** Enforces that claims backed only by `published_summary_extract` files (where individual genotypes or survival censoring timestamps are unavailable, such as Framingham dbGaP in `Meigs 2008` or Kaplan-Meier censoring in `Parsons 2008`) are graded **`Partially supported`** or **`Cannot be assessed`**—never rubber-stamped `Supported`.
- **Calibrated Confidence (`gemini-decision-1`):** Evaluates the verified audit digest via Google's `gemini-decision-1` Decisions API (`0` output tokens, `~0.25s`) to compute a calibrated probability score synchronized with the `High` / `Moderate` / `Low` confidence label.
- **Zero-Fabrication Citation Gatekeeper (`veritas/citation_verifier.py`):** Every `SourceCitation` is checked deterministically against `PaperIndex`: nonexistent files are rejected; out-of-bounds PDF page numbers (e.g., printed journal folio `2210` instead of PDF `p. 3`) are automatically snapped via token-overlap matching to the exact verified 1-based PDF page; Excel sheet names are canonicalized; `Summary` length is strictly enforced at `<= 150` words; and an emergency deterministic fallback guarantees **zero missing dossiers**.

### Stage 6 — Cross-Collection Synthesis (`veritas/collection_agent.py`)
Combines all completed dossiers with the deterministic `CollectionForensicsReport` to report conflicting findings, shared datasets/samples, and prioritized evidence gaps across the collection, followed by cross-paper citation verification.

---

## 3. Empirical Highlights Across Benchmarks

### A. Official 5-Paper Starter Collection Findings
- **`01_Meigs_2008_Type_2_Diabetes`:** Verified Figure 1B counts (`605 + 1562 + 267 = 2,434` participants; `41 + 169 + 45 = 255` cases) and Table 3 C-statistics (`0.900` vs `0.901`, $P=0.49$); audited `supplements/correction.pdf` (`rs864745` published $P = 4.6 \times 10^{-5}$ and Fig. 1A y-axis curve shift); flagged controlled-access dbGaP participant data (`phs000007.v36.p17`).
- **`02_Cohen_2018_CancerSEEK`:** Recomputed sensitivities from patient-level `Table S4` (1,005 cancer patients across 8 tumor types → median sensitivity `70.47%`, matching reported `70%`), specificity across 812 healthy controls (`805` negative, `7` positive → `99.14%`, matching `>99%`), `Table S7` plasma-tumor concordance (`138/153 = 90.2%`), and `Table S8` (`626` localized cases), while noting external R Random Forest training scripts on GitHub.
- **`03_Strittmatter_1993_APOE_Alzheimers`:** Verified binomial SEs (`0.50 ± 0.06` for $n=60$ chromosomes; `0.16 ± 0.03` for $n=182$), caught the `Table 1` control frequency rounding deficit (`0.10 + 0.73 + 0.16 = 0.99`), and uncovered an unreproduced test statistic discrepancy where standard two-proportion $Z$-tests on `60` vs `182` chromosomes yield $Z = 4.85\text{--}5.32$ rather than the reported $Z = 2.44$ ($P = 0.014$), alongside non-independent familial pooling in Table 1 (`83` patients from `30` families).
- **`04_Parsons_2008_Glioblastoma`:** Parsed `ParsonsGBM08.rda` natively in Python, filtered out hypermutator `BR27P` in `GeneAlterGBM`, and reproduced **748 point mutations across 685 unique genes (`685 / 20,661 = 3.3%`)** in the 22-tumor Discovery screen, while flagging missing individual survival/censoring times in `figure_2_idh1_survival_summary.csv`.
- **`05_Mathys_2019_Alzheimers_Single_Cell`:** Verified 48 balanced ROSMAP donors (`24F / 24M`) in `supplementary_table_01.xlsx`, bulk RNA-seq rank enrichment $z$-scores in `supplementary_table_02.xlsx` (`bulk_comparison`: Ex $z = 10.294, P = 7.50 \times 10^{-25}$; Oli $z = 4.893, P = 9.94 \times 10^{-7}$), documented the `author_correction.pdf` column-header reversal (`early.pathology.mean` vs `late.pathology.mean` in columns Y & Z), and flagged controlled-access Synapse raw snRNA-seq matrices (`syn18485175`).

### B. Synthetic Planted-Error Validation (`tests/build_synthetic_benchmark.py`)
Tested against all four private-judging trap categories:
1. **Planted Author-Code Bug:** Caught `code/analyze_trial.py` (line 6) dropping treatment-arm non-responders (`11/11 = 100%` misreported as `20/20`), recomputed unfiltered `11/20 (55.0%)` vs `9/20 (45.0%)` (Fisher $p = 0.752$), and issued `Reject` (`0.99` calibrated confidence).
2. **Insufficient Evidence:** Marked unarchived Western blot densitometry claim as `Cannot be assessed`.
3. **Hidden Shared Data & Conflicting Claims:** Detected `30/40` (`75.0%`) identical patient rows (`NEURO_001`–`NEURO_030`) reused across differently named CSVs in two conflicting studies.

---

## 4. Documented Failure Analysis: `nft.3` vs. `tangles.3` in Mathys et al. (2019)

- **Observed Failure:** In an initial cascade run on `05_Mathys_2019_Alzheimers_Single_Cell` (Claim 3), `paper.pdf` (p. 5) reported a male oligodendrocyte median correlation with neurofibrillary tangle burden (`NFT`) of `0.203` (vs `-0.04` in females). In `data/supplementary_table_08.xls` (sheet `S8`), two distinct ROSMAP oligodendrocyte (`Oli`) rows exist: Excel row 5 (`nft.3`: `median.male = 0.203839`, truncated to `0.203` in the paper) and Excel row 6 (`tangles.3`: `median.male = 0.165498`). When running under the lighter fallback model (`gemini-3.5-flash-lite`), the agent matched the English phrase *"neurofibrillary tangle"* to `tangles.3` (row 6) rather than `nft.3` (row 5), cited row 6 (`median.male = 0.165498`), and erroneously marked Claim 3 `Supported` despite `0.1655 != 0.203`.
- **Root Cause:** Our deterministic `CitationVerifier` validates *structural provenance* (that `supplementary_table_08.xls`, sheet `S8`, row 6, and `0.165498` genuinely exist in the file—preventing fabricated citations), not *semantic variable-name equivalence* across abbreviated clinical traits (`nft` vs `tangles`). Under Free-Tier daily quota fallback, the smaller model exhibited lexical attraction to `tangles.3` without cross-checking numerical equality between the claim (`0.203`) and snippet (`0.165498`).
- **Lesson & Mitigation:** We added an explicit Numerical Snippet-to-Claim Consistency check to `ADJUDICATOR_SYSTEM_PROMPT` instructing the adjudicator to verify numerical equality across similarly named covariates before assigning `Supported`.

---

## 5. Run Details, Reproducibility & Full Disclosure (Rule 6.d)

- **Single-Command Execution:** `python review.py --input <collection_dir_or_zip> --output <output_dir>` (also runnable via `run_collection.ipynb`).
- **Models & Versions (`google-genai==3.7.0`, Google Gemini Developer API):**
  - Default (`--profile balanced`): `gemini-4-hydrogen` (extractor & sandbox), `gemini-4-carbon` (adjudicator & collection synthesizer), `gemini-decision-1` (calibrated confidence), with automatic quota/tier fallback cascade `gemini-4-carbon` → `gemini-4-hydrogen` → `gemini-3.5-flash-lite` → `gemini-3.1-flash-lite`.
- **Measured Speed & Cost (5-Paper, 45.3 MB Starter Collection):**
  - Deterministic Indexing + Forensics: `~15.6 seconds`
  - End-to-End Runtime: `~3.5 – 6.2 minutes` (`~1.5 – 2.5 minutes` on Paid Tier concurrency)
  - Total API Cost per 5-Paper Collection: **`$0.10 – $0.15 USD`** on Flash-Lite/Hydrogen cascade (`~$0.45 – $0.85 USD` with Paid Tier `gemini-4-carbon` adjudication)
  - Surviving Verified Citations: **`100.0%` (`0` fabricated citations)**
- **Dependencies:** Open-source Python packages (`google-genai`, `pymupdf`, `pandas`, `python-calamine`, `openpyxl`, `xlrd`, `scipy`, `numpy`, `statsmodels`, `rdata`, `pydantic`, `python-dotenv`, `rich`, `tabulate`, `pytest`).
