# paper-audit (`veritas`)

Closed-world scientific manuscript and data verification pipeline built for the AI Robotix Hackathon. Given a folder (or `.zip` archive) of scientific papers with supplementary tables, spreadsheets, R data binaries, or analysis scripts, the system indexes every local file, runs deterministic statistical and tabular checks, executes Python verification scripts in a network-disabled subprocess sandbox, verifies every source citation against the local index, and writes one structured review dossier per paper plus a cross-collection summary.

---

## How It Works

```mermaid
flowchart TD
    A["Input Collection Folder or .zip"] --> B["1. Deterministic Indexer (veritas/indexer.py)"]
    B --> B1["PDF Pages + Line Numbers + Figure Page PNGs (PyMuPDF)"]
    B --> B2["Spreadsheets .csv/.xlsx/.xls (calamine) + Multi-Row Header & A1 Column Letters"]
    B --> B3["R Binaries .rda/.rds (rdata) + .Rd Docs + Author Code .py/.R/.ipynb"]
    B1 & B2 & B3 --> C["2. Biostatistical & Tabular Forensics (veritas/stats_forensics.py)"]
    B1 & B2 & B3 --> D["3. Cross-Paper Data Overlap Scan (veritas/forensics.py)"]
    C --> E["4. Claim & Errata Extraction (Gemini 4 Hydrogen)"]
    E --> F["5. Air-Gapped Python/R Reproduction Sandbox (veritas/sandbox.py)"]
    F --> G["6. Adjudication + Provenance Verdict Cap + Citation Gatekeeper"]
    G --> H["Confidence Calibration (gemini-decision-1)"]
    D & H --> I["Dossiers (dossiers/*.md) + Collection Summary + run_metrics.json"]
```

### 1. Local Indexing and Format Support (`veritas/indexer.py`)
- **PDFs and visual figures:** Validates the `%PDF-` binary header first (catching HTML paywall or CAPTCHA verification pages saved with a `.pdf` extension), extracts 1-based page and line-numbered text, and renders figure/table pages to PNG images so the model inspects axes, survival curves, and blots directly rather than relying solely on OCR text.
- **Multi-header spreadsheets:** Reads `.xlsx` (including 23.5 MB multi-sheet differential expression files) and legacy `.xls` files via Rust `python-calamine` in `<0.2s`. `_detect_smart_header` skips single-cell title banners, merges two-row group headers with sub-headers, labels columns with Excel letters (`[A]` through `[Z]`, `[AA]`, etc.), and records exact 1-based spreadsheet row numbers.
- **R/Bioconductor binaries without R:** Parses `.rda`, `.RData`, and `.rds` files into `pandas.DataFrame` objects in pure Python (`rdata`), alongside `.Rd` documentation files.
- **Code static inspection:** Numbers every line of `.py`, `.R`, and `.ipynb` files and checks Python AST syntax, missing-value filtering (`.dropna()`, `na.omit()`), hardcoded test statistics, and missing random seeds.
- **Provenance classification:** Tags every file as `raw_or_processed_data`, `published_summary_extract` (using `sources.csv` manifest labels and file structure), `author_code`, `correction_or_erratum`, `supplement_pdf`, or `documentation_or_readme`.

### 2. Deterministic Biostatistical Pre-Scan (`veritas/stats_forensics.py`)
Before calling any language model, a pure-Python scanner audits every manuscript PDF and data table:
- **Test-statistic vs. P-value checks (`statcheck` method, Nuijten et al., 2016):** Recomputes two-sided and one-sided normal and Student-$t$ tail probabilities from inline `Z = x, P = y` and `t(df) = x, P = y` statements.
- **Effect-size and 95% CI validation (Altman & Bland, 2011):** Checks `OR`, `HR`, and `RR` intervals to verify that point estimates lie inside `[lower, upper]` and compares implied log-scale Wald $p$-values against stated $p$-values.
- **Count-percentage checks:** Verifies inline `k of N (X%)`, `k/N (X%)`, and `k (X%) of N` expressions against `100 * k / N`.
- **Tabular anomaly detection:** Flags probability or allele-frequency columns that fail to sum to `1.00`, and detects consecutive constant runs in decimal columns (catching imputed or block-duplicated records).

