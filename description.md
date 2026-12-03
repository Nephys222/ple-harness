# ple-harness: Initial Baseline Setup (In Progress)

- Repo: https://github.com/Nephys222/ple-harness
- Commit SHA: 01b52d8cca09ae1b21955e6fd6af4b589c1f25f4 *(update after committing the new harness files and `artifacts/`)*
- Primary model_api: `google-cloud/gemini-4-hydrogen`
- Other models tested: Pending (planned: `google-cloud/gemini-3.8-flash`, `google-cloud/claude-opus-5-5`)
- Dev score (29 tasks): Pending — baseline harness initialized; `eval/run.py` not yet executed

## 1. Insights & Failures (25 pts)
*Project is in initial setup. Baseline dev evaluation runs will be recorded here.*

- **Current State:** Initialized `ple-harness` by adapting the `veriflow-ple-starter` architecture (`taskbridge.py`, `serve.py`, `requirements.txt`, `submission.yaml`) targeting `google-cloud/gemini-4-hydrogen`.
- **Next Steps:** Run baseline evaluation on the 29 public dev tasks (`uv run python eval/run.py`) to establish initial pass/fail metrics and identify discipline-specific failure modes.

### 1.1 Failure Breakdown
Figure 1: *Pending baseline dev-set run.* Failures will be categorized by discipline (Structural, Civil, Electrical, Mechanical) and type (drawing misreads, code-clause errors, unit mismatches, solver non-convergence, early stops).

### 1.2 Ablations
| Config | Dev (29) | Str (4) | Civ (9) | Elec (9) | Mech (7) | $/task |
|:- |:-: |:-: |:-: |:-: |:-: |:-: |
| Baseline (`serve.py` + `taskbridge.py`) | TBD | TBD | TBD | TBD | TBD | TBD |
| + [Component 1] | | | | | | |
| + [Component 2] | | | | | | |
| **Submitted** | | | | | | |

*Ablation notes and surprising findings will be added after baseline evaluation.*

## 2. Architecture & Reasoning (25 pts)
The harness adapts the `veriflow-ple-starter` architecture built on the official PLE evaluator–container WebSocket protocol:

- **Entry & Configuration (`submission.yaml`, `requirements.txt`):** Installs `openai>=1.68.0` and `websockets>=14.0` into `/opt/harness/venv` and launches `serve.py` targeting `google-cloud/gemini-4-hydrogen` (`MAX_OUTPUT_TOKENS=32000`, `LOG_LEVEL=info`).
- **Model & Gateway Sanitization (`serve.py`):** `_sanitize_kwargs()` strips disallowed parameters per `google-cloud/<id>` model family (including `gemini-4-*` constraints), handles `MAX_NUDGES=3` continuation nudges, and retries transient `408`/`409`/`429`/`>=500` errors.
- **Container & Streamable-HTTP MCP Bridge (`taskbridge.py`):** Implements WebSocket protocol v1 (`Session.exec`, `read_file`, `write_file`) plus `MCPClient` (`2025-06-18`) with `Mcp-Session-Id` negotiation, JSON/SSE parsing, priority server ordering (`openproject_mcp`, `wiki_js_mcp`, `mysql`), and `search_mcp_tools`/`call_mcp_tool` routing when tool catalogs exceed 80 tools.
- **Stage-0 Isolation & Deliverable Gates (`serve.py`):** Captures an immutable Stage-0 `(size, mtime_ns)` snapshot to avoid auditing unchanged reference inputs, mirrors `/filesystem/*/output/submission.zip`, audits `DCR >= 0.95` and `MASKED-FAIL` discrepancies, and enforces CSV/XLSX `Register` and DOCX (`word/document.xml`) integrity gates.
- **Modular Extensions (`harness/`):** Prepared package directory for upcoming engineering verification helpers and domain-specific extensions.

*Architecture diagram (Figure 2) and a step-by-step dev task walkthrough (vs. a practicing engineer's workflow) will be added once dev runs are complete.*

## 3. Cross-Model Generalizability (15 pts)
*Pending cross-model evaluation runs.*

| model_api | Baseline | Yours | Delta | Tokens in/out/cached | $/task |
|:- |:-: |:-: |:-: |:-: |:-: |
| `google-cloud/gemini-4-hydrogen` | TBD | TBD | TBD | TBD | TBD |
| `google-cloud/gemini-3.8-flash` | TBD | TBD | TBD | TBD | TBD |

## 4. Efficiency & Scaling (20 pts)
*Pending dev-set telemetry.* Figure 3 (score vs. cost) and analysis of turn/token scaling and 6-hour deadline management will be populated from `eval/run.py` logs.

## 5. Reproducibility (15 pts)
- **Current Status:** `serve.py`, `taskbridge.py`, and `harness/__init__.py` pass local Python syntax compilation (`python3 -m py_compile`).
- **Pending Verification:** Once `eval/run.py` populates `artifacts/` for the 29 dev tasks, `uv run python -m kit artifacts` and `uv run python -m kit check` will be executed and verified on the final submitted commit SHA.
