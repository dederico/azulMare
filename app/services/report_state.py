import json
import threading
import time
from copy import deepcopy
from datetime import datetime
from typing import Any

try:
    import psycopg2
    from psycopg2.extras import Json
except ImportError:  # pragma: no cover
    psycopg2 = None
    Json = None

from app.services.conversation_control import normalize_phone_key
from app.util.logger import logger


REPORT_STATE_TABLE = "conversation_report_state"
REPORT_DRAFT_PAUSED_AT_KEY = "inactivity_paused_at"
REPORT_DRAFT_RESUME_EXPIRES_AT_KEY = "resume_expires_at"
_schema_lock = threading.Lock()
_schema_ready = False


def pause_report_draft_for_inactivity(
    report_session: dict[str, Any] | None,
    *,
    ttl_seconds: float,
    now: float | None = None,
) -> dict[str, Any] | None:
    """Return a durable, expiring snapshot that can cross a chat boundary."""
    if not isinstance(report_session, dict) or not report_session:
        return None
    paused_at = time.time() if now is None else float(now)
    paused_session = deepcopy(report_session)
    paused_session[REPORT_DRAFT_PAUSED_AT_KEY] = paused_at
    paused_session[REPORT_DRAFT_RESUME_EXPIRES_AT_KEY] = paused_at + max(
        0.0,
        float(ttl_seconds),
    )
    return paused_session


def report_draft_is_paused_for_inactivity(
    report_session: dict[str, Any] | None,
) -> bool:
    session = report_session or {}
    return (
        session.get(REPORT_DRAFT_PAUSED_AT_KEY) is not None
        and session.get(REPORT_DRAFT_RESUME_EXPIRES_AT_KEY) is not None
    )


def report_draft_resume_is_expired(
    report_session: dict[str, Any] | None,
    *,
    now: float | None = None,
) -> bool:
    if not report_draft_is_paused_for_inactivity(report_session):
        return False
    try:
        expires_at = float(
            (report_session or {}).get(REPORT_DRAFT_RESUME_EXPIRES_AT_KEY)
        )
    except (TypeError, ValueError):
        return True
    current_time = time.time() if now is None else float(now)
    return expires_at <= current_time


def report_draft_can_resume(
    report_session: dict[str, Any] | None,
    *,
    now: float | None = None,
) -> bool:
    return report_draft_is_paused_for_inactivity(
        report_session
    ) and not report_draft_resume_is_expired(report_session, now=now)


def consume_report_draft_resume(
    report_session: dict[str, Any] | None,
) -> bool:
    """Clear the one-shot resume marker after the first returning inbound."""
    if not isinstance(report_session, dict):
        return False
    had_marker = report_draft_is_paused_for_inactivity(report_session)
    report_session.pop(REPORT_DRAFT_PAUSED_AT_KEY, None)
    report_session.pop(REPORT_DRAFT_RESUME_EXPIRES_AT_KEY, None)
    return had_marker


def ensure_report_session_defaults(
    report_session: dict[str, Any] | None,
    *,
    timestamp: datetime | None = None,
    started_at: float | None = None,
) -> dict[str, Any]:
    """Backfill the complete runtime shape of a report session.

    A pre-report emergency answer is intentionally persisted as a minimal
    session.  When the citizen subsequently describes a problem, that session
    must be promoted to a full report session before legacy report code reads
    keys such as ``location`` or ``images``.
    """

    session = report_session if isinstance(report_session, dict) else {}
    list_defaults = (
        "images",
        "image_descriptions",
        "pending_images",
        "pending_image_descriptions",
        "citizen_report_messages",
    )
    for key in list_defaults:
        if not isinstance(session.get(key), list):
            session[key] = []

    defaults = {
        "location": None,
        "started_at": time.time() if started_at is None else started_at,
        "timestamp": datetime.now() if timestamp is None else timestamp,
        "image_prompted": False,
        "image_decision": None,
        "awaiting_report_image": False,
        "declared_emergency": None,
        "report_intent_confirmed": False,
    }
    for key, value in defaults.items():
        session.setdefault(key, value)
    return session


def _connect(storage):
    if psycopg2 is None:
        raise RuntimeError("psycopg2 no está instalado")
    return psycopg2.connect(
        dbname=storage.dbName,
        user=storage.user,
        password=storage.password,
        host=storage.host,
        port=storage.port,
    )


