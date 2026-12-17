import re
import unicodedata


EXPLICIT_HANDOFF = "explicit_user_request"
VERIFIED_NO_CONTEXT = "verified_no_context"
TOOL_FAILURE = "tool_failure"
VERIFIED_PUBLIC_PHONE_DIGITS = frozenset(
    {
        "8189882000",  # C4
        "8184004400",  # Conmutador / CIAC
        "8112121212",  # Atención Ciudadana
    }
)
WIDGET_EMPTY_RESPONSE_FALLBACK = (
    "No pude obtener una respuesta en este momento. "
    "¿Deseas que te comunique con un agente de Atención Ciudadana?"
)
OUT_OF_SCOPE_REDIRECT = (
    "Este canal está destinado a reportes, denuncias e información municipal "
    "de San Pedro Garza García. ¿Qué asunto municipal deseas consultar o reportar?"
)


def classify_post_folio_continuity(
    message: str | None,
    completion: dict | None,
) -> str:
    """Classify a turn after a folio without reopening the completed report."""
    normalized = normalize_policy_text(message)
    if not normalized or not completion or not completion.get("folio"):
        return "unrelated"

    if any(
        marker in normalized
        for marker in (
            "otro reporte", "nuevo reporte", "reporte nuevo",
            "otra situacion", "otro problema", "en otra calle",
            "otra ubicacion", "otro domicilio", "otro lugar",
            "quiero reportar", "quiero levantar", "necesito reportar",
        )
    ):
        return "new_report"

    snapshot = completion.get("report_snapshot") or {}
    snapshot_text = normalize_policy_text(
        " ".join(
            str(snapshot.get(field) or "")
            for field in ("selection4", "selection5", "selection7")
        )
    )
    meaningful_words = {
        word for word in snapshot_text.split()
        if len(word) >= 5 and word not in {"calle", "colonia", "reporte"}
    }
    shared_words = meaningful_words.intersection(normalized.split())
    explicit_reference = any(
        marker in normalized
        for marker in (
            "ese mismo", "esa misma", "los mismos", "las mismas",
            "se lo lleve", "se los lleve", "se la lleve", "se las lleve",
            "sobre ese reporte", "sobre el folio", "del mismo reporte",
        )
    )
    continuation_with_overlap = bool(
        shared_words
        and any(
            marker in normalized
            for marker in (
                "sigue", "siguen", "continua", "continuan", "todavia",
                "aun", "tambien", "ademas", "ya llego", "ya llegaron",
            )
        )
    )
    return (
        "same_incident"
        if explicit_reference or continuation_with_overlap
        else "unrelated"
    )


def should_suppress_recent_post_folio_input(
    completion: dict | None,
    *,
    text: str | None,
    has_media: bool = False,
    is_new_request: bool = False,
    explicit_new_report: bool = False,
    newer_report_active: bool = False,
    now: float | None = None,
    window_seconds: float = 180.0,
) -> bool:
    """Keep late report fragments from reopening a completed workflow.

    Chat2Desk can deliver an older citizen message after SAM has already sent
    the folio. A recent completion is therefore a terminal state for short
    field answers, FIN and unaccompanied media. Explicit new requests remain
    available, so this guard does not freeze the rest of the assistant.
    """
    if (
        not completion
        or is_new_request
        or explicit_new_report
        or newer_report_active
    ):
        return False

    try:
        import time

        current_time = float(time.time() if now is None else now)
        completed_at = float(completion.get("completed_at") or 0)
    except (TypeError, ValueError, AttributeError):
        return False
    age = current_time - completed_at
    if completed_at <= 0 or age < -3 or age > float(window_seconds):
        return False

    if has_media:
        return True

    normalized = normalize_policy_text(text)
    if not normalized:
        return False
    if normalized.isdigit():
        return True
    if normalized in {
        "fin", "finalizar", "listo", "lista", "ok", "gracias",
        "si", "no", "anonimo", "anonima", "sin nombre",
    }:
        return True
    if re.fullmatch(
        r"(?:el\s+)?numero(?:\s+exterior)?\s*(?:es\s+|[:#]\s*)?\d{1,8}[.!]?",
        normalized,
    ):
        return True
    return False


def context_reset_marker_uid(reason: str, event_id) -> str:
    """Build the stable marker that makes a conversation boundary idempotent."""
    safe_reason = re.sub(r"[^a-z0-9_-]", "-", str(reason or "boundary").lower())
    safe_event_id = re.sub(
        r"[^a-zA-Z0-9_-]",
        "-",
        str(event_id or "unknown"),
    )
    return f"conversation-reset-{safe_reason}-{safe_event_id}"


def classify_optional_image_answer(value: str | None) -> str | None:
    """Fast-path only canonical answers; the model owns free-form language."""
    normalized = " ".join(str(value or "").casefold().split())
    # These single-letter forms are consumed only while the optional-image
    # question is active, so common chat abbreviations are unambiguous here.
    if normalized in {"n", "no", "s", "sí", "si"}:
        return "no" if normalized in {"n", "no"} else "yes"
    return None


def validate_structured_optional_image_decision(value: str | None) -> str | None:
    """Accept only the machine-readable decision produced by the model."""
    normalized = str(value or "").strip().casefold()
    return normalized if normalized in {"yes", "no"} else None


def validate_structured_optional_image_resolution(
    value: str | None,
) -> str | None:
    """Validate the model's closed interpretation of an optional-image reply.

    ``unclear`` belongs to the conversational resolver only.  It is deliberately
    not accepted by ``validate_structured_optional_image_decision`` because the
    report submission guard may persist only a definitive yes/no answer.
    """
    normalized = str(value or "").strip().casefold()
    return normalized if normalized in {"yes", "no", "unclear"} else None