### 3. Network-Disabled Reproduction Sandbox (`veritas/sandbox.py`)
For each paper containing tabular data or scripts, the reproduction agent writes and executes Python scripts (`pandas`, `numpy`, `scipy.stats`, `statsmodels`, `rdata`) and runs supplied author scripts (`run_author_script`) in an isolated temporary directory:
- Monkey-patches `socket.socket.connect` and `socket.create_connection` inside the child process to block all non-loopback network connections, enforcing Competition Rule 6.b (no external retrieval during judging) at the socket layer.
- Strips `*API_KEY*`, `*SECRET*`, `*TOKEN*`, and `*PASSWORD*` variables from the child environment (Rule 9.d) and leaves the input paper directory untouched.

### 4. Anti-Circularity Provenance Cap and Zero-Fabrication Citation Verifier (`veritas/citation_verifier.py`)
- **Provenance-aware verdict cap:** Matching a number in `paper.pdf` against a CSV classified as `published_summary_extract` only confirms transcription consistency, not raw-data reproduction. `verify_and_repair_dossier` inspects the provenance category of every file cited by a claim: if a statistical claim is marked `Supported` solely on `published_summary_extract` files (with zero `raw_or_processed_data` or `author_code` citations), the verifier deterministically caps the verdict at `Partially supported` and adjusts `Accept` recommendations accordingly.
- **Deterministic citation verification:** Every `SourceCitation` is checked against `PaperIndex`. Nonexistent file paths are dropped before output. Out-of-bounds PDF page numbers (for example, printed 4-digit journal folios such as `p. 2210` in *NEJM* or `p. 1979` in *PNAS*) are matched by token overlap across all pages of the PDF and snapped to the verified 1-based PDF page index. Worksheet names are canonicalized against the workbook's actual tabs, and `Summary` length is strictly capped at `<= 150` words.
- **Confidence calibration and fault isolation:** Uses `gemini-decision-1` (`0` output tokens) to compute a calibrated recommendation probability synchronized with `High` / `Moderate` / `Low` labels. Per-paper try/except isolation emits a valid deterministic fallback dossier if an unexpected runtime error occurs, preventing missing-dossier failures.

### 5. Cross-Paper Data Forensics (`veritas/forensics.py`)
Compares all paper folders pairwise using SHA-256 checksums, MD5 row-tuple overlap, patient/sample ID intersections, and named cohort registries (Framingham, ROSMAP, TCGA, ADNI, UK Biobank) to feed verified shared-data evidence into `collection_summary.md`.

---

## Setup and Single-Command Execution

### Requirements
- Python 3.11+ (tested on Python 3.11 through 3.14; R is not required)
- A Google Gemini Developer API key (`GEMINI_API_KEY`)

### Installation
```bash
git clone https://github.com/xxtedskccxx/ai-robotix-hackathon.git
cd ai-robotix-hackathon

python -m venv .venv
# Linux / macOS:
source .venv/bin/activate
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1

pip install -r requirements.txt
```

### Configuration
Copy `.env.example` to `.env` and set your key:
```bash
cp .env.example .env
# Set GEMINI_API_KEY=... inside .env
```

### Run a Collection
Pass either an extracted collection directory or a `.zip` file:
```bash
python review.py --input path/to/collection_dir_or_zip --output outputs/run_01
```

CLI options:
- `--profile balanced` *(default)*: `gemini-4-hydrogen` for extraction and sandbox scripts, `gemini-4-carbon` for dossier adjudication and collection synthesis, and `gemini-decision-1` for confidence calibration. Automatically cascades (`gemini-4-carbon` -> `gemini-4-hydrogen` -> `gemini-3.5-flash-lite` -> `gemini-3.1-flash-lite`) if an API key lacks Paid-Tier quota or exhausts daily Free-Tier requests, with a shared thread-safe rate-limit gate for per-minute token caps.
- `--profile fast`: Uses `gemini-4-hydrogen` / `gemini-3.5-flash-lite` + `gemini-decision-1` for lowest latency and cost.
- `--profile rigor`: Uses `gemini-4-carbon` with high thinking budget.
- `--max-concurrency 3`: Maximum papers processed concurrently.

You can also run the full pipeline from `run_collection.ipynb`.

