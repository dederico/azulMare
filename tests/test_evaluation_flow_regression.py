import ast
from pathlib import Path


ROUTES_PATH = Path("app/api/original_routes.py")


def _function(module, name):
    return next(
        node
        for node in module.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == name
    )


def test_every_evaluation_state_save_records_the_visible_prompt():
    """A survey answer must survive Chat2Desk's ``is_new_request`` flag.

    The session-boundary guard can only identify a visible Sí/No, rating or
    reason answer when the durable row contains the prompt shown to the
    citizen. A prompt-less transition recreated the reported incident: SAM
    sent the emergency greeting and consumed the same ``Sí`` there instead.
    """

    module = ast.parse(ROUTES_PATH.read_text(encoding="utf-8"))
    save_calls = [
        node
        for node in ast.walk(module)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "save_evaluation_state"
    ]

    assert save_calls
    assert all(
        any(keyword.arg == "visible_prompt" for keyword in call.keywords)
        for call in save_calls
    )


def test_direct_message_dedup_is_an_idempotent_success():
    """A confirmed earlier send cannot make prompt persistence look failed."""

    module = ast.parse(ROUTES_PATH.read_text(encoding="utf-8"))
    sender = _function(module, "send_chat2desk_message_direct")
    dedup_branch = next(
        node
        for node in ast.walk(sender)
        if isinstance(node, ast.If)
        and "recent_direct_message_keys.contains" in ast.unparse(node.test)
    )
    returns = [node for node in ast.walk(dedup_branch) if isinstance(node, ast.Return)]

    assert any(
        isinstance(node.value, ast.Constant) and node.value.value is True
        for node in returns
    )


def test_resolution_prompt_is_persisted_before_it_is_sent():
    """Never expose a survey question before its durable ownership exists."""

    module = ast.parse(ROUTES_PATH.read_text(encoding="utf-8"))
    handler = _function(module, "handle_evaluation_response")
    prompt_saves = [
        node
        for node in ast.walk(handler)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "save_evaluation_state"
        and any(keyword.arg == "visible_prompt" for keyword in node.keywords)
    ]
    prompt_sends = [
        node
        for node in ast.walk(handler)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "send_chat2desk_message_direct"
        and any(
            isinstance(arg, ast.Name)
            and arg.id in {"validation_message", "rating_message", "reason_message"}
            for arg in node.args
        )
    ]

    assert len(prompt_saves) == 3
    assert len(prompt_sends) == 3
    for save_line, send_line in zip(
        sorted(call.lineno for call in prompt_saves),
        sorted(call.lineno for call in prompt_sends),
    ):
        assert save_line < send_line
