"""VeriFlow-PLE WebSocket harness entrypoint (`docs/protocol.md` v1).

Pairs `taskbridge.Session` + `taskbridge.MCPClient` with:
  1. Domain-priority MCP discovery (`openproject_mcp`, `wiki_js_mcp`, `mysql`, `nextcloud_mcp`,
     `mail`, `calendar_v2`, `freecad_mcp`) + `search_mcp_tools`/`call_mcp_tool` cap routing.
  2. In-memory Stage-0 `(size, mtime_ns)` baseline snapshot + One-Shot Workspace Index
     so unchanged reference inputs never trigger false defects.
  3. Runtime `claude-opus-5-5` / `gemini-4-*` / `openai-compatible/` parameter sanitization
     and 2-breakpoint ephemeral prompt caching.
  4. Built-in `verify_claims` (AST re-derivation, DCR >= 0.95 narrow-margin warnings, `MASKED-FAIL`)
     and `verify_deliverables` (register atomicity, `.docx` body check, `.xlsx`/`.zip`/`.ifc`
     all-pairs 3D clash & dual-path `/filesystem/filesystem/` mirroring).
  5. Planner -> Worker -> Cold-Read Verifier loop where empty verifier timeouts never count
     as `PASS` and post-fix mutations always trigger a fresh verification pass before `done`.
"""

from __future__ import annotations

import ast
import asyncio
import base64
import contextlib
import csv
import hashlib
import io
import json
import math
import operator
import os
import posixpath
import re
import shlex
import time
from typing import Any
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

try:
    import openai
except ImportError:  # Allows offline protocol testing with an injected client or local OSS proxy
    openai = None  # type: ignore[assignment]

import taskbridge
from harness.engineering import (
    ClauseSpec,
    TrayAABB,
    audit_supersession_conflicts,
    audit_unit_consistency,
    check_mep_tray_clashes,
    scan_cross_document_traps,
)
from harness.physics import (
    convert_unit,
    verify_dimensional_consistency,
    verify_physical_admissibility,
)
from harness.solvers import (
    CivilEarthworkSolver,
    ElectricalFeederSolver,
    MechanicalHydraulicSolver,
    StructuralBeamSolver,
    calculate_asce7_wind_pressure,
    calculate_terzaghi_consolidation,
)

MODEL_API = os.environ.get("MODEL_API", "")
MODEL = (
    os.environ.get("MODEL_NAME")
    or (MODEL_API.split("/", 1)[1] if "/" in MODEL_API else MODEL_API)
    or "claude-opus-5-5"
)
MAX_EFFORT_MODELS = ("claude", "glm", "gpt-6", "deepseek-v4")
EFFORT = os.environ.get("REASONING_EFFORT") or (
    "omit"
    if MODEL_API.lower().startswith("openai-compatible/")
    else ("max" if any(m in MODEL.lower() for m in MAX_EFFORT_MODELS) else "high")
)
MAX_OUTPUT_TOKENS = int(os.environ.get("MAX_OUTPUT_TOKENS", "32000"))
CACHE_MARK = "claude" in MODEL.lower()
WRAP_UP_SEC = 240
PLAN_SHARE = 0.08
CHECK_SHARE = 0.18
MIN_STEP_SEC = 120
MAX_FIX_ROUNDS = 2
MAX_NUDGES = 3
RESULT_CHARS = 20_000
_GEMINI_4_RE = re.compile(r"gemini-(?:[4-9]|[1-9][0-9])")
COMPACT_AT_TOKENS = int(
    os.environ.get("COMPACT_AT_TOKENS")
    or ("450000" if (_GEMINI_4_RE.search(MODEL.lower()) or _GEMINI_4_RE.search(MODEL_API.lower())) else "150000")
)
KEEP_RECENT_TOOL_OUTPUTS = 12
CUT_KEEP = 1_200
MAX_IMAGE_BYTES = 5 << 20
RETRY_WAITS = (5, 15, 30, 60, 120, 180)
MIN_CALL_INTERVAL_SEC = max(0.0, float(os.environ.get("PLE_MIN_CALL_INTERVAL_SEC", "0")))
MCP_DIRECT_LIMIT = 80
MCP_SEARCH_CAP = 50
CLAIM_MARGIN_WARN_RATIO = 0.95
WORKSPACE_INDEX_MAX_FILES = 120
WORKSPACE_INDEX_MAX_CHARS = 6_000
WORKSPACE_XLSX_INSPECT_LIMIT = 15
_CALL_FIELDS = {"index", "id", "type", "function"}
_FUNCTION_FIELDS = {"name", "arguments"}
_DELTA_FIELDS = {
    "role",
    "content",
    "tool_calls",
    "function_call",
    "refusal",
    "audio",
    "annotations",
    "reasoning_content",
    "reasoning",
}
_MCP_PRIORITY_ORDER = {
    "openproject_mcp": 0,
    "openproject": 0,
    "wiki_js_mcp": 1,
    "wiki": 1,
    "mysql": 2,
    "nextcloud_mcp": 3,
    "mail": 4,
    "calendar_v2": 5,
    "freecad_mcp": 6,
    "pdfs": 20,
    "word_v2": 21,
    "excel_v2": 22,
    "powerpoint_v2": 23,
    "filesystem": 30,
    "code_execution": 31,
    "stirrup_code_execution": 32,
}
CONTEXT_FULL = re.compile(
    r"context.?(length|window)|prompt is too long|maximum prompt length|exceed[^.]{0,40}(token|context)",
    re.I,
)

PLANNER_SYSTEM = (
    "You are the Lead Engineering Planner inside an offline Linux container (workdir {workdir}). "
    "Inspect all project drawings, schedules, addenda, RFIs, schematics, and connected MCP tools "
    "(prefer authenticated `mcp__*`/`mcp_call` over raw localhost `curl`), without creating or modifying files. "
    "Use `read_file` directly on `.png`/`.jpg`/`.webp` images to inspect diagrams visually. "
    "Output an authoritative execution plan listing: "
    "(1) every required deliverable path, file format, and any required MCP portal/database updates, "
    "(2) governing document revisions (`AHJ_Letter > Addendum > RFI_Response > Field_Directive > IFC > Bid > Permit > Preliminary`) "
    "and primary unit system, "
    "(3) every hard safety, code, clearance, and boundary constraint (`G = 1`), plus the economic/performance objective (`O'`) to optimize, and "
    "(4) the deterministic Python scripts and verification checks to run before finishing."
)

WORKER_SYSTEM = (
    "You are the Responsible Physical Engineer working in {workdir}. "
    "Follow a two-stage design workflow: first satisfy every hard safety, code, and spatial clearance constraint (`G = 1`) "
    "using deterministic float64 Python scripts (never mental arithmetic); once feasible, optimize cost/weight/energy objective (`O'`) "
    "with Python (`scipy.optimize`, MILP, or parametric search) while preserving safety margin (`DCR <= 0.98`) against rounding drift. "
    "Reconcile governing RFIs/Addenda before computing, use `read_file` on schematics/images (and render PDF/DXF drawing sheets to PNG "
    "when visual inspection helps), persist all required MCP app mutations, write atomic constraint registers "
    "(one governing doc+clause per row, <= 8 numbers/row, explicit numeric `value`, <= 150 rows), "
    "log key numeric claims with `verify_claims`, write every deliverable to its exact required path/format, "
    "test-run executable `.py` deliverables, and run `verify_deliverables` before finishing. "
    "Never ask the user for missing files or clarification; all task requirements are in the prompt and container filesystem—complete all deliverables autonomously."
)

VERIFIER_SYSTEM = (
    "You are an independent Cold-Read Peer Reviewer in {workdir}. Do NOT create or modify any file. "
    "Start from the handed-over deliverable paths, reopen every written file from disk, and recompute hard code/safety ratios "
    "and objective feasibility independently in Python (checking governing revision selection, unit conversions, "
    "DCR >= 0.95 razor-edge sensitivity, 3D BIM/CAD clearances, atomic constraint registers, and required MCP state). "
    "Run `verify_claims` on claim ledgers and `verify_deliverables` on output files, and confirm every required deliverable path "
    "exists and is non-empty. Reply with the single word PASS only if every hard gate holds; otherwise return a numbered defect list."
)

SUMMARY_PROMPT = (
    "The conversation is approaching the context compaction threshold, so older turns will be condensed. "
    "Write a dense technical checkpoint preserving: (1) all required deliverable paths/formats and MCP state targets, "
    "(2) governing document revisions, authoritative design parameters, and units, (3) every file created or modified so far "
    "and its current state, (4) verified numerical results and safety margins, and (5) remaining work and checks."
)

_CLAIM_KNOWN_UNITS = frozenset({
    "1", "", "dimensionless", "unitless", "ratio", "rad", "deg", "%",
    "m", "meter", "meters", "cm", "mm", "in", "inch", "inches", "ft", "foot", "feet", "yd",
    "m2", "cm2", "mm2", "in2", "ft2", "kcmil",
    "m3", "l", "liter", "in3", "ft3", "gal",
    "kg", "g", "lb", "lbm", "slug",
    "s", "sec", "min", "hr", "hour", "yr",
    "n", "kn", "lbf", "kip", "kips",
    "pa", "kpa", "mpa", "gpa", "psi", "ksi", "psf", "ksf", "bar",
    "j", "kj", "kwh", "mwh", "btu", "n*m", "kn*m", "lbf*ft", "lbf*in", "kip*ft", "kip*in",
    "w", "kw", "hp", "btu/hr", "kva", "mva",
    "a", "ma", "ka", "v", "kv", "mv", "ohm", "mohm", "hz",
    "m3/s", "l/s", "gpm", "cfs", "pa*s", "poise", "cp",
    "m/s", "ft/s", "fps", "c", "degc", "k", "k*m/w", "usd",
})
_CLAIM_BIN_OPS: dict[type[ast.operator], Any] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_CLAIM_UNARY_OPS: dict[type[ast.unaryop], Any] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}
_CLAIM_FUNCS: dict[str, Any] = {
    "abs": abs, "min": min, "max": max, "round": round, "sum": sum, "pow": pow,
    "sqrt": math.sqrt, "log": math.log, "log10": math.log10, "exp": math.exp,
    "sin": math.sin, "cos": math.cos, "tan": math.tan, "ceil": math.ceil, "floor": math.floor,
    "hypot": math.hypot,
}


def _eval_claim_ast(node: ast.AST, env: dict[str, float]) -> tuple[float, bool]:
    if isinstance(node, ast.Expression):
        return _eval_claim_ast(node.body, env)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise ValueError(f"unsupported constant {node.value!r}")
        return float(node.value), False
    if isinstance(node, ast.Name):
        if node.id in env:
            return float(env[node.id]), True
        if node.id == "pi":
            return math.pi, False
        if node.id == "e":
            return math.e, False
        raise KeyError(f"undefined input {node.id!r}")
    if isinstance(node, ast.UnaryOp):
        fn = _CLAIM_UNARY_OPS.get(type(node.op))
        if fn is None:
            raise ValueError(f"unsupported unary op {type(node.op).__name__}")
        val, computed = _eval_claim_ast(node.operand, env)
        return float(fn(val)), computed
    if isinstance(node, ast.BinOp):
        fn = _CLAIM_BIN_OPS.get(type(node.op))
        if fn is None:
            raise ValueError(f"unsupported binary op {type(node.op).__name__}")
        lv, _ = _eval_claim_ast(node.left, env)
        rv, _ = _eval_claim_ast(node.right, env)
        return float(fn(lv, rv)), True
    if isinstance(node, ast.Call):
        if node.keywords:
            raise ValueError("keyword args disallowed in claim expr")
        if isinstance(node.func, ast.Name) and node.func.id in _CLAIM_FUNCS:
            fn = _CLAIM_FUNCS[node.func.id]
        elif (
            isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "math"
            and node.func.attr in _CLAIM_FUNCS
        ):
            fn = _CLAIM_FUNCS[node.func.attr]
        else:
            raise ValueError("disallowed function call in claim expr")
        args = [_eval_claim_ast(a, env)[0] for a in node.args]
        return float(fn(*args)), True
    raise ValueError(f"disallowed AST node {type(node).__name__}")