def ensure_report_state_storage(storage) -> bool:
    global _schema_ready
    if _schema_ready:
        return True
    with _schema_lock:
        if _schema_ready:
            return True
        conn = None
        try:
            conn = _connect(storage)
            with conn.cursor() as cursor:
                cursor.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {REPORT_STATE_TABLE} (
                        phone_number TEXT PRIMARY KEY,
                        report_session JSONB,
                        user_answers JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                        conversation_epoch BIGINT NOT NULL DEFAULT 0,
                        updated_at DOUBLE PRECISION NOT NULL
                    )
                    """
                )
                cursor.execute(
                    f"""
                    ALTER TABLE {REPORT_STATE_TABLE}
                    ADD COLUMN IF NOT EXISTS conversation_epoch BIGINT NOT NULL DEFAULT 0
                    """
                )
            conn.commit()
            _schema_ready = True
            return True
        except Exception as error:
            logger.exception("No se pudo preparar estado durable de reportes: %s", error)
            return False
        finally:
            if conn is not None:
                conn.close()


def _json_safe(value: Any) -> Any:
    return json.loads(json.dumps(value, default=lambda item: item.isoformat() if isinstance(item, datetime) else str(item)))


def save_report_state(
    storage,
    phone_number: str,
    report_session,
    answers,
    *,
    conversation_epoch: int = 0,
) -> bool:
    key = normalize_phone_key(phone_number)
    if not ensure_report_state_storage(storage):
        return False
    if not report_session and not answers:
        return delete_report_state(storage, key)

    conn = None
    try:
        conn = _connect(storage)
        with conn.cursor() as cursor:
            cursor.execute(
                f"""
                INSERT INTO {REPORT_STATE_TABLE}
                    (phone_number, report_session, user_answers, conversation_epoch, updated_at)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (phone_number) DO UPDATE SET
                    report_session = EXCLUDED.report_session,
                    user_answers = EXCLUDED.user_answers,
                    conversation_epoch = EXCLUDED.conversation_epoch,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    key,
                    Json(_json_safe(report_session)) if report_session else None,
                    Json(_json_safe(answers or {})),
                    int(conversation_epoch),
                    time.time(),
                ),
            )
        conn.commit()
        return True
    finally:
        if conn is not None:
            conn.close()


