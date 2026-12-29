"""
main.py — monthly run entry point using IntakeOrchestrator.

Flow:
    Runs the 5-step Intake Orchestrator (Task 0 -> 1 -> 2 -> 3 -> 4) for all
    input statement PDFs.
"""

import argparse
import os
import tempfile

from dotenv import load_dotenv

from data_load import download_model, local_client, run_intake, sync_transaction_vectors
try:
    from data_load import drive_client
except ImportError:  # pragma: no cover - optional when running local-only mode
    drive_client = None
from db import db

load_dotenv()

DATA_SOURCE = os.environ.get("DATA_SOURCE", "drive").lower()
source = local_client if DATA_SOURCE == "local" else drive_client

LOCAL_INPUT_DIR = "local_input"
LOCAL_PROCESSED_DIR = "local_processed"


def ensure_local_dirs() -> None:
    os.makedirs(LOCAL_INPUT_DIR, exist_ok=True)
    os.makedirs(LOCAL_PROCESSED_DIR, exist_ok=True)


def skipped_note(result: dict) -> str:
    skipped = result.get("transactions_skipped", 0)
    note = f", {skipped} skipped as already stored" if skipped else ""
    duplicates = (result.get("transfers") or {}).get("duplicates_removed", 0)
    return note + (f", {duplicates} duplicates of another file removed" if duplicates else "")


def process_single_file(service, file_meta: dict) -> None:
    file_id = file_meta["id"]
    file_name = file_meta["name"]

    with db.fresh_connection() as conn:
        db.init_db(conn)
        if db.is_file_processed(conn, file_id):
            print(f"[SKIP] Already loaded: {file_name}")
            return

    if DATA_SOURCE == "drive":
        with tempfile.TemporaryDirectory() as tmp_dir:
            pdf_path = os.path.join(tmp_dir, file_name)
            try:
                source.download_file(service, file_id, pdf_path)
            except Exception as e:
                with db.fresh_connection() as conn:
                    db.log_error(conn, file_name, "download", str(e))
                print(f"[ERROR] Download failed for {file_name}: {e}")
                return

            try:
                result = run_intake(pdf_path, file_id=file_id, filename=file_name)
                print(f"[OK] Processed {file_name}: {result['transactions_written']} transactions ({result['status']}){skipped_note(result)}")
            except Exception as e:
                with db.fresh_connection() as conn:
                    db.log_error(conn, file_name, "intake_orchestrator", str(e))
                print(f"[ERROR] Intake failed for {file_name}: {e}")
                return

            try:
                source.move_to_processed(service, file_id)
            except Exception as e:
                with db.fresh_connection() as conn:
                    db.log_error(conn, file_name, "drive_move", str(e))
                print(f"[WARN] Loaded but failed to move file in Drive: {file_name}: {e}")
                return
    else:
        ensure_local_dirs()
        local_path = file_meta.get("path") or os.path.join(LOCAL_INPUT_DIR, file_name)
        if not os.path.exists(local_path):
            with db.fresh_connection() as conn:
                db.log_error(conn, file_name, "local_file_missing", f"Local file missing: {local_path}")
            print(f"[WARN] Skipped missing local file: {file_name}")
            return

        if not file_id or not file_id.startswith("sha256:"):
            file_id = f"sha256:{local_client.compute_file_sha256(local_path)}"
            with db.fresh_connection() as conn:
                db.init_db(conn)
                if db.is_file_processed(conn, file_id):
                    print(f"[SKIP] Already loaded: {file_name}")
                    return

        try:
            result = run_intake(local_path, file_id=file_id, filename=file_name)
            print(f"[OK] Processed {file_name}: {result['transactions_written']} transactions ({result['status']}){skipped_note(result)}")
        except Exception as e:
            with db.fresh_connection() as conn:
                db.log_error(conn, file_name, "intake_orchestrator", str(e))
            print(f"[ERROR] Intake failed for {file_name}: {e}")
            return

        try:
            processed_dir = (
                LOCAL_PROCESSED_DIR
                if LOCAL_PROCESSED_DIR != "local_processed"
                else None
            )
            local_client.move_to_processed(
                service,
                file_id,
                file_name=file_name,
                src_path=local_path,
                processed_dir=processed_dir,
            )
        except Exception as e:
            with db.fresh_connection() as conn:
                db.log_error(conn, file_name, "local_move", str(e))
            print(f"[WARN] Loaded but failed to move local file: {file_name}: {e}")
            return


def reprocess_local_files() -> None:
    """Re-read archived local statements and add only the movements that are missing."""
    ensure_local_dirs()
    names = sorted(n for n in os.listdir(LOCAL_PROCESSED_DIR) if n.lower().endswith(".pdf"))
    if not names:
        print(f"No statements found in {LOCAL_PROCESSED_DIR}/.")
        return
    for name in names:
        path = os.path.join(LOCAL_PROCESSED_DIR, name)
        file_id = f"sha256:{local_client.compute_file_sha256(path)}"
        try:
            result = run_intake(path, file_id=file_id, filename=name, reprocess=True)
            print(
                f"[OK] Reprocessed {name}: {result['transactions_written']} added, "
                f"{result['transactions_skipped']} already stored"
            )
        except Exception as e:
            with db.fresh_connection() as conn:
                db.log_error(conn, name, "reprocess", str(e))
            print(f"[ERROR] Reprocess failed for {name}: {e}")


def refresh_search(download: bool) -> None:
    """Bring the search vectors up to date, downloading the MiniLM model first if asked."""
    if download:
        print("Downloading the search model (once, free)...")
        try:
            download_model()
        except Exception as e:
            print(f"[ERROR] The model could not be downloaded; search keeps working without it: {e}")
            return
    with db.fresh_connection() as conn:
        result = sync_transaction_vectors(conn)
    encoder = "MiniLM" if result["backend"] == "sentence_transformers" else "the built-in encoder"
    print(f"[OK] Search uses {encoder}: {result['updated']} movements updated.")


def load_files(service) -> None:
    ensure_local_dirs()
    files = source.list_input_files(service)
    if not files:
        print(f"No files found to load ({DATA_SOURCE} mode).")
        return

    print(f"Found {len(files)} file(s) to load ({DATA_SOURCE} mode).")
    for file_meta in files:
        process_single_file(service, file_meta)


def main() -> None:
    parser = argparse.ArgumentParser(description="Finance Agent Intake Runner")
    parser.add_argument(
        "mode",
        nargs="?",
        default="load",
        choices=["load", "all", "reprocess", "refresh-search", "download-model"],
        help="load: load new statements; reprocess: re-read local_processed/ and add missing movements; "
        "refresh-search: bring search up to date; download-model: download MiniLM and use it in search",
    )
    args = parser.parse_args()

    # Ensure database file & tables are initialized unconditionally on start
    with db.fresh_connection() as conn:
        db.init_db(conn)

    if args.mode == "reprocess":
        reprocess_local_files()
        return

    if args.mode in ("refresh-search", "download-model"):
        refresh_search(download=args.mode == "download-model")
        return

    service = source.get_drive_service() if DATA_SOURCE == "drive" else None
    load_files(service)


if __name__ == "__main__":
    main()
