# Reproducible Evidence Auditing and Data Forensics for Scientific Manuscripts

## 1. Approach: Recomputing Claims Instead of Summarizing Text

Reviewing a scientific paper requires checking whether its data and code actually produce the numbers printed in the text, tables, and figures. Language models prompted over a PDF alone tend to fail at three points:
1. They accept reported percentages, test statistics, and $p$-values without recomputing them from supplementary data or running supplied scripts.
2. They treat summary CSVs transcribed from a published table as independent confirmation of regression or survival models whose participant-level records are unavailable.
3. They misquote page numbers (confusing 4-digit journal page folios with PDF page indices) or hallucinate table locations.

Our system (`paper-audit` / `veritas`) separates deterministic verification in Python from model-driven statistical scripting and synthesis, operating in strict closed-world mode (Competition Rule 6.b: external web search and network access disabled).

---

## 2. Pipeline Architecture

### Stage 1: Deterministic Multi-Format Indexer (`veritas/indexer.py`)
Indexes the 5-paper, 36-file (45.32 MB) starter collection in ~15 seconds:
- **PDFs and visual figures (`PyMuPDF`):** Verifies the `%PDF-` binary header first (catching HTML verification or paywall pages saved with a `.pdf` suffix), extracts 1-based page and line-numbered text, and renders figure/table pages as PNG images so the model inspects plotted curves, axes, and blots visually.
- **Spreadsheets (`python-calamine` in Rust):** Loads large `.xlsx` workbooks (23.5 MB `supplementary_table_02.xlsx` in Mathys et al.) and legacy `.xls` files (`supplementary_table_08.xls`) in `<0.2s`. A custom `_detect_smart_header` routine skips title banners, merges multi-row group headers with sub-headers, tags columns with Excel letters (`[A]`..`[Z]`, `[AA]`), and records exact 1-based Excel row numbers.
- **R binaries in pure Python (`rdata`):** Parses `.rda`, `.RData`, and `.rds` objects (`ParsonsGBM08.rda` -> `GeneAlterGBM`, `GeneSampGBM`, `GeneCovGBM`, `BackRatesGBM`) directly into `pandas.DataFrame`s without requiring R on the host machine.
- **Author code static audit:** Numbers every line of `.py`, `.R`, and `.ipynb` files and checks AST syntax, row filtering (`.dropna()`, `na.omit()`), hardcoded metrics, and missing random seeds.
- **Provenance classification:** Labels each artifact as `raw_or_processed_data`, `published_summary_extract`, `author_code`, `correction_or_erratum`, `supplement_pdf`, or `documentation_or_readme`.

### Stage 2: Deterministic Biostatistical and Cross-Study Forensics (`veritas/stats_forensics.py`, `veritas/forensics.py`)
Before calling an LLM, pure-Python scanners run two passes:
1. **Inline statistical consistency (`statcheck` method, Nuijten et al., 2016; Altman & Bland, 2011):** Checks `Z = x, P = y` and `t(df) = x, P = y` tail probabilities against `scipy.stats`, checks `OR`/`HR`/`RR` 95% confidence interval bounds and implied log-scale Wald $p$-values, checks `k of N (X%)` and `k (X%) of N` percentages, flags frequency columns not summing to `1.00`, and detects consecutive constant runs in continuous columns.
2. **Cross-paper data overlap:** Compares all papers pairwise via file SHA-256 hashes, MD5 row-tuple containment, patient/sample ID intersections, and cohort registry patterns (Framingham, ROSMAP, TCGA, ADNI, UK Biobank).

### Stage 3: Claim and Errata Extraction (`veritas/paper_agent.py`)
`gemini-4-hydrogen` inspects the indexed text, rendered figure/table PNGs, pre-scan forensic alerts, and any `correction.pdf` / `author_correction.pdf` files to extract numbered quantitative claims and concrete Python verification tasks.

### Stage 4: Socket-Airgapped Reproduction Sandbox (`veritas/sandbox.py`)
The reproduction agent writes and runs Python scripts (`pandas`, `numpy`, `scipy.stats`, `statsmodels`, `rdata`) and executes supplied author scripts (`run_author_script`) in an isolated temporary directory:
- Blocks all non-loopback outbound sockets inside child processes (`socket.socket.connect` guard enforcing Rule 6.b) and strips `*API_KEY*`/`*SECRET*`/`*TOKEN*` environment variables (Rule 9.d).
- Recomputes contingency tables, Fisher's exact / $\chi^2$ / $t$ / Mann-Whitney tests, binomial standard errors, subgroup sensitivities/specificities, and mutation counts, logging `Reported vs. Reproduced` numbers.