def should_enter_legacy_report_finalization(
    *,
    explicit_finalization: bool,
    pending_field: str | None,
    image_decision: str | None,
    semantic_number_resolution_needed: bool = False,
    semantic_optional_image_resolution_needed: bool = False,
) -> bool:
    """Reserve the legacy branch for an actual request to submit the report.

    A pending field is an intake turn, not a finalization turn. Sending it into
    the legacy branch bypasses queue coalescing and the report-loop circuit
    breaker because that branch contacts Chat2Desk and returns immediately.
    Canonical and semantic field answers now stay in the deterministic intake
    path; only FIN (or a completed no-image decision) enters this branch.
    """
    if (
        semantic_number_resolution_needed
        or semantic_optional_image_resolution_needed
    ):
        return False
    return bool(
        explicit_finalization
        or str(image_decision or "").strip().casefold() == "no"
    )


def validate_structured_emergency_decision(value: str | None) -> str | None:
    """Accept only the closed emergency decision produced by the model."""
    normalized = str(value or "").strip().casefold()
    return normalized if normalized in {"yes", "no"} else None


def validate_structured_report_start_emergency(
    value: str | None,
) -> str | None:
    """Validate the model's urgency assessment when it starts a report.

    ``unclear`` is intentionally supported here because the citizen may request
    municipal action without providing enough information to determine whether
    there is immediate danger.  The existing intake flow owns that follow-up.
    """
    normalized = str(value or "").strip().casefold()
    return normalized if normalized in {"yes", "no", "unclear"} else None


def assistant_asked_for_optional_image(message: str | None) -> bool:
    """Recognize both the current optional prompt and the legacy image guard."""
    normalized = " ".join(str(message or "").casefold().split())
    return any(
        pattern in normalized
        for pattern in (
            "deseas agregar una imagen",
            "deseas agregar imagen",
            "agregar una imagen para complementar tu reporte",
            "agregar imagen para complementar tu reporte",
            "quieres agregar una imagen",
            "no se han adjuntado imágenes al reporte",
            "no se han adjuntado imagenes al reporte",
        )
    )


def evaluation_prompt_matches_state(
    state: str | None,
    last_outbound_message: str | None,
) -> bool:
    """Allow a survey state to consume input only after its visible question.

    Evaluation state is durable and can outlive the chat turn that created it.
    Without this check an old survey can interpret report details, ``FIN`` or an
    address as survey answers and hijack a new report.
    """
    normalized_state = str(state or "").strip().casefold()
    prompt = normalize_policy_text(last_outbound_message)
    if not normalized_state or not prompt:
        return False

    if normalized_state in {"waiting_ok_click", "evaluacion_esperando_click_ok"}:
        return "ok" in prompt and any(
            instruction in prompt
            for instruction in ("responde", "escribe", "presiona")
        )
    if normalized_state in {
        "waiting_resolution_response",
        "evaluacion_esperando_respuesta_resolucion",
    }:
        return "de acuerdo" in prompt and "resolucion" in prompt
    if normalized_state in {"waiting_rating", "evaluacion_esperando_calificacion"}:
        return (
            "que te parecio" in prompt
            or "calificacion" in prompt
            or ("1" in prompt and "5" in prompt and "evaluacion" in prompt)
        )
    if normalized_state in {"waiting_reason", "evaluacion_esperando_motivo"}:
        return "motivo" in prompt and "resolucion" in prompt
    return False


def evaluation_turn_matches_visible_prompt(
    state: str | None,
    last_outbound_message: str | None,
    durable_visible_prompt: str | None,
) -> bool:
    """Match a survey turn against chat history or its durable sent prompt.

    Some Chat2Desk messages are sent directly and are visible to the citizen
    without being copied into SAM's ``Message`` history.  The durable prompt is
    written only after that send succeeds, so it is safe evidence that the
    citizen is answering the current survey rather than an abandoned state.
    """
    return evaluation_prompt_matches_state(
        state,
        last_outbound_message,
    ) or evaluation_prompt_matches_state(
        state,
        durable_visible_prompt,
    )


def evaluation_answer_matches_state(
    state: str | None,
    inbound_message: str | None,
) -> bool:
    """Return whether the current inbound can answer the active survey step."""

    normalized_state = str(state or "").strip().casefold()
    answer = normalize_policy_text(inbound_message)
    if not answer:
        return False

    if normalized_state in {"waiting_ok_click", "evaluacion_esperando_click_ok"}:
        return answer == "ok"
    if normalized_state in {
        "waiting_resolution_response",
        "evaluacion_esperando_respuesta_resolucion",
    }:
        return answer in {"si", "s", "no", "n"}
    if normalized_state in {"waiting_rating", "evaluacion_esperando_calificacion"}:
        return answer in {"1", "2", "3", "4", "5"}
    if normalized_state in {"waiting_reason", "evaluacion_esperando_motivo"}:
        return bool(answer)
    return False


def is_evaluation_skip_request(inbound_message: str | None) -> bool:
    """Recognize an explicit request to leave the optional survey."""

    answer = normalize_policy_text(inbound_message)
    if not answer:
        return False
    return bool(
        re.search(
            r"\b(?:omitir|saltar|cancelar|terminar)\b.*\b(?:evaluacion|encuesta)\b",
            answer,
        )
        or re.search(
            r"\bno\s+(?:quiero|deseo|puedo)\b.*\b(?:evaluar|calificar)\b",
            answer,
        )
        or re.search(
            r"\bno\s+(?:quiero|deseo|puedo)\b.*\bresponder\b.*"
            r"\b(?:evaluacion|encuesta|pregunta)\b",
            answer,
        )
    )


def _evaluation_instruction(state: str | None) -> str:
    normalized_state = str(state or "").strip().casefold()
    if normalized_state in {"waiting_ok_click", "evaluacion_esperando_click_ok"}:
        return "Presiona o escribe *OK* para continuar con la evaluación."
    if normalized_state in {
        "waiting_resolution_response",
        "evaluacion_esperando_respuesta_resolucion",
    }:
        return "¿Estás de acuerdo con la resolución? Responde *Sí* o *No*."
    if normalized_state in {
        "waiting_rating",
        "evaluacion_esperando_calificacion",
    }:
        return "Indica tu calificación de la evaluación con un número del *1* al *5*."
    if normalized_state in {"waiting_reason", "evaluacion_esperando_motivo"}:
        return "Indica brevemente el motivo por el que no tuvo resolución."
    return "Responde la pregunta de evaluación pendiente."


