# ple-harness: Initial Baseline Setup (In Progress)

- Repo: https://github.com/Nephys222/ple-harness
- Commit SHA: 01b52d8cca09ae1b21955e6fd6af4b589c1f25f4 *(update after committing the new harness files and `artifacts/`)*
- Primary model_api: `google-cloud/gemini-4-hydrogen`
- Other models tested: Pending (planned: `google-cloud/gemini-3.8-flash`, `google-cloud/claude-opus-5-5`)
- Dev score (29 tasks): Pending — baseline harness initialized; `eval/run.py` not yet executed

## 1. Insights & Failures (25 pts)
*Project is in initial setup. Baseline dev evaluation runs will be recorded here.*

- **Current State:** Initialized the `ple-harness` repository with the PLE WebSocket/MCP protocol bridge (`taskbridge.py`), OpenAI-compatible agent loop (`serve.py`), dependency manifest (`requirements.txt`), and `submission.yaml` targeting `google-cloud/gemini-4-hydrogen`.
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
The harness is structured around the official PLE evaluator–container WebSocket architecture:

- **Entry & Configuration (`submission.yaml`, `requirements.txt`):** Installs `openai==3.26.1` and `websockets==15.0.1` into `/opt/harness/venv` and launches `serve.py` with `COMPACT_AT_TOKENS=120000` and `REASONING_EFFORT=high`.
- **Control Loop (`serve.py`):** Streaming OpenAI-compatible tool-calling loop with automatic deadline-aware wrap-up, retry/backoff recovery, and context compaction over 6-hour runs.
- **Container & Tool Bridge (`taskbridge.py`):** Exposes container shell execution (`Session.exec`), file I/O (`Session.read_file`, `Session.write_file`), and local task MCP servers (`MCPClient` for documents, spreadsheets, email, CAD).
- **Modular Extensions (`harness/`):** Prepared package directory for upcoming engineering verification helpers, specialized prompts, and domain-specific tool wrappers.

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