### Stage 5: Provenance Verdict Cap, Citation Gatekeeper, and Confidence Calibration (`veritas/citation_verifier.py`)
- **Deterministic anti-circularity cap:** If a statistical claim is marked `Supported` solely on `published_summary_extract` files (with zero `raw_or_processed_data` or `author_code` citations), `verify_and_repair_dossier` downgrades the verdict to `Partially supported` and prevents rubber-stamp `Accept` decisions when participant-level data are missing.
- **Zero-fabrication citation verification:** Rejects nonexistent file paths; snaps printed 4-digit journal page folios (such as `p. 2210` or `p. 1979`) to verified 1-based PDF pages via token-overlap matching; canonicalizes Excel sheet names; enforces the `<= 150`-word `Summary` limit; and guarantees zero missing dossiers via per-paper fault isolation.
- **Confidence calibration:** Evaluates the verified audit digest with `gemini-decision-1` (`0` output tokens) to obtain a calibrated probability synchronized with `High`, `Moderate`, and `Low` labels.

### Stage 6: Cross-Collection Synthesis (`veritas/collection_agent.py`)
Combines all completed dossiers with the deterministic cross-paper overlap report to summarize conflicting findings, shared datasets, and missing evidence across the collection.

---

## 3. Verification Highlights Across Test Collections

### Starter Collection (5 Papers, 36 Files)
- **`01_Meigs_2008_Type_2_Diabetes`:** Verified Figure 1B counts (`605 + 1,562 + 267 = 2,434` participants vs. `2,377` in the covariate-complete Table 3 regression cohort; `255` incident cases) and Table 3 C-statistics (`0.900` vs. `0.901`, `P = 0.49`). Checked `supplements/correction.pdf` (`rs864745` `P = 4.6e-5` and Figure 1A y-axis curve shift). Capped model claims at `Partially supported` due to controlled-access dbGaP participant genotypes (`phs000007.v36.p17`).
- **`02_Cohen_2018_CancerSEEK`:** Recomputed `Table S4` patient outcomes (`1,005` cancers across 8 types: median sensitivity `70.47%`; `805/812` healthy controls negative = `99.14%` specificity) and `Table S7` concordance (`138/153 = 90.2%`). In `Table S8` (`n = 626`), mapping `Esophagus` and `Stomach` to the classifier's merged `Upper GI` prediction class reproduces the reported `63%` (`62.9%`) top-1 and `83%` (`82.9%`) top-2 median localization accuracies across the 7 output classes (`55.6%` top-1 across the 8 unmerged tumor types).
- **`03_Strittmatter_1993_APOE_Alzheimers`:** Verified binomial SEs (`0.50 +/- 0.06` on `60` chromosomes; `0.16 +/- 0.03` on `182`), flagged the `0.99` control frequency sum (`0.10 + 0.73 + 0.16`) and non-independent familial pooling (`83` relatives in `30` families) in `Table 1`, and identified that standard two-proportion $Z$-tests on `60` vs. `182` chromosomes yield `Z = 4.85` (unpooled) or `Z = 5.32` (pooled) rather than the reported `Z = 2.44` (`P = 0.014`).
- **`04_Parsons_2008_Glioblastoma`:** Parsed `ParsonsGBM08.rda` in Python, excluded hypermutator `BR27P`, and reproduced `748` point mutations across `685` unique genes (`685 / 20,661 = 3.3%`) and exact 22-tumor Discovery copy-number counts (`CDKN2A` `11/22` deletions, `EGFR` `5/22` amplifications, `CDK4` `3/22` amplifications), while capping survival hazard-ratio claims (`HR = 3.7`) at `Partially supported` because `figure_2_idh1_survival_summary.csv` omits individual event and censoring times.
- **`05_Mathys_2019_Alzheimers_Single_Cell`:** Verified `48` balanced ROSMAP donors (`24F / 24M`) in `Table S1`, reproduced `1,031` unique `DEGs.Ind.Mix.models` genes across the 6 cell-type sheets in `supplementary_table_02.xlsx` (`92.6%` single-cell-type; `95%` grouping neuronal subtypes vs. single glial types), verified that columns `Y` (`late.pathology.mean`) and `Z` (`early.pathology.mean`) reflect the post-erratum orientation matching `IndModel.FC.2`, and noted controlled-access Synapse raw snRNA-seq matrices (`syn18485175`).

