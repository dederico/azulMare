import unittest
from datetime import datetime, timedelta, timezone

from app.services import conversation_policy
from app.services.conversation_policy import (
    assistant_asked_if_emergency,
    assistant_asked_for_optional_image,
    WIDGET_EMPTY_RESPONSE_FALLBACK,
    OUT_OF_SCOPE_REDIRECT,
    apply_widget_empty_response_fallback,
    automatic_report_timeouts_enabled,
    authorize_transfer,
    build_pending_report_evaluation_notice,
    classify_emergency_answer,
    classify_emergency_declaration,
    classify_emergency_turn,
    classify_optional_image_answer,
    classify_handoff_signal,
    classify_inbound_provider_noise,
    consume_report_prompt_attempt,
    context_reset_marker_uid,
    dialog_transfer_confirms_pending_control,
    event_precedes_context_boundary,
    evaluation_prompt_matches_state,
    evaluation_turn_matches_visible_answer,
    evaluation_turn_matches_visible_prompt,
    extract_confirmed_folio,
    greeting_display_name,
    inactivity_snapshot_is_still_stale,
    is_explicit_report_finalization_token,
    is_active_danger_statement,
    is_contextual_handoff_request,
    is_bot_return_message,
    is_human_takeover_message,
    is_evaluation_skip_request,
    is_known_automated_outbound,
    is_likely_bot_echo,
    is_non_authoritative_control_source,
    is_quoted_hsm_completion_ok,
    is_report_reactivation_notification,
    is_trusted_human_control,
    is_verified_public_phone,
    return_greeting_covers_current_inbound,
    resolve_high_confidence_out_of_scope_response,
    should_replace_unconfirmed_transfer_response,
    should_preserve_evaluation_across_new_request,
    should_confirm_operator_outbox_takeover,
    should_accept_bot_return_event,
    should_send_initial_greeting,
    should_suppress_recent_post_folio_input,
    should_coalesce_pending_report_question,
    should_suppress_repeated_report_question,
    should_resolve_handoff_semantically,
    should_enter_legacy_report_finalization,
    validate_structured_handoff_decision,
    validate_structured_emergency_decision,
    validate_structured_optional_image_decision,
    validate_structured_optional_image_resolution,
    validate_structured_report_start_emergency,
)


