import hashlib
import logging
import os
import re
import shutil
import sqlite3
import sys
import threading
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

try:
    from werkzeug.utils import secure_filename
except ImportError:  # pragma: no cover - fallback when werkzeug is not installed
    def secure_filename(filename: str) -> str:
        name = Path(filename or "").name
        name = re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("._")
        return name or "upload.pdf"

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

logger = logging.getLogger("web_app.processor")

# Loaded up front: importing it from two first requests at once can deadlock
import data_analysis  # noqa: F401
from data_load import run_intake
from data_load.categorize import (
    CATEGORY_TO_MACRO_GROUP,
    MACRO_GROUP_LEISURE,
    MACRO_GROUP_NEEDS,
    MACRO_GROUP_SAVINGS,
    detect_category_rule_conflicts,
    normalize_merchant,
    reapply_category_rules,
    resolve_category_flow_type,
)
from data_load.duplicates import clean_duplicates, find_duplicates
from data_load.embeddings import encode_transaction, sync_transaction_vectors
from data_load.transfers import reconcile_transfers, triage_group
from data_load.project_invoices import read_project_pdf
from data_analysis.projects import get_projects_overview
from db import db

DEFAULT_UPLOAD_FOLDER = ROOT_DIR / "uploaded_pdfs"


def _resolve_upload_folder() -> Path:
    env_folder = (os.environ.get("UPLOAD_FOLDER") or "").strip()
    if env_folder:
        candidate = Path(env_folder)
        return candidate if candidate.is_absolute() else (ROOT_DIR / candidate)
    return DEFAULT_UPLOAD_FOLDER


UPLOAD_FOLDER = _resolve_upload_folder()
PROCESSED_FOLDER = UPLOAD_FOLDER / "processed"
UPLOAD_FOLDER.mkdir(parents=True, exist_ok=True)
PROCESSED_FOLDER.mkdir(parents=True, exist_ok=True)

ALLOWED_OVERRIDE_FIELDS = frozenset(
    {"category", "macro_group", "flow_type", "excluded_from_budget", "notes", "investment_id"}
)
ALLOWED_PDF_MIMETYPES = frozenset(
    {"application/pdf", "application/x-pdf", "application/octet-stream", ""}
)
_SAFE_FILE_ID_RE = re.compile(r"^[A-Za-z0-9-]+$")

_JOBS_LOCK = threading.Lock()
_INTAKE_JOBS: dict[str, dict] = {}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def init_db(db_path: str | None = None) -> None:
    logger.info("Initializing database connection & schemas...")
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)


def _validate_file_id(file_id: str) -> str:
    if not isinstance(file_id, str):
        raise ValueError("Invalid file_id.")
    cleaned = file_id.strip()
    if (
        not cleaned
        or "/" in cleaned
        or "\\" in cleaned
        or ".." in cleaned
        or not _SAFE_FILE_ID_RE.match(cleaned)
    ):
        raise ValueError("Invalid file_id.")
    return cleaned


def validate_pdf_upload(file_storage) -> None:
    """Validate uploaded file extension, MIME type, and %PDF- magic header."""
    if file_storage is None:
        raise ValueError("No file selected for upload.")

    filename = (getattr(file_storage, "filename", None) or "").strip()
    if not filename:
        raise ValueError("No file selected for upload.")
    if not filename.lower().endswith(".pdf"):
        raise ValueError("Only PDF files (.pdf) are allowed.")

    raw_mime = (getattr(file_storage, "mimetype", None) or "").strip().lower()
    mime_base = raw_mime.split(";", 1)[0].strip()
    if mime_base not in ALLOWED_PDF_MIMETYPES:
        raise ValueError(
            f"Unsupported MIME type '{mime_base}'. Only PDF files are allowed."
        )

    stream = getattr(file_storage, "stream", None)
    if stream is None:
        raise ValueError("Uploaded file stream is missing.")

    pos = stream.tell() if hasattr(stream, "tell") else 0
    header = stream.read(5)
    if hasattr(stream, "seek"):
        stream.seek(pos)
    if isinstance(header, str):
        header = header.encode("latin-1", errors="ignore")
    if header != b"%PDF-":
        raise ValueError(
            "Uploaded file is not a valid PDF document (missing %PDF- header)."
        )


def save_uploaded_pdf(file_storage, file_id: str) -> str:
    clean_id = _validate_file_id(file_id)
    UPLOAD_FOLDER.mkdir(parents=True, exist_ok=True)
    filename = secure_filename(file_storage.filename)
    if not filename.lower().endswith(".pdf"):
        filename = f"{filename}.pdf" if filename else "upload.pdf"
    dest_filename = f"{clean_id}_{filename}"
    dest_path = UPLOAD_FOLDER / dest_filename
    file_storage.save(dest_path)
    logger.info(f"Saved PDF '{filename}' to path: {dest_path}")
    return str(dest_path)


def get_uploaded_pdf_path(file_id: str, *, include_processed: bool = False) -> Path:
    clean_id = _validate_file_id(file_id)
    upload_root = UPLOAD_FOLDER.resolve()
    matches = [
        p
        for p in UPLOAD_FOLDER.glob(f"{clean_id}_*")
        if p.is_file() and p.resolve().parent == upload_root
    ]
    if not matches and include_processed:
        processed_root = PROCESSED_FOLDER.resolve()
        matches = [
            p
            for p in PROCESSED_FOLDER.glob(f"{clean_id}_*")
            if p.is_file() and p.resolve().parent == processed_root
        ]
    if not matches:
        logger.error(f"File ID {clean_id} not found in upload directory: {UPLOAD_FOLDER}")
        raise FileNotFoundError(f"Uploaded file with ID {clean_id} not found.")
    return matches[0]


def is_uploaded_pdf_pending(file_id: str) -> bool:
    """Return True only when file_id exists in UPLOAD_FOLDER and has not yet been processed."""
    try:
        get_uploaded_pdf_path(file_id, include_processed=False)
        return True
    except (FileNotFoundError, ValueError):
        return False


def get_uploaded_pdf_name(file_id: str) -> str:
    path = get_uploaded_pdf_path(file_id, include_processed=True)
    return path.name.split("_", 1)[1]


def get_uploaded_pdf_info(file_id: str) -> dict:
    path = get_uploaded_pdf_path(file_id, include_processed=True)
    filename = path.name.split("_", 1)[1]
    is_processed = path.resolve().parent == PROCESSED_FOLDER.resolve()
    return {
        "file_name": filename,
        "file_path": str(path),
        "status": "processed" if is_processed else "pending",
    }


def find_source_pdf(name: str) -> Path | None:
    """Find a stored PDF by its exact name, with or without the upload ID before it."""
    wanted = Path(name).name
    if not wanted.lower().endswith(".pdf"):
        return None
    with_upload_id = None
    for root in dict.fromkeys([
        ROOT_DIR / "local_processed", UPLOAD_FOLDER, ROOT_DIR / "uploaded_pdfs",
    ]):
        for path in sorted(root.rglob("*")) if root.is_dir() else ():
            if not path.is_file():
                continue
            if path.name == wanted:
                return path
            upload_id, _, original = path.name.partition("_")
            if original == wanted and _SAFE_FILE_ID_RE.match(upload_id):
                with_upload_id = with_upload_id or path
    return with_upload_id


def _intake_message(verb: str, filename: str, result: dict) -> str:
    message = f"{verb} {filename}: {result.get('transactions_written', 0)} transactions committed"
    skipped = result.get("transactions_skipped", 0)
    if skipped:
        message += f", {skipped} skipped because they were already stored"
    exchanges = result.get("currency_exchanges", 0)
    if exchanges:
        message += f", {exchanges} dollar exchanges read"
    duplicates = (result.get("transfers") or {}).get("duplicates_removed", 0)
    if duplicates:
        message += f", {duplicates} duplicates of another file removed"
    return message + "."


_DUPLICATE_FIELDS = (
    "id", "bank", "card_network", "close_date", "date", "description", "amount", "currency",
    "category", "file_name",
)


def _duplicate_view(row: dict) -> dict:
    return {field: row.get(field) for field in _DUPLICATE_FIELDS}


def get_duplicates(*, db_path: str | None = None) -> dict:
    """List duplicates that can be removed now, unclear pairs, and past removals."""
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        found = find_duplicates(conn)
        removed = db.list_removed_duplicates(conn)
    return {
        **{
            kind: [{"keep": _duplicate_view(a), "extra": _duplicate_view(b)} for a, b in pairs]
            for kind, pairs in found.items()
        },
        "removed": [{**item, "transaction": _duplicate_view(item["transaction"])} for item in removed],
    }


def _change_duplicates(change, db_path: str | None) -> None:
    """Apply a change and re-evaluate transfers in one transaction."""
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        conn.execute("BEGIN TRANSACTION")
        try:
            change(conn)
            reconcile_transfers(conn)
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def remove_all_duplicates(*, db_path: str | None = None) -> dict:
    counts: list[int] = []
    _change_duplicates(lambda conn: counts.append(clean_duplicates(conn)), db_path)
    return {"removed_count": counts[0], **get_duplicates(db_path=db_path)}


