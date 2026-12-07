"""Gemini 4 Interactions API & Decisions API client with exact token/cost tracking and fallback."""

from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Type, TypeVar

from google import genai
from pydantic import BaseModel

from veritas.config import MODEL_PRICING_PER_1M

T = TypeVar("T", bound=BaseModel)


@dataclass
class APICallRecord:
    phase: str
    paper_id: str
    model: str
    input_tokens: int
    output_tokens: int
    total_tokens: int
    cost_usd: float
    latency_sec: float


@dataclass
class UsageLedger:
    """Thread-safe ledger tracking every LLM and Decisions API call across a collection run."""

    records: list[APICallRecord] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add(self, rec: APICallRecord) -> None:
        with self._lock:
            self.records.append(rec)

    @property
    def total_cost_usd(self) -> float:
        return round(sum(r.cost_usd for r in self.records), 6)

    @property
    def total_tokens(self) -> int:
        return sum(r.total_tokens for r in self.records)

    @property
    def total_calls(self) -> int:
        return len(self.records)

    def summary_dict(self) -> dict[str, Any]:
        by_model: dict[str, dict[str, Any]] = {}
        for r in self.records:
            m = by_model.setdefault(
                r.model,
                {"calls": 0, "input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cost_usd": 0.0},
            )
            m["calls"] += 1
            m["input_tokens"] += r.input_tokens
            m["output_tokens"] += r.output_tokens
            m["total_tokens"] += r.total_tokens
            m["cost_usd"] = round(m["cost_usd"] + r.cost_usd, 6)
        return {
            "total_api_calls": self.total_calls,
            "total_input_tokens": sum(r.input_tokens for r in self.records),
            "total_output_tokens": sum(r.output_tokens for r in self.records),
            "total_tokens": self.total_tokens,
            "estimated_total_cost_usd": self.total_cost_usd,
            "by_model": by_model,
            "calls": [
                {
                    "phase": r.phase,
                    "paper_id": r.paper_id,
                    "model": r.model,
                    "input_tokens": r.input_tokens,
                    "output_tokens": r.output_tokens,
                    "cost_usd": round(r.cost_usd, 6),
                    "latency_sec": round(r.latency_sec, 2),
                }
                for r in self.records
            ],
        }


def _estimate_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    in_rate, out_rate = MODEL_PRICING_PER_1M.get(model, (2.00, 10.00))
    return (input_tokens / 1_000_000.0) * in_rate + (output_tokens / 1_000_000.0) * out_rate


def _extract_usage_tokens(interaction: Any) -> tuple[int, int, int]:
    usage = getattr(interaction, "usage", None)
    if usage is None:
        return 0, 0, 0
    in_tok = int(
        getattr(usage, "total_input_tokens", 0)
        or getattr(usage, "input_tokens", 0)
        or getattr(usage, "prompt_tokens", 0)
        or 0
    )
    total_tok = int(getattr(usage, "total_tokens", 0) or 0)
    out_tok = int(
        getattr(usage, "total_output_tokens", 0)
        or getattr(usage, "output_tokens", 0)
        or getattr(usage, "completion_tokens", 0)
        or 0
    )
    thought_tok = int(getattr(usage, "total_thought_tokens", 0) or 0)
    billed_out = out_tok + thought_tok
    if total_tok > in_tok + billed_out:
        billed_out = total_tok - in_tok
    elif total_tok == 0:
        total_tok = in_tok + billed_out
    return in_tok, billed_out, total_tok


def _clean_json_text(raw: str) -> str:
    txt = (raw or "").strip()
    if txt.startswith("```"):
        lines = txt.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        txt = "\n".join(lines).strip()
    return txt


FALLBACK_CASCADE: tuple[str, ...] = (
    "gemini-4-hydrogen",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
)


