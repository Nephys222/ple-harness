# ple-harness: Streaming Multimodal & Domain-Gated Harness for Gemini 4 Neon

- Repo: https://github.com/Nephys222/ple-harness
- Commit SHA: *(update to `git rev-parse HEAD` after committing)*
- Primary model_api: `google-cloud/gemini-4-neon`
- Local models tested (per #757726): `openai-compatible/gpt-oss:20b` (Ollama), `openai-compatible/qwen3:14b` (Ollama), `gemini/gemini-3-flash-preview` (`kit check` smoke + MCP)
- Dev score (29 tasks): `0.000` across 2 usable local open-weight artifact tasks (`fire-test-validation-memo`, `landscape-sheet-revision`); 27 tasks unrun locally (Stage 2 evaluated on `google-cloud/gemini-4-neon`)
- Local `artifacts/` note: Committed `artifacts/` were generated locally using `openai-compatible/gpt-oss:20b` (`fire-test-validation-memo`, judged with `gemini-4-hydrogen`) and `openai-compatible/qwen3:14b` (`landscape-sheet-revision`, judged with `qwen3:14b`) per Kaggle Staff guidance (#757726), then `submission.yaml` was set to `google-cloud/gemini-4-neon` for Stage 2.

## 1. Insights & Failures (25 pts)
- **Truncated Tool-Call JSON Recovery:** Local Ollama (`gpt-oss:20b`) truncated a long `write_file` JSON payload mid-stream (`APIError: unexpected end of JSON input`). Adding mid-stream `APIError` retry + JSON truncation recovery nudges in `_call_model()` eliminated the crash.
- **Binary Office/PDF `read_file` Guard:** `qwen3:14b` initially called `read_file` on binary `.xlsx` and `.pdf` files, receiving raw `PK`/`%PDF-` bytes. Intercepting binary extensions (`.pdf`, `.xlsx`, `.xlsm`, `.docx`, `.pptx`, `.zip`, `.dwg`) with an explicit `bash` + `python3` parser hint fixed this behavior.
- **Autonomous Completion & No-Deliverables Guard:** Small open-weight models (`14B`–`20B`) tended to ask the user for missing files or exit with text summaries and `0` written deliverables. Adding `no_deliverables_reply` nudges and an explicit autonomous directive in `WORKER_SYSTEM` kept the loop running cleanly (`48` requests on `frame-extension-method`), though 14B–20B models still struggled with multi-file container paths.
- **Gemini 4 Streaming & Multimodal Vision:** Added `_StreamReply` to preserve `extra_content` (`thought_signature` on tool calls), native PNG/JPEG/GIF/WEBP `image_url` attachment in `read_file`, and `COMPACT_AT_TOKENS=450000` checkpoint summarization (`_summarize_middle_turns`) to utilize Gemini 4's 1M context window.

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

- **Entry & Configuration (`submission.yaml`, `requirements.txt`):** Installs `openai>=1.68.0` and `websockets>=14.0` into `/opt/harness/venv` and launches `serve.py` targeting `google-cloud/gemini-4-neon` (`COMPACT_AT_TOKENS=450000`, `MAX_OUTPUT_TOKENS=32000`, `LOG_LEVEL=info`).
- **Gemini-4 Streaming & Multimodal Control Loop (`serve.py`):** Streams Chat Completions via `_StreamReply` while preserving provider `extra_content` (`thought_signature` on tool calls), enforces `Feasible (G=1) -> Optimize (O')` design synthesis, supports native PNG/JPEG/GIF/WEBP visual inspection in `read_file`, triggers structured checkpoint summarization (`_summarize_middle_turns`) above `450k` tokens, and passes a written-file handover to the Cold-Read Verifier.
- **Container & Streamable-HTTP MCP Bridge (`taskbridge.py`):** Implements WebSocket protocol v1 (`Session.exec`, `read_file`, `write_file`) plus `MCPClient` (`2025-06-18`) with `Mcp-Session-Id` negotiation, JSON/SSE parsing, priority server ordering (`openproject_mcp`, `wiki_js_mcp`, `mysql`), and `search_mcp_tools`/`call_mcp_tool` routing when tool catalogs exceed 80 tools.
- **Stage-0 Isolation & Deliverable Gates (`serve.py`):** Captures an immutable Stage-0 `(size, mtime_ns)` snapshot to avoid auditing unchanged reference inputs, mirrors `/filesystem/*/output/submission.zip`, audits `DCR >= 0.95` and `MASKED-FAIL` discrepancies, checks final summaries for mixed SI/Imperial units, and enforces CSV/XLSX `Register`, `.ifc` 3D clash, and DOCX (`word/document.xml`) integrity gates.
- **Domain Verification & Solver Modules (`harness/`):**
  - `harness/physics.py`: Dimensional homogeneity checks, unit conversion, and physical boundary admissibility (`verify_units_and_bounds`).
  - `harness/engineering.py`: Cross-document trap scanning, `ClauseSpec` authority/supersession resolution (`Preliminary..AHJ_Letter`), mixed-unit audits, Neher-McGrath / voltage drop helpers, and 3D MEP tray AABB clash checks (`scan_engineering_traps`).
  - `harness/solvers.py`: Closed-form AISC 360 W-beam, NEC 75°C copper feeder, Swamee-Jain hydraulic LCC, civil cut/fill earthwork, ASCE 7-16 wind pressure, and Terzaghi 1D consolidation calculators (`run_engineering_calc`).
  - `harness/preflight.py`: Local Stage 2 `kit/spec.py` & `kit/export.py` parity auditor.

*Architecture diagram (Figure 2) and a step-by-step dev task walkthrough (vs. a practicing engineer's workflow) will be added once dev runs are complete.*

## 3. Cross-Model Generalizability (15 pts)
Local cross-model comparison across Ollama open-weight models and Google AI Studio `kit check`:

| model_api | Tasks Tested | Result / Behavior | Notes |
|:- |:-: |:- |:- |
| `gemini/gemini-3-flash-preview` | `kit check` (`smoke` + `mcp`) | **PASS** (`58 s` smoke / `198 s` mcp) | `16,568` in / `158` out (smoke); `24,404` in / `277` out (mcp) |
| `openai-compatible/gpt-oss:20b` | `wind-diaphragm-shear`, `fire-test-validation-memo`, Batch 1 | `0.000` (`234–601 s`) | Clean execution; struggled to write target archive paths; `fire-test-validation-memo` judged `ok` via `gemini-4-hydrogen` |
| `openai-compatible/qwen3:14b` | `landscape-sheet-revision`, `frame-extension-method` | `0.000` (`457–1811 s`) | Followed structured JSON judge rubric cleanly (`landscape-sheet-revision` `ok`); struggled with nested container paths |
| `google-cloud/gemini-4-neon` | Vertex AI Express Mode (`HTTP 200`) | **Stage 2 Target** | Top-ranked sponsored model on `ple-bench.com` (`0.525` peak / `0.507` native); `_GEMINI_4_RE` + `PLE_MIN_CALL_INTERVAL_SEC` pacer supported |
| `google-cloud/gemini-4-hydrogen` | `kit validate` + Vertex AI proxy | Verified (`HTTP 200`) | Earlier target; Vertex AI Express Mode hit `429` on multi-turn `wind-diaphragm-shear` |

## 4. Efficiency & Scaling (20 pts)
- Local `eval/run.py` runs execute sequentially (`--trials 1`) on Apple Silicon (`24 GB` RAM, `DOCKER_DEFAULT_PLATFORM=linux/amd64`) in ~4–30 min/task depending on turn count (`15–48` requests).
- For Stage 2 on `google-cloud/gemini-4-hydrogen`, `PLAN_SHARE=0.08`, `CHECK_SHARE=0.18`, `WRAP_UP_SEC=240`, and `COMPACT_AT_TOKENS=450000` reserve 74% of the 6h budget for the Worker while condensing older turns via `_summarize_middle_turns` instead of blind truncation.

## 5. Reproducibility (15 pts)
- **Validated Checks:**
  - `uv run python -m kit validate ../ple-harness` → `ok: ple-harness, google-cloud/gemini-4-hydrogen (Gemini 4 Hydrogen); egress none`
  - `uv run python -m kit artifacts ../ple-harness` → exits `0` (`2 of 29 dev tasks usable`: `fire-test-validation-memo`, `landscape-sheet-revision`; expected warning that `submission.yaml` was switched to `google-cloud/gemini-4-hydrogen` after local artifact generation per #757726)
  - `python3 -m py_compile` passes on `serve.py`, `taskbridge.py`, and all `harness/*.py` modules.
