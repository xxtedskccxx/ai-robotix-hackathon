"""Network-airgapped, timeout-protected Python/R reproduction sandbox."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path


SANDBOX_PREAMBLE = '''# Auto-injected VERITAS Sandbox Preamble (enforces Rule 6.b offline airgap & fast lazy loaders)
import os, sys, math, json, re, socket, warnings
from pathlib import Path
warnings.filterwarnings("ignore")

import numpy as np
import pandas as pd
from scipy import stats

PAPER_DIR = Path(r"""__PAPER_DIR__""")

def load_rda(rel_path: str) -> dict:
    """Load an .rda / .RData / .rds file from PAPER_DIR into Python dict/DataFrames."""
    import rdata
    parsed = rdata.parser.parse_file(PAPER_DIR / rel_path)
    return rdata.conversion.convert(parsed)

def read_excel_fast(rel_path: str, sheet_name=0, header=0) -> pd.DataFrame:
    """Fast Rust-backed Excel reader supporting both .xlsx and legacy .xls."""
    return pd.read_excel(PAPER_DIR / rel_path, sheet_name=sheet_name, header=header, engine="calamine")

class _LazyStatsmodels:
    def __getattr__(self, item):
        import statsmodels.api as _sm
        return getattr(_sm, item)

sm = _LazyStatsmodels()

# Block all outbound network connections inside sandbox AFTER local imports (Rule 6.b compliance)
_orig_connect = socket.socket.connect
def _blocked_network(self, address):
    host = address[0] if isinstance(address, tuple) and address else ""
    if host not in {"127.0.0.1", "::1", "localhost"}:
        raise RuntimeError("External network access is disabled inside VERITAS verification sandbox (Rule 6.b).")
    return _orig_connect(self, address)

def _blocked_create_connection(address, *args, **kwargs):
    host = address[0] if isinstance(address, tuple) and address else ""
    if host not in {"127.0.0.1", "::1", "localhost"}:
        raise RuntimeError("External network access is disabled inside VERITAS verification sandbox (Rule 6.b).")
    raise RuntimeError("External network access is disabled inside VERITAS verification sandbox (Rule 6.b).")

socket.socket.connect = _blocked_network
socket.create_connection = _blocked_create_connection
'''


@dataclass
class SandboxExecutionResult:
    step_id: int
    description: str
    code_or_command: str
    exit_code: int
    stdout: str
    stderr: str
    duration_sec: float
    timed_out: bool = False

    def to_tool_response_text(self, max_chars: int = 8000) -> str:
        status = "TIMEOUT" if self.timed_out else ("SUCCESS" if self.exit_code == 0 else f"ERROR (exit={self.exit_code})")
        out = self.stdout.strip()
        err = self.stderr.strip()
        if len(out) > max_chars:
            out = out[: max_chars // 2] + "\n...[truncated]...\n" + out[-max_chars // 2 :]
        if len(err) > 3000:
            err = err[-3000:]
        parts = [f"[Sandbox Check #{self.step_id} | {status} | {self.duration_sec:.2f}s] {self.description}"]
        if out:
            parts.append(f"STDOUT:\n{out}")
        if err:
            parts.append(f"STDERR:\n{err}")
        if not out and not err:
            parts.append("(No output printed — remember to use `print(...)` to display computed values!)")
        return "\n".join(parts)


class ReproductionSandbox:
    """Executes verification scripts and author-supplied code safely with full audit logging."""

    def __init__(self, paper_dir: Path, timeout_sec: int = 25) -> None:
        self.paper_dir = paper_dir.resolve()
        self.timeout_sec = timeout_sec
        self.history: list[SandboxExecutionResult] = []
        self._step_counter = 0

    def run_python(self, code: str, description: str = "Statistical verification check") -> SandboxExecutionResult:
        """Run a Python verification snippet against `PAPER_DIR` in an isolated temporary working dir."""
        self._step_counter += 1
        step_id = self._step_counter
        t0 = time.perf_counter()

        with tempfile.TemporaryDirectory(prefix="veritas_sbx_") as tmp_dir:
            script_path = Path(tmp_dir) / f"check_{step_id}.py"
            preamble = SANDBOX_PREAMBLE.replace("__PAPER_DIR__", str(self.paper_dir))
            full_script = f"{preamble}\n# --- Agent Verification Script ---\n{code}\n"
            script_path.write_text(full_script, encoding="utf-8")

            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHONUTF8"] = "1"
            # Strip any API keys from child sandbox environment for defense-in-depth (Rule 9.d)
            for secret_key in list(env.keys()):
                if any(tok in secret_key.upper() for tok in ("API_KEY", "SECRET", "TOKEN", "PASSWORD")):
                    env.pop(secret_key, None)

            try:
                proc = subprocess.run(
                    [sys.executable, str(script_path)],
                    cwd=tmp_dir,
                    env=env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self.timeout_sec,
                )
                res = SandboxExecutionResult(
                    step_id=step_id,
                    description=description,
                    code_or_command=code,
                    exit_code=proc.returncode,
                    stdout=proc.stdout,
                    stderr=proc.stderr,
                    duration_sec=time.perf_counter() - t0,
                )
            except subprocess.TimeoutExpired as te:
                res = SandboxExecutionResult(
                    step_id=step_id,
                    description=description,
                    code_or_command=code,
                    exit_code=-1,
                    stdout=(te.stdout or "") if isinstance(te.stdout, str) else "",
                    stderr=f"Execution timed out after {self.timeout_sec}s.",
                    duration_sec=time.perf_counter() - t0,
                    timed_out=True,
                )

        self.history.append(res)
        return res

    def run_author_script(self, rel_script_path: str, args: list[str] | None = None) -> SandboxExecutionResult:
        """Copy the paper directory (lightweight symlinks/copies) into a temp sandbox and run an author script."""
        self._step_counter += 1
        step_id = self._step_counter
        args = args or []
        target = (self.paper_dir / rel_script_path).resolve()
        t0 = time.perf_counter()

        if not str(target).startswith(str(self.paper_dir)) or not target.is_file():
            res = SandboxExecutionResult(
                step_id=step_id,
                description=f"Run author script {rel_script_path}",
                code_or_command=rel_script_path,
                exit_code=2,
                stdout="",
                stderr=f"Author script `{rel_script_path}` does not exist inside paper folder.",
                duration_sec=0.0,
            )
            self.history.append(res)
            return res

        ext = target.suffix.lower()
        if ext == ".py":
            runner = [sys.executable, rel_script_path, *args]
        elif ext == ".r":
            rscript_bin = shutil.which("Rscript")
            if not rscript_bin:
                res = SandboxExecutionResult(
                    step_id=step_id,
                    description=f"Run author R script {rel_script_path}",
                    code_or_command=f"Rscript {rel_script_path}",
                    exit_code=127,
                    stdout="",
                    stderr="Rscript binary is not installed in the host environment; audit R logic statically and port calculations to Python.",
                    duration_sec=0.0,
                )
                self.history.append(res)
                return res
            runner = [rscript_bin, "--vanilla", rel_script_path, *args]
        else:
            res = SandboxExecutionResult(
                step_id=step_id,
                description=f"Run author file {rel_script_path}",
                code_or_command=rel_script_path,
                exit_code=126,
                stdout="",
                stderr=f"Direct execution not supported for extension `{ext}`; inspect and reproduce via `run_python`.",
                duration_sec=0.0,
            )
            self.history.append(res)
            return res

        with tempfile.TemporaryDirectory(prefix="veritas_author_") as tmp_dir:
            work_copy = Path(tmp_dir) / "paper_work"
            # Copy files < 50 MB so author scripts using relative paths (`data/...`) work without touching original data
            shutil.copytree(
                self.paper_dir,
                work_copy,
                ignore=lambda src, names: [
                    n for n in names if (Path(src) / n).is_file() and (Path(src) / n).stat().st_size > 50_000_000
                ],
            )
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            for secret_key in list(env.keys()):
                if any(tok in secret_key.upper() for tok in ("API_KEY", "SECRET", "TOKEN", "PASSWORD")):
                    env.pop(secret_key, None)

            try:
                proc = subprocess.run(
                    runner,
                    cwd=str(work_copy),
                    env=env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self.timeout_sec,
                )
                res = SandboxExecutionResult(
                    step_id=step_id,
                    description=f"Execute author script `{rel_script_path}`",
                    code_or_command=" ".join(runner),
                    exit_code=proc.returncode,
                    stdout=proc.stdout,
                    stderr=proc.stderr,
                    duration_sec=time.perf_counter() - t0,
                )
            except subprocess.TimeoutExpired:
                res = SandboxExecutionResult(
                    step_id=step_id,
                    description=f"Execute author script `{rel_script_path}`",
                    code_or_command=" ".join(runner),
                    exit_code=-1,
                    stdout="",
                    stderr=f"Author script timed out after {self.timeout_sec}s.",
                    duration_sec=time.perf_counter() - t0,
                    timed_out=True,
                )

        self.history.append(res)
        return res

    def format_audit_log(self) -> str:
        if not self.history:
            return "(No sandbox scripts executed.)"
        blocks = []
        for item in self.history:
            blocks.append(item.to_tool_response_text(max_chars=5000))
        return "\n\n".join(blocks)
