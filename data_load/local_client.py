"""
local_client.py — drop-in replacement for drive_client for local folder testing.

Mirrors drive_client's function signatures (list_input_files, download_file,
move_to_processed) while using SHA-256 content hashes for idempotent file IDs
(INV-06) and collision-safe archival into local_processed/.
"""

import hashlib
import os
import shutil

LOCAL_INPUT_DIR = "local_input"
LOCAL_PROCESSED_DIR = "local_processed"


def compute_file_sha256(file_path: str) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of a file's raw contents."""
    hasher = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def get_drive_service():
    """No-op for local mode."""
    os.makedirs(LOCAL_INPUT_DIR, exist_ok=True)
    os.makedirs(LOCAL_PROCESSED_DIR, exist_ok=True)
    return None


def list_input_files(service=None) -> list[dict]:
    """
    Mimics Drive file metadata shape with content-based file_id:
      {"id": "sha256:<digest>", "name": filename, "path": full_path}

    Two different PDFs sharing similar names (e.g. Resumen.pdf / Resumen (1).pdf)
    receive distinct file_ids, while re-dropping the identical PDF under another
    copy name produces the exact same file_id and is idempotently skipped (INV-06).
    """
    files = []
    if not os.path.exists(LOCAL_INPUT_DIR):
        return files
    for name in sorted(os.listdir(LOCAL_INPUT_DIR)):
        full_path = os.path.join(LOCAL_INPUT_DIR, name)
        if os.path.isfile(full_path) and name.lower().endswith(".pdf"):
            digest = compute_file_sha256(full_path)
            files.append({
                "id": f"sha256:{digest}",
                "name": name,
                "path": full_path,
            })
    return files


def _resolve_input_file(
    file_id: str,
    *,
    file_name: str | None = None,
    src_path: str | None = None,
) -> tuple[str, str]:
    """Resolve (source_path, filename) for SHA-256 IDs, explicit paths, or legacy filenames."""
    if src_path and os.path.isfile(src_path):
        return src_path, file_name or os.path.basename(src_path)

    if file_name:
        candidate = os.path.join(LOCAL_INPUT_DIR, file_name)
        if os.path.isfile(candidate):
            return candidate, file_name

    if file_id and not file_id.startswith("sha256:"):
        direct = os.path.join(LOCAL_INPUT_DIR, file_id)
        if os.path.isfile(direct):
            return direct, os.path.basename(direct)

    if file_id and file_id.startswith("sha256:") and os.path.exists(LOCAL_INPUT_DIR):
        for name in sorted(os.listdir(LOCAL_INPUT_DIR)):
            full_path = os.path.join(LOCAL_INPUT_DIR, name)
            if os.path.isfile(full_path) and f"sha256:{compute_file_sha256(full_path)}" == file_id:
                return full_path, name

    raise FileNotFoundError(
        f"Local input file not found for file_id='{file_id}'"
        + (f", file_name='{file_name}'" if file_name else "")
    )


def download_file(
    service,
    file_id: str,
    dest_path: str,
    file_name: str | None = None,
) -> None:
    resolved_src, _ = _resolve_input_file(file_id, file_name=file_name)
    shutil.copy(resolved_src, dest_path)


def move_to_processed(
    service,
    file_id: str,
    file_name: str | None = None,
    src_path: str | None = None,
    processed_dir: str | None = None,
) -> str:
    """
    Move a processed input file into local_processed/ without overwriting existing files.

    If local_processed/<name> already exists, appends _<short_hash> before the
    extension (and an incrementing counter if that path also exists).
    """
    target_dir = processed_dir or LOCAL_PROCESSED_DIR
    os.makedirs(target_dir, exist_ok=True)

    resolved_src, resolved_name = _resolve_input_file(
        file_id,
        file_name=file_name,
        src_path=src_path,
    )
    digest = (
        file_id.split(":", 1)[1]
        if file_id and file_id.startswith("sha256:")
        else compute_file_sha256(resolved_src)
    )
    short_hash = digest[:8]

    dest_path = os.path.join(target_dir, resolved_name)
    if os.path.exists(dest_path):
        stem, ext = os.path.splitext(resolved_name)
        candidate = os.path.join(target_dir, f"{stem}_{short_hash}{ext}")
        counter = 1
        while os.path.exists(candidate):
            candidate = os.path.join(target_dir, f"{stem}_{short_hash}_{counter}{ext}")
            counter += 1
        dest_path = candidate

    shutil.move(resolved_src, dest_path)
    return dest_path