def build_pending_report_evaluation_notice(
    state: str | None,
    folio: str | None,
) -> str:
    """Explain that a new report is safe and repeat the active survey step."""

    folio_label = str(folio or "").strip() or "anterior"
    prefix = (
        "Detecté tu nuevo reporte y lo guardé para que no tengas que repetirlo. "
        f"Primero terminemos la evaluación pendiente del folio {folio_label}; "
        "después retomaré automáticamente tu reporte. "
    )
    instruction = _evaluation_instruction(state)
    return f"{prefix}{instruction} También puedes escribir *OMITIR EVALUACIÓN*."


def build_emergency_evaluation_resume_notice(
    state: str | None,
    folio: str | None,
) -> str:
    """Resume the survey after the higher-priority emergency was submitted."""

    folio_label = str(folio or "").strip() or "anterior"
    return (
        "El reporte de emergencia ya fue enviado. Ahora retomemos la evaluación "
        f"pendiente del folio {folio_label}. {_evaluation_instruction(state)} "
        "También puedes escribir *OMITIR EVALUACIÓN*."
    )


def evaluation_turn_matches_visible_answer(
    state: str | None,
    last_outbound_message: str | None,
    durable_visible_prompt: str | None,
    inbound_message: str | None,
) -> bool:
    """Let a survey own a turn only when both its prompt and answer match."""

    return bool(
        evaluation_turn_matches_visible_prompt(
            state,
            last_outbound_message,
            durable_visible_prompt,
        )
        and evaluation_answer_matches_state(state, inbound_message)
    )


def is_quoted_hsm_completion_ok(
    original_message: str | None,
    user_response: str | None,
) -> bool:
    """Identify the OK reply that opens a CIAC conclusion survey."""
    original = str(original_message or "")
    response = normalize_policy_text(user_response)
    return bool(
        response == "ok"
        and "@hsm@" in original.casefold()
        and "notifica_conclusion" in original.casefold()
    )


def should_preserve_evaluation_across_new_request(
    state: str | None,
    last_outbound_message: str | None,
    inbound_message: str | None,
) -> bool:
    """Keep a visible survey turn from being reset by ``is_new_request``.

    Chat2Desk can label a delayed survey answer as a new request.  Preserve the
    current turn only when both sides are unambiguous: the last visible prompt
    must match the durable survey state and the inbound value must be a valid
    answer for that state.  This deliberately does not preserve an old survey
    for report details such as an address, ``FIN`` or a new report request.
    """
    if not evaluation_prompt_matches_state(state, last_outbound_message):
        return False

    return evaluation_answer_matches_state(state, inbound_message)


def should_suppress_repeated_report_question(
    previous_outbound: str | None,
    proposed_outbound: str | None,
    *,
    report_progress_made: bool,
    repeated_count: int = 0,
) -> bool:
    """Never emit the exact same report question twice in succession."""
    previous = normalize_policy_text(previous_outbound)
    proposed = normalize_policy_text(proposed_outbound)
    is_question = str(proposed_outbound or "").strip().endswith("?")
    return bool(
        previous
        and proposed
        and previous == proposed
        and is_question
    )


def consume_report_prompt_attempt(
    session: dict,
    prompt_key: str,
    *,
    max_attempts: int = 1,
) -> bool:
    """Allow a report prompt once; unresolved answers go to human review."""
    prompt_counts = session.setdefault("report_prompt_counts", {})
    prompt_count = int(prompt_counts.get(prompt_key) or 0)
    if prompt_count >= max(1, int(max_attempts)):
        return False
    prompt_counts[prompt_key] = prompt_count + 1
    return True


def should_coalesce_pending_report_question(
    *,
    report_active: bool,
    has_newer_pending_inbound: bool,
    proposed_outbound: str | None,
) -> bool:
    """Avoid showing an intermediate report question during an inbound burst.

    Every inbound is still processed and persisted in order.  Only the
    intermediate question is omitted when another citizen message for the same
    conversation is already waiting; that newer turn will answer from the
    accumulated report state.  Statements and terminal responses are never
    coalesced here.
    """
    return bool(
        report_active
        and has_newer_pending_inbound
        and str(proposed_outbound or "").strip().endswith("?")
    )


def automatic_report_timeouts_enabled(value: str | None) -> bool:
    """Automatic report creation is opt-in; silence must never create a folio."""
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def extract_confirmed_folio(value) -> str | None:
    """Accept only a complete, numeric folio returned by the report backend."""
    match = re.fullmatch(
        r"\s*Folio:\s*\*?(\d{4,12})\*?\s*",
        str(value or ""),
        flags=re.IGNORECASE,
    )
    return match.group(1) if match else None


def canonical_phone_digits(value) -> str:
    digits = "".join(character for character in str(value or "") if character.isdigit())
    if len(digits) == 13 and digits.startswith("521"):
        return digits[-10:]
    if len(digits) == 12 and digits.startswith("52"):
        return digits[-10:]
    return digits


def trusted_phone_digits(reference_texts=None) -> set[str]:
    """Extract official 10-digit phones returned by trusted knowledge tools."""
    trusted = set()
    for text in reference_texts or []:
        for match in re.finditer(r"(?<!\d)(?:\+?\d[\d\s().-]{8,}\d)", str(text or "")):
            digits = canonical_phone_digits(match.group(0))
            if len(digits) == 10:
                trusted.add(digits)
    return trusted


def is_verified_public_phone(value, trusted_reference_texts=None) -> bool:
    digits = canonical_phone_digits(value)
    return (
        digits in VERIFIED_PUBLIC_PHONE_DIGITS
        or digits in trusted_phone_digits(trusted_reference_texts)
    )


def normalize_policy_text(value: str | None) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = re.sub(r"[^a-zA-Z0-9\s]", " ", text.lower())
    return " ".join(text.split())