class GeminiClient:
    """Resilient client around `google-genai` Interactions API (v1) and Decisions API (v1beta)."""

    def __init__(self, api_key: Optional[str] = None, ledger: Optional[UsageLedger] = None) -> None:
        key = api_key or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if not key:
            raise EnvironmentError(
                "Missing GEMINI_API_KEY. Set GEMINI_API_KEY in your environment or .env file before running VERITAS."
            )
        self._api_key = key
        # Disable SDK's opaque internal 429 retry loops so we handle tier fallback & rate-limits smartly
        self.client = genai.Client(
            api_key=key,
            http_options={"api_version": "v1beta", "retry_options": {"attempts": 1}},
        )
        self.beta_client = self.client
        self.ledger = ledger or UsageLedger()
        self._unavailable_models: set[str] = set()
        self._model_lock = threading.Lock()
        self._cooldown_until: float = 0.0

    def _wait_for_rate_limit_gate(self) -> None:
        while True:
            with self._model_lock:
                rem = self._cooldown_until - time.monotonic()
            if rem <= 0:
                return
            time.sleep(min(rem, 5.0))

    def _register_transient_429(self, wait_seconds: float, err_str: str = "") -> None:
        m = re.search(r"retry\s+in\s+(\d+(?:\.\d+)?)s", err_str, re.IGNORECASE)
        if m:
            wait_seconds = max(wait_seconds, float(m.group(1)) + 5.0)
        with self._model_lock:
            target = time.monotonic() + wait_seconds
            if target > self._cooldown_until:
                self._cooldown_until = target

    def _is_permanently_unavailable_error(self, err_str: str) -> bool:
        s = err_str.lower()
        return any(
            k in s
            for k in (
                "limit: 0",
                "requests per day",
                "per day",
                "not available on the free tier",
                "no longer available",
                "not found",
                "404",
                "permission_denied",
                "403",
            )
        )

    def _mark_unavailable(self, model_name: str) -> None:
        with self._model_lock:
            self._unavailable_models.add(model_name)

    def _is_marked_unavailable(self, model_name: str) -> bool:
        with self._model_lock:
            return model_name in self._unavailable_models

    @staticmethod
    def build_multimodal_content(
        prompt_text: str,
        rendered_pages: Optional[list[tuple[str, int, bytes]]] = None,
    ) -> list[dict[str, Any]]:
        """Assemble Interactions API content blocks combining text and rendered PDF figure/table pages."""
        blocks: list[dict[str, Any]] = []
        if rendered_pages:
            for rel_path, page_num, png_bytes in rendered_pages:
                blocks.append(
                    {
                        "type": "text",
                        "text": f"\n[Visual Page Render: `{rel_path}` page {page_num}]\n",
                    }
                )
                blocks.append(
                    {
                        "type": "image",
                        "data": base64.b64encode(png_bytes).decode("ascii"),
                        "mime_type": "image/png",
                    }
                )
        blocks.append({"type": "text", "text": prompt_text})
        return blocks

    def generate_structured(
        self,
        *,
        phase: str,
        paper_id: str,
        model: str,
        system_instruction: str,
        content_blocks: list[dict[str, Any]] | str,
        schema_cls: Type[T],
        thinking_level: str = "medium",
        fallback_model: str = "gemini-4-hydrogen",
        max_retries: int = 5,
    ) -> T:
        """Call `client.interactions.create` with strict Pydantic JSON Schema validation & automatic fallback."""
        candidates = [model, fallback_model, *FALLBACK_CASCADE]
        models_to_try = [m for m in dict.fromkeys(candidates) if m and not self._is_marked_unavailable(m)]
        if not models_to_try:
            models_to_try = list(FALLBACK_CASCADE)

        last_err: Optional[Exception] = None
        for active_model in models_to_try:
            for attempt in range(1, max_retries + 1):
                self._wait_for_rate_limit_gate()
                t0 = time.perf_counter()
                try:
                    interaction = self.client.interactions.create(
                        model=active_model,
                        store=False,
                        system_instruction=system_instruction,
                        input=content_blocks,
                        generation_config={"thinking_level": thinking_level},
                        response_format={
                            "type": "text",
                            "mime_type": "application/json",
                            "schema": schema_cls.model_json_schema(),
                        },
                        timeout=120.0,
                    )
                    dt = time.perf_counter() - t0
                    in_tok, out_tok, tot_tok = _extract_usage_tokens(interaction)
                    self.ledger.add(
                        APICallRecord(
                            phase=phase,
                            paper_id=paper_id,
                            model=active_model,
                            input_tokens=in_tok,
                            output_tokens=out_tok,
                            total_tokens=tot_tok,
                            cost_usd=_estimate_cost(active_model, in_tok, out_tok),
                            latency_sec=dt,
                        )
                    )
                    raw_out = _clean_json_text(interaction.output_text or "")
                    return schema_cls.model_validate_json(raw_out)
                except Exception as exc:
                    last_err = exc
                    err_str = str(exc)
                    if self._is_permanently_unavailable_error(err_str):
                        self._mark_unavailable(active_model)
                        break
                    if attempt < max_retries:
                        if "429" in err_str or "rate" in err_str.lower():
                            wait_s = min(70.0, 22.0 * attempt)
                            self._register_transient_429(wait_s, err_str)
                        else:
                            time.sleep(min(10.0, 2.5 * attempt))

        raise RuntimeError(f"[{phase} | {paper_id}] Failed structured generation: {last_err}") from last_err

    def run_tool_loop(
        self,
        *,
        phase: str,
        paper_id: str,
        model: str,
        system_instruction: str,
        initial_prompt: str,
        tools: list[dict[str, Any]],
        tool_dispatcher: Callable[[str, dict[str, Any]], str],
        max_turns: int = 4,
        thinking_level: str = "medium",
        fallback_model: str = "gemini-4-hydrogen",
    ) -> str:
        """Stateless Interactions API function-calling loop (`store=False` preserving exact `steps` signatures)."""
        candidates = [m for m in dict.fromkeys([model, fallback_model, *FALLBACK_CASCADE]) if m and not self._is_marked_unavailable(m)]
        if not candidates:
            candidates = list(FALLBACK_CASCADE)
        cand_idx = 0
        active_model = candidates[cand_idx]
        history: list[dict[str, Any]] = [
            {
                "type": "user_input",
                "content": [{"type": "text", "text": initial_prompt}],
            }
        ]

        final_summary = ""
        for _turn in range(max_turns):
            t0 = time.perf_counter()
            interaction = None
            while True:
                for attempt in range(1, 6):
                    self._wait_for_rate_limit_gate()
                    try:
                        interaction = self.client.interactions.create(
                            model=active_model,
                            store=False,
                            system_instruction=system_instruction,
                            input=history,
                            tools=tools,
                            generation_config={"thinking_level": thinking_level},
                            timeout=120.0,
                        )
                        break
                    except Exception as exc:
                        err_str = str(exc)
                        if self._is_permanently_unavailable_error(err_str):
                            self._mark_unavailable(active_model)
                            break
                        if attempt < 5:
                            if "429" in err_str or "rate" in err_str.lower():
                                self._register_transient_429(min(70.0, 22.0 * attempt), err_str)
                            else:
                                time.sleep(3.0 * attempt)
                        else:
                            raise
                if interaction is not None:
                    break
                # Advance to next available fallback model in cascade
                cand_idx += 1
                while cand_idx < len(candidates) and self._is_marked_unavailable(candidates[cand_idx]):
                    cand_idx += 1
                if cand_idx >= len(candidates):
                    raise RuntimeError(f"All models in fallback cascade exhausted during {phase} ({paper_id}).")
                active_model = candidates[cand_idx]

            dt = time.perf_counter() - t0
            in_tok, out_tok, tot_tok = _extract_usage_tokens(interaction)
            self.ledger.add(
                APICallRecord(
                    phase=phase,
                    paper_id=paper_id,
                    model=active_model,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    total_tokens=tot_tok,
                    cost_usd=_estimate_cost(active_model, in_tok, out_tok),
                    latency_sec=dt,
                )
            )

            # Append all model steps unchanged (including thought + signature + function_call)
            fn_calls = []
            for step in interaction.steps or []:
                history.append(step.model_dump(exclude_none=True))
                if getattr(step, "type", None) == "function_call":
                    fn_calls.append(step)

            if not fn_calls:
                final_summary = interaction.output_text or ""
                break

            for fc in fn_calls:
                args = dict(fc.arguments or {})
                tool_out = tool_dispatcher(fc.name, args)
                history.append(
                    {
                        "type": "function_result",
                        "name": fc.name,
                        "call_id": fc.id,
                        "result": [{"type": "text", "text": tool_out}],
                    }
                )
        else:
            # Final wrap-up turn without tools if max_turns reached
            t0 = time.perf_counter()
            history.append(
                {
                    "type": "user_input",
                    "content": [
                        {
                            "type": "text",
                            "text": "Summarize all quantitative verification findings, exact numbers compared, and any discrepancies or unrunnable analyses.",
                        }
                    ],
                }
            )
            interaction = self.client.interactions.create(
                model=active_model,
                store=False,
                system_instruction=system_instruction,
                input=history,
                generation_config={"thinking_level": "low"},
            )
            dt = time.perf_counter() - t0
            in_tok, out_tok, tot_tok = _extract_usage_tokens(interaction)
            self.ledger.add(
                APICallRecord(
                    phase=f"{phase}_wrapup",
                    paper_id=paper_id,
                    model=active_model,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    total_tokens=tot_tok,
                    cost_usd=_estimate_cost(active_model, in_tok, out_tok),
                    latency_sec=dt,
                )
            )
            final_summary = interaction.output_text or ""

        return final_summary

    def calibrate_recommendation_confidence(
        self,
        *,
        paper_id: str,
        evidence_digest: str,
    ) -> Optional[tuple[str, float]]:
        """Optional zero-output-token calibration pass via `gemini-decision-1` (`v1beta`)."""
        t0 = time.perf_counter()
        try:
            res = self.beta_client.decisions.create(
                model="gemini-decision-1",
                input=evidence_digest[:40_000],
                questions={
                    "editorial_recommendation": {
                        "type": "choice",
                        "instructions": (
                            "Given the verified scientific audit digest below, select the most appropriate "
                            "peer-review editorial recommendation."
                        ),
                        "criteria": {
                            "Accept": "All main claims are supported by independent reproducible evidence with no material errors.",
                            "Minor revision": "Core claims are supported by data, with minor reporting gaps, errata notes, or peripheral unassessable sub-analyses.",
                            "Major revision": "Substantial reporting gaps, statistical methodology issues (e.g. non-independent samples), missing primary data/code for key claims, or partial contradictions.",
                            "Reject": "Core claims are directly contradicted by supplied data/code, fabricated, or fatally flawed.",
                        },
                    }
                },
            )
            dt = time.perf_counter() - t0
            ans = res.answers["editorial_recommendation"]
            in_tok = max(1, len(evidence_digest[:40_000]) // 4)
            self.ledger.add(
                APICallRecord(
                    phase="decisions_calibration",
                    paper_id=paper_id,
                    model="gemini-decision-1",
                    input_tokens=in_tok,
                    output_tokens=0,
                    total_tokens=in_tok,
                    cost_usd=_estimate_cost("gemini-decision-1", in_tok, 0),
                    latency_sec=dt,
                )
            )
            return str(ans.choice), round(float(ans.confidence), 3)
        except Exception:
            return None