class AutomaticReportPolicyTests(unittest.TestCase):
    def test_provider_unknown_placeholder_is_noise(self):
        self.assertEqual(
            classify_inbound_provider_noise("Message type unknown"),
            "chat2desk_unknown_message_type",
        )

    def test_quali_bot_messages_are_noise(self):
        self.assertEqual(
            classify_inbound_provider_noise(
                "¡Hola! Soy Quali, el asistente virtual de Quálitas 🤖"
            ),
            "external_bot_quali_greeting",
        )
        self.assertEqual(
            classify_inbound_provider_noise(
                "Para comunicarte conmigo: selecciona la opción que te interesa. "
                "Escribe frases breves con lo que quieres saber."
            ),
            "external_bot_menu",
        )

    def test_citizen_mention_of_qualitas_is_not_noise(self):
        self.assertIsNone(
            classify_inbound_provider_noise(
                "Quiero reportar un problema que tuve con Qualitas"
            )
        )

    def test_semantic_report_start_accepts_closed_emergency_vocabulary(self):
        self.assertEqual(
            validate_structured_report_start_emergency("YES"),
            "yes",
        )
        self.assertEqual(
            validate_structured_report_start_emergency(" no "),
            "no",
        )
        self.assertEqual(
            validate_structured_report_start_emergency("unclear"),
            "unclear",
        )
        self.assertIsNone(
            validate_structured_report_start_emergency("tal vez"),
        )

    def test_recent_folio_suppresses_brenda_late_fragments_and_media(self):
        completion = {"folio": "473811", "completed_at": 100.0}

        for text in ("136", "Número 136", "Anónimo", "FIN", "Sí"):
            with self.subTest(text=text):
                self.assertTrue(
                    should_suppress_recent_post_folio_input(
                        completion,
                        text=text,
                        now=120.0,
                    )
                )

        self.assertTrue(
            should_suppress_recent_post_folio_input(
                completion,
                text="",
                has_media=True,
                now=120.0,
            )
        )

    def test_recent_folio_does_not_block_new_request_or_normal_question(self):
        completion = {"folio": "473811", "completed_at": 100.0}

        self.assertFalse(
            should_suppress_recent_post_folio_input(
                completion,
                text="Quiero levantar otro reporte por un bache",
                explicit_new_report=True,
                now=120.0,
            )
        )
        self.assertFalse(
            should_suppress_recent_post_folio_input(
                completion,
                text="¿Dónde puedo consultar el estatus de mi reporte?",
                now=120.0,
            )
        )
        self.assertFalse(
            should_suppress_recent_post_folio_input(
                completion,
                text="136",
                now=400.0,
            )
        )

    def test_recent_folio_never_suppresses_current_report_generation(self):
        completion = {"folio": "477399", "completed_at": 100.0}

        self.assertFalse(
            should_suppress_recent_post_folio_input(
                completion,
                text="",
                has_media=True,
                newer_report_active=True,
                now=120.0,
            )
        )
        self.assertFalse(
            should_suppress_recent_post_folio_input(
                completion,
                text="FIN",
                newer_report_active=True,
                now=120.0,
            )
        )

    def test_delayed_resolution_answer_preserves_visible_evaluation(self):
        prompt = "¿Está de acuerdo con la resolución? Por favor responda Sí o No."
        for answer in ("Sí", "S", "No", "N"):
            with self.subTest(answer=answer):
                self.assertTrue(
                    should_preserve_evaluation_across_new_request(
                        "evaluacion_esperando_respuesta_resolucion",
                        prompt,
                        answer,
                    )
                )

    def test_new_report_does_not_revive_old_evaluation(self):
        prompt = "¿Está de acuerdo con la resolución? Por favor responda Sí o No."
        for answer in ("Quiero reportar un bache", "Vasconcelos 123", "FIN"):
            with self.subTest(answer=answer):
                self.assertFalse(
                    should_preserve_evaluation_across_new_request(
                        "evaluacion_esperando_respuesta_resolucion",
                        prompt,
                        answer,
                    )
                )

    def test_evaluation_boundary_requires_matching_prompt_and_answer_type(self):
        self.assertTrue(
            should_preserve_evaluation_across_new_request(
                "evaluacion_esperando_calificacion",
                "¿Qué te pareció la atención? Escribe una calificación del 1 al 5.",
                "5",
            )
        )
        self.assertFalse(
            should_preserve_evaluation_across_new_request(
                "evaluacion_esperando_calificacion",
                "¿En qué calle se encuentra el problema?",
                "5",
            )
        )
        self.assertFalse(
            should_preserve_evaluation_across_new_request(
                "evaluacion_esperando_calificacion",
                "¿Qué te pareció la atención? Escribe una calificación del 1 al 5.",
                "Palo Blanco",
            )
        )

    def test_burst_progress_does_not_repeat_visible_question(self):
        question = "¿Cuál es el número del domicilio o poste más cercano?"
        self.assertTrue(
            should_suppress_repeated_report_question(
                question,
                question,
                report_progress_made=True,
            )
        )
        self.assertTrue(
            should_suppress_repeated_report_question(
                question,
                question,
                report_progress_made=False,
            )
        )
        self.assertFalse(
            should_suppress_repeated_report_question(
                question,
                "¿En qué colonia se encuentra el problema?",
                report_progress_made=True,
            )
        )

    def test_same_report_question_is_never_repeated(self):
        question = "¿En qué colonia se encuentra el problema?"

        self.assertTrue(
            should_suppress_repeated_report_question(
                question,
                question,
                report_progress_made=False,
                repeated_count=0,
            )
        )
        self.assertTrue(
            should_suppress_repeated_report_question(
                question,
                question,
                report_progress_made=False,
                repeated_count=1,
            )
        )
        session = {}
        self.assertTrue(consume_report_prompt_attempt(session, "ask_field:selection7"))
        self.assertFalse(consume_report_prompt_attempt(session, "ask_field:selection7"))

    def test_post_folio_continuity_distinguishes_followup_from_new_report(self):
        completion = {
            "folio": "482932",
            "completed_at": 100.0,
            "report_snapshot": {
                "selection4": "Vehículo abandonado que obstruye la vialidad",
                "selection5": "Río Guadalquivir",
                "selection6": "136",
                "selection7": "Villas de Santa Engracia",
                "image_count": 1,
            },
        }

        self.assertEqual(
            conversation_policy.classify_post_folio_continuity(
                "También necesito que manden una grúa para ese mismo vehículo",
                completion,
            ),
            "same_incident",
        )
        self.assertEqual(
            conversation_policy.classify_post_folio_continuity(
                "Quiero levantar otro reporte por un bache en otra calle",
                completion,
            ),
            "new_report",
        )
        self.assertEqual(
            conversation_policy.classify_post_folio_continuity(
                "La grúa tiró un poste en Gómez Morín",
                completion,
            ),
            "unrelated",
        )
        self.assertEqual(
            conversation_policy.classify_post_folio_continuity(
                "Quiero reportar ese mismo problema en otra ubicación",
                completion,
            ),
            "new_report",
        )

    def test_report_burst_coalesces_only_intermediate_questions(self):
        question = "¿Deseas agregar una imagen para complementar tu reporte?"

        self.assertTrue(
            should_coalesce_pending_report_question(
                report_active=True,
                has_newer_pending_inbound=True,
                proposed_outbound=question,
            )
        )
        self.assertFalse(
            should_coalesce_pending_report_question(
                report_active=True,
                has_newer_pending_inbound=False,
                proposed_outbound=question,
            )
        )
        self.assertFalse(
            should_coalesce_pending_report_question(
                report_active=False,
                has_newer_pending_inbound=True,
                proposed_outbound=question,
            )
        )
        self.assertFalse(
            should_coalesce_pending_report_question(
                report_active=True,
                has_newer_pending_inbound=True,
                proposed_outbound="Entendido, conservaré la información.",
            )
        )

    def test_evaluation_only_consumes_answer_after_matching_visible_prompt(self):
        self.assertTrue(
            evaluation_prompt_matches_state(
                "evaluacion_esperando_respuesta_resolucion",
                "¿Está de acuerdo con la resolución? Por favor responda Sí o No.",
            )
        )
        self.assertFalse(
            evaluation_prompt_matches_state(
                "evaluacion_esperando_respuesta_resolucion",
                "¿Deseas agregar una imagen para complementar tu reporte?",
            )
        )
        self.assertFalse(
            evaluation_prompt_matches_state(
                "evaluacion_esperando_calificacion",
                "¿En qué calle se encuentra el problema?",
            )
        )
        self.assertTrue(
            evaluation_prompt_matches_state(
                "evaluacion_esperando_motivo",
                "¿Podrías indicarnos el motivo por el cuál no tuvo resolución?",
            )
        )

    def test_hsm_ok_prompt_accepts_the_actual_button_instruction(self):
        self.assertTrue(
            evaluation_prompt_matches_state(
                "evaluacion_esperando_click_ok",
                "Presiona o escribe OK para conocer los detalles de tu reporte.",
            )
        )
        self.assertTrue(
            should_preserve_evaluation_across_new_request(
                "evaluacion_esperando_click_ok",
                "Presiona o escribe OK para conocer los detalles de tu reporte.",
                "OK",
            )
        )

    def test_durable_prompt_keeps_survey_active_when_history_is_stale(self):
        self.assertTrue(
            evaluation_turn_matches_visible_prompt(
                "evaluacion_esperando_respuesta_resolucion",
                "Tu reporte ha sido generado con éxito. Folio 473812.",
                "¿Está de acuerdo con la resolución? Responda Sí o No.",
            )
        )
        self.assertFalse(
            evaluation_turn_matches_visible_prompt(
                "evaluacion_esperando_respuesta_resolucion",
                "Tu reporte ha sido generado con éxito. Folio 473812.",
                None,
            )
        )

    def test_visible_survey_does_not_consume_a_new_report(self):
        self.assertFalse(
            evaluation_turn_matches_visible_answer(
                "evaluacion_esperando_click_ok",
                "Tu reporte anterior concluyó.",
                "Presiona o escribe OK para conocer los detalles de tu reporte.",
                "Quiero reportar luminarias apagadas. No es una emergencia.",
            )
        )

    def test_visible_survey_consumes_only_the_answer_for_its_step(self):
        self.assertTrue(
            evaluation_turn_matches_visible_answer(
                "evaluacion_esperando_click_ok",
                "Tu reporte anterior concluyó.",
                "Presiona o escribe OK para conocer los detalles de tu reporte.",
                "OK",
            )
        )
        self.assertFalse(
            evaluation_turn_matches_visible_answer(
                "evaluacion_esperando_calificacion",
                "¿Qué te pareció la atención? Califícala del 1 al 5.",
                None,
                "Vasconcelos 321, colonia Centro",
            )
        )

    def test_pending_report_notice_keeps_the_current_survey_question_visible(self):
        notice = build_pending_report_evaluation_notice(
            "evaluacion_esperando_respuesta_resolucion",
            "475667",
        )

        self.assertIn("guardé", notice)
        self.assertIn("475667", notice)
        self.assertTrue(
            evaluation_prompt_matches_state(
                "evaluacion_esperando_respuesta_resolucion",
                notice,
            )
        )

    def test_citizen_can_explicitly_skip_the_pending_evaluation(self):
        for message in (
            "Omitir evaluación",
            "Quiero saltar la encuesta",
            "No deseo calificar",
        ):
            with self.subTest(message=message):
                self.assertTrue(is_evaluation_skip_request(message))

        self.assertFalse(is_evaluation_skip_request("No es una emergencia"))
        self.assertFalse(
            is_evaluation_skip_request("No puedo responder el número exterior")
        )

    def test_quoted_hsm_ok_is_control_event_not_report_content(self):
        quoted_hsm = (
            "@HSM@\nnotifica_conclusion|es_mx\n\n473812\n"
            "Quiero levantar un reporte, una luminaria que no funciona."
        )
        self.assertTrue(is_quoted_hsm_completion_ok(quoted_hsm, "OK"))
        self.assertFalse(is_quoted_hsm_completion_ok(quoted_hsm, "Sí"))
        self.assertFalse(
            is_quoted_hsm_completion_ok(
                "¿Deseas agregar una imagen para complementar tu reporte?",
                "OK",
            )
        )

    def test_optional_image_answer_fast_path_accepts_only_canonical_tokens(self):
        self.assertEqual(classify_optional_image_answer("N"), "no")
        self.assertEqual(classify_optional_image_answer("S"), "yes")
        self.assertEqual(classify_optional_image_answer("No"), "no")

    def test_free_form_optional_image_answer_is_left_to_the_model(self):
        for answer in (
            "No tengo",
            "No no tengo",
            "Nel",
            "No puedo",
            "No traigo",
            "Sin imagen",
            "No quiero compartir una foto",
            "Sí, deseo seguir sin agregar imagen",
            "No hay luz mercurial en mi calle",
            "Estorba la visibilidad",
        ):
            with self.subTest(answer=answer):
                self.assertIsNone(classify_optional_image_answer(answer))

    def test_structured_optional_image_decision_accepts_only_closed_values(self):
        self.assertEqual(validate_structured_optional_image_decision("no"), "no")
        self.assertEqual(validate_structured_optional_image_decision("YES"), "yes")
        self.assertIsNone(validate_structured_optional_image_decision("no tengo"))
        self.assertIsNone(validate_structured_optional_image_decision("tal vez"))

    def test_optional_image_semantic_resolver_has_closed_three_way_contract(self):
        for decision in ("yes", "NO", "unclear"):
            with self.subTest(decision=decision):
                self.assertEqual(
                    validate_structured_optional_image_resolution(decision),
                    decision.casefold(),
                )
        self.assertIsNone(
            validate_structured_optional_image_resolution("sin imagen")
        )
        self.assertIsNone(
            validate_structured_optional_image_resolution("tal vez")
        )

    def test_semantic_number_turn_bypasses_legacy_finalization(self):
        self.assertFalse(
            should_enter_legacy_report_finalization(
                explicit_finalization=False,
                pending_field="selection6",
                image_decision=None,
                semantic_number_resolution_needed=True,
            )
        )

    def test_semantic_optional_image_turn_bypasses_legacy_finalization(self):
        self.assertFalse(
            should_enter_legacy_report_finalization(
                explicit_finalization=False,
                pending_field=None,
                image_decision=None,
                semantic_optional_image_resolution_needed=True,
            )
        )

    def test_canonical_pending_answer_stays_in_guarded_intake_path(self):
        self.assertFalse(
            should_enter_legacy_report_finalization(
                explicit_finalization=False,
                pending_field="selection7",
                image_decision=None,
            )
        )
        self.assertTrue(
            should_enter_legacy_report_finalization(
                explicit_finalization=False,
                pending_field=None,
                image_decision="no",
            )
        )

    def test_explicit_fin_still_enters_legacy_submission_path(self):
        self.assertTrue(
            should_enter_legacy_report_finalization(
                explicit_finalization=True,
                pending_field=None,
                image_decision=None,
            )
        )

    def test_legacy_required_image_message_is_treated_as_optional_prompt(self):
        self.assertTrue(
            assistant_asked_for_optional_image(
                "No se han adjuntado imágenes al reporte. Por favor, envía al menos una imagen."
            )
        )

    def test_context_reset_marker_is_stable_for_same_webhook_uid(self):
        first = context_reset_marker_uid("new-request", 972178561)
        retry = context_reset_marker_uid("new-request", "972178561")

        self.assertEqual(first, "conversation-reset-new-request-972178561")
        self.assertEqual(retry, first)

    def test_automatic_reports_are_disabled_by_default(self):
        self.assertFalse(automatic_report_timeouts_enabled(None))
        self.assertFalse(automatic_report_timeouts_enabled("false"))

    def test_automatic_reports_require_explicit_opt_in(self):
        self.assertTrue(automatic_report_timeouts_enabled("true"))