def classify_inbound_provider_noise(value: str | None) -> str | None:
    """Identify high-confidence provider placeholders and external bot output.

    Chat2Desk occasionally emits ``Message type unknown`` as the text of an
    inbound webhook for an unsupported message. Sending that placeholder to
    the model creates a reply with no citizen intent. Likewise, a connected
    WhatsApp number can belong to another automated assistant; only explicit,
    multi-phrase bot signatures are classified here so ordinary mentions of a
    company or bot name remain valid citizen messages.
    """
    normalized = normalize_policy_text(value)
    if not normalized:
        return None
    if normalized == "message type unknown":
        return "chat2desk_unknown_message_type"
    if (
        "soy quali" in normalized
        and "asistente virtual de qualitas" in normalized
    ):
        return "external_bot_quali_greeting"
    if all(
        marker in normalized
        for marker in (
            "para comunicarte conmigo",
            "selecciona la opcion",
            "escribe frases breves",
        )
    ):
        return "external_bot_menu"
    return None


def resolve_high_confidence_out_of_scope_response(
    message: str | None,
) -> str | None:
    """Redirect unmistakable general-assistant requests before calling the LLM.

    This guard is intentionally narrow. Prompt policy handles ambiguous topics;
    local code only blocks clear programming requests and isolated arithmetic so
    municipal questions involving prices, taxes or calculations remain valid.
    """
    raw = str(message or "").strip()
    normalized = normalize_policy_text(raw)
    if not normalized:
        return None

    municipal_markers = (
        "san pedro",
        "municipio",
        "municipal",
        "reporte",
        "reportar",
        "denuncia",
        "denunciar",
        "tramite",
        "servicio",
        "predial",
        "multa",
        "folio",
        "bache",
        "luminaria",
        "basura",
        "colonia",
        "calle",
        "parque",
        "permiso",
        "licencia",
        "atencion ciudadana",
    )
    if any(marker in normalized for marker in municipal_markers):
        return None

    programming_markers = (
        "hola mundo",
        "hello world",
        "python",
        "javascript",
        "typescript",
        "programacion",
        "codigo fuente",
        "escribe codigo",
        "genera codigo",
        "haz un script",
        "crea un script",
        "consulta sql",
    )
    if any(marker in normalized for marker in programming_markers):
        return OUT_OF_SCOPE_REDIRECT

    ascii_text = unicodedata.normalize("NFKD", raw.lower())
    ascii_text = "".join(char for char in ascii_text if not unicodedata.combining(char))
    arithmetic_request = re.fullmatch(
        r"\s*[¿?]*(?:(?:cuanto es|cuanto da|calcula|resuelve|resultado de|"
        r"suma|resta|multiplica|divide|hazme una suma(?: de)?)\s*)?"
        r"[0-9\s.,()+\-*/xX÷=]+[?\s]*",
        ascii_text,
    )
    number_count = len(re.findall(r"\d+(?:[.,]\d+)?", ascii_text))
    has_operator = bool(re.search(r"[+\-*/xX÷]", ascii_text))
    if arithmetic_request and number_count >= 2 and has_operator:
        return OUT_OF_SCOPE_REDIRECT

    explicit_math_request = any(
        marker in normalized
        for marker in (
            "hazme una suma",
            "ponme una suma",
            "resuelve esta suma",
            "haz esta operacion matematica",
            "resuelve esta operacion matematica",
        )
    )
    if explicit_math_request:
        return OUT_OF_SCOPE_REDIRECT

    return None


def is_explicit_report_finalization_token(value: str | None) -> bool:
    """Recognize the exact token citizens are instructed to send after photos."""
    return normalize_policy_text(value) == "fin"


def is_likely_bot_echo(
    citizen_text: str | None,
    recent_assistant_texts=None,
) -> bool:
    """Match real echoed bot messages without swallowing short citizen replies."""
    candidate = str(citizen_text or "").strip()
    if not candidate or is_explicit_report_finalization_token(candidate):
        return False

    for assistant_text in recent_assistant_texts or []:
        assistant = str(assistant_text or "").strip()
        if not assistant:
            continue
        if candidate == assistant:
            return True
        if len(candidate) > 20 and len(assistant) > 20:
            if candidate in assistant or assistant in candidate:
                return True
    return False


def dialog_transfer_confirms_pending_control(
    control: dict | None,
    event_timestamp: float | None,
    *,
    tolerance_seconds: float = 2.0,
) -> bool:
    """Trust dialog_transferred only as confirmation of our own pending handoff."""
    if not control or event_timestamp is None:
        return False
    source = str(control.get("source") or "")
    if not source.startswith("pending_transfer:"):
        return False
    try:
        pending_since = float(control.get("updated_at") or 0)
        event_time = float(event_timestamp)
    except (TypeError, ValueError):
        return False
    return pending_since > 0 and event_time + tolerance_seconds >= pending_since


_HANDOFF_CONTROL_WORDS = frozenset(
    {
        "agente",
        "asesor",
        "ejecutivo",
        "humano",
        "operador",
        "representante",
        "transferencia",
    }
)
_HANDOFF_PERSON_WORDS = _HANDOFF_CONTROL_WORDS | {"alguien", "persona"}
_HANDOFF_ACTION_STEMS = (
    "atend",
    "atiend",
    "canaliz",
    "comunic",
    "escal",
    "habl",
    "pas",
    "transfer",
    "trasfier",
    "transfier",
)


def _assistant_mentions_handoff(value: str | None) -> bool:
    normalized = normalize_policy_text(value)
    return any(
        marker in normalized
        for marker in (
            "agente humano",
            "agente ciudadano",
            "atencion humana",
            "una persona",
            "un asesor",
            "un ejecutivo",
            "transferencia",
            "transferirte",
            "canalizarte",
            "comunicarte con",
        )
    )


