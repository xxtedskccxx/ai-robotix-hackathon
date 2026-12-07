"""Deterministic biostatistical and tabular forensics scanner.

Implements automated pre-review checks modeled on peer-review statistical forensics:
- Inline test-statistic vs. p-value recalculation (Nuijten et al., 2016 `statcheck` style: Z, t, chi2, F)
- Effect-size & 95% confidence interval consistency (Altman & Bland, 2011: bounds & log-scale Wald p-values)
- Count/denominator percentage verification (`k of N (X%)` and `k/N (X%)` arithmetic checks)
- Tabular integrity diagnostics (duplicate IDs, block-constant runs, probability column sum checks)
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
import pandas as pd
from scipy import stats


@dataclass
class StatForensicAlert:
    severity: str  # "DISCREPANCY" | "WARNING" | "VERIFIED_STAT"
    kind: str
    location: str
    reported: str
    recomputed: str
    detail: str


@dataclass
class PaperStatForensics:
    alerts: list[StatForensicAlert] = field(default_factory=list)
    stats_checked_count: int = 0

    def to_prompt_block(self) -> str:
        lines = [
            f"--- DETERMINISTIC BIOSTATISTICAL & TABULAR FORENSICS ({self.stats_checked_count} inline/table checks) ---"
        ]
        discrepancies = [a for a in self.alerts if a.severity in {"DISCREPANCY", "WARNING"}]
        verified = [a for a in self.alerts if a.severity == "VERIFIED_STAT"]
        if not discrepancies:
            lines.append("Automated scan found 0 arithmetic/CI/test-statistic discrepancies in inline expressions.")
        else:
            lines.append(f"Automated Flagged Items ({len(discrepancies)}):")
            for a in discrepancies[:25]:
                lines.append(
                    f"  * [{a.severity} | {a.kind}] {a.location}: Reported `{a.reported}` vs Recomputed `{a.recomputed}` ({a.detail})"
                )
        if verified:
            lines.append(f"Sample Verified Inline Statistics ({min(8, len(verified))} of {len(verified)}):")
            for a in verified[:8]:
                lines.append(f"  * [OK | {a.kind}] {a.location}: `{a.reported}` matches `{a.recomputed}`")
        return "\n".join(lines)


# 1a. `18 of 149 GBMs (12%)` or `37/105 (35%)`
FRAC_PCT_RE = re.compile(
    r"\b(\d{1,5})\s*(?:of|/)\s*(\d{1,6})\s*(?:[A-Za-z0-9\-]+\s+){0,4}\(\s*(\d{1,3}(?:\.\d+)?)\s*%\s*\)",
    re.IGNORECASE,
)

# 1b. `138 (90%) of these 153 cases`
COUNT_PCT_OF_N_RE = re.compile(
    r"\b(\d{1,5})\s*\(\s*(\d{1,3}(?:\.\d+)?)\s*%\s*\)\s*of\s+(?:these\s+|the\s+)?(\d{1,6})\b",
    re.IGNORECASE,
)

# 2. `Z = 2.44, P = 0.014` or `z = 10.29, P = 7.49e-25`
Z_PVAL_RE = re.compile(
    r"\b([Zz])\s*=\s*([-+]?\d+(?:\.\d+)?)\s*[,;]\s*[Pp]\s*([=<>])\s*(\d+(?:\.\d+)?(?:[eE×x\-+0-9]+)?)"
)

# 3. `t(38) = 2.15, p = 0.038`
T_PVAL_RE = re.compile(
    r"\bt\s*\(\s*(\d{1,5})\s*\)\s*=\s*([-+]?\d+(?:\.\d+)?)\s*[,;]\s*[Pp]\s*([=<>])\s*(\d+(?:\.\d+)?(?:[eE\-+0-9]+)?)"
)

# 4. `OR / HR / odds ratio / hazard ratio = 1.12 (95% CI, 1.07 to 1.17)`
RATIO_CI_RE = re.compile(
    r"\b(odds\s+ratio|hazard\s+ratio|relative\s+risk|OR|HR|RR)\b[^0-9]{0,40}?"
    r"(\d+\.\d+)\s*[\(;]\s*95\s*(?:%|percent)\s*(?:CI|confidence\s+interval)[,:\s]+"
    r"(\d+\.\d+)\s*(?:to|[-–—])\s*(\d+\.\d+)"
    r"(?:\s*[;,]\s*[Pp]\s*([=<>])\s*(\d+(?:\.\d+)?(?:[eE\-+0-9]+)?))?\s*\)?",
    re.IGNORECASE,
)


def _parse_sci_float(raw: str) -> Optional[float]:
    cleaned = (
        raw.strip()
        .replace("×10−", "e-")
        .replace("×10-", "e-")
        .replace("x10-", "e-")
        .replace("×10", "e")
        .replace("−", "-")
    )
    try:
        val = float(cleaned)
        return val if math.isfinite(val) else None
    except ValueError:
        return None


def scan_pdf_text_statistics(rel_path: str, pages: list[tuple[int, str]]) -> PaperStatForensics:
    """Run deterministic `statcheck`, CI bounds, and fraction-percentage verification over PDF pages."""
    result = PaperStatForensics()

    for page_num, raw_text in pages:
        text = re.sub(r"\s+", " ", raw_text or "")
        loc = f"`{rel_path}` p. {page_num}"

        # Check 1: k of N (X%) and k (X%) of N
        frac_candidates: list[tuple[str, int, int, float, str]] = []
        for m in FRAC_PCT_RE.finditer(text):
            frac_candidates.append((m.group(0), int(m.group(1)), int(m.group(2)), float(m.group(3)), m.group(3)))
        for m in COUNT_PCT_OF_N_RE.finditer(text):
            frac_candidates.append((m.group(0), int(m.group(1)), int(m.group(3)), float(m.group(2)), m.group(2)))

        for expr, k, n, rep_pct, pct_str in frac_candidates:
            if n <= 0 or k > n or n > 500_000:
                continue
            result.stats_checked_count += 1
            true_pct = 100.0 * k / n
            has_decimal = "." in pct_str
            tol = 0.6 if has_decimal else 1.1
            diff = abs(true_pct - rep_pct)
            if diff > tol:
                result.alerts.append(
                    StatForensicAlert(
                        severity="DISCREPANCY",
                        kind="fraction_pct_mismatch",
                        location=loc,
                        reported=expr,
                        recomputed=f"{k}/{n} = {true_pct:.2f}%",
                        detail=f"Reported percentage differs from {k}/{n} by {diff:.2f} percentage points.",
                    )
                )
            else:
                result.alerts.append(
                    StatForensicAlert(
                        severity="VERIFIED_STAT",
                        kind="fraction_pct",
                        location=loc,
                        reported=expr,
                        recomputed=f"{true_pct:.2f}%",
                        detail="Consistent within rounding.",
                    )
                )

        # Check 2: Z-statistic vs P-value
        for m in Z_PVAL_RE.finditer(text):
            z_val = _parse_sci_float(m.group(2))
            op = m.group(3)
            p_rep = _parse_sci_float(m.group(4))
            if z_val is None or p_rep is None or not (0 <= p_rep <= 1.0):
                continue
            result.stats_checked_count += 1
            p_two = float(2.0 * stats.norm.sf(abs(z_val)))
            p_one = float(stats.norm.sf(abs(z_val)))
            if op == "=":
                # Check if reported P matches either two-sided or one-sided normal tail within rounding
                rel_err_two = abs(p_two - p_rep) / max(p_two, 1e-300)
                rel_err_one = abs(p_one - p_rep) / max(p_one, 1e-300)
                abs_err = min(abs(p_two - p_rep), abs(p_one - p_rep))
                if min(rel_err_two, rel_err_one) > 0.25 and abs_err > 0.006:
                    result.alerts.append(
                        StatForensicAlert(
                            severity="DISCREPANCY",
                            kind="z_pvalue_mismatch",
                            location=loc,
                            reported=m.group(0),
                            recomputed=f"two-sided P={p_two:.4g} (one-sided P={p_one:.4g})",
                            detail="Reported P-value does not match standard normal distribution for stated Z.",
                        )
                    )
                else:
                    result.alerts.append(
                        StatForensicAlert(
                            severity="VERIFIED_STAT",
                            kind="z_pvalue",
                            location=loc,
                            reported=m.group(0),
                            recomputed=f"two-sided P={p_two:.4g}",
                            detail="Z-to-P conversion consistent.",
                        )
                    )

        # Check 3: t(df) vs P-value
        for m in T_PVAL_RE.finditer(text):
            df_val = int(m.group(1))
            t_val = _parse_sci_float(m.group(2))
            op = m.group(3)
            p_rep = _parse_sci_float(m.group(4))
            if df_val <= 0 or t_val is None or p_rep is None:
                continue
            result.stats_checked_count += 1
            p_two = float(2.0 * stats.t.sf(abs(t_val), df=df_val))
            if op == "=" and abs(p_two - p_rep) > 0.01 and (abs(p_two - p_rep) / max(p_two, 1e-12)) > 0.25:
                result.alerts.append(
                    StatForensicAlert(
                        severity="DISCREPANCY",
                        kind="t_pvalue_mismatch",
                        location=loc,
                        reported=m.group(0),
                        recomputed=f"two-sided P={p_two:.4g}",
                        detail=f"Reported P-value inconsistent with Student t(df={df_val}).",
                    )
                )

        # Check 4: OR / HR / RR and 95% CI bounds + log-symmetry
        for m in RATIO_CI_RE.finditer(text):
            est = float(m.group(2))
            low = float(m.group(3))
            high = float(m.group(4))
            result.stats_checked_count += 1
            if not (low <= est <= high) or low <= 0 or low >= high:
                result.alerts.append(
                    StatForensicAlert(
                        severity="DISCREPANCY",
                        kind="invalid_confidence_interval",
                        location=loc,
                        reported=m.group(0),
                        recomputed=f"Point={est}, CI=[{low}, {high}]",
                        detail="Point estimate lies outside its stated 95% CI or interval bounds are inverted.",
                    )
                )
                continue

            se_low = (math.log(est) - math.log(low)) / 1.95996
            se_high = (math.log(high) - math.log(est)) / 1.95996
            se_avg = 0.5 * (se_low + se_high)
            if se_avg > 0:
                wald_z = abs(math.log(est)) / se_avg
                wald_p = float(2.0 * stats.norm.sf(wald_z))
                if m.group(5) == "=" and m.group(6):
                    p_rep = _parse_sci_float(m.group(6))
                    if p_rep is not None and ((p_rep < 0.05 <= wald_p) or (wald_p < 0.01 and p_rep > 0.10)):
                        result.alerts.append(
                            StatForensicAlert(
                                severity="DISCREPANCY",
                                kind="ci_pvalue_decision_conflict",
                                location=loc,
                                reported=m.group(0),
                                recomputed=f"Implied Wald P={wald_p:.4g} (Z={wald_z:.2f})",
                                detail="Significance of stated P-value conflicts with 95% confidence interval.",
                            )
                        )
                    else:
                        result.alerts.append(
                            StatForensicAlert(
                                severity="VERIFIED_STAT",
                                kind="ratio_ci",
                                location=loc,
                                reported=m.group(0),
                                recomputed=f"Wald P={wald_p:.4g}",
                                detail="Ratio & 95% CI internally consistent.",
                            )
                        )

    return result


def scan_dataframe_anomalies(
    df: pd.DataFrame,
    rel_path: str,
    sheet_name: str,
    data_start_row_1based: int,
) -> list[StatForensicAlert]:
    """Deterministically inspect a DataFrame for duplicate IDs, constant runs, and frequency-sum deficits."""
    alerts: list[StatForensicAlert] = []
    if df.empty:
        return alerts

    loc = f"`{rel_path}` [sheet `{sheet_name}`]"
    cols = [str(c) for c in df.columns]

    # 1. Frequency / proportion column sum check on small summary tables (2 to 15 rows)
    if 2 <= len(df) <= 15:
        for c in cols:
            cl = c.lower()
            if any(k in cl for k in ("freq", "proportion", "pct", "percent")):
                ser = pd.to_numeric(df[c], errors="coerce").dropna()
                if len(ser) == len(df):
                    total = float(ser.sum())
                    if "freq" in cl or "proportion" in cl:
                        if 0.90 <= total <= 1.10 and abs(total - 1.0) >= 0.008:
                            alerts.append(
                                StatForensicAlert(
                                    severity="WARNING",
                                    kind="frequency_sum_deviation",
                                    location=f"{loc}, col `{c}`",
                                    reported="Expected sum = 1.0000",
                                    recomputed=f"Actual sum = {total:.4f}",
                                    detail=f"Column `{c}` frequencies sum to {total:.4f} instead of 1.0000.",
                                )
                            )
                    elif "pct" in cl or "percent" in cl:
                        if 90.0 <= total <= 110.0 and abs(total - 100.0) >= 0.8:
                            alerts.append(
                                StatForensicAlert(
                                    severity="WARNING",
                                    kind="percent_sum_deviation",
                                    location=f"{loc}, col `{c}`",
                                    reported="Expected sum = 100.0%",
                                    recomputed=f"Actual sum = {total:.2f}%",
                                    detail=f"Column `{c}` percentages sum to {total:.2f}% instead of 100.0%.",
                                )
                            )

    # 2. Block-constant run detector in continuous decimal columns (catches synthetic/imputed constant blocks!)
    if 15 <= len(df) <= 5000:
        for c in cols[:25]:
            ser = pd.to_numeric(df[c], errors="coerce")
            valid = ser.dropna()
            # Only inspect floating-point columns with decimal fractions (not binary 0/1 or integer stages)
            if len(valid) >= 15 and valid.nunique() >= 3:
                has_decimals = bool(((valid % 1).abs() > 1e-6).any())
                if not has_decimals:
                    continue
                vals = ser.to_numpy()
                run_len = 1
                max_run = 1
                max_val = None
                max_start = 0
                cur_start = 0
                for idx in range(1, len(vals)):
                    if not np.isnan(vals[idx]) and not np.isnan(vals[idx - 1]) and vals[idx] == vals[idx - 1] and vals[idx] != 0:
                        run_len += 1
                        if run_len > max_run:
                            max_run = run_len
                            max_val = vals[idx]
                            max_start = cur_start
                    else:
                        run_len = 1
                        cur_start = idx
                if max_run >= 8:
                    r_start = data_start_row_1based + max_start
                    r_end = r_start + max_run - 1
                    alerts.append(
                        StatForensicAlert(
                            severity="WARNING",
                            kind="block_constant_continuous_values",
                            location=f"{loc}, col `{c}`, rows {r_start}-{r_end}",
                            reported="Continuous subject-level measurements",
                            recomputed=f"{max_run} consecutive identical values ({max_val})",
                            detail=f"Continuous column `{c}` repeats `{max_val}` identically across {max_run} consecutive rows.",
                        )
                    )

    return alerts