### Outputs Produced
```text
outputs/run_01/
â”œâ”€â”€ collection_summary.md           # Cross-paper conflicts, shared data, and missing evidence
â”œâ”€â”€ full_review_report.md           # Combined collection summary + all individual dossiers
â”œâ”€â”€ run_metrics.json                # Runtime, token usage, USD cost, and citation audit counts
â”œâ”€â”€ dossiers/
â”‚   â””â”€â”€ <paper_id>.md               # One 7-section review dossier per paper
â”œâ”€â”€ json/
â”‚   â”œâ”€â”€ <paper_id>.json             # Structured JSON per paper
â”‚   â””â”€â”€ collection_summary.json
â””â”€â”€ sandbox_logs/
    â””â”€â”€ <paper_id>_sandbox.log      # Executed Python scripts and stdout/stderr logs
```

### Run Automated Tests
```bash
pytest -v
```

---

## Key Findings on the Starter and Synthetic Collections

- **`01_Meigs_2008_Type_2_Diabetes`:** Verified Figure 1B counts (`605 + 1,562 + 267 = 2,434` participants at risk vs. `2,377` in the covariate-complete Table 3 regression cohort; `41 + 169 + 45 = 255` diabetes cases) and Table 3 C-statistics (`0.900` vs. `0.901`, `P = 0.49`). Checked `supplements/correction.pdf` (`rs864745` published `P = 4.6e-5` already updated on `paper.pdf` p. 3, and Figure 1A y-axis curve shift). Capped regression verdicts at `Partially supported` because individual Framingham genotypes are under dbGaP controlled access (`phs000007.v36.p17`).
- **`02_Cohen_2018_CancerSEEK`:** Recomputed patient-level outcomes from `Table S4` (`1,005` cancer cases across 8 tumor types: median sensitivity `70.47%`, range `33.5%` Breast to `98.1%` Ovary; `805/812` negative controls = `99.14%` specificity) and `Table S7` concordance (`138/153 = 90.2%`). In `Table S8` (`n = 626`), mapping `Esophagus` and `Stomach` to the classifier's merged `Upper GI` output class reproduces the reported `63%` (`62.9%`) top-1 and `83%` (`82.9%`) top-2 median localization accuracies across the 7 prediction classes (compared with `55.6%` top-1 across the 8 unmerged tumor types).
- **`03_Strittmatter_1993_APOE_Alzheimers`:** Verified binomial standard errors (`0.50 +/- 0.06` on `60` chromosomes vs. `0.16 +/- 0.03` on `182` chromosomes), caught the `0.99` control allele-frequency sum (`0.10 + 0.73 + 0.16`) in `Table 1`, flagged non-independent pooling of `83` relatives across `30` families (`166` chromosomes), and found that standard two-proportion $Z$-tests on `60` vs. `182` chromosomes give `Z = 4.85` (unpooled) or `Z = 5.32` (pooled) rather than the reported `Z = 2.44` (`P = 0.014`).
- **`04_Parsons_2008_Glioblastoma`:** Loaded `ParsonsGBM08.rda` in Python, excluded hypermutator `BR27P`, and reproduced `748` point mutations across `685` unique genes (`685 / 20,661 = 3.3%`) plus exact 22-tumor Discovery copy-number counts (`CDKN2A` `11/22` deletions, `EGFR` `5/22` amplifications, `CDK4` `3/22` amplifications), while capping survival hazard-ratio claims (`HR = 3.7`) at `Partially supported` due to missing individual event and censoring timestamps in `figure_2_idh1_survival_summary.csv`.
- **`05_Mathys_2019_Alzheimers_Single_Cell`:** Verified `48` balanced ROSMAP donors (`24F / 24M`) in `Table S1`, reproduced `1,031` unique `DEGs.Ind.Mix.models` genes across the 6 cell-type sheets in the 23.5 MB `supplementary_table_02.xlsx` (`92.6%` single-cell-type; `95%` when grouping excitatory and inhibitory neurons vs. single glial types), confirmed columns `Y` (`late.pathology.mean`) and `Z` (`early.pathology.mean`) in the supplied `.xlsx` reflect the post-correction orientation matching `IndModel.FC.2`, and noted controlled-access raw snRNA-seq count matrices on Synapse (`syn18485175`).
- **Synthetic Planted-Error Benchmark (`tests/build_synthetic_benchmark.py`):** Caught a treatment-arm-only filter bug in `code/analyze_trial.py` (line 6) inflating treatment response from `55.0%` (`11/20`, Fisher `p = 0.752`) to `100.0%`, marked an unsupported Western blot claim `Cannot be assessed`, and detected `30/40` (`75.0%`) shared patient rows (`NEURO_001` to `NEURO_030`) reused across renamed CSVs in two conflicting papers.

---