def _explicit_handoff_polarity(raw_message: str) -> str | None:
    """Return the last explicit yes/no handoff clause in a citizen message."""
    clauses = re.split(
        r"[,;.!?]+|\bpero\b|\bsin embargo\b|\by\b",
        str(raw_message or ""),
        flags=re.IGNORECASE,
    )
    polarity = None
    desire_stems = ("quier", "necesit", "dese", "quisier", "prefer", "gustaria")
    for raw_clause in clauses:
        clause = normalize_policy_text(raw_clause)
        if not clause:
            continue
        clause_words = set(clause.split())
        has_person = bool(clause_words & _HANDOFF_PERSON_WORDS)
        has_action = any(stem in clause for stem in _HANDOFF_ACTION_STEMS)
        has_desire = any(stem in clause for stem in desire_stems)
        directed_transfer = (
            any(stem in clause for stem in ("transfer", "trasfier", "transfier"))
            and any(
                marker in clause_words
                for marker in {"me", "nos", "puedes", "podrias", "deberias"}
            )
        )
        targeted_bot_complaint = any(
            marker in clause
            for marker in (
                "reportarte a ti",
                "reportar a sam",
                "reportar al bot",
                "quejarme de ti",
            )
        )
        if not (
            (has_person and (has_action or has_desire))
            or directed_transfer
            or targeted_bot_complaint
        ):
            continue

        predicate_positions = []
        for stem in _HANDOFF_ACTION_STEMS:
            match = re.search(rf"\b{re.escape(stem)}\w*", clause)
            if match:
                predicate_positions.append(match.start())
        for marker in (
            "reportarte a ti",
            "reportar a sam",
            "reportar al bot",
            "quejarme de ti",
        ):
            position = clause.find(marker)
            if position >= 0:
                predicate_positions.append(position)
        if not predicate_positions:
            for stem in desire_stems:
                match = re.search(rf"\b{re.escape(stem)}\w*", clause)
                if match:
                    predicate_positions.append(match.start())
        first_predicate = min(predicate_positions) if predicate_positions else 0
        negated = any(
            match.start() < first_predicate
            for match in re.finditer(
                r"\b(?:no|nunca|jamas|sin|evit\w*)\b",
                clause,
            )
        )
        if "no solo" in clause:
            negated = False
        polarity = "no" if negated else "yes"
    return polarity


def classify_handoff_signal(
    current_message: str | None,
    previous_assistant_message: str | None = None,
) -> str:
    """Resolve only high-confidence handoff controls without phrase matching.

    The deterministic layer owns standalone control words and structurally
    unambiguous requests. Free-form language remains ``unclear`` so the model
    can interpret it in context instead of forcing the citizen to repeat a
    prescribed sentence.
    """
    raw_current = str(current_message or "").strip()
    # Chat2Desk prefixes replies with a quoted assistant block. Only the text
    # after the balanced quote belongs to the citizen and may authorize a
    # transfer. Handle nested quotes produced by repeatedly quoted replies.
    while raw_current.startswith("«"):
        depth = 0
        closing_index = None
        for index, character in enumerate(raw_current):
            if character == "«":
                depth += 1
            elif character == "»":
                depth -= 1
                if depth == 0:
                    closing_index = index
                    break
        if closing_index is None:
            break
        raw_current = raw_current[closing_index + 1:].strip()

    current = normalize_policy_text(raw_current)
    if not current:
        return "unclear"

    negated_loop_or_complaint = any(
        marker in current
        for marker in (
            "no estas en un loop",
            "ya no estas en un loop",
            "no sigues en un loop",
            "no me haces perder el tiempo",
            "no me estas haciendo perder el tiempo",
        )
    )
    if negated_loop_or_complaint:
        return "unclear"

    explicit_handoff_polarity = _explicit_handoff_polarity(raw_current)
    if explicit_handoff_polarity is not None:
        return explicit_handoff_polarity

    # A citizen explicitly reporting SAM, identifying a loop, or protesting
    # repeated questions needs a human immediately. Keeping these phrases in
    # the deterministic layer prevents the same broken flow from asking yet
    # another question before the transfer.
    if (
        "estas en un loop" in current
        or "sigues en un loop" in current
        or (
            not current.startswith(("no quiero", "no deseo"))
            and any(
                marker in current
                for marker in (
                    "quiero reportarte a ti",
                    "quiero reportar a sam",
                    "quiero reportar al bot",
                    "quiero quejarme de ti",
                )
            )
        )
        or (
            not current.startswith(("no quiero", "no deseo"))
            and "quiero reportarte" in current
            and any(
                marker in current
                for marker in (
                    "sigues repitiendo", "estas en un loop",
                    "me haces perder el tiempo",
                )
            )
        )
        or "me haces perder el tiempo" in current
        or "me estas haciendo perder el tiempo" in current
        or (
            ("cuantas veces" in current or "cuantas mas veces" in current)
            and any(marker in current for marker in ("preguntar", "decir", "repetir"))
        )
    ):
        return "yes"

    if current in _HANDOFF_CONTROL_WORDS:
        return "yes"

    previous_mentions_handoff = _assistant_mentions_handoff(
        previous_assistant_message
    )
    if previous_mentions_handoff:
        negative_replies = {
            "no",
            "no gracias",
            "mejor no",
            "ahorita no",
            "por ahora no",
        }
        if current in negative_replies:
            return "no"

        affirmative_replies = {
            "si",
            "si sam",
            "si por favor",
            "si porfa",
            "si gracias",
            "si adelante",
            "porfa",
            "por favor",
            "claro",
            "claro que si",
            "adelante",
            "de acuerdo",
            "ok",
            "okay",
            "hazlo",
            "please",
        }
        if current in affirmative_replies:
            return "yes"

        current_words = current.split()
        if len(current_words) <= 6 and (
            current.startswith("si ")
            or current.startswith("claro ")
            or current.startswith("de acuerdo ")
            or current.startswith("me gustaria")
            or current.startswith("quisiera")
        ):
            return "yes"

    words = set(current.split())
    has_person_word = bool(words & _HANDOFF_PERSON_WORDS)
    has_action = any(stem in current for stem in _HANDOFF_ACTION_STEMS)
    if has_person_word and has_action:
        return "yes"

    if (
        previous_mentions_handoff
        and has_action
        and bool(words & {"uno", "una"})
    ):
        return "yes"

    # A direct transfer verb addressed to SAM is also unambiguous even if the
    # citizen omits the role (for example, "me transfieres").
    addressed_transfer = (
        any(stem in current for stem in ("transfer", "trasfier", "transfier"))
        and any(marker in words for marker in {"me", "nos", "puedes", "podrias"})
    )
    if addressed_transfer:
        return "yes"

    return "unclear"


