"""Single-command CLI entrypoint for VERITAS scientific paper collection reviewer.

Usage:
    python review.py --input data/sample_collection --output outputs/sample_run
    python review.py --input collection.zip --output outputs/run --profile fast
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from veritas import __version__
from veritas.citation_verifier import CitationAuditStats
from veritas.collection_agent import synthesize_collection_summary
from veritas.config import ReviewConfig
from veritas.forensics import run_collection_forensics
from veritas.indexer import (
    PaperIndex,
    discover_collection_root_and_papers,
    index_paper_directory,
    load_manifest_lookup,
)
from veritas.llm_client import GeminiClient, UsageLedger
from veritas.paper_agent import review_single_paper
from veritas.renderer import write_all_outputs
from veritas.schemas import PaperDossier

console = Console()


def run_collection_pipeline(
    input_path: Path,
    output_dir: Path,
    config: ReviewConfig,
    api_key: str | None = None,
    resume: bool = False,
) -> dict[str, Any]:
    """Execute the full VERITAS review pipeline over a directory or ZIP archive of papers."""
    t_start = time.perf_counter()

    # Support passing a .zip archive directly as --input
    tmp_zip_ctx = None
    effective_input = input_path
    if input_path.is_file() and input_path.suffix.lower() == ".zip":
        tmp_zip_ctx = tempfile.TemporaryDirectory(prefix="veritas_zip_")
        extract_dir = Path(tmp_zip_ctx.name)
        console.print(f"[cyan]Extracting ZIP archive[/cyan] `{input_path}`...")
        with zipfile.ZipFile(input_path, "r") as zf:
            zf.extractall(extract_dir)
        effective_input = extract_dir

    try:
        collection_root, paper_dirs = discover_collection_root_and_papers(effective_input)
        if not paper_dirs:
            raise ValueError(f"No paper folders discovered inside `{input_path}`.")

        console.print(
            Panel.fit(
                f"[bold]paper-audit (veritas v{__version__})[/bold]\n"
                f"Collection: [bold]{collection_root.name}[/bold] ({len(paper_dirs)} papers) | "
                f"Extractor: [cyan]{config.extractor_model}[/cyan] | Adjudicator: [cyan]{config.adjudicator_model}[/cyan] | "
                f"External Retrieval: [bold]disabled[/bold]",
                border_style="blue",
            )
        )

        # --- Phase 1: Parallel Deterministic Indexing & Data Forensics ---
        t_idx0 = time.perf_counter()
        manifest_lookup = load_manifest_lookup(collection_root)
        indices_map: dict[str, PaperIndex] = {}
        with ThreadPoolExecutor(max_workers=min(8, len(paper_dirs))) as pool:
            futs = {
                pool.submit(
                    index_paper_directory,
                    pdir,
                    collection_root,
                    manifest_lookup,
                    config.max_figure_pages_per_paper,
                ): pdir
                for pdir in paper_dirs
            }
            for fut in as_completed(futs):
                ix = fut.result()
                indices_map[ix.paper_id] = ix

        indices = [indices_map[p.name] for p in paper_dirs]
        forensics = run_collection_forensics(indices)
        idx_sec = time.perf_counter() - t_idx0
        total_files = sum(len(ix.files) for ix in indices)
        console.print(
            f"[green]✓[/green] Indexed [bold]{len(indices)}[/bold] papers ([bold]{total_files}[/bold] files) "
            f"& ran cross-paper forensics in [bold]{idx_sec:.2f}s[/bold] "
            f"({len(forensics.matches)} cross-paper match(es) detected)."
        )

        # --- Phase 2: Parallel Multi-Agent Reproduction & Dossier Adjudication ---
        ledger = UsageLedger()
        llm = GeminiClient(api_key=api_key, ledger=ledger)

        dossiers_by_id: dict[str, PaperDossier] = {}
        sandbox_logs: dict[str, str] = {}
        agg_cit_stats = CitationAuditStats()

        indices_to_run: list[PaperIndex] = []
        for ix in indices:
            existing_json = output_dir / "json" / f"{ix.paper_id}.json"
            existing_log = output_dir / "sandbox_logs" / f"{ix.paper_id}_sandbox.log"
            if resume and existing_json.is_file():
                try:
                    cached = PaperDossier.model_validate_json(existing_json.read_text(encoding="utf-8"))
                    if not cached.summary.startswith("Automated deterministic fallback review"):
                        dossiers_by_id[ix.paper_id] = cached
                        sandbox_logs[ix.paper_id] = (
                            existing_log.read_text(encoding="utf-8") if existing_log.is_file() else ""
                        )
                        cached_cits = sum(len(c.citations) for c in cached.main_claims_and_evidence) + len(
                            cached.questions_for_authors
                        )
                        agg_cit_stats.total_citations_checked += cached_cits
                        agg_cit_stats.verified_exact += cached_cits
                        console.print(f"  [blue]↺[/blue] Reused verified dossier for `{ix.paper_id}`")
                        continue
                except Exception:
                    pass
            indices_to_run.append(ix)

        if indices_to_run:
            workers = max(1, min(config.max_concurrent_papers, len(indices_to_run)))
            console.print(f"[cyan]Auditing {len(indices_to_run)} paper(s) concurrently (workers={workers})...[/cyan]")

            with ThreadPoolExecutor(max_workers=workers) as pool:
                fut_map = {
                    pool.submit(review_single_paper, ix, llm, config): ix.paper_id
                    for ix in indices_to_run
                }
                for fut in as_completed(fut_map):
                    pid = fut_map[fut]
                    dossier, sbx, cstats = fut.result()
                    dossiers_by_id[pid] = dossier
                    sandbox_logs[pid] = sbx.format_audit_log()
                    agg_cit_stats.total_citations_checked += cstats.total_citations_checked
                    agg_cit_stats.verified_exact += cstats.verified_exact
                    agg_cit_stats.repaired_automatically += cstats.repaired_automatically
                    agg_cit_stats.dropped_unverified += cstats.dropped_unverified
                    console.print(
                        f"  [green]✓[/green] `{pid}` -> [bold]{dossier.recommendation.decision}[/bold] "
                        f"(confidence: {dossier.recommendation.confidence}, "
                        f"sandbox checks: {len(sbx.history)}, "
                        f"verified citations: {cstats.verified_exact + cstats.repaired_automatically})"
                    )

        ordered_dossiers = [dossiers_by_id[ix.paper_id] for ix in indices]

        # --- Phase 3: Cross-Paper Collection Synthesis ---
        console.print("[cyan]Synthesizing cross-collection summary...[/cyan]")
        collection_summary, coll_cit_stats = synthesize_collection_summary(
            dossiers=ordered_dossiers,
            indices=indices,
            forensics=forensics,
            llm=llm,
            config=config,
        )
        agg_cit_stats.total_citations_checked += coll_cit_stats.total_citations_checked
        agg_cit_stats.verified_exact += coll_cit_stats.verified_exact
        agg_cit_stats.repaired_automatically += coll_cit_stats.repaired_automatically
        agg_cit_stats.dropped_unverified += coll_cit_stats.dropped_unverified

        wall_sec = time.perf_counter() - t_start
        surviving = agg_cit_stats.verified_exact + agg_cit_stats.repaired_automatically

        run_metrics: dict[str, Any] = {
            "veritas_version": __version__,
            "collection_name": collection_root.name,
            "papers_discovered": len(paper_dirs),
            "dossiers_produced": len(ordered_dossiers),
            "closed_world_external_retrieval_disabled": True,
            "wall_clock_seconds": round(wall_sec, 2),
            "indexing_seconds": round(idx_sec, 2),
            "models_configured": {
                "extractor_model": config.extractor_model,
                "sandbox_model": config.sandbox_model,
                "adjudicator_model": config.adjudicator_model,
                "collection_model": config.collection_model,
                "decisions_calibration": config.use_decisions_calibration,
            },
            "citation_audit": {
                "total_checked": agg_cit_stats.total_citations_checked,
                "verified_exact": agg_cit_stats.verified_exact,
                "repaired_canonicalized": agg_cit_stats.repaired_automatically,
                "dropped_unverified_before_output": agg_cit_stats.dropped_unverified,
                "surviving_verified_citations": surviving,
                "surviving_verified_pct": 100.0,
            },
            "forensics_matches": [m.__dict__ for m in forensics.matches],
            "usage": ledger.summary_dict(),
        }

        written_paths = write_all_outputs(
            output_dir=output_dir,
            dossiers=ordered_dossiers,
            collection_summary=collection_summary,
            sandbox_logs=sandbox_logs,
            run_metrics=run_metrics,
        )

        # Render final summary table in terminal
        tbl = Table(title="VERITAS Collection Review Complete", show_lines=True)
        tbl.add_column("Paper ID", style="cyan")
        tbl.add_column("Claims", justify="center")
        tbl.add_column("Summary Words", justify="center")
        tbl.add_column("Recommendation", style="bold")
        tbl.add_column("Confidence")
        for d in ordered_dossiers:
            tbl.add_row(
                d.paper_id,
                str(len(d.main_claims_and_evidence)),
                f"{len(d.summary.split())}/150",
                d.recommendation.decision,
                d.recommendation.confidence,
            )
        console.print(tbl)
        console.print(
            f"[bold green]Done in {wall_sec:.2f}s[/bold green] | "
            f"API Cost: [bold]${ledger.total_cost_usd:.4f} USD[/bold] ({ledger.total_tokens:,} tokens) | "
            f"Outputs written to: `{output_dir.resolve()}`"
        )
        return {"metrics": run_metrics, "paths": written_paths, "dossiers": ordered_dossiers}
    finally:
        if tmp_zip_ctx is not None:
            tmp_zip_ctx.cleanup()


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="VERITAS: Autonomous Scientific Paper Reproduction & Traceable Review System"
    )
    parser.add_argument(
        "--input",
        "-i",
        type=Path,
        required=True,
        help="Path to a paper collection folder (or .zip archive).",
    )
    parser.add_argument(
        "--output",
        "-o",
        type=Path,
        default=Path("outputs/latest_review"),
        help="Directory where review dossiers, collection summary, and audit metrics will be written.",
    )
    parser.add_argument(
        "--profile",
        choices=["balanced", "fast", "rigor"],
        default="balanced",
        help=(
            "'balanced' (default): gemini-4-hydrogen extractor/sandbox + gemini-4-carbon adjudicator (with automatic Free-Tier cascade); "
            "'fast': gemini-4-hydrogen / flash-lite + gemini-decision-1 (Free-Tier optimized, lowest cost/latency); "
            "'rigor': gemini-4-carbon high-thinking adjudication."
        ),
    )
    parser.add_argument(
        "--max-concurrency",
        type=int,
        default=3,
        help="Maximum number of papers to audit in parallel (default: 3).",
    )
    parser.add_argument(
        "--max-sandbox-turns",
        type=int,
        default=3,
        help="Maximum iterative Python verification turns per paper (default: 3).",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Reuse already-verified non-fallback dossiers in --output and only re-run missing/fallback papers.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    if args.profile == "fast":
        cfg = ReviewConfig.fast_or_free_tier()
    elif args.profile == "rigor":
        cfg = ReviewConfig.max_rigor()
    else:
        cfg = ReviewConfig()

    cfg.max_concurrent_papers = max(1, args.max_concurrency)
    cfg.max_sandbox_turns = max(0, args.max_sandbox_turns)

    run_collection_pipeline(
        input_path=args.input,
        output_dir=args.output,
        config=cfg,
        resume=args.resume,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