## Documented Failure Case: `nft.3` vs. `tangles.3` in Mathys et al. (2019)

During testing on `05_Mathys_2019_Alzheimers_Single_Cell`, after our Free-Tier API key exhausted the `20 requests/day` limit on `gemini-4-hydrogen` and cascaded to `gemini-3.5-flash-lite`, the system made a variable-matching error on Claim 3:

1. **What the paper reported (`paper.pdf`, p. 5, Fig. 4):** Male oligodendrocytes showed global transcriptional activation correlated with neurofibrillary tangle burden (`NFT`), with a reported median correlation of `0.203` versus `-0.04` in females.
2. **What is in `data/supplementary_table_08.xls` (sheet `S8`):** The ROSMAP pathology table contains two separate tangle variables for oligodendrocytes (`cell.type == "Oli"`):
   - Excel row 5 (`nft.3`, silver-stain NFT count): `median.female = -0.040787`, `median.male = 0.203839` (truncated to `0.203` in the manuscript text).
   - Excel row 6 (`tangles.3`, immunohistochemistry tangle density): `median.female = -0.042873`, `median.male = 0.165498`.
3. **What went wrong:** The fallback model matched the English phrase *"neurofibrillary tangle"* in the text to the row named `tangles.3` (row 6) instead of the acronym `nft.3` (row 5). It cited `supplementary_table_08.xls`, sheet `S8`, row 6 (`median.male = 0.165498`) underneath Claim 3 (`0.203`) and still output `Supported` without flagging that `0.1655 != 0.203`.
4. **Why it happened:** `CitationVerifier` verifies structural provenance: that the file, worksheet `S8`, row 6, and values `-0.0428725` and `0.165498` actually exist in `supplementary_table_08.xls` (which they do, so the citation was real rather than fabricated). Structural verification cannot tell that `nft.3` rather than `tangles.3` is the ROSMAP variable behind the text's `0.203` figure when the clinical codebook is hosted externally on Synapse. Combined with lexical matching on the word *"tangles"* by the smaller model, the mismatch slipped past citation verification.
5. **Mitigation:** We added an explicit numerical agreement check in `ADJUDICATOR_SYSTEM_PROMPT` instructing the adjudicator to compare every number in a quantitative claim against the exact numeric value in the cited row and inspect adjacent similarly named variables (`nft.3` vs. `tangles.3`) before marking a claim `Supported`.

---

## Run Details and Disclosures (Competition Rule 6.d)

- **Models and API provider:** Google Gemini Developer API via `google-genai==3.7.0` (`Interactions API` and `Decisions API`, with external search tools disabled):
  - Default (`--profile balanced`): `gemini-4-hydrogen` (extractor and sandbox), `gemini-4-carbon` (adjudicator and collection synthesizer), `gemini-decision-1` (confidence calibration), with automatic quota fallback cascade `gemini-4-carbon` -> `gemini-4-hydrogen` -> `gemini-3.5-flash-lite` -> `gemini-3.1-flash-lite`.
- **Measured runtime and cost per 5-paper collection (45.32 MB, 36 files):**
  - Local deterministic indexing, `statcheck` pre-scan, and cross-paper forensics: `~15 to 17 seconds`.
  - End-to-end collection runtime: `~3.5 to 6.2 minutes` on Hydrogen / Flash-Lite (`~1.5 to 2.5 minutes` on Paid-Tier concurrency without Free-Tier per-minute throttling).
  - Total API cost per 5-paper collection: **`$0.10 to $0.16 USD`** on Flash-Lite / Hydrogen cascade (`~$0.45 to $0.85 USD` when adjudicating with Paid-Tier `gemini-4-carbon`).
- **Dependencies:** Open-source PyPI packages listed in `requirements.txt`: `google-genai` (Apache-2.0), `pymupdf` (AGPL-3.0), `pandas` (BSD-3-Clause), `python-calamine` (MIT), `openpyxl` (MIT), `xlrd` (BSD), `scipy` (BSD-3-Clause), `numpy` (BSD-3-Clause), `statsmodels` (BSD-3-Clause), `rdata` (MIT), `pydantic` (MIT), `python-dotenv` (BSD-3-Clause), `rich` (MIT), `tabulate` (MIT), `pytest` (MIT).


## VERITAS Evidence Workbench (Web UI)
Launch the local split-screen audit viewer with `python app.py` at `http://127.0.0.1:8765`. CLI runs also support incremental resumption via `--resume`.