def should_resolve_handoff_semantically(
    current_message: str | None,
    previous_assistant_message: str | None = None,
) -> bool:
    """Send ambiguous human-attention language to a structured model decision."""
    if classify_handoff_signal(
        current_message,
        previous_assistant_message,
    ) != "unclear":
        return False

    if _assistant_mentions_handoff(previous_assistant_message):
        return True

    current = normalize_policy_text(current_message)
    if not current:
        return False
    words = set(current.split())
    semantic_roles = _HANDOFF_CONTROL_WORDS - {"transferencia"}
    mentions_role = bool(words & semantic_roles)
    mentions_transfer = any(
        stem in current for stem in ("transfer", "trasfier", "transfier")
    )
    return mentions_role or mentions_transfer


def validate_structured_handoff_decision(value: str | None) -> str | None:
    """Accept only the closed vocabulary emitted by semantic handoff review."""
    normalized = str(value or "").strip().casefold()
    return normalized if normalized in {"yes", "no", "unclear"} else None


def is_contextual_handoff_request(
    current_message: str | None,
    previous_assistant_message: str | None,
) -> bool:
    """Recognize a citizen accepting/retrying a just-mentioned human handoff.

    Short replies such as "sí", "porfa" or "comunícame con uno" are only
    authoritative when SAM's immediately preceding message mentioned human
    attention or a transfer. This avoids treating an unrelated "sí" as a
    handoff request.
    """
    return bool(
        _assistant_mentions_handoff(previous_assistant_message)
        and classify_handoff_signal(
            current_message,
            previous_assistant_message,
        ) == "yes"
    )


def greeting_display_name(sender_name: str | None, transport: str | None) -> str:
    """Hide Chat2Desk's synthetic client label only in widget conversations."""
    clean_name = str(sender_name or "").strip()
    if str(transport or "").strip().lower() == "widget" and re.match(
        r"^\[chat\](?:\s|$)", clean_name, flags=re.IGNORECASE
    ):
        return ""
    return clean_name or "ciudadano"


def apply_widget_empty_response_fallback(
    response: str | None,
    transport: str | None,
) -> str:
    """Prevent empty user-facing messages only for the web widget transport."""
    text = str(response or "")
    if str(transport or "").strip().lower() == "widget" and not text.strip():
        return WIDGET_EMPTY_RESPONSE_FALLBACK
    return text


def is_trusted_human_control(control: dict | None) -> bool:
    """Return True only for takeover sources created by an explicit local action."""
    if not control or control.get("mode") != "human":
        return False

    source = str(control.get("source") or "")
    return (
        source == EXPLICIT_HANDOFF
        or source == "chat2desk_takeover_message"
        or source.startswith("confirmed_operator_outbox:")
        or source.startswith("confirmed_dialog_transferred_after_pending:")
        or source.startswith("tool:")
    )


def is_non_authoritative_control_source(source: str | None) -> bool:
    """Identify takeover rows created by the withdrawn dialog assignment heuristic."""
    return str(source or "").startswith("dialog_transferred:")


def is_human_takeover_message(text: str | None) -> bool:
    """Recognize the official operator greeting that confirms manual control."""
    normalized = normalize_policy_text(text)
    return (
        "buen dia" in normalized
        and "atencion ciudadana" in normalized
        and "le atiende" in normalized
    )


def is_bot_return_message(text: str | None) -> bool:
    """Recognize the official operator macro that explicitly returns control."""
    normalized = normalize_policy_text(text)
    return (
        "gracias por comunicarse" in normalized
        and "atencion ciudadana" in normalized
        and "reiniciar el chatbot" in normalized
        and "sam" in normalized
    )


def should_accept_bot_return_event(
    *,
    message_type: str | None,
    text: str | None,
    stale: bool,
) -> bool:
    """Only a fresh outbound return macro may release current human control."""
    return bool(
        message_type == "to_client"
        and not stale
        and is_bot_return_message(text)
    )


def should_replace_unconfirmed_transfer_response(
    *,
    transfer_attempted: bool,
    transfer_succeeded: bool,
    response: str | None,
) -> bool:
    """Prevent SAM from claiming a transfer that the backend did not complete."""
    if not transfer_attempted or transfer_succeeded:
        return False

    normalized = normalize_policy_text(response)
    transfer_claims = (
        "te transfiero",
        "te transferire",
        "voy a transferirte",
        "te canalizare",
        "voy a canalizarte",
        "hablar con una persona",
        "hablar con un humano",
        "atencion humana",
    )
    return any(claim in normalized for claim in transfer_claims)


def history_after_latest_context_reset(messages, *, uid_prefix: str = "conversation-reset-"):
    """Return only messages belonging to the session after the latest reset marker."""
    items = list(messages or [])
    for index in range(len(items) - 1, -1, -1):
        item = items[index]
        uid = str(
            item.get("uid", "") if isinstance(item, dict) else getattr(item, "uid", "")
        )
        if uid.startswith(uid_prefix):
            return items[index + 1 :], uid
    return items, None


def is_known_automated_outbound(text: str | None) -> bool:
    """Recognize deterministic SAM/system templates even without a provider marker."""
    if is_report_reactivation_notification(text):
        return True

    normalized = normalize_policy_text(text)
    if not normalized:
        return False

    known_templates = (
        (
            "soy sam",
            "asistente virtual de atencion ciudadana",
        ),
        (
            "parece que te ausentaste",
            "conversacion se cerro por inactividad",
        ),
        (
            "reporte",
            "concluido",
            "comentario de conclusion",
            "ubicacion atendida",
        ),
        (
            "le atendio",
            "que tenga un buen dia",
        ),
        (
            "reporte con folio",
            "fue asignado exitosamente",
            "area correspondiente",
        ),
    )
    return any(all(fragment in normalized for fragment in template) for template in known_templates)