### Synthetic Planted-Error Benchmark (`tests/build_synthetic_benchmark.py`)
Validated all four private-judging failure modes: caught a treatment-arm-only filter bug in `code/analyze_trial.py` (line 6) inflating response from `55.0%` (`11/20`, Fisher `p = 0.752`) to `100.0%` (`Reject`, `0.99` calibrated confidence); marked an unarchived Western blot claim `Cannot be assessed`; and detected `30/40` (`75.0%`) identical patient rows (`NEURO_001`..`NEURO_030`) shared across renamed CSV files in two conflicting studies.

---

## 4. Documented Failure: Variable Aliasing (`nft.3` vs. `tangles.3`) in Mathys et al. (2019)

- **What went wrong:** In an initial cascade run on `05_Mathys_2019_Alzheimers_Single_Cell` (Claim 3), `paper.pdf` (p. 5) reported a male oligodendrocyte median correlation with neurofibrillary tangle burden (`NFT`) of `0.203` (vs. `-0.04` in females). In `data/supplementary_table_08.xls` (sheet `S8`), ROSMAP records two distinct oligodendrocyte (`Oli`) tangle rows: Excel row 5 (`nft.3`: `median.male = 0.203839`, truncated to `0.203` in the paper) and Excel row 6 (`tangles.3`: `median.male = 0.165498`). After exhausting `gemini-4-hydrogen`'s `20 requests/day` Free-Tier quota and cascading to `gemini-3.5-flash-lite`, the model matched the English phrase *"neurofibrillary tangle"* to `tangles.3` (row 6) rather than `nft.3` (row 5), cited row 6 (`0.165498`), and marked Claim 3 `Supported` despite `0.1655 != 0.203`.
- **Why it happened:** `CitationVerifier` checks structural provenance: worksheet `S8`, row 6, and `0.165498` genuinely exist in `supplementary_table_08.xls`, so the citation was not fabricated. Without the external Synapse ROSMAP clinical codebook mapping `nft` vs. `tangles`, structural checking could not detect that row 5 (`nft.3`) was the intended covariate, and the smaller fallback model failed to enforce numeric equality between `0.203` and `0.1655`.
- **Mitigation:** Added an explicit numeric-agreement rule in `ADJUDICATOR_SYSTEM_PROMPT` requiring exact comparison between each quantitative claim metric and the cited cell value across adjacent similarly named variables before assigning `Supported`.

---

## 5. Run Details and Full Disclosure (Rule 6.d)

- **Single-command execution:** `python review.py --input <collection_dir_or_zip> --output <output_dir>` (or `run_collection.ipynb`).
- **Models (`google-genai==3.7.0`, Google Gemini Developer API, external search disabled):** Default `--profile balanced` uses `gemini-4-hydrogen` (extractor/sandbox), `gemini-4-carbon` (adjudicator/collection synthesis), and `gemini-decision-1` (confidence calibration), with automatic quota fallback cascade `gemini-4-carbon` -> `gemini-4-hydrogen` -> `gemini-3.5-flash-lite` -> `gemini-3.1-flash-lite` and thread-safe per-minute rate-limit coordination.
- **Runtime and cost per 5-paper collection (45.32 MB):** Indexing and forensics take `~15s`; full run takes `~3.5 to 6.2 min` (`~1.5 to 2.5 min` on Paid-Tier concurrency) at **`$0.10 to $0.16 USD`** on Flash-Lite/Hydrogen cascade (`~$0.45 to $0.85 USD` with Paid-Tier `gemini-4-carbon`), achieving **`100.0%` verified citations (`0` fabricated)**.
- **Open-source dependencies:** `google-genai`, `pymupdf`, `pandas`, `python-calamine`, `openpyxl`, `xlrd`, `scipy`, `numpy`, `statsmodels`, `rdata`, `pydantic`, `python-dotenv`, `rich`, `tabulate`, `pytest`.

## Local Traceability Workbench & Metrics Note
VERITAS includes a local split-screen web interface (`python app.py`) to inspect PDF evidence boxes, sandbox Python logs, and source tables. Note: `outputs/sample_collection_run/run_metrics.json` reflects an incremental `--resume` run reusing 4 cached dossiers.