def _verify_claims_list(claims: list[dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(claims, list) or not claims:
        return {
            "claims": 0,
            "passed": 0,
            "failed": 1,
            "warnings_count": 0,
            "detail": [{"id": None, "errors": ["empty claim ledger"]}],
            "warnings": [],
        }
    seen_ids: set[str] = set()
    failures: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    for idx, c in enumerate(claims):
        cid = str(c.get("id") or c.get("claim_id") or f"claim-{idx + 1}")
        errs: list[str] = []
        claim_warns: list[str] = []
        if cid in seen_ids:
            errs.append(f"duplicate claim id {cid!r}")
        seen_ids.add(cid)
        unit = str(c.get("unit") or "").strip().lower().replace(" ", "")
        if unit and unit not in _CLAIM_KNOWN_UNITS:
            errs.append(f"unrecognized unit {c.get('unit')!r}")
        raw_val = c.get("value")
        val: float | None = None
        if raw_val is None or isinstance(raw_val, bool):
            errs.append("missing numeric value")
        else:
            try:
                val = float(raw_val)
                if not math.isfinite(val):
                    errs.append("non-finite value")
                    val = None
            except (TypeError, ValueError):
                errs.append(f"non-numeric value {raw_val!r}")
        sense = str(c.get("sense") or "max").strip().lower()
        lo = c.get("min") if "min" in c else c.get("min_value")
        hi = c.get("max") if "max" in c else c.get("max_value")
        if "limit" in c and c.get("limit") is not None:
            if sense == "min" and lo is None:
                lo = c["limit"]
            elif sense != "min" and hi is None:
                hi = c["limit"]
        naive_raw = c.get("naive_value")
        naive_val: float | None = None
        if naive_raw is not None and not isinstance(naive_raw, bool):
            with contextlib.suppress(TypeError, ValueError):
                nv = float(naive_raw)
                if math.isfinite(nv):
                    naive_val = nv
        warn_ratio = float(c.get("margin_warn_ratio", CLAIM_MARGIN_WARN_RATIO))
        if val is not None:
            if lo is not None:
                lo_f = float(lo)
                if val < lo_f:
                    errs.append(f"value {val:.6g} below min {lo_f:.6g}")
                elif lo_f > 0:
                    dcr_lo = lo_f / val
                    if dcr_lo >= warn_ratio:
                        claim_warns.append(
                            f"narrow lower margin (DCR={dcr_lo:.4f}, value={val:.6g} vs min={lo_f:.6g})"
                        )
                if naive_val is not None and naive_val >= lo_f > val:
                    errs.append(
                        f"MASKED-FAIL: naive_value {naive_val:.6g} >= min {lo_f:.6g} but derived value {val:.6g} violates lower bound"
                    )
            if hi is not None:
                hi_f = float(hi)
                if val > hi_f:
                    errs.append(f"value {val:.6g} above max {hi_f:.6g}")
                elif hi_f > 0 and val >= 0:
                    dcr_hi = val / hi_f
                    if dcr_hi >= warn_ratio:
                        claim_warns.append(
                            f"narrow upper margin (DCR={dcr_hi:.4f}, value={val:.6g} vs limit={hi_f:.6g})"
                        )
                if naive_val is not None and naive_val <= hi_f < val:
                    errs.append(
                        f"MASKED-FAIL: naive_value {naive_val:.6g} <= limit {hi_f:.6g} but derived value {val:.6g} exceeds limit"
                    )
        expr = str(c.get("expr") or "").strip()
        inputs = {str(k): float(v) for k, v in (c.get("inputs") or {}).items()}
        is_const = bool(c.get("is_input_constant", False))
        if not expr:
            errs.append("missing expr for re-derivation")
        else:
            try:
                tree = ast.parse(expr, mode="eval")
                rederived, has_comp = _eval_claim_ast(tree, inputs)
                if not math.isfinite(rederived):
                    errs.append("re-derived value is non-finite")
                elif not has_comp and not is_const:
                    errs.append("non-derived literal echo (provide inputs/expr or set is_input_constant=true)")
                elif val is not None:
                    tol = c.get("tolerance")
                    tol_f = float(tol) if tol is not None else max(1e-9, abs(val) * 1e-6)
                    if abs(rederived - val) > tol_f:
                        errs.append(f"re-derived {rederived:.6g} != claimed {val:.6g} (tol {tol_f:.3g})")
            except Exception as exc:  # noqa: BLE001
                errs.append(f"expr error: {exc}")
        if not (c.get("clauses") or []):
            errs.append("no code clause cited")
        if not (c.get("evidence") or []):
            errs.append("no evidence handle")
        if errs:
            failures.append({"id": cid, "errors": errs})
        elif claim_warns:
            warnings.append({"id": cid, "warnings": claim_warns})
    return {
        "claims": len(claims),
        "passed": len(claims) - len(failures),
        "failed": len(failures),
        "warnings_count": len(warnings),
        "detail": failures[:12],
        "warnings": warnings[:12],
    }


_EXCEL_ERROR_TOKENS = ("#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!", "#NULL!")
_ABORTED_REPLY_EXACT = frozenset({"", "[tool call]", "..."})
_PLACEHOLDER_RE = re.compile(r"\b(?:TODO|TBD|FIXME|XXX|PLACEHOLDER)\b|\?\?\?", re.IGNORECASE)
_REG_NUM_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")
_SUPERSEDED_RE = re.compile(
    r"\b(?:supersed(?:ed|es|ing)|obsolete|replaced\s+by|void(?:ed)?)\b",
    re.IGNORECASE,
)


def _is_aborted_reply(text: str | None) -> bool:
    stripped = (text or "").strip()
    return stripped in _ABORTED_REPLY_EXACT or stripped.endswith("...")


def _has_unresolved_placeholder(text: str | None) -> bool:
    return bool(_PLACEHOLDER_RE.search(text or ""))


def _is_stub_python_ast(tree: ast.Module) -> bool:
    stmts = list(tree.body)
    if (
        stmts
        and isinstance(stmts[0], ast.Expr)
        and isinstance(stmts[0].value, ast.Constant)
        and isinstance(stmts[0].value.value, str)
    ):
        stmts = stmts[1:]
    return not stmts or all(
        isinstance(stmt, ast.Pass)
        or (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and stmt.value.value is Ellipsis)
        for stmt in stmts
    )


def _reject_nonfinite_json(tok: str) -> None:
    raise ValueError(f"non-finite JSON constant {tok!r}")


def _is_explicit_deliverable_path(path: str) -> bool:
    low = path.lower()
    base = posixpath.basename(low)
    return (
        "/output/" in low
        or "/submission/" in low
        or base in ("submission.zip", "solution.py", "model.ifc")
    )


def _audit_register_rows(label: str, rows: list[list[str]]) -> list[str]:
    defects: list[str] = []
    non_empty = [
        [str(c or "").strip() for c in r]
        for r in rows
        if any(str(c or "").strip() for c in r)
    ]
    if len(non_empty) < 2:
        defects.append(f"{label}: constraint register has fewer than 2 rows")
        return defects
    header = [c.lower().strip() for c in non_empty[0]]
    doc_idx = next((i for i, h in enumerate(header) if "doc" in h or "source" in h), None)
    clause_idx = next((i for i, h in enumerate(header) if "clause" in h or "sec" in h), None)
    val_idx = next((i for i, h in enumerate(header) if h in ("value", "limit", "threshold")), None)
    type_idx = next(
        (i for i, h in enumerate(header) if h in ("type", "hardness", "severity", "category", "kind")),
        None,
    )
    sweep_rows: list[int] = []
    superseded_rows: list[int] = []
    multi_doc_rows: list[int] = []
    empty_hard_val_rows: list[int] = []
    total_hard_rows = 0
    for r_idx, row in enumerate(non_empty[1:], start=2):
        row_text = " | ".join(row)
        if len(_REG_NUM_RE.findall(row_text)) > 8:
            sweep_rows.append(r_idx)
        doc_txt = row[doc_idx] if doc_idx is not None and doc_idx < len(row) else ""
        cl_txt = row[clause_idx] if clause_idx is not None and clause_idx < len(row) else ""
        if _SUPERSEDED_RE.search(f"{doc_txt} {cl_txt}"):
            superseded_rows.append(r_idx)
        doc_parts = [p.strip() for p in re.split(r"\s*;\s*|\s+/\s+", doc_txt) if p.strip()]
        clause_parts = [p.strip() for p in re.split(r"[,;]+", cl_txt) if p.strip()]
        if len(doc_parts) >= 2 or len(clause_parts) > 3:
            multi_doc_rows.append(r_idx)
        t_txt = row[type_idx].lower() if type_idx is not None and type_idx < len(row) else "hard"
        if "hard" in t_txt:
            total_hard_rows += 1
            if val_idx is not None:
                v_txt = row[val_idx] if val_idx < len(row) else ""
                if not v_txt:
                    empty_hard_val_rows.append(r_idx)
    if len(non_empty) - 1 > 150:
        defects.append(f"{label}: register has {len(non_empty) - 1} data rows (exceeds MAX_ROWS=150 cap)")
    if sweep_rows:
        defects.append(
            f"{label}: row(s) {sweep_rows[:5]} contain >8 numbers (MAX_NUMS=8 sweep rejection; split into atomic rows)"
        )
    if superseded_rows:
        defects.append(
            f"{label}: row(s) {superseded_rows[:5]} mention superseded/obsolete documents in document/clause cells"
        )
    if multi_doc_rows:
        defects.append(
            f"{label}: row(s) {multi_doc_rows[:5]} concatenate multiple documents or >3 clauses in one row"
        )
    if (
        len(empty_hard_val_rows) >= 5 and len(empty_hard_val_rows) / max(1, total_hard_rows) > 0.40
    ) or (total_hard_rows >= 2 and len(empty_hard_val_rows) == total_hard_rows):
        defects.append(
            f"{label}: {len(empty_hard_val_rows)}/{total_hard_rows} hard rows have empty `value` cells"
        )
    return defects


def _col_ref_to_idx(ref: str) -> int | None:
    letters = "".join(ch for ch in ref if ch.isalpha()).upper()
    if not letters:
        return None
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _extract_xlsx_shared_strings(xz: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in xz.namelist():
        return []
    try:
        root = ET.fromstring(xz.read("xl/sharedStrings.xml"))
    except ET.ParseError:
        return []
    out: list[str] = []
    for si in root:
        if si.tag.rsplit("}", 1)[-1] == "si":
            texts = [(t.text or "") for t in si.iter() if t.tag.rsplit("}", 1)[-1] == "t"]
            out.append("".join(texts))
    return out


def _extract_xlsx_sheet_rows(root: ET.Element, shared_strings: list[str]) -> list[list[str]]:
    rows: list[list[str]] = []
    for elem in root.iter():
        if elem.tag.rsplit("}", 1)[-1] != "row":
            continue
        row_vals: list[str] = []
        for c in elem:
            if c.tag.rsplit("}", 1)[-1] != "c":
                continue
            c_type = c.attrib.get("t", "")
            val_txt = ""
            for child in c:
                ctag = child.tag.rsplit("}", 1)[-1]
                if ctag == "v" and child.text is not None:
                    if c_type == "s":
                        try:
                            s_idx = int(child.text)
                            val_txt = shared_strings[s_idx] if 0 <= s_idx < len(shared_strings) else child.text
                        except ValueError:
                            val_txt = child.text
                    else:
                        val_txt = child.text
                elif ctag == "is":
                    val_txt = "".join((t.text or "") for t in child.iter() if t.tag.rsplit("}", 1)[-1] == "t")
            col_idx = _col_ref_to_idx(c.attrib.get("r", ""))
            if col_idx is not None:
                while len(row_vals) < col_idx:
                    row_vals.append("")
                if col_idx < len(row_vals):
                    row_vals[col_idx] = val_txt
                else:
                    row_vals.append(val_txt)
            else:
                row_vals.append(val_txt)
        rows.append(row_vals)
    return rows


def _audit_deliverable_bytes(label: str, data: bytes, depth: int = 0) -> list[str]:
    defects: list[str] = []
    if len(data) == 0:
        defects.append(f"{label}: empty 0-byte deliverable")
        return defects
    inner_name = label.rsplit("!", 1)[-1]
    dot = inner_name.rfind(".")
    ext = inner_name[dot:].lower() if dot >= 0 else ""
    if ext == ".zip":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                entries = [i for i in zf.infolist() if not i.is_dir()]
                if not entries:
                    defects.append(f"{label}: archive has zero files")
                    return defects
                bad = zf.testzip()
                if bad is not None:
                    defects.append(f"{label}: corrupt archive entry {bad}")
                    return defects
                if depth < 2:
                    total_read = 0
                    for info in entries[:128]:
                        if info.file_size > (16 << 20) or total_read + max(0, info.file_size) > (64 << 20):
                            continue
                        raw_inner = zf.read(info.filename)
                        total_read += len(raw_inner)
                        defects.extend(_audit_deliverable_bytes(f"{label}!{info.filename}", raw_inner, depth + 1))
        except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
            defects.append(f"{label}: corrupt ZIP archive ({type(exc).__name__})")
    elif ext in (".xlsx", ".xlsm"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as xz:
                names = set(xz.namelist())
                if "xl/workbook.xml" not in names:
                    defects.append(f"{label}: missing xl/workbook.xml")
                    return defects
                is_reg_book = "register" in inner_name.lower()
                reg_sheet_files: set[str] = set()
                rel_map: dict[str, str] = {}
                if "xl/_rels/workbook.xml.rels" in names:
                    with contextlib.suppress(ET.ParseError, KeyError):
                        rels_root = ET.fromstring(xz.read("xl/_rels/workbook.xml.rels"))
                        for rel in rels_root.iter():
                            if rel.tag.rsplit("}", 1)[-1] == "Relationship":
                                rid = rel.attrib.get("Id")
                                tgt = rel.attrib.get("Target") or ""
                                if rid and tgt:
                                    norm = tgt.lstrip("/")
                                    if not norm.startswith("xl/"):
                                        norm = f"xl/{norm}"
                                    rel_map[rid] = posixpath.normpath(norm)
                with contextlib.suppress(ET.ParseError, KeyError):
                    wb_root = ET.fromstring(xz.read("xl/workbook.xml"))
                    sheets = [e for e in wb_root.iter() if e.tag.rsplit("}", 1)[-1] == "sheet"]
                    for idx, sh in enumerate(sheets, start=1):
                        sh_name = (sh.attrib.get("name") or "").lower()
                        if "register" in sh_name or (is_reg_book and idx == 1):
                            rid = next((v for k, v in sh.attrib.items() if k == "id" or k.endswith("}id")), "")
                            reg_sheet_files.add(rel_map.get(rid) or f"xl/worksheets/sheet{idx}.xml")
                shared_strings = _extract_xlsx_shared_strings(xz) if reg_sheet_files else []
                for nm in sorted(names):
                    if not (nm.startswith("xl/worksheets/") and nm.endswith(".xml")):
                        continue
                    try:
                        root = ET.fromstring(xz.read(nm))
                    except ET.ParseError as exc:
                        defects.append(f"{label} ({nm}): malformed worksheet XML ({exc})")
                        return defects
                    for elem in root.iter():
                        tag_local = elem.tag.rsplit("}", 1)[-1]
                        if tag_local == "c" and elem.attrib.get("t") == "e":
                            defects.append(f"{label} ({nm}): Excel error cell (t='e')")
                            return defects
                        if tag_local == "v" and (elem.text or "").strip() in _EXCEL_ERROR_TOKENS:
                            defects.append(f"{label} ({nm}): formula error {(elem.text or '').strip()}")
                            return defects
                    if nm in reg_sheet_files:
                        sheet_rows = _extract_xlsx_sheet_rows(root, shared_strings)
                        defects.extend(_audit_register_rows(f"{label} ({nm})", sheet_rows))
        except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
            defects.append(f"{label}: corrupt OOXML workbook ({type(exc).__name__})")
    elif ext == ".docx":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as dz:
                if "word/document.xml" not in set(dz.namelist()):
                    defects.append(f"{label}: missing word/document.xml")
                else:
                    try:
                        doc_root = ET.fromstring(dz.read("word/document.xml"))
                        doc_text = "".join(
                            (t.text or "") for t in doc_root.iter() if t.tag.rsplit("}", 1)[-1] == "t"
                        ).strip()
                        if len(doc_text) < 20:
                            defects.append(f"{label}: Word deliverable is empty or placeholder (<20 chars)")
                    except ET.ParseError as exc:
                        defects.append(f"{label}: malformed word/document.xml ({exc})")
        except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
            defects.append(f"{label}: corrupt DOCX document ({type(exc).__name__})")
    elif ext == ".json":
        try:
            json.loads(data.decode("utf-8"), parse_constant=_reject_nonfinite_json)
        except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as exc:
            defects.append(f"{label}: invalid JSON ({exc})")
    elif ext == ".py":
        try:
            py_tree = ast.parse(data.decode("utf-8"), filename=label)
            if _is_stub_python_ast(py_tree):
                defects.append(f"{label}: Python deliverable has no executable body (empty or pass-only stub)")
        except (UnicodeDecodeError, SyntaxError) as exc:
            defects.append(f"{label}: invalid Python syntax ({exc})")
    elif ext == ".ifc":
        txt = data.decode("utf-8", errors="replace")
        s_pos = txt.find("ISO-10303-21;")
        e_pos = txt.find("END-ISO-10303-21;")
        if s_pos < 0 or e_pos < 0 or e_pos < s_pos:
            defects.append(f"{label}: incomplete IFC (missing ISO-10303-21/END-ISO-10303-21 wrapper)")
        if "IFCPROJECT(" not in txt.upper():
            defects.append(f"{label}: IFC deliverable missing IFCPROJECT root entity")
    elif ext == ".dxf":
        txt = data.decode("utf-8", errors="replace")
        if "SECTION" not in txt or "EOF" not in txt:
            defects.append(f"{label}: incomplete DXF (missing SECTION/EOF)")
    elif ext == ".csv":
        try:
            rows = list(csv.reader(io.StringIO(data.decode("utf-8"))))
            if not any(any(cell.strip() for cell in row) for row in rows):
                defects.append(f"{label}: CSV contains no non-empty rows")
            else:
                for row in rows:
                    tok = next((c.strip() for c in row if c.strip() in _EXCEL_ERROR_TOKENS), None)
                    if tok is not None:
                        defects.append(f"{label}: CSV contains spreadsheet error token {tok}")
                        break
                if "register" in inner_name.lower():
                    defects.extend(_audit_register_rows(label, rows))
        except (UnicodeDecodeError, csv.Error) as exc:
            defects.append(f"{label}: invalid CSV ({exc})")
    return defects


_DELIV_EXTS_FIND_ARGS = (
    "-name '*.zip' -o -name '*.xlsx' -o -name '*.xlsm' -o -name '*.docx' -o -name '*.json' "
    "-o -name '*.py' -o -name '*.ifc' -o -name '*.dxf' -o -name '*.csv'"
)


def _clip(text: str) -> str:
    if len(text) <= RESULT_CHARS:
        return text
    half = RESULT_CHARS // 2
    return f"{text[:half]}\n[... {len(text) - RESULT_CHARS} chars omitted ...]\n{text[-half:]}"


def _detect_image_mime(raw: bytes) -> str | None:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


def _extra_fields(part: Any, known: set[str]) -> dict[str, Any]:
    """Extract provider-specific extra fields (e.g., Gemini `extra_content` / `thought_signature`)."""
    fields = getattr(part, "model_extra", None) or {}
    return {k: v for k, v in fields.items() if k not in known and v is not None}


def _merged_extra(old: Any, new: Any) -> Any:
    if isinstance(old, dict) and isinstance(new, dict):
        out = dict(old)
        for k, v in new.items():
            out[k] = _merged_extra(out[k], v) if k in out else v
        return out
    if isinstance(old, list) and isinstance(new, list):
        return old + new
    return new


class _StreamReply:
    """Accumulate streamed Chat Completions deltas while preserving `extra_content` / `thought_signature`."""

    def __init__(self) -> None:
        self.text: str = ""
        self.reasoning: str = ""
        self.calls: dict[int, dict[str, Any]] = {}
        self.usage: Any = None
        self.finish: str | None = None
        self.extra: dict[str, Any] = {}
        self._by_index: dict[int, int] = {}
        self._by_id: dict[str, int] = {}
        self._last: int | None = None

    @staticmethod
    def _another_call(call: dict[str, Any], name: str) -> bool:
        if not call["name"]:
            return False
        if name != call["name"]:
            return True
        try:
            return isinstance(json.loads(call["arguments"]), dict)
        except ValueError:
            return False

    def add_call(self, part: Any) -> None:
        index = getattr(part, "index", None)
        call_id = getattr(part, "id", None) or ""
        function = getattr(part, "function", None)
        name = (getattr(function, "name", None) or "") if function else ""
        key = self._by_index.get(index) if index is not None else None
        if key is not None and call_id and self.calls[key]["id"] not in ("", call_id):
            key = None
        if key is not None and not call_id and name and self._another_call(self.calls[key], name):
            key = None
        if key is None and call_id:
            key = self._by_id.get(call_id)
        if (
            key is None
            and index is None
            and not call_id
            and self._last is not None
            and not (name and self._another_call(self.calls[self._last], name))
        ):
            key = self._last
        if key is None:
            key = len(self.calls)
            self.calls[key] = {
                "id": "",
                "name": "",
                "arguments": "",
                "extra": {},
                "function_extra": {},
            }
        if index is not None:
            self._by_index[index] = key
        if call_id:
            self._by_id[call_id] = key
        call = self.calls[key]
        call["id"] = call["id"] or call_id
        call["name"] = call["name"] or name
        call["arguments"] += (getattr(function, "arguments", None) or "") if function else ""
        call["extra"] = _merged_extra(call["extra"], _extra_fields(part, _CALL_FIELDS))
        if function:
            call["function_extra"] = _merged_extra(call["function_extra"], _extra_fields(function, _FUNCTION_FIELDS))
        self._last = key

    def to_response(self, msg_count: int = 0) -> Any:
        tool_calls: list[dict[str, Any]] = []
        for idx, c in self.calls.items():
            cid = c["id"] or f"call_{idx}_{msg_count}"
            cname = c["name"].split("<|")[0].strip()
            tool_calls.append(
                {
                    **c["extra"],
                    "id": cid,
                    "type": "function",
                    "function": {
                        **c["function_extra"],
                        "name": cname,
                        "arguments": c["arguments"],
                    },
                }
            )
        content_val = self.text or None
        extra_copy = dict(self.extra)
        reasoning_val = self.reasoning

        class _StreamMsg:
            def __init__(self) -> None:
                self.content = content_val
                self.tool_calls = tool_calls or None

            def model_dump(self, exclude_none: bool = True) -> dict[str, Any]:
                out: dict[str, Any] = {**extra_copy, "role": "assistant"}
                if self.content is not None or not exclude_none:
                    out["content"] = self.content
                if self.tool_calls:
                    out["tool_calls"] = self.tool_calls
                if reasoning_val:
                    out["reasoning_content"] = reasoning_val
                return out

        choice_obj = type("Choice", (), {"message": _StreamMsg(), "finish_reason": self.finish or "stop"})()
        return type("Resp", (), {"choices": [choice_obj], "usage": self.usage})()


def _compact_older_tool_outputs(messages: list[dict[str, Any]], keep_recent: int = KEEP_RECENT_TOOL_OUTPUTS) -> int:
    tool_indices = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    compacted = 0
    for idx in tool_indices[:-keep_recent]:
        content = messages[idx].get("content")
        if isinstance(content, str) and len(content) > 2 * CUT_KEEP + 200:
            messages[idx] = {
                **messages[idx],
                "content": (
                    f"{content[:CUT_KEEP]}\n"
                    f"[... compacted {len(content) - 2 * CUT_KEEP} chars ...]\n"
                    f"{content[-CUT_KEEP:]}"
                ),
            }
            compacted += 1
    return compacted


def _marked(messages: list[dict[str, Any]], *, cache_mark: bool | None = None) -> list[dict[str, Any]]:
    use_cache = CACHE_MARK if cache_mark is None else cache_mark
    if not use_cache or not messages:
        return messages
    out = list(messages)
    for idx in {0, len(out) - 1}:
        msg = out[idx]
        content = msg.get("content")
        if isinstance(content, str) and content:
            out[idx] = {
                **msg,
                "content": [{"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}],
            }
        else:
            out[idx] = {**msg, "cache_control": {"type": "ephemeral"}}
    return out


def _sanitize_kwargs(model_name: str, kwargs: dict[str, Any], *, model_api: str = "") -> dict[str, Any]:
    clean = dict(kwargs)
    low = model_name.lower()
    api_low = (model_api or os.environ.get("MODEL_API", MODEL_API)).lower()
    clean.pop("web_search_options", None)
    if "claude" in low:
        for bad_key in ("temperature", "top_p", "top_k"):
            clean.pop(bad_key, None)
        if clean.get("tool_choice") not in (None, "auto", "none"):
            clean["tool_choice"] = "auto"
        thinking = clean.get("thinking")
        if isinstance(thinking, dict) and ("budget_tokens" in thinking or thinking.get("type") == "disabled"):
            clean.pop("thinking", None)
    if _GEMINI_4_RE.search(low) or _GEMINI_4_RE.search(api_low):
        clean.pop("thinkingBudget", None)
        if isinstance(clean.get("thinkingConfig"), dict) and "thinkingBudget" in clean["thinkingConfig"]:
            cfg = dict(clean["thinkingConfig"])
            cfg.pop("thinkingBudget", None)
            clean["thinkingConfig"] = cfg
        eff_g4 = clean.get("reasoning_effort")
        eff_g4_low = str(eff_g4).strip().lower() if eff_g4 is not None else ""
        if eff_g4 is not None and eff_g4_low not in ("", "none", "off", "omit") and eff_g4 not in ("low", "medium", "high"):
            clean["reasoning_effort"] = "high"
    eff = str(clean.get("reasoning_effort") or "").strip().lower()
    if (
        api_low.startswith("openai-compatible/")
        or eff in ("", "none", "off", "omit")
        or os.environ.get("PLE_OMIT_REASONING_EFFORT") == "1"
    ):
        clean.pop("reasoning_effort", None)
    return clean


def _order_mcp_servers(servers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        servers,
        key=lambda srv: (_MCP_PRIORITY_ORDER.get(str(srv.get("name") or ""), 10), str(srv.get("name") or "")),
    )


def _clean_mcp_name(raw: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", raw)


def _clean_mcp_schema(schema: Any) -> dict[str, Any]:
    if not isinstance(schema, dict):
        return {"type": "object", "properties": {}}
    out = dict(schema)
    out.pop("$schema", None)
    if "type" not in out:
        out["type"] = "object"
    if out.get("type") == "object" and "properties" not in out:
        out["properties"] = {}
    return out


class _StdlibOpenAICompatibleClient:
    """Minimal stdlib async OpenAI Chat Completions HTTP client for local OSS proxies."""

    def __init__(self, *, base_url: str, api_key: str, timeout: float = 1800.0) -> None:
        self._endpoint = base_url.rstrip("/") + "/chat/completions"
        self._api_key = api_key
        self._timeout = timeout
        self.chat = type("Chat", (), {"completions": self})()

    async def create(self, **kwargs: Any) -> Any:
        req_payload = {k: v for k, v in kwargs.items() if k not in ("stream", "stream_options")}
        body = json.dumps(req_payload).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        def _post() -> dict[str, Any]:
            req = urllib.request.Request(self._endpoint, data=body, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))

        raw = await asyncio.to_thread(_post)
        first_choice = (raw.get("choices") or [{}])[0]
        msg_raw = first_choice.get("message") or {}
        finish_reason = first_choice.get("finish_reason") or "stop"
        tool_calls = msg_raw.get("tool_calls")
        content = msg_raw.get("content")
        msg_extra = {k: v for k, v in msg_raw.items() if k not in ("role", "content", "tool_calls") and v is not None}

        class _CompatMsg:
            def __init__(self, c: Any, tc: Any) -> None:
                self.content = c
                self.tool_calls = tc

            def model_dump(self, exclude_none: bool = True) -> dict[str, Any]:
                out: dict[str, Any] = {**msg_extra, "role": "assistant"}
                if self.content is not None or not exclude_none:
                    out["content"] = self.content
                if self.tool_calls:
                    out["tool_calls"] = self.tool_calls
                return out

        usage_raw = raw.get("usage")
        usage_obj = None
        if isinstance(usage_raw, dict):
            details_raw = usage_raw.get("prompt_tokens_details") or {}
            details_obj = type(
                "D", (), {"cached_tokens": int(details_raw.get("cached_tokens") or 0)}
            )()
            usage_obj = type(
                "U",
                (),
                {
                    "prompt_tokens": int(usage_raw.get("prompt_tokens") or 0),
                    "completion_tokens": int(usage_raw.get("completion_tokens") or 0),
                    "prompt_tokens_details": details_obj,
                },
            )()

        choice_obj = type(
            "C", (), {"message": _CompatMsg(content, tool_calls), "finish_reason": finish_reason}
        )()
        return type("R", (), {"choices": [choice_obj], "usage": usage_obj})()


async def _workspace_digest(session: taskbridge.Session) -> str:
    res = await session.exec(
        "find /app /filesystem -maxdepth 4 -type f -printf '%p %s %T@\n' 2>/dev/null | sort | sha256sum"
    )
    return hashlib.sha256(res.get("output", "").encode("utf-8")).hexdigest()


async def _capture_stage0_snapshot(session: taskbridge.Session) -> tuple[dict[str, tuple[int, int]], str]:
    extra_wd = (
        session.workdir
        if session.workdir
        and session.workdir != "/app"
        and not session.workdir.startswith(("/app/", "/filesystem/"))
        else ""
    )
    inline_code = (
        "import json, os, re, xml.etree.ElementTree as ET, zipfile\n"
        f"roots = ['/app', '/filesystem'] + ([{extra_wd!r}] if {extra_wd!r} else [])\n"
        "skip = {'.git', '__pycache__', 'node_modules', '.venv', '.helpers_cache'}\n"
        "img_exts = {'.png', '.jpg', '.jpeg', '.gif', '.webp'}\n"
        "auth_re = re.compile(r'(?:rfi|addend|directive|rev(?:ision)?[\\s_-]*\\d|ifc|permit|ahj|errata|as[-_ ]?built)', re.I)\n"
        "snapshot, entries = {}, []\n"
        "for base in roots:\n"
        "    if not os.path.isdir(base): continue\n"
        "    for root, dirs, files in os.walk(base):\n"
        "        rel = os.path.relpath(root, base)\n"
        "        depth = 0 if rel == '.' else rel.count(os.sep) + 1\n"
        "        dirs[:] = sorted(d for d in dirs if d not in skip and not d.startswith('.') and not (os.path.basename(root) == 'filesystem' and d == 'filesystem') and depth < 4)\n"
        "        for fn in sorted(files):\n"
        "            if fn.startswith('.'): continue\n"
        "            fp = os.path.join(root, fn)\n"
        "            try: st = os.stat(fp)\n"
        "            except OSError: continue\n"
        "            snapshot[fp] = [int(st.st_size), int(st.st_mtime_ns)]\n"
        "            entries.append((fp, int(st.st_size)))\n"
        "            if len(snapshot) >= 2000: break\n"
        "        if len(snapshot) >= 2000: break\n"
        "    if len(snapshot) >= 2000: break\n"
        "lines, auth, xlsx_n = [], [], 0\n"
        f"for fp, sz in sorted(entries)[:{WORKSPACE_INDEX_MAX_FILES}]:\n"
        "    sz_s = f'{sz/1024:.1f} KB' if sz >= 1024 else f'{sz} B'\n"
        "    ext = os.path.splitext(fp)[1].lower()\n"
        "    meta = ''\n"
        f"    if ext in ('.xlsx', '.xlsm') and sz <= (10 << 20) and xlsx_n < {WORKSPACE_XLSX_INSPECT_LIMIT}:\n"
        "        xlsx_n += 1\n"
        "        try:\n"
        "            with zipfile.ZipFile(fp) as zf:\n"
        "                if 'xl/workbook.xml' in zf.namelist():\n"
        "                    wb = ET.fromstring(zf.read('xl/workbook.xml'))\n"
        "                    sh = [e.attrib.get('name', '') for e in wb.iter() if e.tag.rsplit('}', 1)[-1] == 'sheet' and e.attrib.get('name')]\n"
        "                    if sh: meta = ' [sheets: ' + ', '.join(sh[:10]) + ']'\n"
        "        except Exception: pass\n"
        "    elif ext in img_exts: meta = ' [image: read_file]'\n"
        "    lines.append(f'- {fp} ({sz_s}){meta}')\n"
        "    if auth_re.search(fp) and len(auth) < 20: auth.append(fp)\n"
        "print(json.dumps({'snapshot': snapshot, 'total': len(entries), 'lines': lines, 'auth': auth}))\n"
    )
    scan_script = "# VERIFLOW_STAGE0_SNAPSHOT\npython3 -c " + shlex.quote(inline_code) + " 2>/dev/null"
    try:
        res = await session.exec(scan_script, timeout_sec=15)
        raw_out = (res.get("output") or "").strip()
        if not raw_out:
            return {}, ""
        data = json.loads(raw_out.splitlines()[-1])
        if not isinstance(data, dict) or not isinstance(data.get("snapshot"), dict):
            return {}, ""
        baseline = {
            str(k): (int(v[0]), int(v[1]))
            for k, v in data["snapshot"].items()
            if isinstance(v, list) and len(v) == 2
        }
        if not baseline:
            return {}, ""
        total = int(data.get("total") or len(baseline))
        lines = [str(ln) for ln in (data.get("lines") or [])]
        auth = [str(p) for p in (data.get("auth") or [])]
        parts = [f"\n\n## Pre-scanned Workspace Index (Stage 0 baseline: {total} file(s))", *lines]
        if auth:
            parts.append("Authority/revision candidates:")
            parts.extend(f"- {p}" for p in auth)
        index_txt = "\n".join(parts)
        if len(index_txt) > WORKSPACE_INDEX_MAX_CHARS:
            index_txt = index_txt[:WORKSPACE_INDEX_MAX_CHARS] + "\n[... workspace index clipped ...]"
        return baseline, index_txt
    except taskbridge.Cancelled:
        raise
    except Exception:  # noqa: BLE001
        return {}, ""


async def _scan_candidate_deliverables(session: taskbridge.Session) -> dict[str, tuple[int, int]]:
    inline_code = (
        "import json, os\n"
        "roots = ['/app', '/filesystem']\n"
        "skip = {'.git', '__pycache__', 'node_modules', '.venv', '.helpers_cache'}\n"
        "explicit_names = {'submission.zip', 'solution.py', 'model.ifc'}\n"
        "deliv_exts = {'.zip', '.xlsx', '.xlsm', '.docx', '.json', '.py', '.ifc', '.dxf', '.csv'}\n"
        "cands = {}\n"
        "for base in roots:\n"
        "    if not os.path.isdir(base): continue\n"
        "    for root, dirs, files in os.walk(base):\n"
        "        rel = os.path.relpath(root, base)\n"
        "        depth = 0 if rel == '.' else rel.count(os.sep) + 1\n"
        "        dirs[:] = sorted(d for d in dirs if d not in skip and not d.startswith('.') and not (os.path.basename(root) == 'filesystem' and d == 'filesystem') and depth < 5)\n"
        "        for fn in sorted(files):\n"
        "            fp = os.path.join(root, fn)\n"
        "            ext = os.path.splitext(fn)[1].lower()\n"
        "            low = fp.lower()\n"
        "            if '/output/' in low or '/submission/' in low or fn in explicit_names or ext in deliv_exts:\n"
        "                try:\n"
        "                    st = os.stat(fp)\n"
        "                    cands[fp] = [int(st.st_size), int(st.st_mtime_ns)]\n"
        "                except OSError: pass\n"
        "print(json.dumps(cands))\n"
    )
    scan_cmd = "# VERIFLOW_CANDIDATES_SCAN\npython3 -c " + shlex.quote(inline_code) + " 2>/dev/null"
    try:
        res = await session.exec(scan_cmd, timeout_sec=20)
        raw_out = (res.get("output") or "").strip()
        if raw_out:
            parsed = json.loads(raw_out.splitlines()[-1])
            if isinstance(parsed, dict):
                return {
                    str(k): (int(v[0]), int(v[1]))
                    for k, v in parsed.items()
                    if isinstance(v, list) and len(v) == 2
                }
    except taskbridge.Cancelled:
        raise
    except Exception:  # noqa: BLE001
        pass
    found = await session.exec(
        rf"find /app /filesystem -maxdepth 5 -type f \( {_DELIV_EXTS_FIND_ARGS} \) 2>/dev/null | sort"
    )
    return {
        ln.strip(): (-1, -1)
        for ln in found.get("output", "").splitlines()
        if ln.strip().startswith(("/app/", "/filesystem/"))
    }


async def solve(session: taskbridge.Session, *, client: Any = None) -> str:
    runtime_model_api = os.environ.get("MODEL_API", MODEL_API)
    runtime_model = (
        os.environ.get("MODEL_NAME")
        or (runtime_model_api.split("/", 1)[1] if "/" in runtime_model_api else runtime_model_api)
        or MODEL
    )
    runtime_effort = os.environ.get("REASONING_EFFORT") or (
        "omit"
        if runtime_model_api.lower().startswith("openai-compatible/")
        else ("max" if any(m in runtime_model.lower() for m in MAX_EFFORT_MODELS) else "high")
    )
    runtime_cache_mark = "claude" in runtime_model.lower()

    if client is None:
        base_url = os.environ.get("OPENAI_BASE_URL") or os.environ.get("MODEL_BASE_URL") or None
        api_key = (
            os.environ.get("OPENAI_API_KEY")
            or os.environ.get("MODEL_API_KEY")
            or ("local-oss" if base_url else None)
        )
        if openai is not None:
            client_kw: dict[str, Any] = {"max_retries": 3, "timeout": 1800}
            if base_url:
                client_kw["base_url"] = base_url
            if api_key:
                client_kw["api_key"] = api_key
            client = openai.AsyncOpenAI(**client_kw)
        elif base_url:
            client = _StdlibOpenAICompatibleClient(base_url=base_url, api_key=api_key or "local-oss")
        else:
            raise RuntimeError("openai>=1.68.0 is required when no client or MODEL_BASE_URL is configured")

    baseline_snapshot, ws_index_note = await _capture_stage0_snapshot(session)
    written_paths: set[str] = set()

    mcp_clients: dict[str, taskbridge.MCPClient] = {}
    mcp_routes: dict[str, tuple[str, str]] = {}
    mcp_catalog: list[dict[str, Any]] = []
    mcp_direct_defs: list[dict[str, Any]] = []
    mcp_summary_lines: list[str] = []
    used_fn_names = {
        "bash",
        "read_file",
        "write_file",
        "edit_file",
        "verify_claims",
        "verify_deliverables",
        "verify_units_and_bounds",
        "scan_engineering_traps",
        "run_engineering_calc",
        "mcp_call",
    }

    for srv in _order_mcp_servers(session.mcp_servers):
        name = str(srv.get("name") or "apps")
        url = str(srv.get("url") or "")
        if not url:
            continue
        try:
            mcp = taskbridge.MCPClient(session, url)
            await mcp.initialize()
            tools = await mcp.list_tools()
            mcp_clients[name] = mcp
            mcp_summary_lines.append(f"### MCP server `{name}` ({len(tools)} tools)")
            for t in tools[:40]:
                orig_name = str(t.get("name") or "")
                schema = _clean_mcp_schema(t.get("inputSchema"))
                desc = str(t.get("description") or "").strip()
                schema_str = json.dumps(schema, separators=(",", ":"))
                mcp_summary_lines.append(f"- `{orig_name}`: {desc} | schema: `{schema_str[:400]}`")
                base_fn = f"mcp__{_clean_mcp_name(name)}__{_clean_mcp_name(orig_name)}"[:60]
                fn_name = base_fn
                seq = 2
                while fn_name in used_fn_names:
                    suffix = f"_{seq}"
                    fn_name = f"{base_fn[:64 - len(suffix)]}{suffix}"
                    seq += 1
                used_fn_names.add(fn_name)
                mcp_routes[fn_name] = (name, orig_name)
                mcp_routes[f"{name}/{orig_name}"] = (name, orig_name)
                mcp_catalog.append({
                    "name": fn_name,
                    "server": name,
                    "tool": orig_name,
                    "description": f"[{name}] {desc or orig_name}"[:500],
                    "parameters": schema,
                })
                mcp_direct_defs.append({
                    "type": "function",
                    "function": {
                        "name": fn_name,
                        "description": f"[{name}] {desc or orig_name}"[:512],
                        "parameters": schema,
                    },
                })
        except Exception as exc:  # noqa: BLE001
            await session.log(f"MCP init warning for {name}: {exc}")

    base_tools: list[dict[str, Any]] = [
        {
            "type": "function",
            "function": {
                "name": "bash",
                "description": "Execute bash inside the task container.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "command": {"type": "string"},
                        "timeout_sec": {"type": "integer"},
                    },
                    "required": ["command"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": (
                    "Read a UTF-8 text file (optionally bounded by 1-indexed start_line/end_line) "
                    "or inspect a PNG/JPEG/GIF/WEBP image visually from the task container."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "start_line": {"type": "integer"},
                        "end_line": {"type": "integer"},
                    },
                    "required": ["path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "write_file",
                "description": "Write a UTF-8 file inside the task container.",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                    "required": ["path", "content"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "edit_file",
                "description": "Replace a unique exact UTF-8 snippet inside an existing container file.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "old_str": {"type": "string"},
                        "new_str": {"type": "string"},
                    },
                    "required": ["path", "old_str", "new_str"],
                },
            },
        },
    ]
    base_tools.extend(
        [
            {
                "type": "function",
                "function": {
                    "name": "verify_claims",
                    "description": (
                        "Deterministically re-derive and audit structured engineering claims "
                        "(value, unit, expr, inputs, limit, sense, naive_value, clauses, evidence) "
                        "with DCR >= 0.95 narrow-margin warnings and MASKED-FAIL detection."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "claims_path": {"type": "string"},
                            "claims_json": {"type": "string"},
                        },
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "verify_deliverables",
                    "description": (
                        "Audit staged deliverable files (.zip, .xlsx, .xlsm, .docx, .json, .py, .ifc, .dxf, .csv) "
                        "for structural integrity, register atomicity, DOCX body text, Stage-0 input isolation, "
                        "3D IFC all-pairs clashes, and dual-path mirroring."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "paths": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                        },
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "verify_units_and_bounds",
                    "description": (
                        "Convert engineering units, verify dimensional homogeneity of equations "
                        "(lhs_unit vs rhs_units with multiply/divide/add/subtract), or check physical "
                        "boundary admissibility across Structural, Civil, Electrical, and Mechanical disciplines."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "mode": {
                                "type": "string",
                                "enum": ["convert", "equation", "admissibility"],
                            },
                            "value": {"type": "number"},
                            "from_unit": {"type": "string"},
                            "to_unit": {"type": "string"},
                            "lhs_unit": {"type": "string"},
                            "rhs_units": {"type": "array", "items": {"type": "string"}},
                            "operation": {"type": "string", "enum": ["multiply", "divide", "add", "subtract"]},
                            "discipline": {"type": "string"},
                            "parameter_name": {"type": "string"},
                            "unit": {"type": "string"},
                        },
                        "required": ["mode"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "scan_engineering_traps",
                    "description": (
                        "Scan task documents for cross-document traps (superseded revisions, NOAA ambient "
                        "temperatures, backfill thermal resistivity, footing elevation, sprinkler clearance), "
                        "resolve governing clauses by authority rank (Preliminary..AHJ_Letter), audit text "
                        "for mixed SI/Imperial units, or check 3D MEP tray AABBs for penetrations > 2mm."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "documents": {"type": "object"},
                            "min_headroom_mm": {"type": "number"},
                            "clauses": {
                                "type": "array",
                                "items": {"type": "object"},
                            },
                            "selected_topics": {"type": "object"},
                            "text": {"type": "string"},
                            "strip_parenthetical_conversions": {"type": "boolean"},
                            "trays": {
                                "type": "array",
                                "items": {"type": "object"},
                            },
                            "same_service_only": {"type": "boolean"},
                        },
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "run_engineering_calc",
                    "description": (
                        "Run closed-form deterministic engineering calculators: "
                        "'structural_beam' (AISC 360 LRFD W-beam bending/shear/L360), "
                        "'electrical_feeder' (NEC 75C Cu ampacity, ambient/fill derating, 3% VD), "
                        "'mechanical_loop_lcc' (Swamee-Jain Darcy-Weisbach head loss & 25-yr LCC), "
                        "'civil_earthwork' (shrinkage-adjusted cut/fill balance & wetland buffer), "
                        "'asce7_wind' (ASCE 7-16 Sec. 26.10 Exposure C velocity pressure q_z), "
                        "or 'terzaghi_consolidation' (1D NC/OC primary consolidation settlement)."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "solver": {
                                "type": "string",
                                "enum": [
                                    "structural_beam",
                                    "electrical_feeder",
                                    "mechanical_loop_lcc",
                                    "civil_earthwork",
                                    "asce7_wind",
                                    "terzaghi_consolidation",
                                ],
                            },
                            "params": {"type": "object"},
                        },
                        "required": ["solver", "params"],
                    },
                },
            },
        ]
    )
    if mcp_clients:
        base_tools.append(
            {
                "type": "function",
                "function": {
                    "name": "mcp_call",
                    "description": "Invoke a tool on a connected task-local MCP server.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "server": {"type": "string"},
                            "tool": {"type": "string"},
                            "arguments_json": {"type": "string"},
                        },
                        "required": ["server", "tool", "arguments_json"],
                    },
                },
            }
        )
        if len(mcp_direct_defs) <= MCP_DIRECT_LIMIT:
            base_tools.extend(mcp_direct_defs)
        else:
            base_tools.extend(
                [
                    {
                        "type": "function",
                        "function": {
                            "name": "search_mcp_tools",
                            "description": "Search connected MCP tools by keyword.",
                            "parameters": {
                                "type": "object",
                                "properties": {"query": {"type": "string"}},
                                "required": ["query"],
                            },
                        },
                    },
                    {
                        "type": "function",
                        "function": {
                            "name": "call_mcp_tool",
                            "description": "Call an MCP tool by `mcp__<server>__<tool>` name.",
                            "parameters": {
                                "type": "object",
                                "properties": {
                                    "name": {"type": "string"},
                                    "arguments": {"type": "object"},
                                },
                                "required": ["name"],
                            },
                        },
                    },
                ]
            )
            base_tools.extend(mcp_direct_defs[:MCP_SEARCH_CAP])
    read_only_tools = [
        t for t in base_tools if t["function"]["name"] not in ("write_file", "edit_file")
    ]
    exec_stats: dict[str, Any] = {
        "file_writes": 0,
        "verify_claims_calls": 0,
        "last_claims_failed": None,
        "verify_deliverables_calls": 0,
        "last_deliverable_defects": None,
    }

    async def _exec_tool(fn: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
        name = fn.get("name", "")
        try:
            args = json.loads(fn.get("arguments") or "{}")
            if not isinstance(args, dict):
                raise TypeError("arguments must be a JSON object")
        except (TypeError, ValueError) as exc:
            fn["arguments"] = "{}"
            return f"error: invalid JSON arguments ({exc})", []
        fn["arguments"] = json.dumps(args, allow_nan=False)
        try:
            if name == "bash":
                out = await session.exec(
                    str(args["command"]),
                    timeout_sec=int(args.get("timeout_sec") or 120),
                )
                return _clip(f"exit code {out['exit_code']}\n{out['output']}"), []
            if name == "read_file":
                path = str(args["path"])
                low_p = path.lower()
                if low_p.endswith((".pdf", ".xlsx", ".xlsm", ".docx", ".pptx", ".zip", ".dwg")):
                    return (
                        f"error: {path} is a binary office/PDF/archive file; parse it via `bash` with `python3` "
                        "(e.g. `pymupdf`/`pypdf` for PDF, `openpyxl` for XLSX, `python-docx` for DOCX, `zipfile` for ZIP).",
                        [],
                    )
                raw = await session.read_file(path)
                mime = _detect_image_mime(raw)
                if mime is not None:
                    if len(raw) > MAX_IMAGE_BYTES:
                        return f"error: image {path} is {len(raw)} bytes (limit {MAX_IMAGE_BYTES} bytes)", []
                    b64 = base64.b64encode(raw).decode("ascii")
                    img_parts = [
                        {"type": "text", "text": f"[Image file: {path} ({mime}, {len(raw)} bytes)]"},
                        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                    ]
                    return f"loaded image {path} ({mime}, {len(raw)} bytes); attached below for visual inspection.", img_parts
                text = raw.decode("utf-8", "replace")
                if args.get("start_line") is not None or args.get("end_line") is not None:
                    lines = text.splitlines()
                    s_idx = max(1, int(args.get("start_line") or 1)) - 1
                    e_raw = args.get("end_line")
                    e_idx = len(lines) if e_raw is None else max(s_idx, int(e_raw))
                    text = "\n".join(lines[s_idx:e_idx])
                return _clip(text), []
            if name == "write_file":
                path = str(args["path"])
                nbytes = await session.write_file(path, str(args["content"]))
                written_paths.add(posixpath.normpath(path))
                exec_stats["file_writes"] += 1
                return f"wrote {nbytes} bytes to {path}", []
            if name == "edit_file":
                path = str(args["path"])
                old_s = str(args["old_str"])
                new_s = str(args["new_str"])
                cur = (await session.read_file(path)).decode("utf-8")
                count = cur.count(old_s)
                if count != 1:
                    return f"error: old_str matched {count} times in {path}; must match exactly once", []
                nbytes = await session.write_file(path, cur.replace(old_s, new_s, 1))
                written_paths.add(posixpath.normpath(path))
                exec_stats["file_writes"] += 1
                return f"edited {path} ({nbytes} bytes)", []
            if name == "verify_claims":
                if args.get("claims_path"):
                    raw_claims = (await session.read_file(str(args["claims_path"]))).decode("utf-8")
                    claims_list = json.loads(raw_claims)
                else:
                    raw_c = args.get("claims_json") or "[]"
                    claims_list = raw_c if isinstance(raw_c, list) else json.loads(str(raw_c))
                rep = _verify_claims_list(claims_list)
                exec_stats["verify_claims_calls"] += 1
                exec_stats["last_claims_failed"] = rep.get("failed")
                return _clip(json.dumps(rep, ensure_ascii=False)), []
            if name == "verify_deliverables":
                mirror_cmd = (
                    "for z in /filesystem/*/output/submission.zip; do "
                    'if [ -f "$z" ]; then rel="${z#/filesystem/}"; '
                    'if [ -d "/filesystem/filesystem" ]; then '
                    'mkdir -p "/filesystem/filesystem/$(dirname "$rel")" && cp -f "$z" "/filesystem/filesystem/$rel"; '
                    "fi; fi; done 2>/dev/null || true"
                )
                with contextlib.suppress(Exception):
                    await session.exec(mirror_cmd, timeout_sec=15)

                skipped_unchanged_inputs = 0
                raw_paths = args.get("paths")
                if isinstance(raw_paths, list) and raw_paths:
                    target_paths = [str(p) for p in raw_paths[:64]]
                else:
                    cands = await _scan_candidate_deliverables(session)
                    discovered: list[str] = []
                    for p in sorted(cands):
                        norm_p = posixpath.normpath(p)
                        prev = baseline_snapshot.get(norm_p)
                        st_now = cands[p]
                        is_changed = (
                            norm_p in written_paths
                            or not baseline_snapshot
                            or prev is None
                            or (st_now != (-1, -1) and st_now != prev)
                        )
                        if _is_explicit_deliverable_path(norm_p) or is_changed:
                            discovered.append(p)
                        else:
                            skipped_unchanged_inputs += 1
                    seen_tp = set(discovered)
                    for wp in sorted(written_paths):
                        if not wp.startswith("/tmp/") and wp not in seen_tp:
                            discovered.append(wp)
                            seen_tp.add(wp)
                    target_paths = discovered[:64]

                defects: list[str] = []
                checked = 0
                for tp in target_paths:
                    checked += 1
                    try:
                        payload = await session.read_file(tp)
                        defects.extend(_audit_deliverable_bytes(tp, payload))
                    except Exception as exc:  # noqa: BLE001
                        defects.append(f"{tp}: unreadable deliverable ({exc})")

                ifc_or_sol = [p for p in target_paths if p.endswith("/solution.py") or p.endswith(".ifc")]
                zip_targets = [p for p in target_paths if p.lower().endswith(".zip")]
                if (ifc_or_sol or zip_targets) and not defects:
                    ifc_inline = (
                        "import io, json, os, shutil, subprocess, sys, tempfile, zipfile\n"
                        "try:\n"
                        "    import ifcopenshell, ifcopenshell.geom, numpy as np\n"
                        "except Exception:\n"
                        "    sys.exit(0)\n"
                        f"targets = {json.dumps(ifc_or_sol[:4])}\n"
                        f"zip_targets = {json.dumps(zip_targets[:4])}\n"
                        "ifc_path = next((p for p in targets if p.endswith('.ifc') and os.path.isfile(p)), None)\n"
                        "sol_path = next((p for p in targets if p.endswith('/solution.py') and os.path.isfile(p)), None)\n"
                        "ifc_label, td = ifc_path or '', None\n"
                        "try:\n"
                        "    if sol_path and not ifc_path:\n"
                        "        td = tempfile.mkdtemp(prefix='_vf_ifc_')\n"
                        "        out_ifc = os.path.join(td, 'model.ifc')\n"
                        "        r = subprocess.run([sys.executable, sol_path, out_ifc], cwd=td, capture_output=True, text=True, timeout=45)\n"
                        "        if r.returncode != 0:\n"
                        "            print('DEFECT: solution.py execution failed: ' + (r.stderr or r.stdout)[-300:])\n"
                        "            sys.exit(0)\n"
                        "        for root, _, files in os.walk(td):\n"
                        "            for fn in sorted(files):\n"
                        "                if fn.endswith('.ifc'):\n"
                        "                    ifc_path = os.path.join(root, fn)\n"
                        "                    ifc_label = ifc_path\n"
                        "                    break\n"
                        "    if not ifc_path and not sol_path:\n"
                        "        for zp in zip_targets:\n"
                        "            if not os.path.isfile(zp): continue\n"
                        "            with zipfile.ZipFile(zp) as zf:\n"
                        "                ifc_names = sorted(n for n in zf.namelist() if n.lower().endswith('.ifc') and not n.endswith('/'))\n"
                        "                if ifc_names:\n"
                        "                    td = td or tempfile.mkdtemp(prefix='_vf_ifc_')\n"
                        "                    extracted = os.path.join(td, 'model.ifc')\n"
                        "                    with open(extracted, 'wb') as out_f: out_f.write(zf.read(ifc_names[0]))\n"
                        "                    ifc_path, ifc_label = extracted, f'{zp}!{ifc_names[0]}'\n"
                        "                    break\n"
                        "    if not ifc_path or not os.path.isfile(ifc_path): sys.exit(0)\n"
                        "    f = ifcopenshell.open(ifc_path)\n"
                        "    s = ifcopenshell.geom.settings()\n"
                        "    s.set(s.USE_WORLD_COORDS, True)\n"
                        "    boxes, seen_gids = [], set()\n"
                        "    for el in f.by_type('IfcFlowSegment'):\n"
                        "        gid = getattr(el, 'GlobalId', None) or str(el.id())\n"
                        "        if gid in seen_gids or not el.Representation: continue\n"
                        "        seen_gids.add(gid)\n"
                        "        try:\n"
                        "            sh = ifcopenshell.geom.create_shape(s, el)\n"
                        "            v = np.asarray(sh.geometry.verts, dtype=float).reshape(-1, 3)\n"
                        "            if len(v): boxes.append((gid, el.Name or gid, v.min(axis=0), v.max(axis=0)))\n"
                        "        except Exception: pass\n"
                        "    tol = 0.0021\n"
                        "    clashes = []\n"
                        "    for i in range(len(boxes)):\n"
                        "        ga, na, lo_a, hi_a = boxes[i]\n"
                        "        for j in range(i + 1, len(boxes)):\n"
                        "            gb, nb, lo_b, hi_b = boxes[j]\n"
                        "            if ga != gb and (lo_a[0] + tol < hi_b[0] and hi_a[0] - tol > lo_b[0] and lo_a[1] + tol < hi_b[1] and hi_a[1] - tol > lo_b[1] and lo_a[2] + tol < hi_b[2] and hi_a[2] - tol > lo_b[2]):\n"
                        "                clashes.append(f'{na} x {nb}')\n"
                        "    if clashes:\n"
                        "        print(f'DEFECT: {ifc_label}: {len(clashes)} 3D segment AABB clash(es) >2mm: {clashes[:6]}')\n"
                        "finally:\n"
                        "    if td: shutil.rmtree(td, ignore_errors=True)\n"
                    )
                    ifc_check_script = "# VERIFLOW_IFC_CLASH_CHECK\npython3 -c " + shlex.quote(ifc_inline) + " 2>/dev/null"
                    with contextlib.suppress(Exception):
                        ifc_res = await session.exec(ifc_check_script, timeout_sec=45)
                        for ln in (ifc_res.get("output") or "").splitlines():
                            if ln.startswith("DEFECT: "):
                                defects.append(ln[len("DEFECT: ") :].strip())

                exec_stats["verify_deliverables_calls"] += 1
                exec_stats["last_deliverable_defects"] = len(defects)
                rep = {
                    "files_checked": checked,
                    "skipped_unchanged_inputs": skipped_unchanged_inputs,
                    "defects_count": len(defects),
                    "defects": defects[:16],
                }
                return _clip(json.dumps(rep, ensure_ascii=False)), []
            if name == "verify_units_and_bounds":
                mode = str(args["mode"])
                if mode == "convert":
                    val = float(args["value"])
                    fu = str(args["from_unit"])
                    tu = str(args["to_unit"])
                    out = convert_unit(val, fu, tu)
                    return json.dumps({"value": val, "from_unit": fu, "to_unit": tu, "converted": out}), []
                if mode == "equation":
                    rep = verify_dimensional_consistency(
                        str(args["lhs_unit"]),
                        [str(u) for u in args.get("rhs_units", [])],
                        operation=str(args.get("operation", "multiply")),
                    )
                    return json.dumps(
                        {
                            "valid": rep.valid,
                            "lhs_dim": rep.lhs_dim.to_symbol(),
                            "rhs_dim": rep.rhs_dim.to_symbol(),
                            "details": rep.details,
                        }
                    ), []
                if mode == "admissibility":
                    rep = verify_physical_admissibility(
                        str(args["discipline"]),
                        str(args["parameter_name"]),
                        float(args["value"]),
                        unit=str(args.get("unit", "1")),
                    )
                    return json.dumps(
                        {
                            "admissible": rep.admissible,
                            "bounds": list(rep.bounds) if rep.bounds else None,
                            "details": rep.details,
                        }
                    ), []
                return f"error: unknown verify_units_and_bounds mode {mode!r}", []
            if name == "scan_engineering_traps":
                out: dict[str, Any] = {}
                docs = args.get("documents")
                if isinstance(docs, dict) and docs:
                    out["document_traps"] = scan_cross_document_traps(
                        {str(k): str(v) for k, v in docs.items()},
                        min_headroom_mm=float(args.get("min_headroom_mm", 2600.0)),
                    )
                trays_raw = args.get("trays")
                if isinstance(trays_raw, list) and trays_raw:
                    trays = [
                        TrayAABB(
                            name=str(t["name"]),
                            service=str(t.get("service", "")),
                            xmin=float(t["xmin"]),
                            ymin=float(t["ymin"]),
                            zmin=float(t["zmin"]),
                            xmax=float(t["xmax"]),
                            ymax=float(t["ymax"]),
                            zmax=float(t["zmax"]),
                        )
                        for t in trays_raw
                    ]
                    out["mep_clashes"] = check_mep_tray_clashes(
                        trays,
                        same_service_only=bool(args.get("same_service_only", False)),
                    )
                clauses_raw = args.get("clauses")
                if isinstance(clauses_raw, list) and clauses_raw:
                    clauses = [
                        ClauseSpec(
                            doc_id=str(c["doc_id"]),
                            authority=str(c["authority"]),
                            revision_date=str(c.get("revision_date", "")),
                            value=c["value"],
                            topic=str(c.get("topic", "default")),
                            locator=str(c.get("locator", "")),
                        )
                        for c in clauses_raw
                    ]
                    sel = args.get("selected_topics")
                    out["supersession"] = audit_supersession_conflicts(
                        clauses,
                        selected_by_topic=sel if isinstance(sel, dict) else None,
                    )
                txt_check = args.get("text")
                if isinstance(txt_check, str) and txt_check.strip():
                    out["unit_consistency"] = audit_unit_consistency(
                        txt_check,
                        strip_parenthetical_conversions=bool(args.get("strip_parenthetical_conversions", False)),
                    )
                if not out:
                    return "error: provide non-empty 'documents', 'trays', 'clauses', or 'text'", []
                return _clip(json.dumps(out, ensure_ascii=False)), []
            if name == "run_engineering_calc":
                solver_name = str(args["solver"])
                p = args.get("params") or {}
                if not isinstance(p, dict):
                    return "error: 'params' must be a JSON object", []
                if solver_name == "structural_beam":
                    s = StructuralBeamSolver(
                        Fy_ksi=float(p.get("Fy_ksi", 50.0)),
                        E_ksi=float(p.get("E_ksi", 29000.0)),
                    )
                    res = s.evaluate_w_beam(
                        span_ft=float(p["span_ft"]),
                        w_dead_klf=float(p["w_dead_klf"]),
                        w_live_klf=float(p["w_live_klf"]),
                        Zx_in3=float(p["Zx_in3"]),
                        Ix_in4=float(p["Ix_in4"]),
                        d_in=float(p["d_in"]),
                        tw_in=float(p["tw_in"]),
                    )
                    return json.dumps(res), []
                if solver_name == "electrical_feeder":
                    s = ElectricalFeederSolver()
                    res = s.evaluate_feeder(
                        load_kVA=float(p["load_kVA"]),
                        voltage_LL=float(p["voltage_LL"]),
                        length_ft=float(p["length_ft"]),
                        gauge=str(p["gauge"]),
                        power_factor=float(p.get("power_factor", 0.90)),
                        ambient_temp_C=float(p.get("ambient_temp_C", 35.0)),
                        conduit_conductors=int(p.get("conduit_conductors", 3)),
                    )
                    return json.dumps(res), []
                if solver_name == "mechanical_loop_lcc":
                    s = MechanicalHydraulicSolver(
                        discount_rate=float(p.get("discount_rate", 0.05)),
                        elec_rate_kwh=float(p.get("elec_rate_kwh", 0.12)),
                    )
                    res = s.evaluate_loop_lcc(
                        flow_gpm=float(p["flow_gpm"]),
                        length_ft=float(p["length_ft"]),
                        pipe_id_in=float(p["pipe_id_in"]),
                        roughness_in=float(p.get("roughness_in", 0.0018)),
                        op_hours_yr=float(p.get("op_hours_yr", 6000.0)),
                        pump_eff=float(p.get("pump_eff", 0.78)),
                        motor_eff=float(p.get("motor_eff", 0.92)),
                        capital_cost=float(p.get("capital_cost", 45000.0)),
                    )
                    return json.dumps(res), []
                if solver_name == "civil_earthwork":
                    s = CivilEarthworkSolver()
                    res = s.evaluate_earthwork_balance(
                        cut_vol_cy=float(p["cut_vol_cy"]),
                        fill_vol_cy=float(p["fill_vol_cy"]),
                        shrink_factor=float(p.get("shrink_factor", 0.88)),
                        max_import_export_pct=float(p.get("max_import_export_pct", 5.0)),
                    )
                    if "min_distance_ft" in p:
                        res["wetland_buffer_ok"] = s.verify_wetland_buffer(
                            float(p["min_distance_ft"]),
                            float(p.get("required_buffer_ft", 100.0)),
                        )
                    return json.dumps(res), []
                if solver_name == "asce7_wind":
                    return json.dumps(
                        calculate_asce7_wind_pressure(
                            V_mph=float(p["V_mph"]),
                            z_ft=float(p["z_ft"]),
                            Kd=float(p.get("Kd", 0.85)),
                            Kzt=float(p.get("Kzt", 1.0)),
                            Ke=float(p.get("Ke", 1.0)),
                        )
                    ), []
                if solver_name == "terzaghi_consolidation":
                    return json.dumps(
                        calculate_terzaghi_consolidation(
                            H0_ft=float(p["H0_ft"]),
                            e0=float(p["e0"]),
                            sigma_v0_psf=float(p["sigma_v0_psf"]),
                            delta_sigma_psf=float(p["delta_sigma_psf"]),
                            sigma_p_psf=float(p["sigma_p_psf"]),
                            Cc=float(p.get("Cc", 0.35)),
                            Cr=float(p.get("Cr", 0.05)),
                        )
                    ), []
                return f"error: unknown solver {solver_name!r}", []
            if name == "mcp_call":
                srv_name = str(args["server"])
                if srv_name not in mcp_clients:
                    return f"error: unknown MCP server {srv_name!r} (available: {sorted(mcp_clients)})", []
                raw_arg = args.get("arguments_json")
                call_args = raw_arg if isinstance(raw_arg, dict) else json.loads(str(raw_arg or "{}"))
                res = await mcp_clients[srv_name].call_tool(str(args["tool"]), call_args)
                return _clip(json.dumps(res, ensure_ascii=False)), []
            if name == "search_mcp_tools":
                terms = [t.lower() for t in str(args.get("query") or "").split() if t.strip()]
                matches = (
                    mcp_catalog[:25]
                    if not terms
                    else [
                        it
                        for _, it in sorted(
                            (
                                (sum(1 for t in terms if t in f"{item['name']} {item['server']} {item['tool']} {item['description']}".lower()), item)
                                for item in mcp_catalog
                            ),
                            key=lambda pair: (-pair[0], pair[1]["name"]),
                        )
                        if _ > 0
                    ][:25]
                )
                return _clip(json.dumps(matches, ensure_ascii=False)), []
            if name == "call_mcp_tool":
                target = str(args.get("name") or "")
                route = mcp_routes.get(target)
                if route is None:
                    return f"error: unknown MCP tool {target!r}", []
                sub_args = args.get("arguments") or {}
                res = await mcp_clients[route[0]].call_tool(route[1], sub_args if isinstance(sub_args, dict) else {})
                return _clip(json.dumps(res, ensure_ascii=False)), []
            if name in mcp_routes:
                srv_name, tool_name = mcp_routes[name]
                res = await mcp_clients[srv_name].call_tool(tool_name, args)
                return _clip(json.dumps(res, ensure_ascii=False)), []
            return f"error: unknown tool {name}", []
        except taskbridge.Cancelled:
            raise
        except Exception as exc:  # noqa: BLE001
            return f"error: {type(exc).__name__}: {exc}", []

    retryable_exc: tuple[type[BaseException], ...] = (
        (
            openai.RateLimitError,
            openai.APITimeoutError,
            openai.APIConnectionError,
            openai.InternalServerError,
        )
        if openai is not None
        else ()
    ) + (urllib.error.URLError,)

    def _is_retryable_model_error(exc: BaseException) -> bool:
        if isinstance(exc, retryable_exc):
            return True
        status = getattr(exc, "status_code", getattr(exc, "code", None))
        if isinstance(status, int):
            return status in (408, 409, 429) or status >= 500
        return openai is not None and isinstance(exc, openai.APIError)

    last_call_ts = 0.0

    async def _call_model(req_kwargs: dict[str, Any], timeout: float | None, messages: list[dict[str, Any]]) -> Any:
        nonlocal last_call_ts
        sanitized = _sanitize_kwargs(runtime_model, req_kwargs, model_api=runtime_model_api)
        use_stream = os.environ.get("PLE_STREAM", "1") != "0" and not isinstance(client, _StdlibOpenAICompatibleClient)
        for attempt, wait_s in enumerate((*RETRY_WAITS, 0)):
            try:
                if MIN_CALL_INTERVAL_SEC > 0.0:
                    gap = MIN_CALL_INTERVAL_SEC - (time.monotonic() - last_call_ts)
                    if gap > 0.0:
                        left = session.time_left()
                        if left is None or left > gap + 30.0:
                            await asyncio.sleep(gap)
                last_call_ts = time.monotonic()
                call_args = dict(sanitized)
                if use_stream:
                    call_args["stream"] = True
                    call_args["stream_options"] = {"include_usage": True}

                async def _invoke() -> Any:
                    res = await client.chat.completions.create(**call_args)
                    if hasattr(res, "__aiter__"):
                        srep = _StreamReply()
                        async for chunk in res:
                            srep.usage = getattr(chunk, "usage", None) or srep.usage
                            choices = getattr(chunk, "choices", None) or []
                            if not choices:
                                continue
                            delta = choices[0].delta
                            srep.finish = getattr(choices[0], "finish_reason", None) or srep.finish
                            srep.text += getattr(delta, "content", None) or ""
                            srep.reasoning += (
                                getattr(delta, "reasoning_content", None)
                                or getattr(delta, "reasoning", None)
                                or ""
                            )
                            srep.extra = _merged_extra(srep.extra, _extra_fields(delta, _DELTA_FIELDS))
                            for part in getattr(delta, "tool_calls", None) or []:
                                srep.add_call(part)
                        return srep.to_response(len(messages))
                    return res

                return await asyncio.wait_for(_invoke(), timeout=timeout)
            except asyncio.TimeoutError:
                raise
            except Exception as exc:  # noqa: BLE001
                msg_s = str(exc)
                if use_stream and re.search(r"stream_options|stream", msg_s, re.I) and "400" in msg_s:
                    use_stream = False
                    continue
                if CONTEXT_FULL.search(msg_s) and _compact_older_tool_outputs(messages, keep_recent=2) > 0:
                    sanitized["messages"] = _marked(messages, cache_mark=runtime_cache_mark)
                    continue
                if re.search(r"error parsing tool call|unexpected end of json input", msg_s, re.I) and attempt < 3:
                    messages.append(
                        {
                            "role": "user",
                            "content": "Your previous tool call JSON was truncated or malformed. Retry with a valid, shorter tool call (or use bash heredoc for large files).",
                        }
                    )
                    sanitized["messages"] = _marked(messages, cache_mark=runtime_cache_mark)
                    await asyncio.sleep(2)
                    continue
                if not _is_retryable_model_error(exc):
                    raise
                if wait_s == 0 or attempt >= len(RETRY_WAITS):
                    raise
                left = session.time_left()
                if left is not None and left < wait_s + 30:
                    raise
                await asyncio.sleep(wait_s)

    async def _summarize_middle_turns(messages: list[dict[str, Any]], timeout: float | None) -> bool:
        """Condense older middle turns into a checkpoint note while keeping recent context intact."""
        if len(messages) <= 14:
            return _compact_older_tool_outputs(messages, keep_recent=KEEP_RECENT_TOOL_OUTPUTS) > 0
        # Keep system (0), initial task+plan (1), and last 10 messages (starting on a non-tool boundary).
        cut_idx = max(2, len(messages) - 10)
        while cut_idx > 2 and messages[cut_idx].get("role") == "tool":
            cut_idx -= 1
        if cut_idx <= 3:
            return _compact_older_tool_outputs(messages, keep_recent=KEEP_RECENT_TOOL_OUTPUTS) > 0
        summary_req = {
            "model": runtime_model,
            "messages": _marked(
                messages[:cut_idx] + [{"role": "user", "content": SUMMARY_PROMPT}],
                cache_mark=runtime_cache_mark,
            ),
            "reasoning_effort": runtime_effort,
            "max_completion_tokens": min(MAX_OUTPUT_TOKENS, 8192),
        }
        try:
            s_reply = await _call_model(summary_req, min(timeout or 300.0, 300.0), messages)
            s_text = (s_reply.choices[0].message.content or "").strip()
            if s_text and not _is_aborted_reply(s_text):
                messages[2:cut_idx] = [
                    {
                        "role": "user",
                        "content": f"## Compacted Checkpoint Summary (earlier turns condensed)\n{s_text}",
                    }
                ]
                return True
        except Exception:  # noqa: BLE001
            pass
        return _compact_older_tool_outputs(messages, keep_recent=KEEP_RECENT_TOOL_OUTPUTS) > 0

    wrap_msg = {"role": "user", "content": "Time budget reached for this phase; summarize immediately."}

    async def _run_role(
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        until_sec: float,
        final: bool = False,
    ) -> str:
        nudges, head = 0, ""
        while True:
            left = session.time_left()
            wrap = left is not None and left < until_sec
            if wrap and messages[-1:] != [wrap_msg]:
                messages.append(dict(wrap_msg))
            timeout = (
                None
                if left is None
                else (min(WRAP_UP_SEC, max(1.0, left)) if wrap else max(1.0, left - until_sec))
            )
            req_kwargs = {
                "model": runtime_model,
                "messages": _marked(messages, cache_mark=runtime_cache_mark),
                "tools": tools,
                "tool_choice": "none" if wrap else "auto",
                "reasoning_effort": runtime_effort,
                "max_completion_tokens": MAX_OUTPUT_TOKENS,
            }
            try:
                reply = await _call_model(req_kwargs, timeout, messages)
            except asyncio.TimeoutError:
                return head
            if getattr(reply, "usage", None):
                details = getattr(reply.usage, "prompt_tokens_details", None)
                await session.usage(
                    runtime_model,
                    reply.usage.prompt_tokens,
                    reply.usage.completion_tokens,
                    getattr(details, "cached_tokens", 0) or 0,
                )
                if reply.usage.prompt_tokens > COMPACT_AT_TOKENS:
                    await _summarize_middle_turns(messages, timeout)
            choice = reply.choices[0]
            msg = choice.message
            cut = getattr(choice, "finish_reason", None) == "length"
            raw_content = msg.content or ""
            has_tools = bool(getattr(msg, "tool_calls", None))
            aborted_reply = _is_aborted_reply(raw_content) and not has_tools
            placeholder_reply = final and not aborted_reply and _has_unresolved_placeholder(raw_content) and not has_tools
            mixed_units_reply = (
                final
                and nudges == 0
                and not aborted_reply
                and not placeholder_reply
                and not has_tools
                and audit_unit_consistency(raw_content, strip_parenthetical_conversions=True)["mixed_families"]
            )
            no_deliverables_reply = (
                final
                and nudges == 0
                and not aborted_reply
                and not placeholder_reply
                and not mixed_units_reply
                and not has_tools
                and exec_stats["file_writes"] == 0
                and exec_stats["verify_deliverables_calls"] == 0
            )
            text = head + ("" if (aborted_reply or placeholder_reply) and head else raw_content)
            if final and text and not _is_aborted_reply(text) and not _has_unresolved_placeholder(text):
                session.final_message = text
            turn = msg.model_dump(exclude_none=True) if hasattr(msg, "model_dump") else dict(msg)
            if wrap or not has_tools:
                turn.pop("tool_calls", None)
                if raw_content and not aborted_reply and not placeholder_reply and not mixed_units_reply and not no_deliverables_reply:
                    messages.append(turn)
                if wrap or (not aborted_reply and not placeholder_reply and not mixed_units_reply and not no_deliverables_reply and not cut) or nudges >= MAX_NUDGES:
                    return "" if _is_aborted_reply(text) else text
                nudges = nudges + 1
                head = head if (aborted_reply or placeholder_reply or mixed_units_reply or no_deliverables_reply) else text
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Your reply was cut off; continue where it stopped."
                            if cut
                            else (
                                "Your previous reply returned an empty or aborted placeholder; finish writing and verifying all deliverables before answering."
                                if aborted_reply
                                else (
                                    "Your final summary contains unresolved placeholders (TODO/TBD/FIXME/???); replace every placeholder with verified numbers and deliverables before answering."
                                    if placeholder_reply
                                    else (
                                        "Your final summary mixes SI and Imperial units outside parenthetical conversions; verify unit consistency and standardize your primary unit system before answering."
                                        if mixed_units_reply
                                        else (
                                            "You have not written or verified any deliverable files in the container yet. Read the task instructions, write every required deliverable to its exact path (or perform required MCP actions), and run `verify_deliverables` before summarizing."
                                            if no_deliverables_reply
                                            else "Continue, and finish with your answer."
                                        )
                                    )
                                )
                            )
                        ),
                    }
                )
                continue
            nudges, head = 0, ""
            messages.append(turn)
            pending_image_parts: list[dict[str, Any]] = []
            for tc in turn["tool_calls"]:
                result_str, img_parts = await _exec_tool(tc["function"])
                messages.append({"role": "tool", "tool_call_id": tc["id"], "content": result_str})
                if img_parts:
                    pending_image_parts.extend(img_parts)
            if pending_image_parts:
                messages.append({"role": "user", "content": pending_image_parts})

    total = session.time_left()
    until = lambda share: 0.0 if total is None else total * share
    mcp_note = ("\n\n## Connected MCP Servers\n" + "\n".join(mcp_summary_lines)) if mcp_summary_lines else ""
    task_prompt = session.instruction + mcp_note + ws_index_note

    plan = await _run_role(
        [
            {"role": "system", "content": PLANNER_SYSTEM.format(workdir=session.workdir)},
            {"role": "user", "content": task_prompt},
        ],
        read_only_tools,
        until(1.0 - PLAN_SHARE),
    )
    work_msgs = [
        {"role": "system", "content": WORKER_SYSTEM.format(workdir=session.workdir)},
        {"role": "user", "content": f"{task_prompt}\n\n## Execution Plan\n{plan}"},
    ]
    summary = await _run_role(work_msgs, base_tools, until(CHECK_SHARE), final=True)

    for round_idx in range(MAX_FIX_ROUNDS + 1):
        left = session.time_left()
        if left is not None and left < WRAP_UP_SEC + MIN_STEP_SEC:
            break
        pre_hash = await _workspace_digest(session)
        telemetry_note = (
            f"file_writes={exec_stats['file_writes']}, "
            f"verify_claims_calls={exec_stats['verify_claims_calls']}, "
            f"last_claims_failed={exec_stats['last_claims_failed']}, "
            f"verify_deliverables_calls={exec_stats['verify_deliverables_calls']}, "
            f"last_deliverable_defects={exec_stats['last_deliverable_defects']}, "
            f"tree_digest={pre_hash[:16]}"
        )
        written_note = (
            "\n".join(f"- `{wp}`" for wp in sorted(written_paths)[:40])
            if written_paths
            else "(none recorded via write_file/edit_file; inspect candidate paths)"
        )
        verdict = await _run_role(
            [
                {"role": "system", "content": VERIFIER_SYSTEM.format(workdir=session.workdir)},
                {
                    "role": "user",
                    "content": (
                        f"## Task\n{task_prompt}\n\n## Plan\n{plan}"
                        f"\n\n## Handed-Over Written/Modified Files\n{written_note}"
                        f"\n\n## Deterministic Harness Telemetry\n{telemetry_note}"
                        f"\n\n## Summary\n{summary}"
                    ),
                },
            ],
            read_only_tools,
            until(CHECK_SHARE / 2.0),
        )
        post_hash = await _workspace_digest(session)
        cleaned = verdict.strip("*_. \r\n\t").upper()
        # Strict cold-read check: empty timeout string "" is NEVER accepted as PASS, and verifier must not mutate files.
        if cleaned == "PASS" and pre_hash == post_hash:
            break
        if round_idx == MAX_FIX_ROUNDS:
            break
        gap_msg = (
            verdict
            if verdict.strip()
            else "Verifier timed out or returned empty output; re-verify all deliverable files and non-zero archive sizes directly."
        )
        work_msgs.append(
            {
                "role": "user",
                "content": f"Cold-read verification flagged issues:\n{gap_msg}\n\nFix every defect and re-check all output paths.",
            }
        )
        summary = await _run_role(work_msgs, base_tools, WRAP_UP_SEC, final=True) or summary

    for cand in (summary, session.final_message):
        if cand and not _is_aborted_reply(cand):
            return cand
    return "Completed engineering deliverables."


if __name__ == "__main__":
    taskbridge.run(solve)
