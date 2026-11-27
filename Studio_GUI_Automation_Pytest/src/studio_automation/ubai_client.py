"""UBAI artifact search + download for Mode B runTest binaries."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .binary_archive import (
    normalize_application_folder,
    normalize_board_folder,
    resolve_build_folder_for_archive,
    toolchain_from_build_folder,
)
from .configuration import (
    PROJECT_ROOT,
    UBAI_API_TOKEN,
    UBAI_BASE_URL,
    UBAI_DEFAULT_EXTENSION,
    UBAI_DEFAULT_STACK,
    UBAI_DOWNLOAD_ROOT,
    UBAI_SEARCH_PATH,
)


def _normalize_filters(ubai_cfg: dict | None, case: dict | None = None) -> dict[str, str]:
    """Build filter dict from case ubai block + settings defaults. No invented values."""
    case = case or {}
    cfg = dict(ubai_cfg or {})
    board = str(case.get("board") or "").strip()
    project_hint = str(case.get("project_hint") or "").strip()

    stack = str(cfg.get("stack") or UBAI_DEFAULT_STACK or "AIML").strip()
    branch = str(cfg.get("branch") or "").strip()
    build_number = str(cfg.get("build_number") or "").strip()
    target = str(cfg.get("target") or "").strip()
    if not target and board:
        target = f"brd{board.lower()}"
    compiler = str(cfg.get("compiler") or "").strip()
    extension = str(
        cfg.get("extension") or UBAI_DEFAULT_EXTENSION or ".s37"
    ).strip()
    if extension and not extension.startswith("."):
        extension = f".{extension}"
    # Local selection stem only — not sent in findAll body.
    app_name = str(cfg.get("app_name") or project_hint or "").strip()

    if not build_number:
        raise ValueError(
            "binary_source=ubai requires ubai.build_number in the test case YAML."
        )

    return {
        "stack": stack,
        "branch": branch,
        "build_number": build_number,
        "target": target,
        "compiler": compiler,
        "extension": extension,
        "app_name": app_name,
    }


def _auth_headers() -> dict[str, str]:
    headers = {"Accept": "application/json"}
    token = str(UBAI_API_TOKEN or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _http_json(url: str, method: str = "GET", body: dict | None = None) -> Any:
    data = None
    headers = _auth_headers()
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"UBAI HTTP {error.code} for {url}\n{detail}"
        ) from error
    except urllib.error.URLError as error:
        raise RuntimeError(f"UBAI request failed for {url}: {error}") from error

    if not raw.strip():
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError as error:
        raise RuntimeError(
            f"UBAI returned non-JSON from {url}: {raw[:500]}"
        ) from error


def _artifact_name(item: dict) -> str:
    for key in ("name", "file_name", "filename", "artifact", "path"):
        value = item.get(key)
        if value:
            return str(value)
    return ""


def _artifact_url(item: dict) -> str:
    for key in ("download_url", "url", "href", "uri"):
        value = item.get(key)
        if value:
            return str(value)
    return ""


def _artifact_metadata(item: dict) -> dict:
    meta = item.get("metadata")
    return meta if isinstance(meta, dict) else {}


def _as_artifact_list(payload: Any) -> list[dict]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    for key in ("artifacts", "results", "items", "data", "files", "hits"):
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
        if isinstance(value, dict):
            nested = (
                value.get("artifacts")
                or value.get("results")
                or value.get("items")
                or value.get("hits")
            )
            if isinstance(nested, list):
                return [item for item in nested if isinstance(item, dict)]
    return []


def _stem_candidates(stem: str) -> list[str]:
    """Normalized forms of app stem for local matching."""
    raw = str(stem or "").strip()
    if not raw:
        return []
    # Drop extension if YAML accidentally includes it.
    path = Path(raw)
    base = path.stem if path.suffix.lower() in {".s37", ".hex", ".bin"} else raw
    return [base, base.lower()]


def _metadata_app_name_values(meta: dict) -> list[str]:
    value = meta.get("app_name")
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v) for v in value if v is not None]
    return [str(value)]


def _stem_in_text(stem: str, text: str) -> bool:
    if not stem or not text:
        return False
    stem_l = stem.lower()
    text_l = text.lower()
    if stem_l == text_l:
        return True
    # Match path segments / filename stems: .../stem.s37 or stem as whole token.
    if stem_l in text_l:
        return True
    return False


def _item_matches_stem(item: dict, stem: str) -> bool:
    """True when stem is in metadata.app_name or hit.name."""
    candidates = _stem_candidates(stem)
    if not candidates:
        return False
    meta = _artifact_metadata(item)
    app_values = _metadata_app_name_values(meta)
    name = _artifact_name(item)
    for cand in candidates:
        for app_val in app_values:
            if _stem_in_text(cand, app_val):
                return True
        if _stem_in_text(cand, name):
            return True
        # Also allow Path(name).stem exact match.
        if name and Path(name).stem.lower() == cand.lower():
            return True
    return False


def search_ubai_artifacts(filters: dict[str, str]) -> list[dict]:
    """
    Search UBAI via POST /api/v1/findAll.

    Body shape (required by Silabs UBAI):
      {
        "extension": ".s37",
        "metadata": {
          "stack": ...,
          "branch": ...,
          "build_number": ...,
          "target": ...,
          "compiler": ...
        }
      }

    Do not send flat filters. Do not send app_name in the API body —
    select the stem locally after search.
    """
    base = str(UBAI_BASE_URL or "").strip().rstrip("/")
    if not base:
        raise RuntimeError(
            "UBAI base URL is not configured.\n"
            "Set UBAI_BASE_URL or ubai.base_url in config/settings.yaml."
        )

    extension = str(filters.get("extension") or ".s37").strip()
    metadata: dict[str, str] = {}
    for key in ("stack", "branch", "build_number", "target", "compiler"):
        value = str(filters.get(key) or "").strip()
        if value:
            metadata[key] = value

    body = {
        "extension": extension,
        "metadata": metadata,
    }

    search_path = str(UBAI_SEARCH_PATH or "/api/v1/findAll").strip()
    if not search_path.startswith("/"):
        search_path = f"/{search_path}"
    url = f"{base}{search_path}"
    print("UBAI search:", url)
    print("UBAI search body:", body)
    payload = _http_json(url, method="POST", body=body)
    artifacts = _as_artifact_list(payload)
    print(f"UBAI search returned {len(artifacts)} artifact(s)")
    if artifacts:
        sample = artifacts[0]
        print(
            "UBAI sample keys:",
            sorted(sample.keys()),
            "metadata keys:",
            sorted(_artifact_metadata(sample).keys()),
        )
    return artifacts


def select_ubai_artifact(artifacts: list[dict], filters: dict[str, str]) -> dict:
    """
    Locally pick the artifact whose stem matches metadata.app_name or hit.name.

    API search is by metadata (stack/branch/build/target/compiler) + extension only.
    """
    stem = str(filters.get("app_name") or "").strip()
    if not stem:
        raise RuntimeError(
            "UBAI local select requires ubai.app_name (or project_hint) as the "
            "artifact stem to match against metadata.app_name / name."
        )

    matched = [item for item in artifacts if _item_matches_stem(item, stem)]

    if not matched:
        sample_names = [_artifact_name(item) for item in artifacts[:10]]
        sample_apps = [
            _metadata_app_name_values(_artifact_metadata(item))
            for item in artifacts[:10]
        ]
        raise RuntimeError(
            "UBAI: no artifact matched stem "
            f"{stem!r} in metadata.app_name or name.\n"
            f"Filters: {filters}\n"
            f"Sample names (first 10): {sample_names}\n"
            f"Sample metadata.app_name (first 10): {sample_apps}"
        )

    if len(matched) > 1:
        names = [
            _artifact_name(item)
            or str(_metadata_app_name_values(_artifact_metadata(item)))
            or _artifact_url(item)
            for item in matched
        ]
        raise RuntimeError(
            "UBAI: multiple artifacts matched stem "
            f"{stem!r}; cannot uniquely select.\n"
            f"Matches: {names}"
        )
    return matched[0]


def _archive_dest_dir(case: dict, filters: dict[str, str]) -> Path:
    """
    <download_root>/<board>/<gcc|llvm>/<app>/

    Parent root comes from settings ubai.download_root (no build_number folder).
    """
    root = Path(UBAI_DOWNLOAD_ROOT)
    if not root.is_absolute():
        root = PROJECT_ROOT / root

    board = normalize_board_folder(case.get("board"))
    build_folder = resolve_build_folder_for_archive(
        build_folder=case.get("build_folder"),
        compiler=filters.get("compiler"),
    )
    toolchain = toolchain_from_build_folder(build_folder)
    app_folder = normalize_application_folder(
        application=(
            case.get("project_hint")
            or filters.get("app_name")
            or case.get("application")
        ),
    )
    return root / board / toolchain / app_folder


def download_ubai_artifact(
    artifact: dict,
    filters: dict[str, str],
    case: dict | None = None,
) -> Path:
    """Download artifact to <download_root>/<board>/<toolchain>/<app>/<file>."""
    case = case or {}
    url = _artifact_url(artifact)
    if not url:
        raise RuntimeError(
            f"UBAI artifact has no download URL: {artifact}"
        )
    if url.startswith("/"):
        base = str(UBAI_BASE_URL or "").strip().rstrip("/")
        url = f"{base}{url}"

    name = _artifact_name(artifact) or Path(urllib.parse.urlparse(url).path).name
    if not name:
        name = f"artifact{filters.get('extension') or '.s37'}"
    # Sanitize filename
    name = re.sub(r"[^\w.\-]+", "_", name)

    dest_dir = _archive_dest_dir(case, filters)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / name

    print(f"UBAI download:\n  url: {url}\n  dest: {dest}")
    request = urllib.request.Request(url, headers=_auth_headers(), method="GET")
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            payload = response.read()
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"UBAI download HTTP {error.code} for {url}\n{detail}"
        ) from error

    dest.write_bytes(payload)
    if dest.stat().st_size <= 0:
        raise RuntimeError(f"UBAI download produced empty file: {dest}")
    print(f"UBAI downloaded {dest.stat().st_size} bytes -> {dest}")
    return dest


def resolve_ubai_binary(case: dict) -> Path:
    """Search + download .s37 for a matrix case with binary_source=ubai."""
    filters = _normalize_filters(case.get("ubai"), case=case)
    print("UBAI filters:", filters)
    artifacts = search_ubai_artifacts(filters)
    artifact = select_ubai_artifact(artifacts, filters)
    print(
        "UBAI selected artifact:",
        _artifact_name(artifact) or _artifact_url(artifact),
    )
    return download_ubai_artifact(artifact, filters, case=case)
