"""Chat routes on SessionService (sessions, messages, options and model choice).

Every route acts on the caller's own chats; another user's chat, another
tenant's, and an unknown id all answer 404.

The session routes run on SessionService so a chat has one record, the one
RunService reads at run start. Their answers keep today's fields (these
routes keep their response shape in the change) beside the API's.
"""

from domain.models import FabricSessionStatus
from handler import app, tracer

from models import CreateSessionRequest, ModelChoiceRequest, SessionPatchRequest
from routes import _factory
from shared_utilities import (
    get_current_context,
    json_response,
    no_content_response,
    paginated_response,
    parse_request_body,
)


@app.post("/agents/sessions")
@tracer.capture_method
def create_session():
    """Create a chat owned by the caller (``Session``)."""
    ctx = get_current_context()
    body = parse_request_body(app, CreateSessionRequest)
    session = _factory.session_service(ctx.tenant_id).create_session(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        agent_id=body.agent_id,
        title=body.title,
        session_id=body.session_id,
    )
    return json_response(_session_view(session), status_code=201, convert_case=False)


@app.get("/agents/sessions")
@tracer.capture_method
def list_sessions():
    """The caller's own chats, newest first (``SessionList``)."""
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    sessions = _factory.session_service(ctx.tenant_id).list_sessions(
        tenant_id=ctx.tenant_id, user_id=ctx.user_id, agent_id=params.get("agentId")
    )
    return paginated_response([_session_view(s) for s in sessions], convert_case=False)


@app.get("/agents/sessions/<session_id>")
@tracer.capture_method
def get_session(session_id: str):
    """One owned chat; anyone else's is 404."""
    ctx = get_current_context()
    session = _factory.session_service(ctx.tenant_id).get_session(
        tenant_id=ctx.tenant_id, user_id=ctx.user_id, session_id=session_id
    )
    return json_response(_session_view(session), convert_case=False)


@app.patch("/agents/sessions/<session_id>")
@tracer.capture_method
def update_session(session_id: str):
    """Rename or archive an owned chat (``SessionPatch``)."""
    ctx = get_current_context()
    body = parse_request_body(app, SessionPatchRequest)
    session = _factory.session_service(ctx.tenant_id).update_session(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        session_id=session_id,
        title=body.title,
        status=FabricSessionStatus(body.status) if body.status else None,
    )
    return json_response(_session_view(session), convert_case=False)


@app.delete("/agents/sessions/<session_id>")
@tracer.capture_method
def delete_session(session_id: str):
    """Delete the chat, its canonical history and its projected memory."""
    ctx = get_current_context()
    _factory.session_service(ctx.tenant_id).delete_session(
        tenant_id=ctx.tenant_id, user_id=ctx.user_id, session_id=session_id
    )
    return no_content_response()


def _message_view(message) -> dict:
    """``Message``: the canonical-history projection the chat reads."""
    return {
        "sequence": message.sequence,
        "role": message.role,
        "parts": message.parts,
        "runId": message.run_id,
        "modelProfileId": message.model_profile_id,
        "createdAt": message.created_at,
    }


@app.get("/agents/sessions/<session_id>/messages")
@tracer.capture_method
def list_messages(session_id: str):
    """``GET /agents/sessions/{sessionId}/messages`` — the session's canonical
    history, ordered by sequence (replaces the AgentCore history read). A
    non-owner or cross-tenant session is a 404."""
    ctx = get_current_context()
    service = _factory.session_service(ctx.tenant_id)
    messages = service.list_messages(
        tenant_id=ctx.tenant_id, user_id=ctx.user_id, session_id=session_id
    )
    items = [_message_view(m) for m in messages]
    return paginated_response(items, has_more=False, page_size=len(items), convert_case=False)


@app.get("/agents/sessions/<session_id>/options")
@tracer.capture_method
def chat_options(session_id: str):
    """``ChatOptions``: the models slice.

    The server and tool slice lists the entitled, assigned
    servers with their availability and switch states. A non-owner
    gets 404.
    """
    ctx = get_current_context()
    service = _factory.session_service(ctx.tenant_id)
    options = service.get_model_options(
        tenant_id=ctx.tenant_id, user_id=ctx.user_id, session_id=session_id
    )
    session = service.get_session(
        tenant_id=ctx.tenant_id, user_id=ctx.user_id, session_id=session_id
    )
    from infra.effective_tools_reader import chat_server_options

    return json_response(
        {
            "defaultModelProfileId": options.default_model_profile_id,
            "userDefaultModelProfileId": options.user_default_model_profile_id,
            "models": options.models,
            "servers": chat_server_options(
                tenant_id=ctx.tenant_id,
                table_name=_factory.TABLE_NAME,
                session=session,
                user_id=ctx.user_id,
                team_ids=list(getattr(ctx, "teams", []) or []),
            ),
        },
        convert_case=False,
    )


@app.put("/agents/sessions/<session_id>/model")
@tracer.capture_method
def choose_model(session_id: str):
    """``PUT /agents/sessions/{sessionId}/model``: the chat's model from the
    next turn, optionally saved as the user's default for the agent. A model the tenant does not allow or the agent does not support is
    422 MODEL_NOT_ALLOWED.
    """
    ctx = get_current_context()
    body = parse_request_body(app, ModelChoiceRequest)
    updated = _factory.session_service(ctx.tenant_id).choose_model(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        session_id=session_id,
        model_profile_id=body.model_profile_id,
        save_as_default=body.save_as_default,
    )
    return json_response(_session_view(updated), convert_case=False)


@app.get("/agents/model-defaults")
@tracer.capture_method
def list_model_defaults():
    """``ModelDefaultList``: the caller's own saved defaults, newest first."""
    ctx = get_current_context()
    rows = _factory.session_service(ctx.tenant_id).list_model_defaults(
        tenant_id=ctx.tenant_id, user_id=ctx.user_id
    )
    items = [
        {
            "agentId": row.agent_id,
            "modelProfileId": row.default_model_profile_id,
            "updatedAt": row.updated_at,
        }
        for row in rows
        if row.default_model_profile_id
    ]
    return paginated_response(items, convert_case=False)


@app.delete("/agents/model-defaults/<agent_id>")
@tracer.capture_method
def clear_model_default(agent_id: str):
    """Clear the caller's saved default for one agent. Idempotent: 204 either way."""
    ctx = get_current_context()
    _factory.session_service(ctx.tenant_id).clear_model_default(
        tenant_id=ctx.tenant_id, user_id=ctx.user_id, agent_id=agent_id
    )
    return no_content_response()


def _session_view(session) -> dict:
    """``Session`` for a FabricSession, plus today's ``sessionId``.

    The session routes keep their response shape in this change so today's
    readers (the chat's sessionsClient reads ``sessionId``) do not move with it;
    ``id`` is the API's name for the same value.
    """
    status = session.status.value if hasattr(session.status, "value") else session.status
    return {
        "id": session.session_id,
        "sessionId": session.session_id,
        "agentId": session.agent_id,
        "title": session.title,
        "status": status,
        "messageCount": session.message_count,
        "selectedModelProfileId": session.selected_model_profile_id,
        "createdAt": session.created_at,
        "updatedAt": session.updated_at,
    }
