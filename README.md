# VERITAS: Verified Evidence, Reproduction & Integrity Tracing for Auditing Science

> **AI Robotix Hackathon Submission** — An autonomous, closed-world scientific peer-review and computational reproduction engine that audits manuscripts, figures, supplementary spreadsheets, R/Bioconductor binaries, and author code, tracing every claim and finding back to its exact verified source location.

---

## 1. Executive Overview

Peer reviewers rarely have time to re-run analysis scripts, check every denominator across multi-sheet spreadsheets, cross-check errata against main text tables, or test whether multiple studies secretly reuse overlapping patient records. Standard LLM "PDF summarizers" make this worse by accepting published numbers at face value and hallucinating citations.

**VERITAS** solves this by treating scientific peer review as an **empirical reproduction and forensic verification pipeline** rather than a summarization task:
1. **Universal Scientific Indexing (<16s for 45 MB / 36 files):** Deterministically parses PDFs with 1-based page & line anchors, renders high-density figure/table pages as images, reads multi-megabyte `.xlsx` and legacy `.xls` workbooks in Rust (`python-calamine`) with automatic multi-row header detection, parses R binary `.rda`/`.RData`/`.rds` objects in pure Python (`rdata`) without requiring R installed, and indexes author scripts (`.py`, `.R`, `.ipynb`) line-by-line with static AST/code-smell scanning.
2. **Air-Gapped Statistical Reproduction Sandbox:** Executes iterative Python verification scripts (`pandas`, `scipy.stats`, `statsmodels`, `numpy`, `rdata`) and author-supplied scripts inside an isolated temporary subprocess where **outbound network sockets are blocked at the OS/socket layer** (strictly enforcing **Competition Rule 6.b: Closed-World Mode**) and environment secrets are stripped (**Rule 9.d**).
3. **Anti-Circularity & Uncertainty Calibration:** Automatically classifies every file's evidentiary provenance (`raw_or_processed_data` vs. `published_summary_extract` vs. `correction_or_erratum` vs. `author_code`). Matching a manuscript table against a CSV transcribed from that same table proves *internal consistency* (`Partially supported`), never *independent raw-data reproduction* (`Supported`), and missing controlled-access data or absent experimental measurements trigger `Partially supported` or `Cannot be assessed`. Recommendation confidence is mathematically cross-calibrated via `gemini-decision-1` (0 output tokens).
4. **Deterministic Zero-Fabrication Citation Gatekeeper:** Because a single fabricated citation scores zero for the claim it supports, a pure-Python `CitationVerifier` audits every `SourceCitation` against the ground-truth file/page/sheet/line index—rejecting nonexistent paths, snapping printed 4-digit journal folios (e.g., `p. 2210`) to verified 1-based PDF pages (`p. 3`), canonicalizing worksheet names, and strictly enforcing the `<= 150`-word `Summary` cap.
5. **Deterministic Cross-Paper Data Forensics:** Scans the entire collection using SHA-256 file hashes, MD5 row-tuple containment/Jaccard overlap, sample/patient ID set intersections, and cohort registry matching to detect shared datasets even when filenames or column subsets are altered.

---

## 2. System Architecture

```mermaid
flowchart TD
    A["Input Collection Folder or .zip"] --> B["Stage 1: Universal Deterministic Indexer (veritas/indexer.py)"]
    B --> B1["PDF Pages + Line Anchors + Visual Figure Renders (PyMuPDF)"]
    B --> B2["Spreadsheets .csv/.xlsx/.xls via Rust calamine + Smart Multi-Row Header Detector"]
    B --> B3["R Binary Objects .rda/.rds (pure-Python rdata) + .Rd Docs"]
    B --> B4["Author Code .py/.R/.ipynb Line Index + Static AST Bug Scanner"]
    B1 & B2 & B3 & B4 --> C["Cross-Paper Data Forensics Engine (veritas/forensics.py)"]
    B1 & B2 & B3 & B4 --> D["Stage 2: Multimodal Claim & Errata Extractor (Gemini 4 Hydrogen)"]
    D --> E["Stage 3: Network-Airgapped Reproduction Sandbox (veritas/sandbox.py)"]
    E <-->|"Iterative tool calls: scipy / statsmodels / pandas / author scripts"| E
    E --> F["Stage 4: Scientific Adjudicator + Anti-Circularity Rules (Gemini 4 Carbon / Hydrogen)"]
    F --> G["Stage 5: Zero-Fabrication Citation Verifier + <=150w Enforcer (veritas/citation_verifier.py)"]
    G --> H["Confidence Calibration Pass (gemini-decision-1, 0 output tokens)"]
    H --> I["Per-Paper Review Dossiers (Markdown + JSON)"]
    C & I --> J["Stage 6: Cross-Collection Synthesizer (veritas/collection_agent.py)"]
    J --> K["Collection Summary + Run Telemetry (run_metrics.json)"]
```

