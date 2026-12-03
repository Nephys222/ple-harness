"""Local Stage 2 parity and pre-submission preflight auditor for ple-harness.

Adapts the notebook's Section 10/12 checks (`kit/spec.py` and `kit/export.py` parity)
using pure Python stdlib so it runs in any environment without extra dependencies.
"""

from __future__ import annotations

import hashlib
import json
import re
import stat
from pathlib import Path
from typing import Any

SPONSORED_MODELS = frozenset(
    {
        "google-cloud/gemini-4-argon",
        "google-cloud/gemini-4-carbon",
        "google-cloud/gemini-4-neon",
        "google-cloud/gemini-4-hydrogen",
        "google-cloud/gemini-3.8-flash",
        "google-cloud/gemini-3.1-pro-preview",
        "google-cloud/claude-opus-5-5",
        "google-cloud/gpt-oss-120b",
        "google-cloud/glm-5.2",
        "google-cloud/gemma-4-26b",
        "google-cloud/llama-4-maverick",
    }
)

_EXCLUDED_TOP_RE = re.compile(r"^\..*|^(?:artifacts|runs|logs|tmp|__pycache__)$")
_IGNORED_PREFIXES = (".git/", "artifacts/", "runs/", ".venv/")
_DOC_RE = re.compile(r"^(?:README(?:\..*)?|description\.md|LICENSE|CHANGELOG(?:\..*)?)$", re.I)
_HOST_PATH_RE = re.compile(r"['\"](?:/home/|/Users/|C:\\\\Users\\\\)[^'\"]+['\"]")
_SECRET_RE = re.compile(r"(?:KGAT_[0-9a-fA-F]{20,}|AIza[0-9A-Za-z_-]{25,}|sk-[A-Za-z0-9_-]{20,})")


def _git_blob_sha1(raw: bytes) -> str:
    header = f"blob {len(raw)}\0".encode("utf-8")
    return hashlib.sha1(header + raw).hexdigest()


def _parse_simple_yaml(yaml_text: str) -> dict[str, Any]:
    """Parse top-level submission.yaml keys cleanly without requiring PyYAML."""
    try:
        import yaml  # type: ignore[import-not-found]

        loaded = yaml.safe_load(yaml_text)
        if isinstance(loaded, dict):
            return loaded
    except ImportError:
        pass

    data: dict[str, Any] = {}
    for line in yaml_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or line.startswith((" ", "\t")):
            continue
        if ":" in stripped:
            k, v = stripped.split(":", 1)
            data[k.strip()] = v.strip().strip("'\"")
    return data


def validate_submission_spec(yaml_text: str, *, require_sponsored: bool = True) -> tuple[bool, str, list[str]]:
    """Validate submission.yaml against PLE Stage 2 rules."""
    data = _parse_simple_yaml(yaml_text)
    errs: list[str] = []
    if not data.get("name"):
        errs.append("missing 'name' in submission.yaml")
    if not data.get("serve"):
        errs.append("missing 'serve' command in submission.yaml")

    api = str(data.get("model_api") or "").strip()
    burl = data.get("model_base_url")
    if api.startswith("google-cloud/"):
        if burl is not None:
            errs.append("model_base_url forbidden for google-cloud/<id>")
        if require_sponsored and api not in SPONSORED_MODELS:
            errs.append(f"unsponsored model_api {api!r}")
    else:
        errs.append(f"Stage 2 requires a google-cloud/<id> model_api, got {api!r}")
    return len(errs) == 0, api, errs


def compute_harness_digests(bundle_dir: Path) -> dict[str, str]:
    """Compute git-entry style digests matching kit/export.py."""
    out: dict[str, str] = {}
    for p in sorted(bundle_dir.rglob("*")):
        if not p.is_file() or p.is_symlink():
            continue
        rel = p.relative_to(bundle_dir).as_posix()
        top = rel.split("/", 1)[0]
        if ("/" in rel and _EXCLUDED_TOP_RE.fullmatch(top)) or rel.startswith(_IGNORED_PREFIXES):
            continue
        if p.name == ".env" or p.name.endswith((".pyc", ".pyo", ".pdf", ".DS_Store")):
            continue
        raw = p.read_bytes()
        fmode = "100755" if (p.stat().st_mode & stat.S_IXUSR) else "100644"
        out[rel] = f"{fmode} {_git_blob_sha1(raw)}"
    return out


def compute_harness_tree(bundle_dir: Path) -> str:
    """Compute deterministic SHA-256 tree digest of harness files."""
    entries = compute_harness_digests(bundle_dir)
    h = hashlib.sha256()
    for rel, entry_val in sorted(entries.items(), key=lambda kv: kv[0].encode("utf-8")):
        h.update(f"{entry_val} {rel}\n".encode("utf-8"))
    return h.hexdigest()


def run_preflight(bundle_dir: Path) -> dict[str, Any]:
    """Run all local Stage 2 preflight checks on bundle_dir."""
    spec_path = bundle_dir / "submission.yaml"
    if not spec_path.exists():
        return {"ok": False, "errors": ["submission.yaml not found"]}

    spec_ok, model_api, spec_errs = validate_submission_spec(spec_path.read_text(encoding="utf-8"))
    errors = list(spec_errs)
    warnings: list[str] = []

    host_leaks: list[str] = []
    secret_leaks: list[str] = []
    for pyf in sorted(bundle_dir.rglob("*.py")):
        rel = pyf.relative_to(bundle_dir).as_posix()
        if rel.startswith(_IGNORED_PREFIXES):
            continue
        txt = pyf.read_text(encoding="utf-8", errors="ignore")
        if _HOST_PATH_RE.search(txt):
            host_leaks.append(rel)
        if _SECRET_RE.search(txt):
            secret_leaks.append(rel)

    if host_leaks:
        errors.append(f"hardcoded host paths in: {host_leaks}")
    if secret_leaks:
        errors.append(f"potential API key/token leak in: {secret_leaks}")

    cur_entries = compute_harness_digests(bundle_dir)
    tree_sha256 = compute_harness_tree(bundle_dir)

    manifest_path = bundle_dir / "artifacts" / "manifest.json"
    manifest_status = "pending (eval/run.py not yet run)"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        h_meta = manifest.get("harness") or {}
        m_api = str(h_meta.get("model_api") or "")
        if m_api != model_api:
            errors.append(f"manifest model_api {m_api!r} != submission.yaml {model_api!r}")
        rec_files = h_meta.get("files") or {}
        changed = [
            k
            for k in sorted(set(cur_entries) | set(rec_files))
            if cur_entries.get(k) != str(rec_files.get(k, "")).strip() and not _DOC_RE.fullmatch(Path(k).name)
        ]
        if changed:
            errors.append(f"harness code drifted since artifacts/manifest.json: {changed}")
            manifest_status = "drifted"
        else:
            manifest_status = "matched"
    else:
        warnings.append("artifacts/manifest.json missing; run eval/run.py before final submission")

    return {
        "ok": spec_ok and not errors,
        "model_api": model_api,
        "tree_sha256": tree_sha256,
        "tracked_files": len(cur_entries),
        "manifest_status": manifest_status,
        "warnings": warnings,
        "errors": errors,
    }


if __name__ == "__main__":
    result = run_preflight(Path(__file__).resolve().parent.parent)
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["ok"] else 1)