def resolve_duplicate(payload: dict, *, db_path: str | None = None) -> dict:
    """Settle one unclear pair: action "remove" deletes extra_id, "keep" keeps both."""
    action = payload.get("action") if isinstance(payload, dict) else None
    if action not in ("remove", "keep"):
        raise ValueError("action must be 'remove' or 'keep'.")
    wanted = (payload.get("keep_id"), payload.get("extra_id"))

    def change(conn):
        for keep, extra in find_duplicates(conn)["unclear"]:
            if wanted in ((keep["id"], extra["id"]), (extra["id"], keep["id"])):
                if action == "remove":
                    db.remove_duplicate_transaction(conn, wanted[1], wanted[0])
                else:
                    db.add_duplicate_exception(conn, keep["duplicate_key"], extra["duplicate_key"])
                return
        raise LookupError("This pair is no longer waiting for review.")

    _change_duplicates(change, db_path)
    return get_duplicates(db_path=db_path)


def restore_duplicate(removal_id: int, *, db_path: str | None = None) -> dict:
    def change(conn):
        row = db.restore_duplicate_transaction(conn, removal_id)
        embedding = encode_transaction(row)
        if embedding:
            db.upsert_transaction_vector(conn, row["id"], embedding)

    _change_duplicates(change, db_path)
    return get_duplicates(db_path=db_path)


def get_statements(*, db_path: str | None = None) -> list[dict]:
    """List loaded statements and whether their PDF is still here to be reprocessed."""
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        statements = db.list_processed_files(conn)
    for statement in statements:
        try:
            get_uploaded_pdf_path(statement["file_id"], include_processed=True)
            statement["can_reprocess"] = True
        except (FileNotFoundError, ValueError):
            statement["can_reprocess"] = False
    return statements


def reprocess_statement(file_id: str) -> dict:
    """
    Read an already loaded statement again and add only its missing movements.

    Raises ValueError for an invalid ID, LookupError if the statement was never loaded,
    and FileNotFoundError if its PDF is no longer available.
    """
    clean_id = _validate_file_id(file_id)
    with db.fresh_connection() as conn:
        db.init_db(conn)
        if not db.is_file_processed(conn, clean_id):
            raise LookupError("This statement has not been loaded yet.")
    pdf_path = get_uploaded_pdf_path(clean_id, include_processed=True)
    filename = pdf_path.name.split("_", 1)[1]
    result = run_intake(str(pdf_path), file_id=clean_id, filename=filename, reprocess=True)
    return {
        "success": True,
        "message": _intake_message("Reprocessed", filename, result),
        "transactions_written": result.get("transactions_written", 0),
        "transactions_skipped": result.get("transactions_skipped", 0),
        "result": result,
        "charts": get_all_chart_data(),
    }


def get_owner_identities(*, db_path: str | None = None) -> list[dict]:
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        return db.list_owner_identities(conn)


def save_owner_identity(payload: dict, *, db_path: str | None = None) -> dict:
    """Store an owner identity and re-evaluate own transfers. Values are never logged."""
    if not isinstance(payload, dict):
        raise ValueError("Payload must be a JSON object.")
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        conn.execute("BEGIN TRANSACTION")
        try:
            identity = db.create_owner_identity(conn, payload.get("kind"), payload.get("value"))
            transfers = reconcile_transfers(conn)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return {"identity": identity, "transfers": transfers}


def remove_owner_identity(identity_id: int, *, db_path: str | None = None) -> dict | None:
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        conn.execute("BEGIN TRANSACTION")
        try:
            if not db.delete_owner_identity(conn, identity_id):
                conn.rollback()
                return None
            transfers = reconcile_transfers(conn)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return {"deleted": True, "id": identity_id, "transfers": transfers}


def process_uploaded_pdf(file_id: str) -> dict:
    try:
        pdf_path = get_uploaded_pdf_path(file_id)
        filename = pdf_path.name.split("_", 1)[1]
        logger.info(f"Executing 5-step Intake Orchestrator for PDF: {filename} ({pdf_path})...")

        result = run_intake(str(pdf_path), file_id=file_id, filename=filename)
        logger.info(
            f"Intake Orchestrator completed for {filename}: {result['transactions_written']} transactions committed."
        )

        try:
            PROCESSED_FOLDER.mkdir(parents=True, exist_ok=True)
            destination = PROCESSED_FOLDER / pdf_path.name
            shutil.move(str(pdf_path), destination)
            logger.info(f"Moved processed PDF to: {destination}")
        except Exception as move_err:
            logger.warning(f"Could not move PDF to processed folder: {move_err}")

        charts = get_all_chart_data()

        return {
            "success": True,
            "action": "processed",
            "message": _intake_message("Successfully processed", filename, result),
            "transactions_written": result.get("transactions_written", 0),
            "transactions_skipped": result.get("transactions_skipped", 0),
            "result": result,
            "charts": charts,
        }
    except Exception as exc:
        logger.exception(f"Intake Orchestrator failed for file_id {file_id}: {exc}")
        return {
            "success": False,
            "message": f"Failed to process statement: {exc}",
        }


def start_intake_job(file_id: str) -> dict:
    """Queue and run statement intake asynchronously in a background daemon thread."""
    info = get_uploaded_pdf_info(file_id)
    if info["status"] == "processed":
        raise ValueError("This statement has already been processed.")

    job_id = str(uuid.uuid4())
    now = _utc_now_iso()
    job = {
        "job_id": job_id,
        "file_id": file_id,
        "file_name": info["file_name"],
        "status": "queued",
        "message": f"Queued {info['file_name']} for processing...",
        "transactions_written": 0,
        "transactions_skipped": 0,
        "result": None,
        "charts": None,
        "error": None,
        "created_at": now,
        "updated_at": now,
    }
    with _JOBS_LOCK:
        _INTAKE_JOBS[job_id] = job
        snapshot = dict(job)

    def _run_job() -> None:
        with _JOBS_LOCK:
            current = _INTAKE_JOBS[job_id]
            current["status"] = "running"
            current["message"] = f"Processing {info['file_name']}..."
            current["updated_at"] = _utc_now_iso()
        try:
            outcome = process_uploaded_pdf(file_id)
            with _JOBS_LOCK:
                current = _INTAKE_JOBS[job_id]
                if outcome.get("success"):
                    current["status"] = "completed"
                    current["message"] = outcome.get("message") or f"Processed {info['file_name']}."
                    current["transactions_written"] = outcome.get("transactions_written", 0)
                    current["transactions_skipped"] = outcome.get("transactions_skipped", 0)
                    current["result"] = outcome.get("result")
                    current["charts"] = outcome.get("charts")
                    current["error"] = None
                else:
                    err_msg = outcome.get("message") or "Statement processing failed."
                    current["status"] = "failed"
                    current["message"] = err_msg
                    current["error"] = err_msg
                current["updated_at"] = _utc_now_iso()
        except Exception as exc:
            logger.exception(f"Unhandled error in background intake job {job_id}: {exc}")
            with _JOBS_LOCK:
                current = _INTAKE_JOBS[job_id]
                current["status"] = "failed"
                current["error"] = str(exc)
                current["message"] = f"Failed to process statement: {exc}"
                current["updated_at"] = _utc_now_iso()

    worker = threading.Thread(target=_run_job, name=f"intake-job-{job_id[:8]}", daemon=True)
    worker.start()
    return snapshot


def get_intake_job(job_id: str) -> dict | None:
    with _JOBS_LOCK:
        job = _INTAKE_JOBS.get(job_id)
        return dict(job) if job is not None else None


def list_intake_jobs(limit: int = 20) -> list[dict]:
    clamped = max(1, min(int(limit), 200))
    with _JOBS_LOCK:
        jobs = sorted(
            _INTAKE_JOBS.values(),
            key=lambda j: j.get("created_at", ""),
            reverse=True,
        )
        return [dict(j) for j in jobs[:clamped]]



def get_all_chart_data(
    month: str | None = None,
    macro_group: str | None = None,
    convert_to: str | None = None,
    account_scope: str = "all",
    *,
    db_path: str | None = None,
) -> dict:
    from data_analysis import (
        get_category_sunburst,
        get_installments,
        get_macro_groups,
        get_monthly_expenses,
    )

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        monthly = get_monthly_expenses(
            conn,
            month=month,
            macro_group=macro_group,
            convert_to=convert_to,
            account_scope=account_scope,
        )
        macro = get_macro_groups(
            conn,
            month=month,
            convert_to=convert_to,
            account_scope=account_scope,
        )
        sunburst = get_category_sunburst(
            conn,
            month=month,
            macro_group=macro_group,
            convert_to=convert_to,
            account_scope=account_scope,
        )
        installments = get_installments(conn, month=month, convert_to=convert_to)

        normalized_convert_to = (
            (convert_to.strip().upper() or None)
            if isinstance(convert_to, str)
            else None
        )
        normalized_scope = (
            (account_scope.strip().lower() or "all")
            if isinstance(account_scope, str)
            else "all"
        )
        return {
            "mode": monthly["mode"],
            "currency": monthly["currency"],
            "fx_applied": monthly["fx_applied"],
            "fx_missing": monthly["fx_missing"],
            "monthly_expenses": monthly,
            "macro_groups": macro,
            "category_sunburst": sunburst,
            "installments": installments,
            "filter_applied": {
                "month": month,
                "macro_group": macro_group,
                "convert_to": normalized_convert_to,
                "account_scope": normalized_scope,
            },
        }