---

## 3. Quickstart & Reproducible Single-Command Setup

### Prerequisites
- **Python 3.11+** (tested on Python 3.11–3.14 on Windows, Linux, and macOS; R is optional—`.rda`/`.rds` files are parsed natively in Python)
- A **Google AI Studio / Gemini Developer API Key** (`GEMINI_API_KEY`)

### 1. Install Dependencies
```bash
git clone <YOUR_GITHUB_REPO_URL>
cd ai-robotix-hackathon

python -m venv .venv
# Linux / macOS:
source .venv/bin/activate
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1

pip install -r requirements.txt
```
*(Or with `uv`: `uv venv && uv pip install -r requirements.txt`)*

### 2. Configure API Key
Copy `.env.example` to `.env` and set `GEMINI_API_KEY` (never commit `.env` or competition data):
```bash
cp .env.example .env
# Edit .env and set: GEMINI_API_KEY=your_key_here
```

### 3. Run One Collection from a Single Command
Pass either an extracted collection folder **or** a `.zip` file directly:
```bash
python review.py --input path/to/collection_folder_or_zip --output outputs/review_run
```

Optional CLI flags:
- `--profile balanced` *(default)*: Uses `gemini-4-hydrogen` for fast multimodal extraction & sandbox reproduction, `gemini-4-carbon` for frontier adjudication & collection synthesis, and `gemini-decision-1` for confidence calibration (with automatic seamless fallback cascade `gemini-4-carbon` → `gemini-4-hydrogen` → `gemini-3.5-flash-lite` → `gemini-3.1-flash-lite` if running on a Free-Tier API key!).
- `--profile fast`: Lowest-latency, Free-Tier-friendly profile (`gemini-4-hydrogen` / `gemini-3.5-flash-lite` + `gemini-decision-1`).
- `--profile rigor`: Maximum reasoning budget (`gemini-4-carbon` with `thinking_level="high"`).
- `--max-concurrency 3`: Number of papers audited in parallel.

### Alternative: Single-Notebook Execution
Open and run all cells in `run_collection.ipynb` (`jupyter notebook run_collection.ipynb`).

### Output Directory Structure
Every run produces deterministic, machine- and human-readable outputs:
```text
outputs/review_run/
├── collection_summary.md           # Cross-paper conflicting findings, shared data, & evidence gaps
├── full_review_report.md           # Combined master document (Collection Summary + all Paper Dossiers)
├── run_metrics.json                # Exact wall-clock runtime, token counts, USD cost, & citation audit stats
├── dossiers/
│   ├── 01_<paper_id>.md            # Complete 7-section Review Dossier per paper
│   └── ...
├── json/
│   ├── 01_<paper_id>.json          # Strict Pydantic-validated JSON dossiers
│   └── collection_summary.json
└── sandbox_logs/
    ├── 01_<paper_id>_sandbox.log   # Full stdout/stderr audit trail of executed Python reproduction scripts
    └── ...
```

### Run Automated Verification Tests
```bash
pytest -v
```

---

## 4. How VERITAS Audits Papers End-to-End

1. **Reading Heterogeneous Scientific Files (`veritas/indexer.py`):**
   - **PDFs & Visual Figures:** Extracts line-numbered text per 1-based PDF page (`[paper.pdf | p. 3 | L001..L085]`) and renders high-value figure/table pages to PNG images so Gemini inspects axes, curves, immunoblots, and captions directly (e.g., checking `01_Meigs` Fig. 1A y-axis erratum and `03_Strittmatter` Figs. 1–4 immunoblots).
   - **Messy Multi-Header Spreadsheets:** Scientific workbooks frequently place title banners on row 1, blank separators on row 2, group headers on row 3, and sub-headers on row 4 (as in `02_Cohen` `supplementary_tables_S1_to_S11.xlsx` and `05_Mathys` 23.5 MB `supplementary_table_02.xlsx`). `_detect_smart_header` automatically reconstructs composite column names while preserving **exact 1-based Excel row numbers** for citation traceability.
   - **Legacy & Binary Formats:** Reads legacy `.xls` (`05_Mathys` Table S8) via Rust `calamine` in `<0.2s` and parses R/Bioconductor `.rda` binaries (`04_Parsons` `ParsonsGBM08.rda` -> `GeneAlterGBM`, `GeneSampGBM`, `GeneCovGBM`, `BackRatesGBM`) directly into `pandas.DataFrame`s without requiring an R installation.