def load_report_state(storage, phone_number: str) -> dict[str, Any] | None:
    key = normalize_phone_key(phone_number)
    if not ensure_report_state_storage(storage):
        return None
    conn = None
    try:
        conn = _connect(storage)
        with conn.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT report_session, user_answers, conversation_epoch
                FROM {REPORT_STATE_TABLE}
                WHERE phone_number = %s
                """,
                (key,),
            )
            row = cursor.fetchone()
        if not row:
            return None
        session = row[0]
        if session and session.get("timestamp") and isinstance(session["timestamp"], str):
            try:
                session["timestamp"] = datetime.fromisoformat(session["timestamp"])
            except ValueError:
                session["timestamp"] = None
        return {
            "report_session": session,
            "user_answers": row[1] or {},
            "conversation_epoch": int(row[2] or 0),
        }
    finally:
        if conn is not None:
            conn.close()


def load_channel_report_state(
    storage,
    *,
    conversation_key: str,
    contact_phone: str | None,
    channel_id,
    transport: str,
    conversation_epoch: int,
) -> dict[str, Any] | None:
    """Load scoped state, atomically adopting a matching WhatsApp snapshot."""

    normalized_transport = str(transport or "").strip().casefold()
    persisted = load_report_state(storage, conversation_key)
    if persisted:
        if (
            contact_phone
            and channel_id not in (None, "")
            and normalized_transport
            in {"whatsapp", "wa_direct", "wa_business"}
            and ensure_report_state_storage(storage)
        ):
            conn = None
            try:
                conn = _connect(storage)
                with conn.cursor() as cursor:
                    cursor.execute(
                        f"""
                        DELETE FROM {REPORT_STATE_TABLE}
                        WHERE phone_number = %s
                          AND COALESCE(report_session->>'channel_id', '') = %s
                          AND LOWER(COALESCE(report_session->>'transport', %s))
                              IN ('whatsapp', 'wa_direct', 'wa_business')
                        """,
                        (
                            normalize_phone_key(contact_phone),
                            str(channel_id),
                            normalized_transport,
                        ),
                    )
                conn.commit()
            finally:
                if conn is not None:
                    conn.close()
        return persisted
    if (
        not contact_phone
        or channel_id in (None, "")
        or normalized_transport not in {"whatsapp", "wa_direct", "wa_business"}
    ):
        return None
    if not ensure_report_state_storage(storage):
        return None

    scoped_key = normalize_phone_key(conversation_key)
    legacy_key = normalize_phone_key(contact_phone)
    conn = None
    row = None
    try:
        conn = _connect(storage)
        with conn.cursor() as cursor:
            cursor.execute(
                f"""
                INSERT INTO {REPORT_STATE_TABLE}
                    (phone_number, report_session, user_answers,
                     conversation_epoch, updated_at)
                SELECT %s,
                       COALESCE(report_session, '{{}}'::jsonb)
                           || jsonb_build_object('contact_phone', %s::text),
                       user_answers,
                       conversation_epoch,
                       updated_at
                FROM {REPORT_STATE_TABLE}
                WHERE phone_number = %s
                  AND conversation_epoch = %s
                  AND COALESCE(report_session->>'channel_id', '') = %s
                  AND COALESCE(report_session->>'transport', %s) = %s
                ON CONFLICT (phone_number) DO NOTHING
                RETURNING report_session, user_answers, conversation_epoch
                """,
                (
                    scoped_key,
                    str(contact_phone),
                    legacy_key,
                    int(conversation_epoch),
                    str(channel_id),
                    normalized_transport,
                    normalized_transport,
                ),
            )
            row = cursor.fetchone()
            cursor.execute(
                f"""
                DELETE FROM {REPORT_STATE_TABLE}
                WHERE phone_number = %s
                  AND COALESCE(report_session->>'channel_id', '') = %s
                  AND LOWER(COALESCE(report_session->>'transport', %s))
                      IN ('whatsapp', 'wa_direct', 'wa_business')
                  AND EXISTS (
                      SELECT 1 FROM {REPORT_STATE_TABLE}
                      WHERE phone_number = %s
                  )
                """,
                (
                    legacy_key,
                    str(channel_id),
                    normalized_transport,
                    scoped_key,
                ),
            )
        conn.commit()
    finally:
        if conn is not None:
            conn.close()

    if row:
        session = row[0]
        if session and session.get("timestamp") and isinstance(session["timestamp"], str):
            try:
                session["timestamp"] = datetime.fromisoformat(session["timestamp"])
            except ValueError:
                session["timestamp"] = None
        return {
            "report_session": session,
            "user_answers": row[1] or {},
            "conversation_epoch": int(row[2] or 0),
        }

    # Another replica may have won the insert race. Its scoped state is
    # authoritative; never overwrite it with the legacy snapshot.
    return load_report_state(storage, scoped_key)


def delete_report_state(storage, phone_number: str) -> bool:
    key = normalize_phone_key(phone_number)
    if not ensure_report_state_storage(storage):
        return False
    conn = None
    try:
        conn = _connect(storage)
        with conn.cursor() as cursor:
            cursor.execute(
                f"DELETE FROM {REPORT_STATE_TABLE} WHERE phone_number = %s",
                (key,),
            )
            changed = cursor.rowcount > 0
        conn.commit()
        return changed
    finally:
        if conn is not None:
            conn.close()


def purge_expired_paused_report_states(
    storage,
    *,
    now: float | None = None,
) -> int:
    """Physically remove report drafts whose inactivity resume window ended."""
    if not ensure_report_state_storage(storage):
        return 0
    current_time = time.time() if now is None else float(now)
    conn = None
    try:
        conn = _connect(storage)
        with conn.cursor() as cursor:
            cursor.execute(
                f"""
                DELETE FROM {REPORT_STATE_TABLE}
                WHERE report_session IS NOT NULL
                  AND CASE
                      WHEN jsonb_typeof(
                          report_session->'{REPORT_DRAFT_RESUME_EXPIRES_AT_KEY}'
                      ) = 'number'
                      THEN (
                          report_session->>'{REPORT_DRAFT_RESUME_EXPIRES_AT_KEY}'
                      )::double precision
                      ELSE NULL
                  END <= %s
                """,
                (current_time,),
            )
            removed = max(0, int(cursor.rowcount or 0))
        conn.commit()
        return removed
    except Exception as error:
        logger.exception(
            "No se pudieron depurar borradores de reporte vencidos: %s",
            error,
        )
        return 0
    finally:
        if conn is not None:
            conn.close()
