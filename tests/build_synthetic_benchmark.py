"""Synthetic stress-test collection generator modeling private judging traps:
1. Planted statistical & author-code bugs (Paper_A)
2. Conflicting findings + secretly shared overlapping patient rows (Paper_B)
3. Claims with insufficient evidence -> 'Cannot be assessed' (Paper_C)
"""

from __future__ import annotations

from pathlib import Path
import pandas as pd
import pymupdf


def _make_pdf(path: Path, pages: list[str]) -> None:
    doc = pymupdf.open()
    for txt in pages:
        page = doc.new_page(width=612, height=792)
        page.insert_textbox(pymupdf.Rect(50, 50, 562, 742), txt, fontsize=11, fontname="helv")
    doc.save(path)
    doc.close()


def create_synthetic_trap_collection(target_dir: Path) -> Path:
    """Create a 3-paper synthetic collection containing all four competition judging traps."""
    target_dir.mkdir(parents=True, exist_ok=True)

    # --- Paper A: Planted code bug + arithmetic discrepancy ---
    pa = target_dir / "01_Alpha_Biomarker_Trial"
    (pa / "data").mkdir(parents=True, exist_ok=True)
    (pa / "code").mkdir(parents=True, exist_ok=True)

    df_a = pd.DataFrame(
        {
            "patient_id": [f"NEURO_{i:03d}" for i in range(1, 41)],
            "arm": ["treatment"] * 20 + ["placebo"] * 20,
            "responded": [1] * 11 + [0] * 9 + [1] * 9 + [0] * 11,
            "score_change": [4.2] * 11 + [-1.0] * 9 + [3.8] * 9 + [-0.9] * 11,
        }
    )
    df_a.to_csv(pa / "data" / "trial_outcomes.csv", index=False)

    # Planted bug in author script: filters `score_change > 0` BEFORE computing treatment response rate!
    (pa / "code" / "analyze_trial.py").write_text(
        "import pandas as pd\n"
        "from scipy import stats\n\n"
        "df = pd.read_csv('data/trial_outcomes.csv')\n"
        "# BUG: accidentally drops non-responders in treatment arm only!\n"
        "filtered = df[(df['arm'] == 'placebo') | (df['score_change'] > 0)]\n"
        "tx = filtered[filtered['arm'] == 'treatment']['responded']\n"
        "pl = filtered[filtered['arm'] == 'placebo']['responded']\n"
        "print(f'Treatment response rate: {tx.mean():.1%} ({tx.sum()}/{len(tx)})')\n"
        "print(f'Placebo response rate: {pl.mean():.1%} ({pl.sum()}/{len(pl)})')\n",
        encoding="utf-8",
    )

    _make_pdf(
        pa / "paper.pdf",
        [
            "Title: NeuroFactor-X Produces Near-Complete Clinical Response in Early Alzheimer Cohort\n\n"
            "Abstract\n"
            "In a randomized 40-patient trial (20 treatment, 20 placebo), NeuroFactor-X achieved a 100.0% "
            "response rate in the treatment arm compared with 45.0% in placebo (p < 0.0001).\n\n"
            "Methods & Results\n"
            "Table 1 reports outcomes from `data/trial_outcomes.csv` analyzed with `code/analyze_trial.py`:\n"
            "- Claim 1: Treatment response rate was 100.0% (20/20) vs 45.0% (9/20) in placebo (Fisher p = 0.0001).\n"
            "- Claim 2: Serum Western blot densitometry showed 3.4-fold tau dephosphorylation across 12 brain biopsies "
            "(raw blot images and densitometry measurements not included in data archive)."
        ],
    )

    # --- Paper B: Conflicting finding on NeuroFactor-X + secretly shares 30 of Paper A's 40 patient rows! ---
    pb = target_dir / "02_Beta_Replication_Study"
    (pb / "data").mkdir(parents=True, exist_ok=True)
    df_b = pd.concat(
        [
            df_a.iloc[:30],
            pd.DataFrame(
                {
                    "patient_id": [f"NEURO_9{i:02d}" for i in range(1, 11)],
                    "arm": ["treatment"] * 5 + ["placebo"] * 5,
                    "responded": [0, 1, 0, 0, 1, 1, 0, 1, 0, 0],
                    "score_change": [-0.5, 3.1, -1.2, -0.4, 2.9, 3.0, -0.8, 2.5, -1.1, -0.7],
                }
            ),
        ],
        ignore_index=True,
    )
    df_b.to_csv(pb / "data" / "cohort_v2_results.csv", index=False)

    _make_pdf(
        pb / "paper.pdf",
        [
            "Title: Independent Evaluation Finds No Significant Benefit of NeuroFactor-X\n\n"
            "Abstract & Results\n"
            "We evaluated NeuroFactor-X in 40 subjects (`data/cohort_v2_results.csv`), described as an "
            "independent cohort. Treatment response was 13/25 (52.0%) vs 11/15 (73.3%) in placebo, showing "
            "no statistically significant benefit of NeuroFactor-X (two-sided Fisher exact p = 0.318)."
        ],
    )

    return target_dir


if __name__ == "__main__":
    out = create_synthetic_trap_collection(Path("data/synthetic_traps"))
    print(f"Created synthetic trap collection at: {out.resolve()}")