def is_report_reactivation_notification(text: str | None) -> bool:
    """Recognize CIAC's report-reactivation HSM or its rendered citizen message."""
    raw = str(text or "").strip()
    normalized = normalize_policy_text(raw)
    if not normalized:
        return False

    rendered_notice = all(
        fragment in normalized
        for fragment in (
            "reporte con folio",
            "ha sido reactivado",
            "continuara con el proceso de atencion",
        )
    )
    if rendered_notice:
        return True

    lines = [line.strip().lower() for line in raw.splitlines() if line.strip()]
    if len(lines) < 2 or lines[0] != "@hsm@":
        return False

    template_name = lines[1].split("|", 1)[0]
    return any(
        marker in template_name
        for marker in ("reactiv", "reapert", "reabiert")
    )


def should_confirm_operator_outbox_takeover(
    *,
    message_type: str | None,
    hook_type: str | None,
    operator_id,
    is_bot_echo: bool,
    stale: bool,
    in_return_grace: bool,
) -> bool:
    """Confirm human control only from a fresh, non-bot operator message."""
    return bool(
        message_type == "to_client"
        and hook_type == "outbox"
        and operator_id not in (None, "")
        and not is_bot_echo
        and not stale
        and not in_return_grace
    )


def event_precedes_context_boundary(
    *,
    event_timestamp: float | None,
    boundary_timestamp: float | None,
    tolerance_seconds: float = 1.0,
) -> bool:
    """Reject a delayed webhook whose original event predates a durable reset."""
    if event_timestamp is None or boundary_timestamp is None:
        return False
    try:
        return float(event_timestamp) <= (
            float(boundary_timestamp) + float(tolerance_seconds)
        )
    except (TypeError, ValueError):
        return False


def return_greeting_covers_current_inbound(
    context_reset_marker: str | None,
    messages_after_boundary,
) -> bool:
    """A human-return boundary owns the greeting until a new inbound is stored."""
    if not str(context_reset_marker or "").startswith(
        "conversation-reset-human-return-"
    ):
        return False

    return not any(
        (
            item.get("direction")
            if isinstance(item, dict)
            else getattr(item, "direction", None)
        )
        == "inbound"
        for item in (messages_after_boundary or [])
    )


def inactivity_snapshot_is_still_stale(
    *,
    observed_last_active,
    current_last_active,
    now,
    threshold_seconds: float,
    human_control_active: bool,
) -> bool:
    """Confirm inactivity using the same activity snapshot seen before async work."""
    if human_control_active:
        return False
    if observed_last_active is None or current_last_active is None or now is None:
        return False
    if current_last_active != observed_last_active:
        return False

    try:
        return (now - current_last_active).total_seconds() > float(threshold_seconds)
    except (TypeError, ValueError, AttributeError):
        return False


def should_send_initial_greeting(
    *,
    is_new_request: bool,
    history_available: bool,
    has_prior_conversation_history: bool,
    resetting_after_human: bool,
) -> bool:
    """Send the institutional greeting exactly once at a conversation boundary."""
    if resetting_after_human:
        # The return-to-SAM webhook already sends the institutional greeting.
        return False
    if is_new_request:
        return True
    return history_available and not has_prior_conversation_history


def assistant_asked_if_emergency(message: str | None) -> bool:
    """Legacy recovery for sessions created before pending-question state existed."""
    raw_message = str(message or "")
    if "?" not in raw_message and "¿" not in raw_message:
        return False
    normalized = normalize_policy_text(raw_message)
    if not normalized:
        return False
    return any(
        marker in normalized
        for marker in (
            "es una emergencia",
            "representa una emergencia",
            "considerarias una emergencia",
            "consideras que es una emergencia",
        )
    )


def classify_emergency_answer(body: str | None) -> bool | None:
    """Classify natural Spanish answers to the bot's emergency question."""
    normalized = normalize_policy_text(body)
    if not normalized:
        return None

    negative_patterns = (
        r"^no$",
        r"^negativo$",
        r"\bno\s+es\b.*\bemergencia\b",
        r"\bno\b.*\bemergencia\b",
        r"\bno\b.*\briesgo\s+inmediato\b",
        r"\bno\s+representa\b.*\briesgo\b",
        r"\bno\s+hay\b.*\briesgo\b",
    )
    if any(re.search(pattern, normalized) for pattern in negative_patterns):
        return False

    positive_exact = {
        "si",
        "si es",
        "claro",
        "asi es",
        "correcto",
    }
    if normalized in positive_exact:
        return True

    positive_markers = (
        "es una emergencia",
        "si es emergencia",
        "emergencia porque",
        "emergencia ya que",
        "necesito una patrulla",
        "requiero una patrulla",
        "manden una patrulla",
        "envien una patrulla",
        "necesito a la policia",
        "agresion fisica",
        "esta agrediendo",
        "crisis psiquiatrica",
        "riesgo inmediato",
        "puede inundar",
        "puede inundarse",
        "puede ocasionar un socavon",
        "puede provocar un socavon",
        "hay riesgo",
    )
    if any(marker in normalized for marker in positive_markers):
        return True

    return None


def _effective_emergency_clause(normalized: str) -> tuple[str, bool]:
    """Drop a negated emergency signal while preserving a contrasting danger."""
    negated_emergency_patterns = (
        r"\b(?:ya\s+)?no\s+me\s+(?:estan\s+)?sig(?:uen|uiendo)\b",
        r"\b(?:ya\s+)?no\s+me\s+(?:estan\s+)?persig(?:uen|uiendo)\b",
        r"\b(?:ya\s+)?no\s+me\s+(?:estan\s+)?amenaz(?:an|ando)\b",
        r"\b(?:ya\s+)?no\s+me\s+(?:estan\s+)?atac(?:an|ando)\b",
        r"\b(?:ya\s+)?no\s+me\s+(?:estan\s+)?(?:avientan|aventando)\s+el\s+carro\b",
        r"\bno\s+(?:esta|estan)\s+agrediendo\b",
        r"\bno\s+hay\s+(?:una\s+)?agresion\b",
        r"\bno\s+(?:existe|hay)\s+(?:una\s+)?crisis\s+psiquiatrica\b",
        r"\bno\s+(?:necesito|requiero)\s+(?:una\s+|a\s+la\s+)?(?:patrulla|policia)\b",
        r"\bno\s+(?:manden|envien)\s+(?:una\s+|a\s+la\s+)?(?:patrulla|policia)\b",
        r"\bno\s+existe\s+riesgo\s+inmediato\b",
    )
    negated_signal = any(
        re.search(pattern, normalized) for pattern in negated_emergency_patterns
    )
    if negated_signal:
        if " pero " not in normalized:
            return "", True
        # Ignore the negated/ended incident and inspect only what the citizen
        # says is still happening after the contrast.
        return normalized.split(" pero ", 1)[1], True
    return normalized, False