class OutOfScopePolicyTests(unittest.TestCase):
    def test_programming_requests_are_redirected(self):
        self.assertEqual(
            resolve_high_confidence_out_of_scope_response(
                "Hazme un Hola Mundo en Python"
            ),
            OUT_OF_SCOPE_REDIRECT,
        )
        self.assertEqual(
            resolve_high_confidence_out_of_scope_response(
                "Escribe código fuente en JavaScript"
            ),
            OUT_OF_SCOPE_REDIRECT,
        )

    def test_isolated_arithmetic_is_redirected(self):
        self.assertEqual(
            resolve_high_confidence_out_of_scope_response("¿Cuánto es 25 + 38?"),
            OUT_OF_SCOPE_REDIRECT,
        )
        self.assertEqual(
            resolve_high_confidence_out_of_scope_response("2+2"),
            OUT_OF_SCOPE_REDIRECT,
        )

    def test_municipal_calculations_remain_available(self):
        self.assertIsNone(
            resolve_high_confidence_out_of_scope_response(
                "¿Cuánto sería el predial con un descuento de 10%?"
            )
        )
        self.assertIsNone(
            resolve_high_confidence_out_of_scope_response(
                "Quiero reportar que el sistema muestra el código Python"
            )
        )

    def test_normal_municipal_and_greeting_messages_continue_to_the_model(self):
        self.assertIsNone(
            resolve_high_confidence_out_of_scope_response(
                "Quiero información de actividades en Parque Mississippi"
            )
        )
        self.assertIsNone(resolve_high_confidence_out_of_scope_response("Hola"))