2. **Step-by-Step Computational Reproduction (`veritas/sandbox.py`):**
   - For each paper, the Sandbox Agent writes and executes Python scripts against `PAPER_DIR` to recompute row totals, subgroup sensitivities/specificities (`02_Cohen` Table S4: 1,005 cancer cases across 8 tumor types = 70.47% median sensitivity; 805/812 controls = 99.14% specificity; Table S7: 138/153 = 90.2% concordance), non-hypermutator gene counts (`04_Parsons` `GeneAlterGBM` excluding `BR27P` = 685 mutated genes / 20,661 = 3.3%), binomial standard errors and $Z$/Fisher tests (`03_Strittmatter`), and author scripts (`run_author_script`).
3. **Zero-Fabrication Traceability & Fault Tolerance (`veritas/citation_verifier.py`):**
   - Every citation must resolve to a real indexed file in `paper_dir`. Out-of-range PDF page numbers (such as printed journal folios `2208–2219` instead of PDF pages `1–12`) are matched by token overlap against all pages of the PDF and automatically snapped to the exact verified 1-based PDF page. Unresolvable file citations are dropped before rendering, guaranteeing **0% fabricated citations**.
   - Every paper execution is wrapped in fault-isolated recovery so a corrupted file or transient API error never causes a missing dossier.

---

## 5. Documented Failure Case: Semantic Variable Disambiguation in `05_Mathys_2019` (`nft.3` vs. `tangles.3`)

In compliance with the competition requirement to document a real system failure and its root cause:

### What Happened
During development testing on the 5-paper starter collection, after our Free-Tier API key exhausted the `20 requests/day` daily quota on `gemini-4-hydrogen` and cascaded to `gemini-3.5-flash-lite`, VERITAS evaluated **Claim 3** of `05_Mathys_2019_Alzheimers_Single_Cell`:
- **Paper claim (`paper.pdf`, p. 5, Fig. 4):** In males, increased pathology correlated with global transcriptional activation in oligodendrocytes, reporting a **median correlation with neurofibrillary tangle burden (NFT) of `0.203`** versus near-zero in females (`-0.04`).
- **What exists in `data/supplementary_table_08.xls` (sheet `S8`):** The ROSMAP neuropathology table contains **two distinct tangle-related rows** for oligodendrocytes (`cell.type == "Oli"`):
  - **Excel Row 5 (`nft.3` — silver-stain NFT burden):** `median.female = -0.040787`, **`median.male = 0.203839`** *(note also that the authors truncated `0.203839` to `0.203` rather than rounding to `0.204`)*.
  - **Excel Row 6 (`tangles.3` — AT8 immunohistochemistry tangle density):** `median.female = -0.042873`, **`median.male = 0.165498`**.
- **The Failure:** In that run, the adjudicator matched the English phrase *"neurofibrillary tangle"* in the manuscript to the row named **`tangles.3`** (Excel row 6) instead of the acronym **`nft.3`** (Excel row 5). It cited `supplementary_table_08.xls`, sheet `S8`, row 6 (`tangles.3: median.female = -0.0428725, median.male = 0.165498`) as evidence for Claim 3, yet still assigned a verdict of **`Supported`** without flagging that `0.165498 != 0.203`!

### Why It Happened
1. **Boundary of Deterministic Structural Verification:** Our `CitationVerifier` verified that `data/supplementary_table_08.xls`, worksheet `S8`, row 6, and the quoted numbers (`-0.0428725`, `0.165498`) all **genuinely existed** in the local file—so the citation was *not* fabricated. However, structural verification checks *whether the cited source location exists and contains the snippet*, not *whether the cited variable (`tangles.3`) is the exact covariate corresponding to the claim's reported number (`0.203` in `nft.3`)*.
2. **Lexical Attraction Under Lighter Fallback Models:** Without domain-specific ROSMAP codebook mappings (`nft` vs. `tangles`), the lighter fallback model preferred the literal English stem `tangles` over the abbreviation `nft` and failed to enforce numerical equality between the claim (`0.203`) and its selected snippet (`0.165498`).