def get_dashboard_summary(
    convert_to: str | None = None,
    *,
    db_path: str | None = None,
) -> dict:
    from data_analysis import get_macro_groups, get_monthly_expenses

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        macro = get_macro_groups(conn, convert_to=convert_to)
        monthly = get_monthly_expenses(conn, convert_to=convert_to)
        return {
            "mode": monthly["mode"],
            "currency": monthly["currency"],
            "fx_applied": monthly["fx_applied"],
            "fx_missing": monthly["fx_missing"],
            "macro_groups": macro,
            "monthly_expenses": monthly,
        }


def get_transactions(
    *,
    limit: int = 20,
    offset: int = 0,
    uncategorized_only: bool = False,
    category: str | None = None,
    account_type: str | None = None,
    bank: str | None = None,
    db_path: str | None = None,
) -> list[dict]:
    clamped_limit = max(1, min(int(limit), 500))
    clamped_offset = max(0, int(offset))
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        rows = db.list_transactions(
            conn,
            limit=clamped_limit,
            offset=clamped_offset,
            category=category or None,
            uncategorized_only=bool(uncategorized_only),
            account_type=account_type or None,
            bank=bank or None,
        )
    if uncategorized_only:
        for row in rows:
            row["triage_group"] = triage_group(row)
    return rows


def get_recent_transactions(
    limit: int = 20,
    *,
    offset: int = 0,
    uncategorized_only: bool = False,
    category: str | None = None,
    account_type: str | None = None,
    bank: str | None = None,
    db_path: str | None = None,
) -> list[dict]:
    return get_transactions(
        limit=limit,
        offset=offset,
        uncategorized_only=uncategorized_only,
        category=category,
        account_type=account_type,
        bank=bank,
        db_path=db_path,
    )