class FolioValidationTests(unittest.TestCase):
    def test_accepts_only_numeric_backend_folio(self):
        self.assertEqual(extract_confirmed_folio("Folio: 471149"), "471149")
        self.assertEqual(extract_confirmed_folio("Folio: *471149*"), "471149")

    def test_rejects_errors_disguised_as_folios(self):
        self.assertIsNone(extract_confirmed_folio("Folio: Error 500"))
        self.assertIsNone(extract_confirmed_folio("Error al procesar la solicitud"))
        self.assertIsNone(extract_confirmed_folio("No pude crear el reporte"))


class ReportFinalizationPolicyTests(unittest.TestCase):
    def test_fin_token_matches_the_instruction_shown_to_citizen(self):
        self.assertTrue(is_explicit_report_finalization_token("FIN"))
        self.assertTrue(is_explicit_report_finalization_token("  fin  "))

    def test_fin_must_be_an_exact_token(self):
        self.assertFalse(is_explicit_report_finalization_token("al fin"))
        self.assertFalse(is_explicit_report_finalization_token("finalizar después"))

    def test_fin_inside_bot_instruction_is_not_classified_as_echo(self):
        self.assertFalse(
            is_likely_bot_echo(
                "FIN",
                ["Si deseas continuar con tu reporte, responde FIN."],
            )
        )

    def test_short_citizen_reply_is_not_classified_by_substring(self):
        self.assertFalse(
            is_likely_bot_echo(
                "Sí",
                ["Si deseas continuar con tu reporte, responde FIN."],
            )
        )

    def test_real_long_bot_echo_is_detected(self):
        message = "Tu reporte fue registrado correctamente con el folio 472626."
        self.assertTrue(is_likely_bot_echo(message, [message]))


class PublicPhoneValidationTests(unittest.TestCase):
    def test_official_public_numbers_are_allowed(self):
        self.assertTrue(is_verified_public_phone("81 89 88 20 00"))
        self.assertTrue(is_verified_public_phone("81 84 00 44 00"))
        self.assertTrue(is_verified_public_phone("81 12 12 12 12"))

    def test_unverified_number_is_rejected(self):
        self.assertFalse(is_verified_public_phone("81 89 88 11 00"))

    def test_department_phone_returned_by_official_tool_is_allowed(self):
        official_directory = "Dirección de Deportes: 81 8676 5365."
        self.assertTrue(
            is_verified_public_phone(
                "81 86 76 53 65",
                [official_directory],
            )
        )

    def test_number_absent_from_official_tool_remains_blocked(self):
        official_directory = "Dirección de Deportes: 81 8676 5365."
        self.assertFalse(
            is_verified_public_phone(
                "81 11 11 11 11",
                [official_directory],
            )
        )