def is_active_danger_statement(body: str | None) -> bool:
    """Return whether the citizen describes concrete danger happening now."""
    normalized, _ = _effective_emergency_clause(normalize_policy_text(body))
    if not normalized:
        return False
    active_danger_markers = (
        "me estan siguiendo",
        "me siguen",
        "me estan persiguiendo",
        "me persiguen",
        "me estan aventando el carro",
        "me avientan el carro",
        "me estan atacando",
        "me atacan",
        "me estan amenazando",
        "me amenazan",
        "hay una agresion",
        "esta agrediendo",
        "crisis psiquiatrica",
        "riesgo inmediato",
    )
    return any(marker in normalized for marker in active_danger_markers)


def classify_emergency_declaration(
    body: str | None,
    *,
    prompted: bool,
) -> bool | None:
    """Classify an emergency answer or an unsolicited active-danger statement.

    Short acknowledgements such as ``si`` are authoritative only when SAM just
    asked the emergency question.  Outside that context we accept explicit
    declarations and concrete active-danger language, while leaving
    informational questions untouched.
    """
    raw_body = str(body or "").strip()
    normalized = normalize_policy_text(raw_body)
    if not normalized:
        return None

    classified = classify_emergency_answer(raw_body)
    effective_normalized, negated_signal = _effective_emergency_clause(normalized)
    if prompted:
        if classified is False:
            return False
        if re.match(r"^no\s*,?\s*pero\b", normalized):
            contrasting_clause = re.split(
                r"^no\s*,?\s*pero\s+",
                normalized,
                maxsplit=1,
            )[-1]
            if is_active_danger_statement(contrasting_clause):
                return True
            return False
        if negated_signal:
            if not effective_normalized:
                return None
            return classify_emergency_answer(effective_normalized)
        return classified

    if "?" in raw_body or "¿" in raw_body:
        return None

    if classified is False and (
        "emergencia" in normalized or "riesgo" in normalized
    ):
        return False

    if negated_signal:
        if not effective_normalized:
            return None
        normalized = effective_normalized

    explicit_emergency_markers = (
        "es una emergencia",
        "si es emergencia",
        "emergencia porque",
        "emergencia ya que",
        "necesito una patrulla",
        "requiero una patrulla",
        "manden una patrulla",
        "envien una patrulla",
        "necesito a la policia",
    )
    if (
        any(marker in normalized for marker in explicit_emergency_markers)
        or is_active_danger_statement(raw_body)
    ):
        return True

    return None


def classify_emergency_turn(
    body: str | None,
    *,
    pending_question: str | None,
    last_assistant_message: str | None = None,
) -> bool | None:
    """Resolve one emergency turn from explicit workflow state.

    Prompt wording is only a migration fallback for conversations that began
    before ``pending_question`` was persisted. New turns must rely on state so
    copy changes cannot reopen or loop the emergency question.
    """
    prompted = (
        str(pending_question or "").strip().casefold() == "emergency"
        or assistant_asked_if_emergency(last_assistant_message)
    )
    return classify_emergency_declaration(body, prompted=prompted)


def is_emergency_related(body: str | None) -> bool:
    normalized = normalize_policy_text(body)
    emergency_markers = (
        "emergencia",
        "necesito una patrulla",
        "requiero una patrulla",
        "agresion fisica",
        "crisis psiquiatrica",
        "riesgo inmediato",
        "fuga de agua",
        "socavon",
        "inundacion",
        "incendio",
        "accidente",
        "persona herida",
        "peligro",
    )
    return any(marker in normalized for marker in emergency_markers)


def reason_claims_missing_context(reason: str | None, reason_code: str | None) -> bool:
    normalized_code = normalize_policy_text(reason_code).replace(" ", "_")
    normalized_reason = normalize_policy_text(reason)
    if not normalized_reason:
        return False

    if normalized_code in {VERIFIED_NO_CONTEXT, TOOL_FAILURE}:
        return True

    missing_context_markers = (
        "sin contexto",
        "no tengo contexto",
        "no cuento con contexto",
        "no tengo informacion",
        "no cuento con informacion",
        "informacion no disponible",
        "fuera de mi conocimiento",
        "fuera de contexto",
        "herramienta fallo",
        "error de herramienta",
        "tool failure",
        "no context",
    )
    return any(marker in normalized_reason for marker in missing_context_markers)


def authorize_transfer(
    *,
    explicit_handoff: bool,
    reason: str | None,
    reason_code: str | None,
    report_intent: bool,
    has_report_session: bool,
    greeting_only: bool,
    emergency_related: bool,
    already_transferred: bool,
) -> tuple[bool, str]:
    """Authorize only explicit handoffs or verified missing-context escalation."""
    if already_transferred:
        return False, "already_transferred"

    if explicit_handoff:
        return True, EXPLICIT_HANDOFF

    normalized_code = normalize_policy_text(reason_code).replace(" ", "_")
    if not reason_claims_missing_context(reason, reason_code):
        return False, "missing_authorized_reason"

    if report_intent or has_report_session:
        return False, "known_report_flow"

    if greeting_only:
        return False, "simple_greeting"

    if emergency_related:
        return False, "known_emergency_flow"

    if normalized_code == TOOL_FAILURE:
        return True, TOOL_FAILURE
    return True, VERIFIED_NO_CONTEXT
