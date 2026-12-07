"""Configuration, model routing, and exact Gemini API pricing for VERITAS."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()
load_dotenv(Path.home() / ".env")


# Official Gemini Developer API Paid Tier pricing (USD per 1M tokens, Dec 2026)
MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    # (input_usd_per_1m, output_including_thinking_usd_per_1m)
    "gemini-4-carbon": (4.00, 20.00),
    "gemini-4-argon": (4.00, 20.00),
    "gemini-4-neon": (3.00, 15.00),
    "gemini-4-hydrogen": (1.50, 7.50),
    "gemini-3.5-flash-lite": (0.10, 0.40),
    "gemini-3.1-flash-lite": (0.075, 0.30),
    "gemini-decision-1": (0.50, 0.00),
}


@dataclass
class ReviewConfig:
    """Runtime configuration for a collection review run."""

    # Model routing: fast multimodal workhorse + frontier scientific adjudicator
    extractor_model: str = field(
        default_factory=lambda: os.getenv("VERITAS_EXTRACTOR_MODEL", "gemini-4-hydrogen")
    )
    sandbox_model: str = field(
        default_factory=lambda: os.getenv("VERITAS_SANDBOX_MODEL", "gemini-4-hydrogen")
    )
    adjudicator_model: str = field(
        default_factory=lambda: os.getenv("VERITAS_ADJUDICATOR_MODEL", "gemini-4-carbon")
    )
    collection_model: str = field(
        default_factory=lambda: os.getenv("VERITAS_COLLECTION_MODEL", "gemini-4-carbon")
    )
    use_decisions_calibration: bool = field(
        default_factory=lambda: os.getenv("VERITAS_USE_DECISIONS_API", "true").lower()
        in {"1", "true", "yes"}
    )

    # Thinking budgets ("low", "medium", "high")
    extractor_thinking: str = "low"
    sandbox_thinking: str = "low"
    adjudicator_thinking: str = "medium"
    collection_thinking: str = "low"

    # Execution & safety bounds
    max_concurrent_papers: int = field(
        default_factory=lambda: int(os.getenv("VERITAS_MAX_CONCURRENCY", "3"))
    )
    max_sandbox_turns: int = 3
    sandbox_timeout_sec: int = 25
    max_figure_pages_per_paper: int = 8
    summary_max_words: int = 150

    # Strict competition compliance (Rule 6.b: Closed-world evidence only)
    disable_external_retrieval: bool = True

    @classmethod
    def fast_or_free_tier(cls) -> "ReviewConfig":
        """Cost/speed-optimized profile compatible with Free Tier keys (Hydrogen + Decision-1)."""
        return cls(
            extractor_model="gemini-4-hydrogen",
            sandbox_model="gemini-4-hydrogen",
            adjudicator_model="gemini-4-hydrogen",
            collection_model="gemini-4-hydrogen",
            use_decisions_calibration=True,
            extractor_thinking="low",
            sandbox_thinking="low",
            adjudicator_thinking="medium",
            collection_thinking="medium",
        )

    @classmethod
    def max_rigor(cls) -> "ReviewConfig":
        """Maximum frontier reasoning profile using Gemini 4 Carbon for adjudication."""
        return cls(
            extractor_model="gemini-4-hydrogen",
            sandbox_model="gemini-4-carbon",
            adjudicator_model="gemini-4-carbon",
            collection_model="gemini-4-carbon",
            use_decisions_calibration=True,
            extractor_thinking="low",
            sandbox_thinking="medium",
            adjudicator_thinking="high",
            collection_thinking="high",
        )