class EmergencyClassificationTests(unittest.TestCase):
    def test_structured_emergency_decision_accepts_only_closed_values(self):
        self.assertEqual(validate_structured_emergency_decision("yes"), "yes")
        self.assertEqual(validate_structured_emergency_decision("NO"), "no")
        self.assertIsNone(
            validate_structured_emergency_decision(
                "sí representa un riesgo para los automovilistas"
            )
        )

    def test_pending_emergency_question_is_authoritative_over_prompt_wording(self):
        self.assertIs(
            classify_emergency_turn(
                "No",
                pending_question="emergency",
                last_assistant_message="Texto del prompt que podría cambiar mañana",
            ),
            False,
        )

    def test_current_emergency_prompt_marks_short_no_as_prompted_answer(self):
        prompt = "¿Esta situación representa una emergencia?"

        self.assertTrue(assistant_asked_if_emergency(prompt))
        self.assertIs(
            classify_emergency_declaration(
                "No",
                prompted=assistant_asked_if_emergency(prompt),
            ),
            False,
        )

    def test_emergency_statement_is_not_mistaken_for_a_pending_question(self):
        self.assertFalse(
            assistant_asked_if_emergency(
                "Entendido, no es una emergencia. Continuemos con la ubicación."
            )
        )

    def test_prompted_no_with_non_emergency_detail_stays_negative(self):
        self.assertIs(
            classify_emergency_declaration(
                "No, pero tiene una bugambilia grande colgando sobre el poste",
                prompted=True,
            ),
            False,
        )

    def test_prompted_no_but_active_attack_remains_emergency(self):
        self.assertIs(
            classify_emergency_declaration(
                "No, pero me están atacando",
                prompted=True,
            ),
            True,
        )

    def test_natural_negative_answer(self):
        self.assertIs(classify_emergency_answer("No es una emergencia"), False)

    def test_natural_positive_answer(self):
        self.assertIs(classify_emergency_answer("Emergencia ya que es agua potable"), True)

    def test_risk_answer(self):
        self.assertIs(classify_emergency_answer("Puede ocasionar un socavón"), True)

    def test_patrol_request_is_emergency_intent(self):
        self.assertIs(classify_emergency_answer("Necesito una patrulla"), True)

    def test_active_psychiatric_crisis_is_emergency_intent(self):
        self.assertIs(
            classify_emergency_answer(
                "Paciente psiquiátrico está teniendo una crisis psiquiátrica"
            ),
            True,
        )

    def test_explicit_negative_declaration_is_recognized_without_prompt(self):
        self.assertIs(
            classify_emergency_declaration(
                "Quiero reportar una luminaria. No es una emergencia.",
                prompted=False,
            ),
            False,
        )

    def test_active_danger_is_recognized_without_prompt(self):
        self.assertIs(
            classify_emergency_declaration(
                "Me están siguiendo y me están aventando el carro",
                prompted=False,
            ),
            True,
        )
        self.assertTrue(
            is_active_danger_statement(
                "Me están siguiendo y me están aventando el carro"
            )
        )
        self.assertFalse(is_active_danger_statement("Necesito una patrulla"))
        self.assertFalse(
            is_active_danger_statement("No me están siguiendo ni amenazando")
        )
        for ended_danger in (
            "No me están siguiendo",
            "Ya no me están persiguiendo",
            "No me están atacando",
            "No hay una agresión",
        ):
            with self.subTest(ended_danger=ended_danger):
                self.assertFalse(is_active_danger_statement(ended_danger))
                self.assertIsNone(
                    classify_emergency_declaration(
                        ended_danger,
                        prompted=False,
                    )
                )
        for negated_with_other_issue in (
            "No me están siguiendo, pero quiero reportar un carro sospechoso",
            "Ya no me persiguen, pero necesito orientación",
            "No hay una agresión, pero están discutiendo fuerte",
        ):
            with self.subTest(negated_with_other_issue=negated_with_other_issue):
                self.assertFalse(
                    is_active_danger_statement(negated_with_other_issue)
                )
        for negated_signal in (
            "No necesito una patrulla",
            "No requiero una patrulla",
            "No manden una patrulla",
            "No necesito a la policía",
            "No me están aventando el carro",
            "No está agrediendo a nadie",
            "No existe una crisis psiquiátrica",
        ):
            with self.subTest(negated_signal=negated_signal):
                self.assertIsNone(
                    classify_emergency_declaration(
                        negated_signal,
                        prompted=False,
                    )
                )
        self.assertTrue(
            is_active_danger_statement("No me siguen pero sí me atacan")
        )
        self.assertIs(
            classify_emergency_declaration(
                "No necesito una patrulla, pero me están atacando",
                prompted=False,
            ),
            True,
        )

    def test_informational_emergency_question_is_not_a_declaration(self):
        self.assertIsNone(
            classify_emergency_declaration(
                "¿Qué debo hacer si es una emergencia?",
                prompted=False,
            )
        )

    def test_potential_municipal_risk_does_not_auto_activate_c4(self):
        for message in (
            "Hay riesgo de que caiga un árbol",
            "La alcantarilla está tapada y puede inundarse",
            "Puede ocasionar un socavón si no lo reparan",
        ):
            with self.subTest(message=message):
                self.assertIsNone(
                    classify_emergency_declaration(message, prompted=False)
                )

    def test_prompted_short_answer_uses_existing_classifier(self):
        self.assertIs(
            classify_emergency_declaration("sí", prompted=True),
            True,
        )

    def test_unprompted_short_no_does_not_decide_emergency_state(self):
        self.assertIsNone(
            classify_emergency_declaration("No", prompted=False)
        )


