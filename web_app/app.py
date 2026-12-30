import logging
import os
import re
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv
from flask import Flask, jsonify, request, send_file, send_from_directory
from flask_cors import CORS
from werkzeug.exceptions import SecurityError

APP_DIR = Path(__file__).resolve().parent
ROOT_DIR = APP_DIR.parent
for _path in (str(ROOT_DIR), str(APP_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

load_dotenv(ROOT_DIR / ".env")
load_dotenv()

# Configure verbose debugging & structured logging
logging.basicConfig(
    level=logging.DEBUG,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("web_app")

if __package__:
    from .processor import (
        PROCESSED_FOLDER,
        UPLOAD_FOLDER,
        RuleConflictError,
        acknowledge_leakage_signal,
        apply_category_rules,
        checkin_investment_valuations,
        create_account_entry,
        create_category_rule_entry,
        create_debt_entry,
        create_debt_payment_entry,
        create_investment_entry,
        create_investment_event_entry,
        create_manual_transaction_entry,
        get_accounts_list,
        get_all_chart_data,
        get_analysis_data,
        get_balance_snapshots,
        get_budget_overview,
    get_duplicates,
    remove_all_duplicates,
    resolve_duplicate,
    restore_duplicate,
    get_month_overview_data,
    add_month_income,
    remove_month_income,
    update_card_bill,
    update_month_check,
    update_month_loan,
    set_month_closed,
    read_project_upload,
    get_project_pdf_path,
    get_projects,
    add_project_expense,
    remove_project_expense,
    pay_project_expense,
        get_budget_targets,
        get_category_rules,
        get_dashboard_summary,
        get_debt_cost_data,
        get_debt_installments_data,
        get_debt_payments,
        get_debt_summary_data,
        get_debts_list,
        get_fx_rates,
        get_intake_job,
        get_investment_events,
        get_investments_list,
        get_investments_summary_data,
        get_leakage_data,
        get_manual_transactions,
        get_net_worth_data,
        get_owner_identities,
        get_recent_transactions,
        get_statements,
        get_transactions,
        get_uploaded_pdf_info,
        find_source_pdf,
        get_uva_rates,
        init_db,
        is_uploaded_pdf_pending,
        list_intake_jobs,
        override_transaction,
        process_uploaded_pdf,
        remove_account_entry,
        remove_balance_snapshot,
        remove_budget_target,
        remove_category_rule,
        remove_debt_entry,
        remove_fx_rate,
        remove_investment_entry,
        remove_investment_event,
        remove_leakage_acknowledgment,
        remove_manual_transaction,
        remove_owner_identity,
        remove_uva_rate,
        reprocess_statement,
        save_balance_snapshots,
        save_budget_target,
        save_fx_rate,
        save_owner_identity,
        save_uploaded_pdf,
        save_uva_rate,
        search_transactions_semantic,
        start_intake_job,
        suggest_transaction_category,
        update_account_entry,
        update_debt_entry,
        update_investment_entry,
        validate_pdf_upload,
    )
    from .chat import simple_intent_matches
else:
    from processor import (
        PROCESSED_FOLDER,
        UPLOAD_FOLDER,
        RuleConflictError,
        acknowledge_leakage_signal,
        apply_category_rules,
        checkin_investment_valuations,
        create_account_entry,
        create_category_rule_entry,
        create_debt_entry,
        create_debt_payment_entry,
        create_investment_entry,
        create_investment_event_entry,
        create_manual_transaction_entry,
        get_accounts_list,
        get_all_chart_data,
        get_analysis_data,
        get_balance_snapshots,
        get_budget_overview,
    get_duplicates,
    remove_all_duplicates,
    resolve_duplicate,
    restore_duplicate,
    get_month_overview_data,
    add_month_income,
    remove_month_income,
    update_card_bill,
    update_month_check,
    update_month_loan,
    set_month_closed,
    read_project_upload,
    get_project_pdf_path,
    get_projects,
    add_project_expense,
    remove_project_expense,
    pay_project_expense,
        get_budget_targets,
        get_category_rules,
        get_dashboard_summary,
        get_debt_cost_data,
        get_debt_installments_data,
        get_debt_payments,
        get_debt_summary_data,
        get_debts_list,
        get_fx_rates,
        get_intake_job,
        get_investment_events,
        get_investments_list,
        get_investments_summary_data,
        get_leakage_data,
        get_manual_transactions,
        get_net_worth_data,
        get_owner_identities,
        get_recent_transactions,
        get_statements,
        get_transactions,
        get_uploaded_pdf_info,
        find_source_pdf,
        get_uva_rates,
        init_db,
        is_uploaded_pdf_pending,
        list_intake_jobs,
        override_transaction,
        process_uploaded_pdf,
        remove_account_entry,
        remove_balance_snapshot,
        remove_budget_target,
        remove_category_rule,
        remove_debt_entry,
        remove_fx_rate,
        remove_investment_entry,
        remove_investment_event,
        remove_leakage_acknowledgment,
        remove_manual_transaction,
        remove_owner_identity,
        remove_uva_rate,
        reprocess_statement,
        save_balance_snapshots,
        save_budget_target,
        save_fx_rate,
        save_owner_identity,
        save_uploaded_pdf,
        save_uva_rate,
        search_transactions_semantic,
        start_intake_job,
        suggest_transaction_category,
        update_account_entry,
        update_debt_entry,
        update_investment_entry,
        validate_pdf_upload,
    )
    from chat import simple_intent_matches

UPLOAD_FOLDER.mkdir(parents=True, exist_ok=True)
PROCESSED_FOLDER.mkdir(parents=True, exist_ok=True)

app = Flask(__name__, static_folder=str(APP_DIR / "frontend_static"), static_url_path="/")
app.debug = os.environ.get("FLASK_DEBUG", "").strip().lower() in ("1", "true", "yes")

_raw_cors = (os.environ.get("CORS_ORIGINS") or "").strip()
if _raw_cors:
    _cors_origins: object = [origin.strip() for origin in _raw_cors.split(",") if origin.strip()]
else:
    _cors_origins = re.compile(r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$")
CORS(app, resources={r"/api/*": {"origins": _cors_origins}})

app.config["UPLOAD_FOLDER"] = str(UPLOAD_FOLDER)
app.config["MAX_CONTENT_LENGTH"] = int(os.environ.get("MAX_UPLOAD_MB", "50")) * 1024 * 1024

# Names the app answers to. Without this, a website can point its own name at this computer
# and read the app as if it were that website (DNS rebinding).
app.config["TRUSTED_HOSTS"] = ["127.0.0.1", "localhost"] + [
    host.strip()
    for host in f"{os.environ.get('FLASK_HOST', '')},{os.environ.get('ALLOWED_HOSTS', '')}".split(",")
    if host.strip() and host.strip() not in ("0.0.0.0", "::")
]

init_db()


@app.errorhandler(SecurityError)
def untrusted_host(_error):
    return jsonify({"error": "Unknown host name. Add it to ALLOWED_HOSTS to use it."}), 400


@app.errorhandler(413)
def request_entity_too_large(_error):
    return jsonify({"error": "Uploaded file exceeds maximum allowed size."}), 413


def _parse_query_bool(raw: str | None) -> bool:
    if raw is None:
        return False
    return raw.strip().lower() in ("1", "true", "yes")


def _is_known_origin(origin: str) -> bool:
    if urlsplit(origin).netloc.lower() == request.host.lower():
        return True
    if isinstance(_cors_origins, re.Pattern):
        return _cors_origins.fullmatch(origin) is not None
    return origin in _cors_origins


@app.before_request
def refuse_other_websites():
    """
    CORS only stops other websites from reading answers: their requests still arrive.
    Browsers say where a request comes from, so refuse those that come from elsewhere.
    """
    if not request.path.startswith("/api/"):
        return None
    origin = request.headers.get("Origin")
    if origin is not None:
        known = _is_known_origin(origin)
    else:
        known = request.headers.get("Sec-Fetch-Site") != "cross-site"
    if known:
        return None
    logger.warning(f"Refused {request.method} {request.path} from another website")
    return jsonify({"error": "Requests from other websites are not allowed."}), 403


@app.after_request
def protect_page(response):
    """Another website cannot show the app inside its own page to capture clicks."""
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.before_request
def log_request_info():
    logger.debug(f"--> Incoming {request.method} {request.path} | Args: {dict(request.args)}")


@app.route("/api/upload", methods=["POST"])
def upload_file():
    logger.info("Received /api/upload request.")
    if "file" not in request.files:
        logger.warning("Upload failed: No file part in request.")
        return jsonify({"error": "No file part in the request."}), 400

    file = request.files["file"]
    if not file or file.filename == "":
        logger.warning("Upload failed: Empty filename.")
        return jsonify({"error": "No file selected for upload."}), 400

    try:
        validate_pdf_upload(file)
    except ValueError as exc:
        logger.warning(f"Upload validation rejected '{file.filename}': {exc}")
        return jsonify({"error": str(exc)}), 400

    try:
        file_id = str(uuid.uuid4())
        saved_path = save_uploaded_pdf(file, file_id)
        info = get_uploaded_pdf_info(file_id)

        logger.info(f"Successfully saved uploaded file: {info['file_name']} (ID: {file_id}) at {saved_path}")
        return jsonify({
            "fileId": file_id,
            "fileName": info["file_name"],
            "status": "uploaded",
            "message": f"File '{info['file_name']}' uploaded successfully.",
        })
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during /api/upload: {exc}")
        return jsonify({"error": f"Failed to upload file: {str(exc)}"}), 500


@app.route("/api/process_upload/<file_id>", methods=["POST"])
def process_upload(file_id):
    logger.info(f"Received request to process uploaded file_id={file_id}")
    body = request.get_json(silent=True) or {}
    is_async = _parse_query_bool(request.args.get("async")) or (
        isinstance(body, dict) and bool(body.get("async"))
    )

    try:
        info = get_uploaded_pdf_info(file_id)
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except FileNotFoundError:
        return jsonify({"success": False, "error": f"Uploaded file '{file_id}' not found."}), 404

    if info["status"] == "processed":
        return jsonify({
            "success": False,
            "already_processed": True,
            "error": "This statement has already been processed.",
        }), 409

    if is_async:
        try:
            job = start_intake_job(file_id)
            return jsonify(job), 202
        except FileNotFoundError:
            return jsonify({"success": False, "error": f"Uploaded file '{file_id}' not found."}), 404
        except ValueError as exc:
            return jsonify({"success": False, "already_processed": True, "error": str(exc)}), 409
        except Exception as exc:
            logger.exception(f"Exception starting async intake job for file_id={file_id}: {exc}")
            return jsonify({"success": False, "error": str(exc)}), 500

    try:
        result = process_uploaded_pdf(file_id)
        return jsonify(result), 200
    except Exception as exc:
        logger.exception(f"Exception during /api/process_upload/{file_id}: {exc}")
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/jobs", methods=["GET"])
def list_jobs_route():
    raw_limit = request.args.get("limit", "20")
    try:
        limit = max(1, min(int(raw_limit), 200))
    except (TypeError, ValueError):
        return jsonify({"error": "limit must be a valid integer."}), 400
    return jsonify({"jobs": list_intake_jobs(limit=limit)}), 200


@app.route("/api/jobs/<job_id>", methods=["GET"])
def get_job_route(job_id):
    job = get_intake_job(job_id)
    if job is None:
        return jsonify({"error": "Job not found."}), 404
    return jsonify(job), 200


@app.route("/api/charts", methods=["GET"])
def charts():
    month = request.args.get("month")
    macro_group = request.args.get("macro_group")
    convert_to = request.args.get("convert_to")
    account_scope = request.args.get("account_scope") or "all"
    logger.info(
        f"Fetching /api/charts with month={month}, macro_group={macro_group}, "
        f"convert_to={convert_to}, account_scope={account_scope}"
    )
    try:
        return jsonify(
            get_all_chart_data(
                month=month,
                macro_group=macro_group,
                convert_to=convert_to,
                account_scope=account_scope,
            )
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/chat", methods=["POST"])
def chat():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body is required."}), 400

    message = (data.get("message") or "").strip() if isinstance(data.get("message"), str) else ""
    raw_file_id = data.get("fileId")
    file_id = raw_file_id.strip() if isinstance(raw_file_id, str) and raw_file_id.strip() else None

    raw_history = data.get("history")
    if raw_history is not None and not isinstance(raw_history, list):
        return jsonify({"error": "history must be a list of message objects."}), 400

    history: list[dict] = []
    if isinstance(raw_history, list):
        for item in raw_history:
            if not isinstance(item, dict):
                continue
            role = item.get("role").strip() if isinstance(item.get("role"), str) else "user"
            text_val = item.get("text") if isinstance(item.get("text"), str) else item.get("content")
            if isinstance(text_val, str) and text_val.strip():
                clean_text = text_val.strip()
                history.append({"role": role or "user", "text": clean_text, "content": clean_text})

    logger.info(
        f"Received /api/chat message: '{message}' | fileId: {file_id} | history_len: {len(history)}"
    )

    if not message:
        return jsonify({"error": "Message text is required."}), 400

    stale_file_id = False
    if file_id:
        pending = is_uploaded_pdf_pending(file_id)
        if simple_intent_matches(message) and pending:
            logger.info(f"Detected processing intent for pending fileId={file_id}.")
            if bool(data.get("async")):
                job = start_intake_job(file_id)
                return jsonify({
                    "reply": job["message"],
                    "action": "queued",
                    "job_id": job["job_id"],
                    "job": job,
                    "fileId": None,
                    "clearFileId": True,
                }), 202
            result = process_uploaded_pdf(file_id)
            logger.info(f"Intake processing result for fileId={file_id}: {result}")
            return jsonify({
                "reply": result["message"],
                "action": result.get("action", "processed"),
                "fileId": None,
                "clearFileId": True,
                "charts": result.get("charts") or get_all_chart_data(),
            }), 200
        if not pending:
            stale_file_id = True

    try:
        from data_analysis.analysis import answer_chat_query
        from db import db as db_mod

        with db_mod.fresh_connection() as conn:
            result = answer_chat_query(conn, message, history)
        if stale_file_id:
            result = dict(result)
            result["clearFileId"] = True
            result["fileId"] = None
        return jsonify(result), 200
    except Exception as exc:
        logger.exception(f"Exception during /api/chat: {exc}")
        return jsonify({
            "reply": "No pude consultar tus datos. Inténtalo de nuevo. / "
                     "I couldn't query your data just now. Please try again."
        }), 500


@app.route("/api/summary", methods=["GET"])
def summary():
    convert_to = request.args.get("convert_to")
    try:
        return jsonify(get_dashboard_summary(convert_to=convert_to))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/transactions", methods=["GET"])
def transactions():
    raw_limit = request.args.get("limit", "20")
    raw_offset = request.args.get("offset", "0")
    try:
        limit = max(1, min(int(raw_limit), 500))
        offset = max(0, int(raw_offset))
    except (TypeError, ValueError):
        return jsonify({"error": "limit and offset must be valid integers."}), 400

    uncategorized_only = _parse_query_bool(request.args.get("uncategorized"))
    category = (request.args.get("category") or "").strip() or None
    account_type = (request.args.get("account_type") or "").strip() or None
    bank = (request.args.get("bank") or "").strip() or None

    rows = get_transactions(
        limit=limit,
        offset=offset,
        uncategorized_only=uncategorized_only,
        category=category,
        account_type=account_type,
        bank=bank,
    )
    return jsonify(rows)


@app.route("/api/transactions/<int:txn_id>", methods=["PATCH"])
def patch_transaction(txn_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body is required."}), 400

    try:
        updated, linked_event = override_transaction(txn_id, data, include_link=True)
    except LookupError as exc:
        return jsonify({"error": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during PATCH /api/transactions/{txn_id}: {exc}")
        return jsonify({"error": f"Failed to update transaction: {str(exc)}"}), 500

    if updated is None:
        return jsonify({"error": f"Transaction {txn_id} not found."}), 404

    response_payload: dict = {
        "transaction": updated,
        "charts": get_all_chart_data(),
    }
    if "investment_id" in data:
        response_payload["investment_event"] = linked_event
    return jsonify(response_payload), 200


@app.route("/api/category_rules", methods=["GET"])
def list_category_rules_route():
    return jsonify(get_category_rules(enabled_only=False)), 200


@app.route("/api/category_rules", methods=["POST"])
def create_category_rule_route():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body is required."}), 400

    try:
        result = create_category_rule_entry(data)
    except RuleConflictError as exc:
        return jsonify({
            "error": str(exc),
            "code": "RULE_CONFLICT",
            "conflicts": exc.conflicts,
        }), 409
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during POST /api/category_rules: {exc}")
        return jsonify({"error": f"Failed to create category rule: {str(exc)}"}), 500

    if "applied" in result:
        result["charts"] = get_all_chart_data()

    return jsonify(result), 201


@app.route("/api/category_rules/<int:rule_id>", methods=["DELETE"])
def delete_category_rule_route(rule_id):
    try:
        deleted = remove_category_rule(rule_id)
    except Exception as exc:
        logger.exception(f"Exception during DELETE /api/category_rules/{rule_id}: {exc}")
        return jsonify({"error": f"Failed to delete category rule: {str(exc)}"}), 500

    if not deleted:
        return jsonify({"error": f"Category rule {rule_id} not found."}), 404

    return jsonify({"deleted": True, "id": rule_id}), 200


@app.route("/api/category_rules/apply", methods=["POST"])
def apply_category_rules_route():
    data = request.get_json(silent=True)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body is required."}), 400

    uncategorized_only = data.get("uncategorized_only", True)
    if not isinstance(uncategorized_only, bool):
        return jsonify({"error": "uncategorized_only must be a boolean."}), 400

    try:
        stats = apply_category_rules(uncategorized_only=uncategorized_only, reembed=True)
    except Exception as exc:
        logger.exception(f"Exception during POST /api/category_rules/apply: {exc}")
        return jsonify({"error": f"Failed to apply category rules: {str(exc)}"}), 500

    return jsonify({
        "applied": stats,
        "charts": get_all_chart_data(),
    }), 200


@app.route("/api/statements", methods=["GET"])
def list_statements_route():
    return jsonify({"statements": get_statements()}), 200


@app.route("/api/statements/<file_id>/reprocess", methods=["POST"])
def reprocess_statement_route(file_id):
    try:
        return jsonify(reprocess_statement(file_id)), 200
    except FileNotFoundError:
        return jsonify({"error": "The PDF for this statement is no longer available."}), 404
    except LookupError as exc:
        return jsonify({"error": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception reprocessing statement {file_id}: {exc}")
        return jsonify({"error": f"Failed to reprocess statement: {str(exc)}"}), 500


def _duplicates_response(action):
    try:
        return jsonify(action()), 200
    except LookupError as exc:
        return jsonify({"error": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception handling duplicates: {exc}")
        return jsonify({"error": f"Failed to update duplicates: {str(exc)}"}), 500


@app.route("/api/duplicates", methods=["GET"])
def list_duplicates_route():
    return _duplicates_response(get_duplicates)


@app.route("/api/duplicates/clean", methods=["POST"])
def clean_duplicates_route():
    return _duplicates_response(remove_all_duplicates)


@app.route("/api/duplicates/resolve", methods=["POST"])
def resolve_duplicate_route():
    payload = request.get_json(silent=True) or {}
    return _duplicates_response(lambda: resolve_duplicate(payload))


@app.route("/api/duplicates/<int:removal_id>/restore", methods=["POST"])
def restore_duplicate_route(removal_id):
    return _duplicates_response(lambda: restore_duplicate(removal_id))


@app.route("/api/owner_identities", methods=["GET"])
def list_owner_identities_route():
    return jsonify({"identities": get_owner_identities()}), 200


@app.route("/api/owner_identities", methods=["POST"])
def create_owner_identity_route():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body is required."}), 400
    try:
        result = save_owner_identity(data)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        # Log the type only: the message could contain personal data
        logger.error(f"Exception during POST /api/owner_identities: {type(exc).__name__}")
        return jsonify({"error": "Failed to save identity."}), 500
    result["charts"] = get_all_chart_data()
    return jsonify(result), 201


@app.route("/api/owner_identities/<int:identity_id>", methods=["DELETE"])
def delete_owner_identity_route(identity_id):
    result = remove_owner_identity(identity_id)
    if result is None:
        return jsonify({"error": f"Identity {identity_id} not found."}), 404
    result["charts"] = get_all_chart_data()
    return jsonify(result), 200


@app.route("/api/fx_rates", methods=["GET"])
def list_fx_rates_route():
    raw_limit = request.args.get("limit", "100")
    try:
        limit = max(1, min(int(raw_limit), 500))
    except (TypeError, ValueError):
        return jsonify({"error": "limit must be a valid integer."}), 400
    return jsonify(get_fx_rates(limit=limit)), 200


@app.route("/api/fx_rates", methods=["POST"])
def upsert_fx_rate_route():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body is required."}), 400
    try:
        result = save_fx_rate(data)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during POST /api/fx_rates: {exc}")
        return jsonify({"error": f"Failed to save FX rate: {str(exc)}"}), 500
    return jsonify(result), 201


@app.route("/api/fx_rates/<as_of_date>", methods=["DELETE"])
def delete_fx_rate_route(as_of_date):
    try:
        result = remove_fx_rate(as_of_date)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during DELETE /api/fx_rates/{as_of_date}: {exc}")
        return jsonify({"error": f"Failed to delete FX rate: {str(exc)}"}), 500

    if result is None:
        return jsonify({"error": f"FX rate for {as_of_date} not found."}), 404
    return jsonify(result), 200


@app.route("/api/uva_rates", methods=["GET"])
def list_uva_rates_route():
    raw_limit = request.args.get("limit", "100")
    try:
        limit = max(1, min(int(raw_limit), 500))
    except (TypeError, ValueError):
        return jsonify({"error": "limit must be a valid integer."}), 400
    return jsonify(get_uva_rates(limit=limit)), 200


@app.route("/api/uva_rates", methods=["POST"])
def upsert_uva_rate_route():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body is required."}), 400
    try:
        result = save_uva_rate(data)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during POST /api/uva_rates: {exc}")
        return jsonify({"error": f"Failed to save UVA rate: {str(exc)}"}), 500
    return jsonify(result), 201


@app.route("/api/uva_rates/<as_of_date>", methods=["DELETE"])
def delete_uva_rate_route(as_of_date):
    try:
        result = remove_uva_rate(as_of_date)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during DELETE /api/uva_rates/{as_of_date}: {exc}")
        return jsonify({"error": f"Failed to delete UVA rate: {str(exc)}"}), 500

    if result is None:
        return jsonify({"error": f"UVA rate for {as_of_date} not found."}), 404
    return jsonify(result), 200


@app.route("/api/month_overview", methods=["GET"])
def month_overview_route():
    month = (request.args.get("month") or "").strip() or None
    try:
        return jsonify(get_month_overview_data(month=month)), 200
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during GET /api/month_overview: {exc}")
        return jsonify({"error": f"Failed to load the month: {str(exc)}"}), 500


def _month_change(action, *args):
    """Run a change to the monthly closing and return the month it applies to."""
    try:
        result = action(*args)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during {request.method} {request.path}: {exc}")
        return jsonify({"error": "Failed to save the change."}), 500
    if result is None:
        return jsonify({"error": "Not found. Refresh the page."}), 404
    return jsonify(result), 200


def _json_object() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


@app.route("/api/month_income", methods=["POST"])
def add_month_income_route():
    return _month_change(add_month_income, _json_object())


@app.route("/api/month_income/<int:income_id>", methods=["DELETE"])
def remove_month_income_route(income_id):
    return _month_change(remove_month_income, income_id)


@app.route("/api/card_bills", methods=["PATCH"])
def update_card_bill_route():
    return _month_change(update_card_bill, _json_object())


@app.route("/api/month_checks", methods=["PUT"])
def update_month_check_route():
    return _month_change(update_month_check, _json_object())


@app.route("/api/month_loans", methods=["PUT"])
def update_month_loan_route():
    return _month_change(update_month_loan, _json_object())


@app.route("/api/month_closings/<month>", methods=["PUT", "DELETE"])
def month_closing_route(month):
    return _month_change(set_month_closed, month, request.method == "PUT")


@app.route("/api/projects", methods=["GET"])
def projects_route():
    return _month_change(get_projects)


@app.route("/api/projects/read", methods=["POST"])
def read_project_pdf_route():
    return _month_change(read_project_upload, request.files.get("file"))


@app.route("/api/projects/expenses", methods=["POST"])
def add_project_expense_route():
    return _month_change(add_project_expense, _json_object())


@app.route("/api/projects/expenses/<int:expense_id>", methods=["PATCH"])
def pay_project_expense_route(expense_id):
    return _month_change(pay_project_expense, expense_id, _json_object())


@app.route("/api/projects/expenses/<int:expense_id>", methods=["DELETE"])
def remove_project_expense_route(expense_id):
    return _month_change(remove_project_expense, expense_id)


@app.route("/api/projects/file/<file_hash>", methods=["GET"])
def project_file_route(file_hash):
    try:
        path = get_project_pdf_path(file_hash)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if path is None:
        return jsonify({"error": "PDF not found."}), 404
    return send_file(path, mimetype="application/pdf")


@app.route("/api/budget", methods=["GET"])
def budget_overview_route():
    month = (request.args.get("month") or "").strip() or None
    convert_to = request.args.get("convert_to")
    try:
        return jsonify(get_budget_overview(month=month, convert_to=convert_to)), 200
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during GET /api/budget: {exc}")
        return jsonify({"error": f"Failed to load budget overview: {str(exc)}"}), 500


@app.route("/api/budget_targets", methods=["GET"])
def list_budget_targets_route():
    month = (request.args.get("month") or "").strip() or None
    try:
        return jsonify(get_budget_targets(month=month)), 200
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during GET /api/budget_targets: {exc}")
        return jsonify({"error": f"Failed to list budget targets: {str(exc)}"}), 500


@app.route("/api/budget_targets", methods=["POST", "PUT"])
def upsert_budget_target_route():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body is required."}), 400
    try:
        result = save_budget_target(data)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during {request.method} /api/budget_targets: {exc}")
        return jsonify({"error": f"Failed to save budget target: {str(exc)}"}), 500

    status_code = 201 if request.method == "POST" else 200
    return jsonify(result), status_code


@app.route("/api/budget_targets/<int:target_id>", methods=["DELETE"])
def delete_budget_target_route(target_id):
    try:
        deleted = remove_budget_target(target_id)
    except Exception as exc:
        logger.exception(f"Exception during DELETE /api/budget_targets/{target_id}: {exc}")
        return jsonify({"error": f"Failed to delete budget target: {str(exc)}"}), 500

    if not deleted:
        return jsonify({"error": f"Budget target {target_id} not found."}), 404
    return jsonify({"deleted": True, "id": target_id}), 200


@app.route("/api/manual_transactions", methods=["GET"])
def list_manual_transactions_route():
    raw_limit = request.args.get("limit", "100")
    try:
        limit = max(1, min(int(raw_limit), 500))
    except (TypeError, ValueError):
        return jsonify({"error": "limit must be a valid integer."}), 400

    month = (request.args.get("month") or "").strip() or None
    try:
        return jsonify(get_manual_transactions(month=month, limit=limit)), 200
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during GET /api/manual_transactions: {exc}")
        return jsonify({"error": f"Failed to list manual transactions: {str(exc)}"}), 500


@app.route("/api/manual_transactions", methods=["POST"])
def create_manual_transaction_route():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body is required."}), 400
    try:
        saved = create_manual_transaction_entry(data)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during POST /api/manual_transactions: {exc}")
        return jsonify({"error": f"Failed to create manual transaction: {str(exc)}"}), 500

    return jsonify({
        "transaction": saved,
        "charts": get_all_chart_data(),
    }), 201


@app.route("/api/manual_transactions/<int:txn_id>", methods=["DELETE"])
def delete_manual_transaction_route(txn_id):
    try:
        deleted = remove_manual_transaction(txn_id)
    except Exception as exc:
        logger.exception(f"Exception during DELETE /api/manual_transactions/{txn_id}: {exc}")
        return jsonify({"error": f"Failed to delete manual transaction: {str(exc)}"}), 500

    if not deleted:
        return jsonify({"error": f"Manual transaction {txn_id} not found."}), 404
    return jsonify({
        "deleted": True,
        "id": txn_id,
        "charts": get_all_chart_data(),
    }), 200


@app.route("/api/debt/summary", methods=["GET"])
def debt_summary_route():
    convert_to = request.args.get("convert_to")
    try:
        return jsonify(get_debt_summary_data(convert_to=convert_to)), 200
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during GET /api/debt/summary: {exc}")
        return jsonify({"error": f"Failed to load debt summary: {str(exc)}"}), 500


@app.route("/api/debt/installments", methods=["GET"])
def debt_installments_route():
    convert_to = request.args.get("convert_to")
    try:
        return jsonify(get_debt_installments_data(convert_to=convert_to)), 200
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during GET /api/debt/installments: {exc}")
        return jsonify({"error": f"Failed to load installment ledger: {str(exc)}"}), 500


@app.route("/api/debt/cost", methods=["GET"])
def debt_cost_route():
    month = (request.args.get("month") or "").strip() or None
    convert_to = request.args.get("convert_to")
    try:
        return jsonify(get_debt_cost_data(month=month, convert_to=convert_to)), 200
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during GET /api/debt/cost: {exc}")
        return jsonify({"error": f"Failed to load cost of debt: {str(exc)}"}), 500


@app.route("/api/debts", methods=["GET"])
def list_debts_route():
    raw_active = request.args.get("active_only")
    if raw_active is None:
        active_only = True
    else:
        norm = raw_active.strip().lower()
        if norm in ("1", "true", "yes"):
            active_only = True
        elif norm in ("0", "false", "no"):
            active_only = False
        else:
            return jsonify({"error": "active_only must be 'true' or 'false'."}), 400
    return jsonify(get_debts_list(active_only=active_only)), 200


@app.route("/api/debts", methods=["POST"])
def create_debt_route():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body is required."}), 400
    try:
        result = create_debt_entry(data)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during POST /api/debts: {exc}")
        return jsonify({"error": f"Failed to create debt: {str(exc)}"}), 500
    return jsonify(result), 201


@app.route("/api/debts/<int:debt_id>", methods=["PUT", "PATCH"])
def update_debt_route(debt_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body is required."}), 400
    try:
        result = update_debt_entry(debt_id, data)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during {request.method} /api/debts/{debt_id}: {exc}")
        return jsonify({"error": f"Failed to update debt: {str(exc)}"}), 500

    if result is None:
        return jsonify({"error": f"Debt {debt_id} not found."}), 404
    return jsonify(result), 200


@app.route("/api/debts/<int:debt_id>", methods=["DELETE"])
def delete_debt_route(debt_id):
    try:
        result = remove_debt_entry(debt_id)
    except Exception as exc:
        logger.exception(f"Exception during DELETE /api/debts/{debt_id}: {exc}")
        return jsonify({"error": f"Failed to delete debt: {str(exc)}"}), 500

    if result is None:
        return jsonify({"error": f"Debt {debt_id} not found."}), 404
    return jsonify(result), 200


@app.route("/api/debts/<int:debt_id>/payments", methods=["GET"])
def list_debt_payments_route(debt_id):
    raw_limit = request.args.get("limit", "100")
    try:
        limit = max(1, min(int(raw_limit), 500))
    except (TypeError, ValueError):
        return jsonify({"error": "limit must be a valid integer."}), 400

    result = get_debt_payments(debt_id, limit=limit)
    if result is None:
        return jsonify({"error": f"Debt {debt_id} not found."}), 404
    return jsonify(result), 200


@app.route("/api/debts/<int:debt_id>/payments", methods=["POST"])
def create_debt_payment_route(debt_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body is required."}), 400
    try:
        result = create_debt_payment_entry(debt_id, data)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during POST /api/debts/{debt_id}/payments: {exc}")
        return jsonify({"error": f"Failed to record debt payment: {str(exc)}"}), 500

    if result is None:
        return jsonify({"error": f"Debt {debt_id} not found."}), 404
    return jsonify(result), 201


@app.route("/api/net_worth", methods=["GET"])
def net_worth_route():
    as_of_date = (request.args.get("as_of_date") or "").strip() or None
    convert_to = request.args.get("convert_to")
    scope = (request.args.get("scope") or "total").strip().lower()
    try:
        return jsonify(
            get_net_worth_data(as_of_date=as_of_date, convert_to=convert_to, scope=scope)
        ), 200
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during GET /api/net_worth: {exc}")
        return jsonify({"error": f"Failed to load net worth: {str(exc)}"}), 500


@app.route("/api/accounts", methods=["GET"])
def list_accounts_route():
    raw_active = request.args.get("active_only")
    if raw_active is None:
        active_only = True
    else:
        norm = raw_active.strip().lower()
        if norm in ("1", "true", "yes"):
            active_only = True
        elif norm in ("0", "false", "no"):
            active_only = False
        else:
            return jsonify({"error": "active_only must be 'true' or 'false'."}), 400
    return jsonify(get_accounts_list(active_only=active_only)), 200


@app.route("/api/accounts", methods=["POST"])
def create_account_route():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body is required."}), 400
    try:
        result = create_account_entry(data)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during POST /api/accounts: {exc}")
        return jsonify({"error": f"Failed to create account: {str(exc)}"}), 500
    return jsonify(result), 201


@app.route("/api/accounts/<int:account_id>", methods=["PUT", "PATCH"])
def update_account_route(account_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body is required."}), 400
    try:
        result = update_account_entry(account_id, data)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during {request.method} /api/accounts/{account_id}: {exc}")
        return jsonify({"error": f"Failed to update account: {str(exc)}"}), 500

    if result is None:
        return jsonify({"error": f"Account {account_id} not found."}), 404
    return jsonify(result), 200


@app.route("/api/accounts/<int:account_id>", methods=["DELETE"])
def delete_account_route(account_id):
    try:
        result = remove_account_entry(account_id)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 409
    except Exception as exc:
        logger.exception(f"Exception during DELETE /api/accounts/{account_id}: {exc}")
        return jsonify({"error": f"Failed to delete account: {str(exc)}"}), 500

    if result is None:
        return jsonify({"error": f"Account {account_id} not found."}), 404
    return jsonify(result), 200


@app.route("/api/balance_snapshots", methods=["GET"])
def list_balance_snapshots_route():
    raw_limit = request.args.get("limit", "200")
    try:
        limit = max(1, min(int(raw_limit), 500))
    except (TypeError, ValueError):
        return jsonify({"error": "limit must be a valid integer."}), 400

    raw_account_id = (request.args.get("account_id") or "").strip()
    if raw_account_id:
        try:
            account_id: int | None = int(raw_account_id)
        except (TypeError, ValueError):
            return jsonify({"error": "account_id must be a valid integer."}), 400
    else:
        account_id = None

    month = (request.args.get("month") or "").strip() or None
    try:
        return jsonify(
            get_balance_snapshots(account_id=account_id, month=month, limit=limit)
        ), 200
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during GET /api/balance_snapshots: {exc}")
        return jsonify({"error": f"Failed to list balance snapshots: {str(exc)}"}), 500


@app.route("/api/balance_snapshots", methods=["POST"])
def upsert_balance_snapshots_route():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body is required."}), 400
    try:
        result = save_balance_snapshots(data)
    except LookupError as exc:
        return jsonify({"error": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during POST /api/balance_snapshots: {exc}")
        return jsonify({"error": f"Failed to save balance snapshot(s): {str(exc)}"}), 500
    return jsonify(result), 201


@app.route("/api/balance_snapshots/<int:snapshot_id>", methods=["DELETE"])
def delete_balance_snapshot_route(snapshot_id):
    try:
        result = remove_balance_snapshot(snapshot_id)
    except Exception as exc:
        logger.exception(f"Exception during DELETE /api/balance_snapshots/{snapshot_id}: {exc}")
        return jsonify({"error": f"Failed to delete balance snapshot: {str(exc)}"}), 500

    if result is None:
        return jsonify({"error": f"Balance snapshot {snapshot_id} not found."}), 404
    return jsonify(result), 200


@app.route("/api/leakage", methods=["GET"])
def leakage_route():
    convert_to = request.args.get("convert_to")
    include_acknowledged = _parse_query_bool(request.args.get("include_acknowledged"))
    try:
        return jsonify(
            get_leakage_data(
                convert_to=convert_to,
                include_acknowledged=include_acknowledged,
            )
        ), 200
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during GET /api/leakage: {exc}")
        return jsonify({"error": f"Failed to load money leakage signals: {str(exc)}"}), 500


@app.route("/api/leakage/acknowledge", methods=["POST"])
def acknowledge_leakage_route():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body is required."}), 400
    try:
        saved = acknowledge_leakage_signal(
            signal_type=data.get("signal_type"),
            fingerprint=data.get("fingerprint"),
            status=data.get("status"),
            note=data.get("note"),
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during POST /api/leakage/acknowledge: {exc}")
        return jsonify({"error": f"Failed to acknowledge leakage signal: {str(exc)}"}), 500
    return jsonify({"acknowledgment": saved}), 200


@app.route("/api/leakage/acknowledge/<path:fingerprint>", methods=["DELETE"])
def delete_leakage_acknowledgment_route(fingerprint):
    try:
        deleted = remove_leakage_acknowledgment(fingerprint)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during DELETE /api/leakage/acknowledge/{fingerprint}: {exc}")
        return jsonify({"error": f"Failed to remove leakage acknowledgment: {str(exc)}"}), 500

    if not deleted:
        return jsonify({"error": "Acknowledgment not found."}), 404
    return jsonify({"deleted": True, "fingerprint": fingerprint}), 200


@app.route("/api/search", methods=["GET"])
def semantic_search_route():
    q = (request.args.get("q") or "").strip()
    if not q:
        return jsonify({"error": "Query parameter 'q' is required."}), 400

    raw_limit = request.args.get("limit", "50")
    try:
        limit = int(raw_limit)
    except (TypeError, ValueError):
        return jsonify({"error": "limit must be an integer between 1 and 500."}), 400
    if limit < 1 or limit > 500:
        return jsonify({"error": "limit must be an integer between 1 and 500."}), 400

    month = (request.args.get("month") or "").strip() or None
    currency = (request.args.get("currency") or "").strip() or None
    account_type = (request.args.get("account_type") or "").strip() or None
    category = (request.args.get("category") or "").strip() or None

    try:
        result = search_transactions_semantic(
            query=q,
            month=month,
            currency=currency,
            account_type=account_type,
            category=category,
            limit=limit,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during GET /api/search: {exc}")
        return jsonify({"error": f"Semantic search failed: {str(exc)}"}), 500
    return jsonify(result), 200


@app.route("/api/transactions/<int:txn_id>/suggest_category", methods=["GET"])
def suggest_transaction_category_route(txn_id):
    try:
        suggestion = suggest_transaction_category(txn_id)
    except LookupError as exc:
        return jsonify({"error": str(exc)}), 404
    except Exception as exc:
        logger.exception(f"Exception during GET /api/transactions/{txn_id}/suggest_category: {exc}")
        return jsonify({"error": f"Failed to suggest category: {str(exc)}"}), 500
    return jsonify({"txn_id": txn_id, "suggestion": suggestion}), 200


@app.route("/api/investments", methods=["GET"])
def list_investments_route():
    raw_active = request.args.get("active_only")
    if raw_active is None:
        active_only = True
    else:
        norm = raw_active.strip().lower()
        if norm in ("1", "true", "yes"):
            active_only = True
        elif norm in ("0", "false", "no"):
            active_only = False
        else:
            return jsonify({"error": "active_only must be 'true' or 'false'."}), 400

    vehicle_type = (request.args.get("vehicle_type") or "").strip() or None
    liquidity_tier = (request.args.get("liquidity_tier") or "").strip() or None
    try:
        return jsonify(
            get_investments_list(
                active_only=active_only,
                vehicle_type=vehicle_type,
                liquidity_tier=liquidity_tier,
            )
        ), 200
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during GET /api/investments: {exc}")
        return jsonify({"error": f"Failed to list investments: {str(exc)}"}), 500


@app.route("/api/investments", methods=["POST"])
def create_investment_route():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body is required."}), 400
    try:
        result = create_investment_entry(data)
    except LookupError as exc:
        return jsonify({"error": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during POST /api/investments: {exc}")
        return jsonify({"error": f"Failed to create investment: {str(exc)}"}), 500
    return jsonify(result), 201


@app.route("/api/investments/summary", methods=["GET"])
def investments_summary_route():
    month = (request.args.get("month") or "").strip() or None
    convert_to = request.args.get("convert_to")
    scope = (request.args.get("scope") or "total").strip().lower()
    try:
        return jsonify(
            get_investments_summary_data(
                month=month,
                convert_to=convert_to,
                scope=scope,
            )
        ), 200
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during GET /api/investments/summary: {exc}")
        return jsonify({"error": f"Failed to load investment summary: {str(exc)}"}), 500


@app.route("/api/investments/events", methods=["GET"])
def list_investment_events_route():
    raw_limit = request.args.get("limit", "100")
    try:
        limit = int(raw_limit)
    except (TypeError, ValueError):
        return jsonify({"error": "limit must be an integer between 1 and 500."}), 400
    if limit < 1 or limit > 500:
        return jsonify({"error": "limit must be an integer between 1 and 500."}), 400

    raw_inv_id = (request.args.get("investment_id") or "").strip()
    if raw_inv_id:
        try:
            investment_id: int | None = int(raw_inv_id)
        except (TypeError, ValueError):
            return jsonify({"error": "investment_id must be a valid integer."}), 400
    else:
        investment_id = None

    event_type = (request.args.get("event_type") or "").strip() or None
    month = (request.args.get("month") or "").strip() or None
    try:
        return jsonify(
            get_investment_events(
                investment_id=investment_id,
                event_type=event_type,
                month=month,
                limit=limit,
            )
        ), 200
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during GET /api/investments/events: {exc}")
        return jsonify({"error": f"Failed to list investment events: {str(exc)}"}), 500


@app.route("/api/investments/events/<int:event_id>", methods=["DELETE"])
def delete_investment_event_route(event_id):
    try:
        deleted = remove_investment_event(event_id)
    except Exception as exc:
        logger.exception(f"Exception during DELETE /api/investments/events/{event_id}: {exc}")
        return jsonify({"error": f"Failed to delete investment event: {str(exc)}"}), 500

    if not deleted:
        return jsonify({"error": f"Investment event {event_id} not found."}), 404
    return jsonify({"deleted": True, "id": event_id}), 200


@app.route("/api/investments/checkin", methods=["POST"])
def checkin_investment_valuations_route():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body is required."}), 400
    try:
        result = checkin_investment_valuations(data)
    except LookupError as exc:
        return jsonify({"error": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during POST /api/investments/checkin: {exc}")
        return jsonify({"error": f"Failed to record investment check-in: {str(exc)}"}), 500
    return jsonify(result), 200


@app.route("/api/investments/<int:inv_id>", methods=["PUT", "PATCH"])
def update_investment_route(inv_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body is required."}), 400
    try:
        result = update_investment_entry(inv_id, data)
    except LookupError as exc:
        return jsonify({"error": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during {request.method} /api/investments/{inv_id}: {exc}")
        return jsonify({"error": f"Failed to update investment: {str(exc)}"}), 500

    if result is None:
        return jsonify({"error": f"Investment {inv_id} not found."}), 404
    return jsonify(result), 200


@app.route("/api/investments/<int:inv_id>", methods=["DELETE"])
def delete_investment_route(inv_id):
    try:
        deleted = remove_investment_entry(inv_id)
    except Exception as exc:
        logger.exception(f"Exception during DELETE /api/investments/{inv_id}: {exc}")
        return jsonify({"error": f"Failed to delete investment: {str(exc)}"}), 500

    if not deleted:
        return jsonify({"error": f"Investment {inv_id} not found."}), 404
    return jsonify({"deleted": True, "id": inv_id}), 200


@app.route("/api/investments/<int:inv_id>/events", methods=["POST"])
def create_investment_event_route(inv_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body is required."}), 400
    try:
        result = create_investment_event_entry(inv_id, data)
    except LookupError as exc:
        return jsonify({"error": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception(f"Exception during POST /api/investments/{inv_id}/events: {exc}")
        return jsonify({"error": f"Failed to record investment event: {str(exc)}"}), 500
    return jsonify(result), 201


@app.route("/api/analysis", methods=["GET"])
def analysis():
    month = request.args.get("month")
    macro_group = request.args.get("macro_group")
    convert_to = request.args.get("convert_to")
    account_scope = request.args.get("account_scope") or "all"
    try:
        return jsonify(
            get_analysis_data(
                month,
                macro_group,
                convert_to=convert_to,
                account_scope=account_scope,
            )
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/analysis_query", methods=["POST"])
def analysis_query():
    data = request.get_json(force=True, silent=True)
    prompt = (data.get("prompt") or data.get("message")) if isinstance(data, dict) else None
    if not isinstance(prompt, str) or not prompt.strip():
        return jsonify({"error": "Prompt text is required."}), 400
    logger.info(f"Received /api/analysis_query prompt: '{prompt}'")
    from data_analysis import query_insights
    from db import db as db_mod

    try:
        with db_mod.fresh_connection() as conn:
            result = query_insights(conn, prompt)
        return jsonify(result)
    except Exception as exc:
        logger.exception(f"Exception during /api/analysis_query: {exc}")
        return jsonify({"error": "Query execution failed."}), 500


@app.route("/api/pdf/<file_id>", methods=["GET"])
def serve_pdf(file_id):
    """Serve the original uploaded PDF file."""
    logger.info(f"Received request to serve PDF file_id={file_id}")
    try:
        info = get_uploaded_pdf_info(file_id)
        file_path = Path(info["file_path"])
        if not file_path.is_file():
            return jsonify({"error": "Uploaded PDF not found."}), 404

        logger.info(f"Serving PDF file: {info['file_name']} from {file_path}")
        return send_file(
            file_path,
            mimetype="application/pdf",
            as_attachment=True,
            download_name=info["file_name"],
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except FileNotFoundError:
        return jsonify({"error": "Uploaded PDF not found."}), 404
    except Exception as exc:
        logger.exception(f"Exception during serve_pdf for file_id={file_id}: {exc}")
        return jsonify({"error": "Failed to retrieve the PDF file."}), 500


@app.route("/api/source_pdf", methods=["GET"])
def source_pdf():
    requested = (request.args.get("name") or "").strip()
    if not requested:
        return jsonify({"error": "Source filename is required."}), 400

    path = find_source_pdf(requested)
    if path is None:
        return jsonify({"error": "Source PDF not found."}), 404

    return send_file(path, mimetype="application/pdf", as_attachment=False, download_name=Path(requested).name)


@app.route("/", defaults={"path": ""})
@app.route("/<path:path>")
def serve_static(path):
    if path != "" and os.path.exists(os.path.join(app.static_folder, path)):
        return send_from_directory(app.static_folder, path)
    return send_from_directory(app.static_folder, "index.html")


if __name__ == "__main__":
    host = os.environ.get("FLASK_HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", 5000))
    debug = os.environ.get("FLASK_DEBUG", "").strip().lower() in ("1", "true", "yes")
    logger.info(f"Starting Flask application on {host}:{port} (debug={debug})...")
    app.run(debug=debug, host=host, port=port)