def _parse_bool_flag(value: object, field_name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise ValueError(f"{field_name} must be a boolean.")


def override_transaction(
    txn_id: int,
    payload: dict,
    *,
    db_path: str | None = None,
    include_link: bool = False,
) -> dict | tuple[dict | None, dict | None] | None:
    """
    Manually override editable classification fields on a transaction (sets manual_override=1),
    recompute its local 384-dim semantic embedding atomically (INV-08, INV-09), and optionally
    link/unlink the transaction to an investment holding in the same SQLite transaction (INT-008).
    """
    if not isinstance(payload, dict) or not payload:
        raise ValueError("Payload must be a non-empty JSON object.")

    unknown_fields = set(payload.keys()) - ALLOWED_OVERRIDE_FIELDS
    if unknown_fields:
        raise ValueError(
            f"Unsupported or read-only fields: {', '.join(sorted(unknown_fields))}"
        )

    category: str | None = None
    macro_group: str | None = None
    flow_type: str | None = None
    excluded_from_budget: bool | None = None
    notes: str | None = None
    has_investment_id = "investment_id" in payload
    investment_id: int | None = None

    if has_investment_id:
        raw_inv = payload["investment_id"]
        if raw_inv is None:
            investment_id = None
        elif isinstance(raw_inv, bool) or not isinstance(raw_inv, int) or raw_inv <= 0:
            raise ValueError("investment_id must be a positive integer or null.")
        else:
            investment_id = raw_inv

    if "category" in payload and payload["category"] is not None:
        if not isinstance(payload["category"], str) or not payload["category"].strip():
            raise ValueError("category must be a non-empty string.")
        category = payload["category"].strip()

    if "macro_group" in payload and payload["macro_group"] is not None:
        if not isinstance(payload["macro_group"], str) or not payload["macro_group"].strip():
            raise ValueError("macro_group must be a non-empty string.")
        macro_group = payload["macro_group"].strip()

    if "flow_type" in payload and payload["flow_type"] is not None:
        if not isinstance(payload["flow_type"], str) or not payload["flow_type"].strip():
            raise ValueError("flow_type must be a non-empty string.")
        flow_type = payload["flow_type"].strip()
        if flow_type not in db.VALID_FLOW_TYPES:
            raise ValueError(
                f"Invalid flow_type '{flow_type}'. Must be one of: {', '.join(db.VALID_FLOW_TYPES)}"
            )

    if "excluded_from_budget" in payload and payload["excluded_from_budget"] is not None:
        excluded_from_budget = _parse_bool_flag(
            payload["excluded_from_budget"], "excluded_from_budget"
        )

    if has_investment_id and investment_id is not None:
        if flow_type is None:
            flow_type = "investment_move"
        if category is None or category == "Other/Uncategorized":
            category = "Investment"
        if macro_group is None and category == "Investment":
            macro_group = MACRO_GROUP_SAVINGS
        if excluded_from_budget is None:
            excluded_from_budget = False

    flow_type = resolve_category_flow_type(category, flow_type)

    if category is not None and macro_group is None:
        derived_macro = CATEGORY_TO_MACRO_GROUP.get(category)
        if derived_macro is None:
            raise ValueError(
                f"Unknown category '{category}'. Provide an explicit macro_group or use a known category."
            )
        macro_group = derived_macro

    if flow_type == "transfer" and excluded_from_budget is False:
        raise ValueError("Transfers must have excluded_from_budget=True (INV-03).")

    if "notes" in payload:
        if payload["notes"] is None:
            notes = ""
        elif isinstance(payload["notes"], str):
            notes = payload["notes"]
        else:
            raise ValueError("notes must be a string.")

    if (
        category is None
        and macro_group is None
        and flow_type is None
        and excluded_from_budget is None
        and notes is None
        and not has_investment_id
    ):
        raise ValueError("At least one editable field value must be provided.")

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        existing = db.get_transaction_by_id(conn, txn_id)
        if existing is None:
            return (None, None) if include_link else None

        leaves_transfer = category not in (None, "Transfer") and existing["category"] == "Transfer"
        if leaves_transfer and flow_type is None:
            if float(existing["amount"]) < 0:
                flow_type = "expense"
            else:
                flow_type = "refund" if existing["account_type"] == "tdc" else "income"

        merged_txn = dict(existing)
        if category is not None:
            merged_txn["category"] = category
        if macro_group is not None:
            merged_txn["macro_group"] = macro_group
        if flow_type is not None:
            merged_txn["flow_type"] = flow_type
        if excluded_from_budget is not None:
            merged_txn["excluded_from_budget"] = 1 if excluded_from_budget else 0
        if notes is not None:
            merged_txn["notes"] = notes

        embedding = encode_transaction(merged_txn)

        conn.execute("BEGIN TRANSACTION")
        try:
            updated = db.update_transaction_override(
                conn,
                txn_id,
                category=category,
                macro_group=macro_group,
                flow_type=flow_type,
                excluded_from_budget=excluded_from_budget,
                notes=notes,
                embedding=embedding,
            )
            linked_event = (
                db.link_transaction_to_investment(
                    conn,
                    txn_id=txn_id,
                    investment_id=investment_id,
                    note=notes,
                )
                if has_investment_id
                else None
            )
            # This decision can confirm or undo the match on the other side
            reconcile_transfers(conn)
            updated = db.get_transaction_by_id(conn, txn_id)
            conn.commit()
        except Exception:
            conn.rollback()
            raise

        return (updated, linked_event) if include_link else updated


def get_category_rules(
    *,
    enabled_only: bool = False,
    db_path: str | None = None,
) -> dict:
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        rules = db.list_category_rules(conn, enabled_only=enabled_only)
    return {
        "rules": rules,
        "categories": dict(CATEGORY_TO_MACRO_GROUP),
        "flow_types": sorted(db.VALID_FLOW_TYPES),
    }


VALID_RULE_CONFLICT_MODES = ("error", "replace", "keep_both")


class RuleConflictError(Exception):
    def __init__(self, message: str, conflicts: list[dict]):
        super().__init__(message)
        self.conflicts = conflicts


def create_category_rule_entry(
    payload: dict,
    *,
    db_path: str | None = None,
) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("Payload must be a JSON object.")

    raw_on_conflict = payload.get("on_conflict")
    if raw_on_conflict is None or (isinstance(raw_on_conflict, str) and not raw_on_conflict.strip()):
        on_conflict = "error"
    elif isinstance(raw_on_conflict, str):
        on_conflict = raw_on_conflict.strip().lower()
    else:
        raise ValueError("on_conflict must be a string.")
    if on_conflict not in VALID_RULE_CONFLICT_MODES:
        raise ValueError(
            f"Invalid on_conflict '{on_conflict}'. Must be one of: {', '.join(VALID_RULE_CONFLICT_MODES)}."
        )

    raw_pattern = payload.get("pattern")
    pattern = raw_pattern.strip() if isinstance(raw_pattern, str) else ""
    if not pattern:
        raise ValueError("pattern is required.")

    raw_category = payload.get("category")
    category = raw_category.strip() if isinstance(raw_category, str) else ""
    if not category:
        raise ValueError("category is required.")

    raw_macro = payload.get("macro_group")
    if raw_macro is None or (isinstance(raw_macro, str) and not raw_macro.strip()):
        macro_group = CATEGORY_TO_MACRO_GROUP.get(category)
        if macro_group is None:
            raise ValueError(
                f"Unknown category '{category}'. Provide an explicit macro_group or use a known category."
            )
    elif isinstance(raw_macro, str):
        macro_group = raw_macro.strip()
    else:
        raise ValueError("macro_group must be a string.")

    raw_match_type = payload.get("match_type")
    if raw_match_type is None or (isinstance(raw_match_type, str) and not raw_match_type.strip()):
        match_type = "regex"
    elif isinstance(raw_match_type, str):
        match_type = raw_match_type.strip().lower()
    else:
        raise ValueError("match_type must be a string.")

    if match_type not in db.VALID_MATCH_TYPES:
        raise ValueError(f"Invalid match_type: {match_type}")
    if match_type == "regex":
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ValueError(f"Invalid regex pattern '{pattern}': {exc}") from exc

    raw_flow_type = payload.get("flow_type")
    if raw_flow_type is None or (isinstance(raw_flow_type, str) and not raw_flow_type.strip()):
        flow_type = None
    elif isinstance(raw_flow_type, str):
        flow_type = raw_flow_type.strip()
    else:
        raise ValueError("flow_type must be a string or null.")

    if flow_type is not None and flow_type not in db.VALID_FLOW_TYPES:
        raise ValueError(f"Invalid flow_type: {flow_type}")
    flow_type = resolve_category_flow_type(category, flow_type)

    raw_priority = payload.get("priority", 100)
    if raw_priority is None or raw_priority == "":
        priority = 100
    elif isinstance(raw_priority, bool):
        raise ValueError("priority must be an integer.")
    else:
        try:
            priority = int(raw_priority)
        except (TypeError, ValueError) as exc:
            raise ValueError("priority must be an integer.") from exc

    enabled = payload.get("enabled", True)
    enabled_bool = _parse_bool_flag(enabled, "enabled")

    apply_to_existing = bool(payload.get("apply_to_existing", False))

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        existing_rules = db.list_category_rules(conn, enabled_only=True)
        conflicts = detect_category_rule_conflicts(
            {
                "pattern": pattern,
                "match_type": match_type,
                "category": category,
                "macro_group": macro_group,
                "flow_type": flow_type,
                "priority": priority,
            },
            existing_rules,
        )

        if conflicts and on_conflict == "error":
            raise RuleConflictError(
                f"Rule '{pattern}' conflicts with {len(conflicts)} existing rule(s).",
                conflicts,
            )

        result: dict
        if conflicts and on_conflict == "replace":
            conn.execute("BEGIN TRANSACTION")
            try:
                primary_id = conflicts[0]["id"]
                rule = db.update_category_rule(
                    conn,
                    primary_id,
                    pattern=pattern,
                    category=category,
                    macro_group=macro_group,
                    match_type=match_type,
                    flow_type=flow_type,
                    priority=priority,
                    enabled=enabled_bool,
                )
                for extra in conflicts[1:]:
                    db.delete_category_rule(conn, extra["id"])
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            result = {
                "rule": rule,
                "replaced_rule_ids": [c["id"] for c in conflicts],
            }
        else:
            rule = db.create_category_rule(
                conn,
                pattern=pattern,
                category=category,
                macro_group=macro_group,
                match_type=match_type,
                flow_type=flow_type,
                priority=priority,
                enabled=enabled_bool,
            )
            result = {"rule": rule}

        if apply_to_existing:
            result["applied"] = reapply_category_rules(
                conn,
                uncategorized_only=True,
                reembed=True,
            )
        return result


def remove_category_rule(rule_id: int, *, db_path: str | None = None) -> bool:
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        return db.delete_category_rule(conn, rule_id)


def apply_category_rules(
    *,
    uncategorized_only: bool = True,
    reembed: bool = True,
    db_path: str | None = None,
) -> dict:
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        return reapply_category_rules(
            conn,
            uncategorized_only=bool(uncategorized_only),
            reembed=bool(reembed),
        )


def get_fx_rates(
    *,
    limit: int = 100,
    db_path: str | None = None,
) -> dict:
    clamped_limit = max(1, min(int(limit), 500))
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        return {
            "rates": db.list_fx_rates(conn, limit=clamped_limit),
            "latest": db.get_latest_fx_rate(conn),
        }


def save_fx_rate(
    payload: dict,
    *,
    db_path: str | None = None,
) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("Payload must be a JSON object.")

    as_of_date = payload.get("as_of_date")
    if as_of_date is None:
        raise ValueError("as_of_date is required.")

    ars_per_usd_mep = payload.get("ars_per_usd_mep")
    if ars_per_usd_mep is None or (isinstance(ars_per_usd_mep, str) and not ars_per_usd_mep.strip()):
        raise ValueError("ars_per_usd_mep is required.")

    ars_per_usd_official = payload.get("ars_per_usd_official")
    if isinstance(ars_per_usd_official, str) and not ars_per_usd_official.strip():
        ars_per_usd_official = None

    note = payload.get("note")
    if note is not None and not isinstance(note, str):
        raise ValueError("note must be a string or null.")

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        saved = db.upsert_fx_rate(
            conn,
            as_of_date=as_of_date,
            ars_per_usd_mep=ars_per_usd_mep,
            ars_per_usd_official=ars_per_usd_official,
            note=note,
        )
        return {
            "rate": saved,
            "latest": db.get_latest_fx_rate(conn),
        }


def remove_fx_rate(
    as_of_date: str,
    *,
    db_path: str | None = None,
) -> dict | None:
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        deleted = db.delete_fx_rate(conn, as_of_date)
        if not deleted:
            return None
        return {
            "deleted": True,
            "as_of_date": as_of_date.strip(),
            "latest": db.get_latest_fx_rate(conn),
        }


def get_uva_rates(
    *,
    limit: int = 100,
    db_path: str | None = None,
) -> dict:
    clamped_limit = max(1, min(int(limit), 500))
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        return {
            "rates": db.list_uva_rates(conn, limit=clamped_limit),
            "latest": db.get_latest_uva_rate(conn),
        }


def save_uva_rate(
    payload: dict,
    *,
    db_path: str | None = None,
) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("Payload must be a JSON object.")

    as_of_date = payload.get("as_of_date")
    if as_of_date is None:
        raise ValueError("as_of_date is required.")

    ars_per_uva = payload.get("ars_per_uva")
    if ars_per_uva is None or (isinstance(ars_per_uva, str) and not ars_per_uva.strip()):
        raise ValueError("ars_per_uva is required.")

    note = payload.get("note")
    if note is not None and not isinstance(note, str):
        raise ValueError("note must be a string or null.")

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        saved = db.upsert_uva_rate(
            conn,
            as_of_date=as_of_date,
            ars_per_uva=ars_per_uva,
            note=note,
        )
        return {
            "rate": saved,
            "latest": db.get_latest_uva_rate(conn),
        }


def remove_uva_rate(
    as_of_date: str,
    *,
    db_path: str | None = None,
) -> dict | None:
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        deleted = db.delete_uva_rate(conn, as_of_date)
        if not deleted:
            return None
        return {
            "deleted": True,
            "as_of_date": as_of_date.strip(),
            "latest": db.get_latest_uva_rate(conn),
        }


def get_month_overview_data(month: str | None = None, *, db_path: str | None = None) -> dict:
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        return data_analysis.get_month_overview(conn, month=month)


def _change_month(change, month: str, db_path: str | None) -> dict:
    """Apply one change by the user to an open month and return that month."""
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        conn.execute("BEGIN IMMEDIATE")
        try:
            change(conn)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        return data_analysis.get_month_overview(conn, month=month)


def _require_open(conn, *months: str) -> None:
    closed = db.list_month_closings(conn)
    for month in months:
        if month in closed:
            raise ValueError(f"{month} is closed. Reopen it to make changes.")


def _flag(payload: dict, name: str) -> bool:
    if not isinstance(payload.get(name), bool):
        raise ValueError(f"{name} must be true or false")
    return payload[name]


def add_month_income(payload: dict, *, db_path: str | None = None) -> dict:
    month = db.clean_month(payload.get("month"))

    def change(conn):
        _require_open(conn, month)
        db.create_month_income(
            conn, month, payload.get("type"), payload.get("amount"), payload.get("note")
        )

    return _change_month(change, month, db_path)


def remove_month_income(income_id: int, *, db_path: str | None = None) -> dict | None:
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        entry = next((i for i in db.list_month_income(conn) if i["id"] == income_id), None)
    if entry is None:
        return None

    def change(conn):
        _require_open(conn, entry["month"])
        db.delete_month_income(conn, income_id)

    return _change_month(change, entry["month"], db_path)


def update_card_bill(payload: dict, *, db_path: str | None = None) -> dict | None:
    """Mark a card statement as paid or not, or set the date it is paid."""
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        bill = next(
            (b for b in data_analysis.list_card_bills(conn) if b["id"] == payload.get("id")), None
        )
    if bill is None:
        return None
    if "paid" not in payload and "due_date" not in payload:
        raise ValueError("paid or due_date is required")
    paid = _flag(payload, "paid") if "paid" in payload else bill["paid"]
    due = None if bill["due_is_estimate"] else bill["due_date"]
    if "due_date" in payload:
        try:
            day = date.fromisoformat(str(payload["due_date"]))
        except ValueError:
            raise ValueError("due_date must be a date like 2026-11-09") from None
        if not 0 <= (day - date.fromisoformat(bill["close_date"])).days <= 90:
            raise ValueError("The payment date must be within 90 days after the statement closes.")
        due = day.isoformat()

    def change(conn):
        _require_open(conn, bill["month"], (due or bill["due_date"])[:7])
        db.save_card_bill_state(
            conn, bill["bank"], bill["network"], bill["close_date"], due_date=due, paid=paid
        )

    return _change_month(change, bill["month"], db_path)


def update_month_check(payload: dict, *, db_path: str | None = None) -> dict:
    month = db.clean_month(payload.get("month"))
    item, checked = payload.get("item"), _flag(payload, "checked")
    if item != data_analysis.LOAN_PAID and item not in data_analysis.CHECKS:
        raise ValueError(f"Unknown item '{item}'")

    def change(conn):
        _require_open(conn, month)
        db.set_month_check(conn, month, item, checked)

    return _change_month(change, month, db_path)


def update_month_loan(payload: dict, *, db_path: str | None = None) -> dict:
    """Set the house loan payment of a month, or remove it with amount null."""
    month = db.clean_month(payload.get("month"))
    if "amount" not in payload:
        raise ValueError("amount is required")

    def change(conn):
        _require_open(conn, month)
        db.set_month_loan(conn, month, payload["amount"])

    return _change_month(change, month, db_path)


def set_month_closed(month: str, closed: bool, *, db_path: str | None = None) -> dict:
    """Close a month once every check is marked, or reopen it."""
    month = db.clean_month(month)

    def change(conn):
        if not closed:
            db.delete_month_closing(conn, month)
            return
        _require_open(conn, month)
        current = data_analysis.get_month_overview(conn, month=month)["selected"]
        left = [c["label"] for c in current["checks"] if not c["checked"]]
        if left:
            raise ValueError(f"Check these first: {'; '.join(left)}.")
        db.create_month_closing(conn, month, current["received"], current["to_pay"])

    return _change_month(change, month, db_path)


def get_budget_overview(
    month: str | None = None,
    convert_to: str | None = None,
    *,
    db_path: str | None = None,
) -> dict:
    from data_analysis import get_budget_status, get_cash_flow_summary

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        budget = get_budget_status(conn, month=month, convert_to=convert_to)
        cash_flow_series = get_cash_flow_summary(conn, month=None, convert_to=convert_to)
        targets = db.list_budget_targets(conn, month=budget["month"])
        return {
            **budget,
            "cash_flow_series": cash_flow_series,
            "targets": targets,
        }


def get_budget_targets(
    *,
    month: str | None = None,
    db_path: str | None = None,
) -> dict:
    clean_month = (month.strip() or None) if isinstance(month, str) else month
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        targets = db.list_budget_targets(conn, month=clean_month)
    return {
        "targets": targets,
        "categories": dict(CATEGORY_TO_MACRO_GROUP),
        "macro_groups": [MACRO_GROUP_NEEDS, MACRO_GROUP_SAVINGS, MACRO_GROUP_LEISURE],
        "currencies": sorted(db.VALID_CURRENCIES),
    }


def save_budget_target(
    payload: dict,
    *,
    db_path: str | None = None,
) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("Payload must be a JSON object.")

    scope_type = payload.get("scope_type")
    if scope_type is None:
        raise ValueError("scope_type is required.")

    scope_name = payload.get("scope_name")
    if scope_name is None:
        raise ValueError("scope_name is required.")

    target_amount = payload.get("target_amount")
    if target_amount is None or (isinstance(target_amount, str) and not target_amount.strip()):
        raise ValueError("target_amount is required.")

    raw_currency = payload.get("currency")
    if raw_currency is None or (isinstance(raw_currency, str) and not raw_currency.strip()):
        currency = "ARS"
    else:
        currency = raw_currency

    raw_month = payload.get("month")
    if raw_month is None or (isinstance(raw_month, str) and not raw_month.strip()):
        month = "default"
    else:
        month = raw_month

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        saved = db.upsert_budget_target(
            conn,
            scope_type=scope_type,
            scope_name=scope_name,
            target_amount=target_amount,
            currency=currency,
            month=month,
        )
        return {
            "target": saved,
            "targets": db.list_budget_targets(conn),
        }


def remove_budget_target(
    target_id: int,
    *,
    db_path: str | None = None,
) -> bool:
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        return db.delete_budget_target(conn, target_id)


def get_manual_transactions(
    *,
    month: str | None = None,
    limit: int = 100,
    db_path: str | None = None,
) -> dict:
    clamped_limit = max(1, min(int(limit), 500))
    clean_month = (month.strip() or None) if isinstance(month, str) else month
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        return {
            "transactions": db.list_manual_transactions(
                conn, month=clean_month, limit=clamped_limit
            )
        }


def create_manual_transaction_entry(
    payload: dict,
    *,
    db_path: str | None = None,
) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("Payload must be a JSON object.")

    date = payload.get("date")
    if date is None:
        raise ValueError("date is required.")

    raw_description = payload.get("description")
    if not isinstance(raw_description, str) or not raw_description.strip():
        raise ValueError("description is required.")
    description = raw_description.strip()

    amount = payload.get("amount")
    if amount is None or (isinstance(amount, str) and not amount.strip()):
        raise ValueError("amount is required.")

    raw_currency = payload.get("currency")
    if raw_currency is None or (isinstance(raw_currency, str) and not raw_currency.strip()):
        currency = "ARS"
    else:
        currency = raw_currency

    raw_flow_type = payload.get("flow_type")
    if raw_flow_type is None or (isinstance(raw_flow_type, str) and not raw_flow_type.strip()):
        flow_type = "income"
    elif isinstance(raw_flow_type, str):
        flow_type = raw_flow_type.strip()
    else:
        raise ValueError("flow_type must be a string.")

    if flow_type not in db.VALID_FLOW_TYPES:
        raise ValueError(
            f"Invalid flow_type '{flow_type}'. Must be one of: {', '.join(db.VALID_FLOW_TYPES)}"
        )

    raw_category = payload.get("category")
    if raw_category is None or (isinstance(raw_category, str) and not raw_category.strip()):
        category: str | None = None
    elif isinstance(raw_category, str):
        category = raw_category.strip()
    else:
        raise ValueError("category must be a string.")

    if raw_flow_type is None and category == "Transfer":
        flow_type = "transfer"
    resolve_category_flow_type(category, flow_type)

    raw_macro_group = payload.get("macro_group")
    if raw_macro_group is None or (isinstance(raw_macro_group, str) and not raw_macro_group.strip()):
        macro_group: str | None = None
    elif isinstance(raw_macro_group, str):
        macro_group = raw_macro_group.strip()
    else:
        raise ValueError("macro_group must be a string.")

    if category is None:
        if flow_type == "income":
            category = "Income"
            if macro_group is None:
                macro_group = MACRO_GROUP_SAVINGS
        else:
            category = "Other/Uncategorized"
            if macro_group is None:
                macro_group = MACRO_GROUP_LEISURE
    elif macro_group is None:
        if category == "Income":
            macro_group = MACRO_GROUP_SAVINGS
        else:
            derived_macro = CATEGORY_TO_MACRO_GROUP.get(category)
            if derived_macro is None:
                raise ValueError(
                    f"Unknown category '{category}'. Provide an explicit macro_group or use a known category."
                )
            macro_group = derived_macro

    raw_account_type = payload.get("account_type")
    if raw_account_type is None or (isinstance(raw_account_type, str) and not raw_account_type.strip()):
        account_type = "checking"
    else:
        account_type = raw_account_type

    raw_bank = payload.get("bank")
    if raw_bank is None or (isinstance(raw_bank, str) and not raw_bank.strip()):
        bank = "manual"
    else:
        bank = raw_bank

    notes = payload.get("notes")
    if notes is not None and not isinstance(notes, str):
        raise ValueError("notes must be a string or null.")

    normalized_merchant = normalize_merchant(description)
    preview_txn = {
        "description": description,
        "normalized_merchant": normalized_merchant,
        "category": category,
        "macro_group": macro_group,
        "notes": notes,
    }
    embedding = encode_transaction(preview_txn)

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        return db.create_manual_transaction(
            conn,
            date=date,
            description=description,
            amount=amount,
            currency=currency,
            flow_type=flow_type,
            category=category,
            macro_group=macro_group,
            account_type=account_type,
            bank=bank,
            notes=notes,
            normalized_merchant=normalized_merchant,
            embedding=embedding,
        )


def remove_manual_transaction(
    txn_id: int,
    *,
    db_path: str | None = None,
) -> bool:
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        return db.delete_manual_transaction(conn, txn_id)


def _blank_to_none(value: object) -> object:
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return value


def _parse_optional_int(value: object, field_name: str) -> int | None:
    cleaned = _blank_to_none(value)
    if cleaned is None:
        return None
    if isinstance(cleaned, bool):
        raise ValueError(f"{field_name} must be a non-negative integer.")
    if isinstance(cleaned, int):
        return cleaned
    if isinstance(cleaned, str):
        try:
            return int(cleaned.strip())
        except ValueError as exc:
            raise ValueError(f"{field_name} must be a non-negative integer.") from exc
    raise ValueError(f"{field_name} must be a non-negative integer.")


def get_debt_summary_data(
    convert_to: str | None = None,
    *,
    db_path: str | None = None,
) -> dict:
    from data_analysis import get_debt_summary

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        return get_debt_summary(conn, convert_to=convert_to)


def get_debt_installments_data(
    convert_to: str | None = None,
    *,
    db_path: str | None = None,
) -> dict:
    from data_analysis import get_active_installment_ledger

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        return get_active_installment_ledger(conn, convert_to=convert_to)


def get_debt_cost_data(
    month: str | None = None,
    convert_to: str | None = None,
    *,
    db_path: str | None = None,
) -> dict:
    from data_analysis import get_cost_of_debt

    clean_month = (month.strip() or None) if isinstance(month, str) else month
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        return get_cost_of_debt(conn, month=clean_month, convert_to=convert_to)


def get_debts_list(
    *,
    active_only: bool = True,
    db_path: str | None = None,
) -> dict:
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        debts = db.list_debts(conn, active_only=bool(active_only))
    return {
        "debts": debts,
        "debt_types": sorted(db.VALID_DEBT_TYPES),
        "principal_units": sorted(db.VALID_PRINCIPAL_UNITS),
    }


def create_debt_entry(
    payload: dict,
    *,
    db_path: str | None = None,
) -> dict:
    from data_analysis import get_debt_summary

    if not isinstance(payload, dict):
        raise ValueError("Payload must be a JSON object.")

    name = payload.get("name")
    if name is None or (isinstance(name, str) and not name.strip()):
        raise ValueError("name is required.")

    lender = payload.get("lender")
    if lender is None or (isinstance(lender, str) and not lender.strip()):
        raise ValueError("lender is required.")

    original_principal = _blank_to_none(payload.get("original_principal"))
    if original_principal is None:
        raise ValueError("original_principal is required.")

    debt_type = _blank_to_none(payload.get("debt_type")) or "personal_loan"
    raw_uva = payload.get("is_uva_indexed", False)
    is_uva_indexed = (
        False
        if raw_uva is None
        else _parse_bool_flag(raw_uva, "is_uva_indexed")
    )

    principal_remaining = _blank_to_none(payload.get("principal_remaining"))
    principal_unit = _blank_to_none(payload.get("principal_unit"))
    interest_rate_tna = _blank_to_none(payload.get("interest_rate_tna"))
    if interest_rate_tna is None:
        interest_rate_tna = 0.0
    monthly_payment_units = _blank_to_none(payload.get("monthly_payment_units"))
    remaining_installments = _parse_optional_int(
        payload.get("remaining_installments"), "remaining_installments"
    )
    start_date = _blank_to_none(payload.get("start_date"))
    notes = _blank_to_none(payload.get("notes"))
    if notes is not None and not isinstance(notes, str):
        raise ValueError("notes must be a string or null.")

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        created = db.create_debt(
            conn,
            name=name,
            lender=lender,
            debt_type=debt_type,
            is_uva_indexed=is_uva_indexed,
            original_principal=original_principal,
            principal_remaining=principal_remaining,
            principal_unit=principal_unit,
            interest_rate_tna=interest_rate_tna,
            monthly_payment_units=monthly_payment_units,
            remaining_installments=remaining_installments,
            start_date=start_date,
            notes=notes,
        )
        return {
            "debt": created,
            "summary": get_debt_summary(conn),
        }


def update_debt_entry(
    debt_id: int,
    payload: dict,
    *,
    db_path: str | None = None,
) -> dict | None:
    from data_analysis import get_debt_summary

    if not isinstance(payload, dict) or not payload:
        raise ValueError("Payload must be a non-empty JSON object.")

    fields = dict(payload)
    for nullable_field in ("monthly_payment_units", "start_date", "notes"):
        if nullable_field in fields:
            fields[nullable_field] = _blank_to_none(fields[nullable_field])

    if "notes" in fields and fields["notes"] is not None and not isinstance(fields["notes"], str):
        raise ValueError("notes must be a string or null.")

    if "remaining_installments" in fields:
        fields["remaining_installments"] = _parse_optional_int(
            fields["remaining_installments"], "remaining_installments"
        )

    if "is_uva_indexed" in fields:
        fields["is_uva_indexed"] = _parse_bool_flag(
            fields["is_uva_indexed"], "is_uva_indexed"
        )

    if "is_active" in fields:
        fields["is_active"] = _parse_bool_flag(fields["is_active"], "is_active")

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        updated = db.update_debt(conn, debt_id, **fields)
        if updated is None:
            return None
        return {
            "debt": updated,
            "summary": get_debt_summary(conn),
        }


def remove_debt_entry(
    debt_id: int,
    *,
    db_path: str | None = None,
) -> dict | None:
    from data_analysis import get_debt_summary

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        deleted = db.delete_debt(conn, debt_id)
        if not deleted:
            return None
        return {
            "deleted": True,
            "id": debt_id,
            "summary": get_debt_summary(conn),
        }


def get_debt_payments(
    debt_id: int,
    *,
    limit: int = 100,
    db_path: str | None = None,
) -> dict | None:
    clamped_limit = max(1, min(int(limit), 500))
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        debt = db.get_debt_by_id(conn, debt_id)
        if debt is None:
            return None
        payments = db.list_debt_payments(conn, debt_id, limit=clamped_limit)
        return {
            "debt": debt,
            "payments": payments,
        }


def create_debt_payment_entry(
    debt_id: int,
    payload: dict,
    *,
    db_path: str | None = None,
) -> dict | None:
    from data_analysis import get_debt_summary

    if not isinstance(payload, dict):
        raise ValueError("Payload must be a JSON object.")

    payment_date = _blank_to_none(payload.get("payment_date"))
    if payment_date is None:
        raise ValueError("payment_date is required.")

    amount_units = _blank_to_none(payload.get("amount_units"))
    if amount_units is None:
        raise ValueError("amount_units is required.")

    amount_currency = _blank_to_none(payload.get("amount_currency")) or "ARS"
    principal_reduced_units = _blank_to_none(payload.get("principal_reduced_units"))
    interest_paid_ars = _blank_to_none(payload.get("interest_paid_ars"))
    uva_rate_used = _blank_to_none(payload.get("uva_rate_used"))
    note = _blank_to_none(payload.get("note"))
    if note is not None and not isinstance(note, str):
        raise ValueError("note must be a string or null.")

    raw_decrement = payload.get("decrement_remaining", True)
    decrement_remaining = (
        True
        if raw_decrement is None
        else _parse_bool_flag(raw_decrement, "decrement_remaining")
    )

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        res = db.record_debt_payment(
            conn,
            debt_id,
            payment_date=payment_date,
            amount_units=amount_units,
            amount_currency=amount_currency,
            principal_reduced_units=principal_reduced_units,
            interest_paid_ars=interest_paid_ars,
            uva_rate_used=uva_rate_used,
            note=note,
            decrement_remaining=decrement_remaining,
        )
        if res is None:
            return None
        return {
            "payment": res["payment"],
            "debt": res["debt"],
            "summary": get_debt_summary(conn),
        }


def get_net_worth_data(
    as_of_date: str | None = None,
    convert_to: str | None = None,
    scope: str = "total",
    *,
    db_path: str | None = None,
) -> dict:
    from data_analysis import get_net_worth

    clean_date = _blank_to_none(as_of_date)
    clean_scope = scope.strip().lower() if isinstance(scope, str) else scope
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        return get_net_worth(
            conn,
            as_of_date=clean_date,
            convert_to=convert_to,
            scope=clean_scope or "total",
        )


def get_accounts_list(
    *,
    active_only: bool = True,
    db_path: str | None = None,
) -> dict:
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        accounts = db.list_accounts(conn, active_only=bool(active_only))
    return {
        "accounts": accounts,
        "account_types": sorted(db.VALID_ACCOUNT_TYPES),
        "asset_classes": sorted(db.VALID_ASSET_CLASSES),
        "currencies": sorted(db.VALID_ACCOUNT_CURRENCIES),
    }


def create_account_entry(
    payload: dict,
    *,
    db_path: str | None = None,
) -> dict:
    from data_analysis import get_net_worth

    if not isinstance(payload, dict):
        raise ValueError("Payload must be a JSON object.")

    name = payload.get("name")
    if name is None or (isinstance(name, str) and not name.strip()):
        raise ValueError("name is required.")

    bank = payload.get("bank")
    if bank is None or (isinstance(bank, str) and not bank.strip()):
        raise ValueError("bank is required.")

    account_type = payload.get("account_type")
    if account_type is None or (isinstance(account_type, str) and not account_type.strip()):
        raise ValueError("account_type is required.")

    asset_class = _blank_to_none(payload.get("asset_class"))
    card_network = _blank_to_none(payload.get("card_network"))
    currency = _blank_to_none(payload.get("currency")) or "ARS"

    raw_active = payload.get("is_active", True)
    is_active = (
        True
        if raw_active is None
        else _parse_bool_flag(raw_active, "is_active")
    )

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        created = db.create_account(
            conn,
            name=name,
            bank=bank,
            account_type=account_type,
            asset_class=asset_class,
            card_network=card_network,
            currency=currency,
            is_active=is_active,
        )
        return {
            "account": created,
            "net_worth": get_net_worth(conn),
        }


def update_account_entry(
    account_id: int,
    payload: dict,
    *,
    db_path: str | None = None,
) -> dict | None:
    from data_analysis import get_net_worth

    if not isinstance(payload, dict) or not payload:
        raise ValueError("Payload must be a non-empty JSON object.")

    fields = dict(payload)
    if "card_network" in fields:
        fields["card_network"] = _blank_to_none(fields["card_network"])
    if "is_active" in fields:
        fields["is_active"] = _parse_bool_flag(fields["is_active"], "is_active")

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        updated = db.update_account(conn, account_id, **fields)
        if updated is None:
            return None
        return {
            "account": updated,
            "net_worth": get_net_worth(conn),
        }


def remove_account_entry(
    account_id: int,
    *,
    db_path: str | None = None,
) -> dict | None:
    from data_analysis import get_net_worth

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        deleted = db.delete_account(conn, account_id)
        if not deleted:
            return None
        return {
            "deleted": True,
            "id": account_id,
            "net_worth": get_net_worth(conn),
        }


def get_balance_snapshots(
    *,
    account_id: int | None = None,
    month: str | None = None,
    limit: int = 200,
    db_path: str | None = None,
) -> dict:
    clamped_limit = max(1, min(int(limit), 500))
    clean_month = _blank_to_none(month)
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        snapshots = db.list_balance_snapshots(
            conn,
            account_id=account_id,
            month=clean_month,
            limit=clamped_limit,
        )
    return {"snapshots": snapshots}


def save_balance_snapshots(
    payload: dict,
    *,
    db_path: str | None = None,
) -> dict:
    from data_analysis import get_net_worth

    if not isinstance(payload, dict):
        raise ValueError("Payload must be a JSON object.")

    if "snapshots" in payload:
        as_of_date = _blank_to_none(payload.get("as_of_date"))
        if as_of_date is None:
            raise ValueError("as_of_date is required.")

        raw_snapshots = payload.get("snapshots")
        if not isinstance(raw_snapshots, list) or not raw_snapshots:
            raise ValueError("snapshots must be a non-empty list.")

        batch_source = _blank_to_none(payload.get("source")) or "manual"
        normalized_items: list[dict] = []
        for idx, item in enumerate(raw_snapshots):
            if not isinstance(item, dict):
                raise ValueError(f"snapshots[{idx}] must be a JSON object.")
            acct_id = _parse_optional_int(
                item.get("account_id"), f"snapshots[{idx}].account_id"
            )
            if acct_id is None:
                raise ValueError(f"snapshots[{idx}].account_id is required.")
            balance = _blank_to_none(item.get("balance"))
            if balance is None:
                raise ValueError(f"snapshots[{idx}].balance is required.")
            currency = _blank_to_none(item.get("currency")) or "ARS"
            item_source = _blank_to_none(item.get("source")) or batch_source
            note = _blank_to_none(item.get("note"))
            if note is not None and not isinstance(note, str):
                raise ValueError(f"snapshots[{idx}].note must be a string or null.")
            normalized_items.append({
                "account_id": acct_id,
                "balance": balance,
                "currency": currency,
                "source": item_source,
                "note": note,
            })

        with db.fresh_connection(db_path) as conn:
            db.init_db(conn)
            saved_list = db.upsert_balance_snapshots_batch(
                conn,
                as_of_date=as_of_date,
                snapshots=normalized_items,
                source=batch_source,
            )
            return {
                "snapshots": saved_list,
                "net_worth": get_net_worth(conn),
            }

    account_id = _parse_optional_int(payload.get("account_id"), "account_id")
    if account_id is None:
        raise ValueError("account_id is required.")

    as_of_date = _blank_to_none(payload.get("as_of_date"))
    if as_of_date is None:
        raise ValueError("as_of_date is required.")

    balance = _blank_to_none(payload.get("balance"))
    if balance is None:
        raise ValueError("balance is required.")

    currency = _blank_to_none(payload.get("currency")) or "ARS"
    source = _blank_to_none(payload.get("source")) or "manual"
    note = _blank_to_none(payload.get("note"))
    if note is not None and not isinstance(note, str):
        raise ValueError("note must be a string or null.")

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        saved = db.upsert_balance_snapshot(
            conn,
            account_id=account_id,
            as_of_date=as_of_date,
            balance=balance,
            currency=currency,
            source=source,
            note=note,
        )
        return {
            "snapshot": saved,
            "net_worth": get_net_worth(conn),
        }


def remove_balance_snapshot(
    snapshot_id: int,
    *,
    db_path: str | None = None,
) -> dict | None:
    from data_analysis import get_net_worth

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        deleted = db.delete_balance_snapshot(conn, snapshot_id)
        if not deleted:
            return None
        return {
            "deleted": True,
            "id": snapshot_id,
            "net_worth": get_net_worth(conn),
        }


def _refresh_search_vectors(conn) -> None:
    """Bring vectors up to date before they are compared (INT-006 c2)."""
    try:
        sync_transaction_vectors(conn)
    except sqlite3.OperationalError as exc:
        # Another write holds the database. Analytics skips outdated vectors, so go on.
        logger.warning(f"Search vectors were not refreshed: {exc}")


def get_leakage_data(
    convert_to: str | None = None,
    include_acknowledged: bool = False,
    *,
    db_path: str | None = None,
) -> dict:
    from data_analysis.analysis import get_money_leakage

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        _refresh_search_vectors(conn)
        return get_money_leakage(
            conn,
            convert_to=convert_to,
            include_acknowledged=bool(include_acknowledged),
        )


def acknowledge_leakage_signal(
    signal_type: str,
    fingerprint: str,
    status: str,
    note: str | None = None,
    *,
    db_path: str | None = None,
) -> dict:
    clean_signal_type = signal_type.strip() if isinstance(signal_type, str) else ""
    if not clean_signal_type:
        raise ValueError("signal_type is required.")

    clean_fingerprint = fingerprint.strip() if isinstance(fingerprint, str) else ""
    if not clean_fingerprint:
        raise ValueError("fingerprint is required.")

    clean_status = status.strip().lower() if isinstance(status, str) else ""
    if clean_status not in db.VALID_LEAKAGE_ACK_STATUSES:
        raise ValueError(
            f"Invalid status '{status}'. Must be one of: {', '.join(db.VALID_LEAKAGE_ACK_STATUSES)}."
        )

    clean_note = _blank_to_none(note)
    if clean_note is not None and not isinstance(clean_note, str):
        raise ValueError("note must be a string or null.")

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        return db.upsert_leakage_acknowledgment(
            conn,
            signal_type=clean_signal_type,
            fingerprint=clean_fingerprint,
            status=clean_status,
            note=clean_note,
        )


def remove_leakage_acknowledgment(
    fingerprint: str,
    *,
    db_path: str | None = None,
) -> bool:
    clean_fingerprint = fingerprint.strip() if isinstance(fingerprint, str) else ""
    if not clean_fingerprint:
        raise ValueError("fingerprint is required.")

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        return db.delete_leakage_acknowledgment(conn, clean_fingerprint)


def search_transactions_semantic(
    query: str,
    month: str | None = None,
    currency: str | None = None,
    account_type: str | None = None,
    category: str | None = None,
    limit: int = 50,
    *,
    db_path: str | None = None,
) -> dict:
    from data_analysis.analysis import semantic_search_transactions

    clean_query = query.strip() if isinstance(query, str) else ""
    if not clean_query:
        raise ValueError("Query 'q' must be a non-empty string.")

    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 500:
        raise ValueError("limit must be an integer between 1 and 500.")

    clean_month = _blank_to_none(month)
    clean_currency = _blank_to_none(currency)
    clean_account_type = _blank_to_none(account_type)
    clean_category = _blank_to_none(category)

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        _refresh_search_vectors(conn)
        return semantic_search_transactions(
            conn,
            query=clean_query,
            month=clean_month,
            currency=clean_currency,
            account_type=clean_account_type,
            category=clean_category,
            limit=limit,
        )


def suggest_transaction_category(
    txn_id: int,
    *,
    db_path: str | None = None,
) -> dict | None:
    from data_analysis.analysis import suggest_category_for_transaction

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        if db.get_transaction_by_id(conn, txn_id) is None:
            raise LookupError(f"Transaction {txn_id} not found")
        _refresh_search_vectors(conn)
        return suggest_category_for_transaction(conn, txn_id)


_INVESTMENT_NULLABLE_FIELDS = frozenset({
    "liquidity_tier",
    "account_id",
    "ticker",
    "custodian",
    "quantity",
    "coupon_rate_pct",
    "coupon_frequency",
    "maturity_date",
    "next_payout_date",
    "recurring_target_amount",
    "recurring_frequency",
    "unlock_date",
    "annual_fee_pct",
    "linked_debt_id",
    "as_of_date",
    "notes",
})


def _parse_optional_positive_int(value: object, field_name: str) -> int | None:
    parsed = _parse_optional_int(value, field_name)
    if parsed is None:
        return None
    if parsed <= 0:
        raise ValueError(f"{field_name} must be a positive integer.")
    return parsed


def get_investments_list(
    *,
    active_only: bool = True,
    vehicle_type: str | None = None,
    liquidity_tier: str | None = None,
    db_path: str | None = None,
) -> dict:
    clean_vehicle = _blank_to_none(vehicle_type)
    clean_tier = _blank_to_none(liquidity_tier)
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        investments = db.list_investments(
            conn,
            active_only=bool(active_only),
            vehicle_type=clean_vehicle,
            liquidity_tier=clean_tier,
        )
    return {"investments": investments}


def create_investment_entry(
    payload: dict,
    *,
    db_path: str | None = None,
) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("Payload must be a JSON object.")

    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("name is required.")

    vehicle_type = payload.get("vehicle_type")
    if not isinstance(vehicle_type, str) or not vehicle_type.strip():
        raise ValueError("vehicle_type is required.")

    currency = _blank_to_none(payload.get("currency")) or "USD"
    liquidity_tier = _blank_to_none(payload.get("liquidity_tier"))
    jurisdiction = _blank_to_none(payload.get("jurisdiction")) or "onshore"
    account_id = _parse_optional_positive_int(payload.get("account_id"), "account_id")
    ticker = _blank_to_none(payload.get("ticker"))
    custodian = _blank_to_none(payload.get("custodian"))
    quantity = _blank_to_none(payload.get("quantity"))

    cost_basis = _blank_to_none(payload.get("cost_basis"))
    if cost_basis is None:
        cost_basis = 0.0
    current_value = _blank_to_none(payload.get("current_value"))
    if current_value is None:
        current_value = 0.0

    coupon_rate_pct = _blank_to_none(payload.get("coupon_rate_pct"))
    coupon_frequency = _blank_to_none(payload.get("coupon_frequency"))
    maturity_date = _blank_to_none(payload.get("maturity_date"))
    next_payout_date = _blank_to_none(payload.get("next_payout_date"))
    recurring_target_amount = _blank_to_none(payload.get("recurring_target_amount"))
    recurring_frequency = _blank_to_none(payload.get("recurring_frequency"))
    unlock_date = _blank_to_none(payload.get("unlock_date"))
    annual_fee_pct = _blank_to_none(payload.get("annual_fee_pct"))
    linked_debt_id = _parse_optional_positive_int(
        payload.get("linked_debt_id"), "linked_debt_id"
    )
    as_of_date = _blank_to_none(payload.get("as_of_date"))
    notes = _blank_to_none(payload.get("notes"))
    if notes is not None and not isinstance(notes, str):
        raise ValueError("notes must be a string or null.")

    raw_active = payload.get("is_active", True)
    is_active = (
        True
        if raw_active is None
        else _parse_bool_flag(raw_active, "is_active")
    )

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        saved = db.create_investment(
            conn,
            name=name,
            vehicle_type=vehicle_type,
            currency=currency,
            liquidity_tier=liquidity_tier,
            jurisdiction=jurisdiction,
            account_id=account_id,
            ticker=ticker,
            custodian=custodian,
            quantity=quantity,
            cost_basis=cost_basis,
            current_value=current_value,
            coupon_rate_pct=coupon_rate_pct,
            coupon_frequency=coupon_frequency,
            maturity_date=maturity_date,
            next_payout_date=next_payout_date,
            recurring_target_amount=recurring_target_amount,
            recurring_frequency=recurring_frequency,
            unlock_date=unlock_date,
            annual_fee_pct=annual_fee_pct,
            linked_debt_id=linked_debt_id,
            as_of_date=as_of_date,
            notes=notes,
            is_active=is_active,
        )
    return {"investment": saved}


def update_investment_entry(
    investment_id: int,
    payload: dict,
    *,
    db_path: str | None = None,
) -> dict | None:
    if not isinstance(payload, dict) or not payload:
        raise ValueError("Payload must be a non-empty JSON object.")

    fields: dict = {}
    for key, val in payload.items():
        if key in _INVESTMENT_NULLABLE_FIELDS:
            val = _blank_to_none(val)
        if key in ("account_id", "linked_debt_id"):
            val = _parse_optional_positive_int(val, key)
        elif key == "is_active":
            val = _parse_bool_flag(val, "is_active")
        elif key == "notes" and val is not None and not isinstance(val, str):
            raise ValueError("notes must be a string or null.")
        fields[key] = val

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        updated = db.update_investment(conn, investment_id, **fields)
        if updated is None:
            return None
        return {"investment": updated}


def remove_investment_entry(
    investment_id: int,
    *,
    db_path: str | None = None,
) -> bool:
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        return db.delete_investment(conn, investment_id)


def get_investments_summary_data(
    *,
    month: str | None = None,
    convert_to: str | None = None,
    scope: str = "total",
    db_path: str | None = None,
) -> dict:
    from data_analysis.analysis import get_investment_portfolio_summary

    clean_month = _blank_to_none(month)
    clean_scope = scope.strip().lower() if isinstance(scope, str) else scope
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        return get_investment_portfolio_summary(
            conn,
            month=clean_month,
            convert_to=convert_to,
            scope=clean_scope or "total",
        )


def get_investment_events(
    *,
    investment_id: int | None = None,
    event_type: str | None = None,
    month: str | None = None,
    limit: int = 100,
    db_path: str | None = None,
) -> dict:
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 500:
        raise ValueError("limit must be an integer between 1 and 500.")
    clean_event_type = _blank_to_none(event_type)
    clean_month = _blank_to_none(month)
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        events = db.list_investment_events(
            conn,
            investment_id=investment_id,
            event_type=clean_event_type,
            month=clean_month,
            limit=limit,
        )
    return {"events": events}


def create_investment_event_entry(
    investment_id: int,
    payload: dict,
    *,
    db_path: str | None = None,
) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("Payload must be a JSON object.")

    event_date = _blank_to_none(payload.get("event_date"))
    if event_date is None:
        raise ValueError("event_date is required.")

    event_type = _blank_to_none(payload.get("event_type"))
    if event_type is None:
        raise ValueError("event_type is required.")

    amount = _blank_to_none(payload.get("amount"))
    currency = _blank_to_none(payload.get("currency"))
    quantity_delta = _blank_to_none(payload.get("quantity_delta"))
    unit_price = _blank_to_none(payload.get("unit_price"))
    note = _blank_to_none(payload.get("note"))
    if note is not None and not isinstance(note, str):
        raise ValueError("note must be a string or null.")

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        ev = db.record_investment_event(
            conn,
            investment_id=investment_id,
            event_date=event_date,
            event_type=event_type,
            amount=amount,
            currency=currency,
            quantity_delta=quantity_delta,
            unit_price=unit_price,
            note=note,
        )
        holding = db.get_investment_by_id(conn, investment_id)
    return {
        "event": ev,
        "investment": holding,
    }


def remove_investment_event(
    event_id: int,
    *,
    db_path: str | None = None,
) -> bool:
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        return db.delete_investment_event(conn, event_id)


def checkin_investment_valuations(
    payload: dict,
    *,
    db_path: str | None = None,
) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("Payload must be a JSON object.")

    as_of_date = _blank_to_none(payload.get("as_of_date"))
    if as_of_date is None:
        raise ValueError("as_of_date is required.")

    raw_valuations = payload.get("valuations")
    if not isinstance(raw_valuations, list) or not raw_valuations:
        raise ValueError("valuations must be a non-empty list.")

    normalized: list[dict] = []
    for idx, item in enumerate(raw_valuations):
        if not isinstance(item, dict):
            raise ValueError(f"valuations[{idx}] must be a JSON object.")
        inv_id = _parse_optional_positive_int(
            item.get("investment_id"), f"valuations[{idx}].investment_id"
        )
        if inv_id is None:
            raise ValueError(f"valuations[{idx}].investment_id is required.")
        note = _blank_to_none(item.get("note"))
        if note is not None and not isinstance(note, str):
            raise ValueError(f"valuations[{idx}].note must be a string or null.")
        normalized.append({
            "investment_id": inv_id,
            "current_value": _blank_to_none(item.get("current_value")),
            "unit_price": _blank_to_none(item.get("unit_price")),
            "note": note,
        })

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        saved = db.batch_checkin_investment_valuations(
            conn,
            as_of_date=as_of_date,
            valuations=normalized,
        )
    return {"valuations": saved}


def get_analysis_data(
    month: str | None = None,
    macro_group: str | None = None,
    convert_to: str | None = None,
    account_scope: str = "all",
    *,
    db_path: str | None = None,
) -> dict:
    from data_analysis import get_category_sunburst

    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        return get_category_sunburst(
            conn,
            month=month,
            macro_group=macro_group,
            convert_to=convert_to,
            account_scope=account_scope,
        )


# Project expenses (INT-009). Their PDFs are kept apart from bank statements.
def _project_pdf_path(file_hash: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{64}", str(file_hash or "")):
        raise ValueError("Invalid file.")
    return UPLOAD_FOLDER / "projects" / f"{file_hash}.pdf"


def read_project_upload(file_storage) -> dict:
    """Keep the PDF and return what could be read from it, for the user to confirm."""
    validate_pdf_upload(file_storage)
    content = file_storage.stream.read()
    file_hash = hashlib.sha256(content).hexdigest()
    path = _project_pdf_path(file_hash)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    name = secure_filename(file_storage.filename) or "expense.pdf"
    return {"file": file_hash, "file_name": name, **read_project_pdf(str(path))}


def get_project_pdf_path(file_hash: str) -> Path | None:
    path = _project_pdf_path(file_hash)
    return path if path.is_file() else None


def get_projects(*, db_path: str | None = None) -> dict:
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        return get_projects_overview(conn)


def add_project_expense(payload: dict, *, db_path: str | None = None) -> dict:
    file_hash = payload.get("file") or None
    if file_hash and get_project_pdf_path(file_hash) is None:
        raise ValueError("The PDF is no longer available. Choose it again.")
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        db.create_project_expense(
            conn, payload.get("project"), payload.get("date"), payload.get("amount"),
            payload.get("currency"), payload.get("description"), file_hash,
            secure_filename(str(payload.get("file_name") or "")) or None,
        )
        conn.commit()
        return get_projects_overview(conn)


def pay_project_expense(expense_id: int, payload: dict, *, db_path: str | None = None) -> dict | None:
    """Record the payment date of an expense, or clear it with null."""
    if "paid_date" not in payload:
        raise ValueError("paid_date is required")
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        if not db.set_project_expense_paid(conn, expense_id, payload["paid_date"]):
            return None
        conn.commit()
        return get_projects_overview(conn)


def remove_project_expense(expense_id: int, *, db_path: str | None = None) -> dict | None:
    with db.fresh_connection(db_path) as conn:
        db.init_db(conn)
        if not db.delete_project_expense(conn, expense_id):
            return None
        conn.commit()
        return get_projects_overview(conn)