class HumanControlPolicyTests(unittest.TestCase):
    def test_fresh_dialog_event_confirms_locally_pending_transfer(self):
        self.assertTrue(
            dialog_transfer_confirms_pending_control(
                {
                    "source": "pending_transfer:explicit_user_request",
                    "updated_at": 100.0,
                },
                100.1,
            )
        )

    def test_dialog_event_cannot_create_takeover_without_local_pending_state(self):
        self.assertFalse(
            dialog_transfer_confirms_pending_control(
                {"source": "explicit_user_request", "updated_at": 100.0},
                101.0,
            )
        )
        self.assertFalse(
            dialog_transfer_confirms_pending_control(
                {
                    "source": "pending_transfer:explicit_user_request",
                    "updated_at": 100.0,
                },
                90.0,
            )
        )

    def test_explicit_user_transfer_is_trusted(self):
        self.assertTrue(
            is_trusted_human_control(
                {"mode": "human", "source": "explicit_user_request"}
            )
        )

    def test_guarded_tool_transfer_is_trusted(self):
        self.assertTrue(
            is_trusted_human_control(
                {"mode": "human", "source": "tool:verified_no_context"}
            )
        )

    def test_operator_takeover_macro_is_trusted(self):
        self.assertTrue(
            is_trusted_human_control(
                {"mode": "human", "source": "chat2desk_takeover_message"}
            )
        )

    def test_dialog_transfer_assignment_is_not_trusted(self):
        self.assertFalse(
            is_trusted_human_control(
                {"mode": "human", "source": "dialog_transferred:228522"}
            )
        )
        self.assertTrue(
            is_non_authoritative_control_source("dialog_transferred:228522")
        )

    def test_trusted_sources_are_not_marked_for_cleanup(self):
        self.assertFalse(
            is_non_authoritative_control_source("chat2desk_takeover_message")
        )
        self.assertFalse(
            is_non_authoritative_control_source("explicit_user_request")
        )

    def test_legacy_operator_outbox_is_not_trusted(self):
        self.assertFalse(
            is_trusted_human_control(
                {"mode": "human", "source": "operator_outbox:228543"}
            )
        )

    def test_confirmed_operator_message_is_trusted(self):
        self.assertTrue(
            is_trusted_human_control(
                {
                    "mode": "human",
                    "source": "confirmed_operator_outbox:228543",
                }
            )
        )

    def test_dialog_confirmation_linked_to_local_pending_transfer_is_trusted(self):
        self.assertTrue(
            is_trusted_human_control(
                {
                    "mode": "human",
                    "source": "confirmed_dialog_transferred_after_pending:228543",
                }
            )
        )

    def test_fresh_non_bot_operator_outbox_confirms_takeover(self):
        self.assertTrue(
            should_confirm_operator_outbox_takeover(
                message_type="to_client",
                hook_type="outbox",
                operator_id=228543,
                is_bot_echo=False,
                stale=False,
                in_return_grace=False,
            )
        )

    def test_bot_and_stale_outbox_do_not_confirm_takeover(self):
        common = {
            "message_type": "to_client",
            "hook_type": "outbox",
            "operator_id": 228522,
            "stale": False,
            "in_return_grace": False,
        }
        self.assertFalse(
            should_confirm_operator_outbox_takeover(
                **common,
                is_bot_echo=True,
            )
        )
        self.assertFalse(
            should_confirm_operator_outbox_takeover(
                **{**common, "stale": True},
                is_bot_echo=False,
            )
        )

    def test_return_greeting_grace_does_not_retake_conversation(self):
        self.assertFalse(
            should_confirm_operator_outbox_takeover(
                message_type="to_client",
                hook_type="outbox",
                operator_id=228522,
                is_bot_echo=False,
                stale=False,
                in_return_grace=True,
            )
        )

    def test_missing_control_is_not_trusted(self):
        self.assertFalse(is_trusted_human_control(None))

    def test_official_operator_greeting_confirms_takeover(self):
        self.assertTrue(
            is_human_takeover_message(
                "Buen día, gracias por comunicarse a Atención Ciudadana, "
                "le atiende Ana Silvia Reyes Tovar ¿en qué le puedo ayudar?"
            )
        )

    def test_fresh_return_macro_can_release_takeover(self):
        text = (
            "Gracias por comunicarse a Atención Ciudadana. Procederé a reiniciar "
            "el chatbot para que pueda generar más reportes usando SAM."
        )
        self.assertTrue(
            should_accept_bot_return_event(
                message_type="to_client",
                text=text,
                stale=False,
            )
        )

    def test_stale_return_macro_cannot_release_current_takeover(self):
        text = (
            "Gracias por comunicarse a Atención Ciudadana. Procederé a reiniciar "
            "el chatbot para que pueda generar más reportes usando SAM."
        )
        self.assertFalse(
            should_accept_bot_return_event(
                message_type="to_client",
                text=text,
                stale=True,
            )
        )

    def test_automated_report_notice_is_not_operator_takeover(self):
        self.assertFalse(
            is_human_takeover_message(
                "Te informamos que tu reporte con folio 471071 fue asignado exitosamente."
            )
        )

    def test_rendered_reactivation_notice_is_automated(self):
        text = (
            "Tu reporte con folio 472988 ha sido reactivado y continuará con el "
            "proceso de atención. Gracias por tus comentarios."
        )
        self.assertTrue(is_report_reactivation_notification(text))
        self.assertTrue(is_known_automated_outbound(text))

    def test_reactivation_hsm_is_automated(self):
        text = "@HSM@\nnotifica_reactivacion|es_mx\n\n472988"
        self.assertTrue(is_report_reactivation_notification(text))
        self.assertTrue(is_known_automated_outbound(text))

    def test_unrelated_hsm_is_not_reactivation(self):
        text = "@HSM@\nnotifica_conclusion|es_mx\n\n472988"
        self.assertFalse(is_report_reactivation_notification(text))

    def test_official_return_macro_is_recognized(self):
        self.assertTrue(
            is_bot_return_message(
                "Gracias por comunicarse a Atención Ciudadana. Procederé a reiniciar "
                "el chatbot para que pueda generar más reportes usando SAM."
            )
        )

    def test_inactivity_notice_is_not_return_macro(self):
        self.assertFalse(
            is_bot_return_message(
                "Parece que te ausentaste. La conversación se cerró por inactividad."
            )
        )

    def test_blocked_transfer_claim_is_replaced(self):
        self.assertTrue(
            should_replace_unconfirmed_transfer_response(
                transfer_attempted=True,
                transfer_succeeded=False,
                response="Como solicitaste hablar con una persona, te canalizaré.",
            )
        )

    def test_normal_response_survives_blocked_transfer_attempt(self):
        self.assertFalse(
            should_replace_unconfirmed_transfer_response(
                transfer_attempted=True,
                transfer_succeeded=False,
                response="Entendido, no es una emergencia. ¿Qué deseas reportar?",
            )
        )

    def test_confirmed_transfer_response_is_not_replaced(self):
        self.assertFalse(
            should_replace_unconfirmed_transfer_response(
                transfer_attempted=True,
                transfer_succeeded=True,
                response="Te transfiero con atención humana.",
            )
        )


class OperatorOutboxClassificationTests(unittest.TestCase):

    def test_delayed_operator_event_before_reset_is_stale(self):
        self.assertTrue(
            event_precedes_context_boundary(
                event_timestamp=100.0,
                boundary_timestamp=200.0,
            )
        )

    def test_operator_event_after_reset_remains_a_valid_takeover(self):
        self.assertFalse(
            event_precedes_context_boundary(
                event_timestamp=201.1,
                boundary_timestamp=200.0,
            )
        )

    def test_known_sam_welcome_is_automated(self):
        self.assertTrue(
            is_known_automated_outbound(
                "¡Bienvenido! Soy SAM, tu asistente virtual de Atención Ciudadana de SPGG."
            )
        )

    def test_known_inactivity_notice_is_automated(self):
        self.assertTrue(
            is_known_automated_outbound(
                "Parece que te ausentaste. La conversación se cerró por inactividad."
            )
        )

    def test_known_operator_farewell_is_automated(self):
        self.assertTrue(
            is_known_automated_outbound(
                "Le atendió Karyme Montserrat, ¡Que tenga un buen día!"
            )
        )

    def test_known_report_assignment_notice_is_automated(self):
        self.assertTrue(
            is_known_automated_outbound(
                "Te informamos que tu reporte con folio *471071* fue asignado "
                "exitosamente con el área correspondiente. Te daremos seguimiento "
                "a través de este chat. ¡Gracias por reportar!"
            )
        )

    def test_normal_operator_text_is_not_automated(self):
        self.assertFalse(is_known_automated_outbound("Buen día, revisaré personalmente su reporte."))