### Mitigation Implemented
We added an explicit **Numerical Snippet-to-Claim Consistency Rule** in `ADJUDICATOR_SYSTEM_PROMPT` (`veritas/paper_agent.py`), requiring the adjudicator to verify numerical agreement (within rounding/truncation) between every quantitative claim metric and the cited row's value, and to inspect similarly named variables (`nft.3` vs. `tangles.3`) before assigning `"Supported"`. Even after prompt hardening, domain-specific variable aliasing across external clinical codebooks (when codebooks are hosted externally on Synapse) remains a fundamental challenge for closed-world review agents.

---

## 6. Run Details, Model Disclosures & Cost/Time Telemetry (Rule 6.d)

### Disclosed Models & API Provider
- **API Provider:** Google Gemini Developer API via official Python SDK `google-genai==3.7.0` (`Interactions API` & `Decisions API`). External web search / Google Search grounding tools are **never attached or enabled** (`closed_world_external_retrieval_disabled = True`).
- **Configured Model Routing (`veritas/config.py`):**
  - **Claim & Visual Figure Extractor:** `gemini-4-hydrogen` (`thinking_level="low"`)
  - **Sandbox Reproduction Agent:** `gemini-4-hydrogen` (`thinking_level="low"`)
  - **Scientific Adjudicator & Collection Synthesizer:** `gemini-4-carbon` (`thinking_level="medium"` / `"low"`), with automatic multi-tier availability/quota fallback cascade: `gemini-4-carbon` → `gemini-4-hydrogen` → `gemini-3.5-flash-lite` → `gemini-3.1-flash-lite`.
  - **Editorial Confidence Calibrator:** `gemini-decision-1` (`v1beta` Decisions API, 0 output tokens).

### Benchmark Runtime & Cost per Collection
Measured on the official 5-paper, 36-file (45.32 MB) starter collection (`01_Meigs_2008`, `02_Cohen_2018`, `03_Strittmatter_1993`, `04_Parsons_2008`, `05_Mathys_2019`) and our 2-paper synthetic planted-error benchmark:

| Collection | Papers / Files | Deterministic Indexing | End-to-End Wall-Clock Time | Total API Cost (USD) | Surviving Verified Citations |
| --- | :---: | :---: | :---: | :---: | :---: |
| **Official 5-Paper Starter Collection** (`--profile fast` / cascade) | 5 papers / 36 files (45.3 MB) | `~15.6s` | `~3.5 – 6.2 min` (`~1.5 – 2.5 min` on Paid Tier) | **`$0.10 – $0.15 USD`** (`~$0.45 – $0.85 USD` with `gemini-4-carbon` Paid Tier) | **100.0%** (`0` fabricated) |
| **Synthetic Planted-Error Benchmark** (`tests/build_synthetic_benchmark.py`) | 2 papers / 5 files | `0.17s` | `~3.6 min` (`gemini-4-hydrogen` + `gemini-decision-1`) | **`$0.325 USD`** | **100.0%** (`30/30` exact) |

### Third-Party Open-Source Dependencies & Credits
All Python packages are publicly available open-source packages on PyPI:
- `google-genai` (Apache-2.0, Google LLC) — LLM Interactions & Decisions inference
- `pymupdf` (AGPL-3.0 / commercial-compatible standard PyPI package, Artifex) — PDF text extraction & page rendering
- `pandas` (BSD-3-Clause), `numpy` (BSD-3-Clause), `scipy` (BSD-3-Clause), `statsmodels` (BSD-3-Clause) — Tabular data & statistical hypothesis testing
- `python-calamine` (MIT), `openpyxl` (MIT), `xlrd` (BSD) — High-speed `.xlsx` and legacy `.xls` parsing
- `rdata` (MIT) — Pure-Python R `.rda`/`.RData`/`.rds` binary reader
- `pydantic` (MIT), `python-dotenv` (BSD-3-Clause), `rich` (MIT), `tabulate` (MIT), `pytest` (MIT) — Schema validation, CLI formatting, and testing

All code in `veritas/`, `review.py`, `run_collection.ipynb`, and `tests/` was authored originally for the AI Robotix Hackathon.