class InactivityPolicyTests(unittest.TestCase):
    def test_unchanged_stale_snapshot_can_close(self):
        observed = datetime.now(timezone.utc) - timedelta(minutes=16)
        self.assertTrue(
            inactivity_snapshot_is_still_stale(
                observed_last_active=observed,
                current_last_active=observed,
                now=datetime.now(timezone.utc),
                threshold_seconds=15 * 60,
                human_control_active=False,
            )
        )

    def test_new_activity_cancels_pending_close(self):
        observed = datetime.now(timezone.utc) - timedelta(minutes=16)
        refreshed = datetime.now(timezone.utc)
        self.assertFalse(
            inactivity_snapshot_is_still_stale(
                observed_last_active=observed,
                current_last_active=refreshed,
                now=refreshed,
                threshold_seconds=15 * 60,
                human_control_active=False,
            )
        )


class InitialGreetingPolicyTests(unittest.TestCase):
    def test_widget_hides_synthetic_chat_name(self):
        self.assertEqual(
            greeting_display_name("[chat] 62ddf69ec67f6bf087b3", "widget"),
            "",
        )

    def test_whatsapp_keeps_same_name_even_if_it_looks_synthetic(self):
        self.assertEqual(
            greeting_display_name("[chat] 62ddf69ec67f6bf087b3", "wa_direct"),
            "[chat] 62ddf69ec67f6bf087b3",
        )

    def test_widget_keeps_real_display_name(self):
        self.assertEqual(greeting_display_name("María", "widget"), "María")

    def test_return_boundary_owns_greeting_before_first_inbound_is_stored(self):
        self.assertTrue(
            return_greeting_covers_current_inbound(
                "conversation-reset-human-return-970590300",
                [{"direction": "outbound", "message": "saludo"}],
            )
        )

    def test_return_boundary_stops_owning_greeting_after_inbound(self):
        self.assertFalse(
            return_greeting_covers_current_inbound(
                "conversation-reset-human-return-970590300",
                [{"direction": "inbound", "message": "Hola"}],
            )
        )

    def test_new_request_gets_institutional_greeting(self):
        self.assertTrue(
            should_send_initial_greeting(
                is_new_request=True,
                history_available=True,
                has_prior_conversation_history=True,
                resetting_after_human=False,
            )
        )

    def test_empty_history_gets_institutional_greeting(self):
        self.assertTrue(
            should_send_initial_greeting(
                is_new_request=False,
                history_available=True,
                has_prior_conversation_history=False,
                resetting_after_human=False,
            )
        )

    def test_active_conversation_does_not_repeat_greeting(self):
        self.assertFalse(
            should_send_initial_greeting(
                is_new_request=False,
                history_available=True,
                has_prior_conversation_history=True,
                resetting_after_human=False,
            )
        )

    def test_return_webhook_owns_its_greeting(self):
        self.assertFalse(
            should_send_initial_greeting(
                is_new_request=False,
                history_available=True,
                has_prior_conversation_history=False,
                resetting_after_human=True,
            )
        )

    def test_human_takeover_cancels_pending_close(self):
        observed = datetime.now(timezone.utc) - timedelta(minutes=16)
        self.assertFalse(
            inactivity_snapshot_is_still_stale(
                observed_last_active=observed,
                current_last_active=observed,
                now=datetime.now(timezone.utc),
                threshold_seconds=15 * 60,
                human_control_active=True,
            )
        )


class WidgetResponsePolicyTests(unittest.TestCase):
    def test_empty_widget_response_gets_safe_fallback(self):
        self.assertEqual(
            apply_widget_empty_response_fallback("", "widget"),
            WIDGET_EMPTY_RESPONSE_FALLBACK,
        )

    def test_nonempty_widget_response_is_unchanged(self):
        response = "La oficina se encuentra en La Leona."
        self.assertEqual(
            apply_widget_empty_response_fallback(response, "widget"),
            response,
        )

    def test_empty_whatsapp_response_is_not_changed(self):
        self.assertEqual(
            apply_widget_empty_response_fallback("", "wa_direct"),
            "",
        )


class TransferAuthorizationTests(unittest.TestCase):
    def authorize(self, **overrides):
        values = {
            "explicit_handoff": False,
            "reason": "",
            "reason_code": None,
            "report_intent": False,
            "has_report_session": False,
            "greeting_only": False,
            "emergency_related": False,
            "already_transferred": False,
        }
        values.update(overrides)
        return authorize_transfer(**values)

    def test_explicit_request_is_allowed(self):
        allowed, decision = self.authorize(explicit_handoff=True)
        self.assertTrue(allowed)
        self.assertEqual(decision, "explicit_user_request")

    def test_arbitrary_model_transfer_is_blocked(self):
        allowed, decision = self.authorize(reason="El usuario necesita un operador")
        self.assertFalse(allowed)
        self.assertEqual(decision, "missing_authorized_reason")

    def test_verified_missing_context_is_allowed(self):
        allowed, decision = self.authorize(
            reason_code="verified_no_context",
            reason="No cuento con información para resolver la consulta",
        )
        self.assertTrue(allowed)
        self.assertEqual(decision, "verified_no_context")

    def test_tool_failure_keeps_its_reason_code(self):
        allowed, decision = self.authorize(
            reason_code="tool_failure",
            reason="get_ubicaciones falló con timeout",
        )
        self.assertTrue(allowed)
        self.assertEqual(decision, "tool_failure")

    def test_reason_code_without_explanation_is_blocked(self):
        allowed, decision = self.authorize(reason_code="verified_no_context")
        self.assertFalse(allowed)
        self.assertEqual(decision, "missing_authorized_reason")

    def test_missing_context_cannot_escape_report_flow(self):
        allowed, decision = self.authorize(
            reason_code="verified_no_context",
            reason="No existe información para resolver la consulta",
            report_intent=True,
        )
        self.assertFalse(allowed)
        self.assertEqual(decision, "known_report_flow")

    def test_emergency_is_not_automatically_transferred(self):
        allowed, decision = self.authorize(
            reason_code="verified_no_context",
            reason="No existe información para resolver la consulta",
            emergency_related=True,
        )
        self.assertFalse(allowed)
        self.assertEqual(decision, "known_emergency_flow")

    def test_duplicate_transfer_is_blocked(self):
        allowed, decision = self.authorize(
            explicit_handoff=True,
            already_transferred=True,
        )
        self.assertFalse(allowed)
        self.assertEqual(decision, "already_transferred")

    def test_affirmative_reply_accepts_immediately_preceding_handoff_offer(self):
        previous = "¿Deseas que te comunique con un agente humano para verificarlo?"
        self.assertTrue(is_contextual_handoff_request("Sí Sam", previous))
        self.assertTrue(is_contextual_handoff_request("Porfa", previous))
        self.assertTrue(is_contextual_handoff_request("sí por favor", previous))
        self.assertTrue(is_contextual_handoff_request("Claro que sí, gracias", previous))
        self.assertTrue(is_contextual_handoff_request("Me gustaría", previous))

    def test_pronoun_request_uses_immediately_preceding_agent_context(self):
        self.assertTrue(
            is_contextual_handoff_request(
                "¿Me puedes comunicar con uno?",
                "Para solicitar la cancelación necesitas atención de un agente ciudadano.",
            )
        )

    def test_unrelated_affirmative_is_not_a_handoff(self):
        self.assertFalse(
            is_contextual_handoff_request(
                "Sí",
                "¿La luminaria está apagada por completo?",
            )
        )
        self.assertFalse(
            is_contextual_handoff_request(
                "Sí por favor",
                "¿Deseas agregar una imagen al reporte?",
            )
        )

    def test_standalone_human_control_words_are_complete_requests(self):
        for message in (
            "AGENTE",
            "Representante",
            "humano",
            "asesor",
            "operador",
            "ejecutivo",
            "TRANSFERENCIA",
        ):
            with self.subTest(message=message):
                self.assertEqual(classify_handoff_signal(message, ""), "yes")

    def test_structural_human_request_does_not_depend_on_an_exact_phrase(self):
        for message in (
            "Quiero que me atienda una persona",
            "¿Me comunican con un asesor por favor?",
            "Necesito hablar con alguien de Atención Ciudadana",
        ):
            with self.subTest(message=message):
                self.assertEqual(classify_handoff_signal(message, ""), "yes")

    def test_loop_frustration_is_a_deterministic_handoff_request(self):
        for message in (
            "Estás en un loop",
            "¿Cuántas veces más me vas a preguntar lo mismo?",
            "Quiero reportarte porque sigues repitiendo lo mismo",
        ):
            with self.subTest(message=message):
                self.assertEqual(classify_handoff_signal(message, ""), "yes")
                self.assertFalse(should_resolve_handoff_semantically(message, ""))

        self.assertEqual(
            classify_handoff_signal(
                "Quiero reportarte un bache en Vasconcelos",
                "",
            ),
            "unclear",
        )
        self.assertEqual(
            classify_handoff_signal("No quiero reportarte a ti", ""),
            "no",
        )
        self.assertEqual(
            classify_handoff_signal("No estás en un loop, ya funciona", ""),
            "unclear",
        )
        self.assertEqual(
            classify_handoff_signal("« Quiero reportarte a ti » No", ""),
            "unclear",
        )
        for message in (
            "No necesito hablar con una persona",
            "No me transfieras con un humano",
            "Nunca quiero reportarte a ti",
            "No puedes transferirme con un humano",
            "No hace falta hablar con una persona",
            "No es necesario hablar con un asesor",
            "Jamás deberías transferirme con un humano",
            "Por favor no me transfieras con un humano",
            "Gracias, pero no necesito hablar con una persona",
            "Definitivamente no quiero hablar con un agente",
            "En este momento no quiero hablar con una persona",
            "Sin transferirme con un humano, quiero seguir aquí",
            "Evita transferirme con un humano",
            "Prefiero evitar hablar con una persona",
            "Quiero continuar sin hablar con un agente",
        ):
            with self.subTest(message=message):
                self.assertEqual(classify_handoff_signal(message, ""), "no")
        self.assertEqual(
            classify_handoff_signal(
                "No puedo resolver esto, pero necesito hablar con una persona",
                "",
            ),
            "yes",
        )
        self.assertEqual(
            classify_handoff_signal(
                "No puedo resolver esto y necesito hablar con una persona",
                "",
            ),
            "yes",
        )
        self.assertEqual(
            classify_handoff_signal(
                "No necesito hablar con una persona, pero sí quiero un humano",
                "",
            ),
            "yes",
        )
        for message in (
            "Necesito hablar con una persona porque el bot no responde",
            "Quiero hablar con un humano que no sea SAM",
            "Necesito un agente ya que SAM no me ayuda",
        ):
            with self.subTest(message=message):
                self.assertEqual(classify_handoff_signal(message, ""), "yes")

    def test_contextual_rejection_is_a_deterministic_no(self):
        previous = "¿Deseas que te comunique con un agente humano?"
        for message in ("No", "No gracias", "Mejor no"):
            with self.subTest(message=message):
                self.assertEqual(
                    classify_handoff_signal(message, previous),
                    "no",
                )

    def test_free_language_is_delegated_to_semantic_decision(self):
        message = "POR QUE NO LO PONEN EN STAND BY O RESPONDE UN HUMANO"
        self.assertEqual(classify_handoff_signal(message, ""), "unclear")
        self.assertTrue(should_resolve_handoff_semantically(message, ""))

    def test_contextual_free_language_is_delegated_without_exact_confirmation(self):
        previous = "Puedo comunicarte con un agente de Atención Ciudadana."
        message = "Eso estaría mucho mejor, gracias"
        self.assertEqual(
            classify_handoff_signal(message, previous),
            "unclear",
        )
        self.assertTrue(
            should_resolve_handoff_semantically(message, previous)
        )

    def test_unrelated_person_narrative_is_not_a_direct_handoff(self):
        message = "Hay una persona tirando basura en la calle"
        self.assertEqual(classify_handoff_signal(message, ""), "unclear")
        self.assertFalse(should_resolve_handoff_semantically(message, ""))

    def test_structured_handoff_decision_has_a_closed_vocabulary(self):
        self.assertEqual(validate_structured_handoff_decision("YES"), "yes")
        self.assertEqual(validate_structured_handoff_decision("no"), "no")
        self.assertEqual(
            validate_structured_handoff_decision("Unclear"),
            "unclear",
        )
        self.assertIsNone(validate_structured_handoff_decision("tal vez"))


if __name__ == "__main__":
    unittest.main()
