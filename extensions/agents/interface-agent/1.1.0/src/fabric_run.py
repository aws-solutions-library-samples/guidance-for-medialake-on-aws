"""The runtime's side of one Fabric run (C2).

``server.py`` hands each invocation here:

* ``SigV4Transport`` signs the C2 calls with the container role and names the
  caller ``agents-run-contract`` (the custom authorizer's IAM strategy takes the
  run's tenant from the run).
* ``MachineTokenSource`` gives IAM-inbound runs (task, child, external) their
  token from the agents runtime machine client: the secret is read into memory
  only, never logged, and each token is reused until 300 s before it expires.
* ``system_prompt`` builds the agent's instructions from the context's
  ``agentVersion`` (its instructions, then each skill's), replacing the
  revision-artifact load.
* ``AgUiRecorder`` sits between ag-ui-strands and the browser: it drops any
  event outside the C3 profile, swaps parts the browser cannot show for the
  fallback, and records the turn through the C2 client (events, assistant and
  tool messages as C3 parts, usage), closing with a terminal batch or the pause
  flush.
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

import caller_proof
from c2_client import C2Client
from c3_profile import ProfileViolation, check_event, ml_part_event, part, renderable
from generated_media import jobs_in, payloads_for, source_asset_ids, tool_kind
from run_redactor import RunRedactor

logger = logging.getLogger(__name__)

REGION = os.environ.get("AWS_REGION", "us-east-1")
API_ENDPOINT = os.environ.get("API_ENDPOINT", "").rstrip("/")
#: The service id the custom authorizer's IAM strategy authorizes the C2 calls as.
SOURCE_SERVICE = "agents-run-contract"
#: A machine token is replaced this long before it expires.
TOKEN_REFRESH_MARGIN_SECONDS = 300

#: RUN_FINISHED interrupt reason -> the C2 event that pauses the run.
_INTERRUPT_EVENT = {
    "approval": "ApprovalRequested",
    # ag-ui-strands >= 1.0 names a tool's approval pause "tool_call" (its approval hook,
    # ToolBehavior(interrupt_on_call=True)). Unmapped, it fell through to InputRequired:
    # no action was opened, and Approve failed with "action ... not found" (test deployment).
    "tool_call": "ApprovalRequested",
    "authorization": "AuthorizationRequired",
    "input": "InputRequired",
}


# ---------------------------------------------------------------- transport

#: One caller-proof source per REST API (service-caller-proof design).
_PROOFS: dict[str, caller_proof.CallerProofSource] = {}


def _caller_proof(base_url: str, region: str) -> str:
    """This container's current proof for the API at ``base_url`` ("" if not an API URL)."""
    api_id = caller_proof.rest_api_id_of(base_url)
    if not api_id:
        return ""
    # The proof is for the API's own region's STS, which the URL names.
    host = base_url.split("//", 1)[-1].split("/", 1)[0]
    region = (
        host.split(".execute-api.", 1)[1].split(".", 1)[0] if ".execute-api." in host else region
    )
    source = _PROOFS.get(api_id)
    if source is None:
        source = caller_proof.CallerProofSource(region=region, rest_api_id=api_id)
        _PROOFS[api_id] = source
    return source.proof()


def _proof_header(base_url: str, region: str) -> dict[str, str]:
    proof = _caller_proof(base_url, region)
    return {caller_proof.PROOF_HEADER: proof} if proof else {}


class SigV4Transport:
    """POST JSON to the agents API, signed for execute-api with the container role."""

    def __init__(
        self, base_url: str = API_ENDPOINT, *, region: str = REGION, timeout: float = 15.0
    ) -> None:
        self._base = base_url.rstrip("/")
        self._region = region
        self._timeout = timeout

    def post(
        self, path: str, body: dict[str, Any], headers: dict[str, str]
    ) -> tuple[int, dict[str, Any]]:
        import boto3
        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest

        if not self._base:
            raise RuntimeError("API_ENDPOINT is not set")
        from identity_proof import identity_proof_headers

        url = f"{self._base}{path}"
        data = json.dumps(body, separators=(",", ":"), default=str)
        creds = boto3.Session().get_credentials().get_frozen_credentials()
        signed = AWSRequest(
            method="POST",
            url=url,
            data=data,
            # The custom authorizer's IAM strategy verifies the identity proof (a
            # presigned sts:GetCallerIdentity) for the container role, which its tags
            # bind to this service id; the run is the tenant. A REQUEST authorizer
            # never sees the SigV4 signature itself, so without the proof the call
            # is refused once the deployment enforces signed identity.
            headers={
                "Content-Type": "application/json",
                **headers,
                "X-Source-Service": SOURCE_SERVICE,
                **identity_proof_headers(url, credentials=creds, region=self._region),
                # And the caller proof, which the authorizer pins to the run's
                # runtime role.
                **_proof_header(self._base, self._region),
            },
        )
        SigV4Auth(creds, "execute-api", self._region).add_auth(signed)
        request = urllib.request.Request(
            url, data=data.encode(), headers=dict(signed.headers), method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                return response.status, _json(response.read())
        except urllib.error.HTTPError as err:
            return err.code, _json(err.read())
        except TimeoutError:
            raise
        except urllib.error.URLError as err:
            if isinstance(getattr(err, "reason", None), TimeoutError):
                raise TimeoutError from err
            raise


def _json(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


# ---------------------------------------------------------------- machine token


class MachineTokenSource:
    """Client-credentials tokens for IAM-inbound runs (C2 context_request).

    Only IAM-inbound runtime containers hold the machine client's secret. It is
    read from Secrets Manager into memory on first use and never logged; every
    token is registered with the run's redactor by the caller.
    """

    def __init__(
        self,
        *,
        client_id: str | None = None,
        secret_arn: str | None = None,
        token_url: str | None = None,
        scope: str | None = None,
        fetch_secret: Callable[[str], str] | None = None,
        exchange: Callable[[str, str, str, str], dict[str, Any]] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._client_id = client_id or os.environ.get("AGENTS_RUNTIME_CLIENT_ID", "")
        self._secret_arn = secret_arn or os.environ.get("AGENTS_RUNTIME_CLIENT_SECRET_ARN", "")
        self._token_url = token_url or os.environ.get("AGENTS_TOKEN_URL", "")
        self._scope = (
            scope if scope is not None else os.environ.get("AGENTS_RUNTIME_TOKEN_SCOPE", "")
        )
        self._fetch_secret = fetch_secret or _secret_value
        self._exchange = exchange or _client_credentials
        self._clock = clock
        self._lock = threading.Lock()
        self._secret: str | None = None
        self._token: str | None = None
        self._expires_at = 0.0

    def token(self) -> str:
        with self._lock:
            if self._token and self._clock() < self._expires_at - TOKEN_REFRESH_MARGIN_SECONDS:
                return self._token
            if not (self._client_id and self._secret_arn and self._token_url):
                raise RuntimeError("the machine client is not configured for this runtime")
            if self._secret is None:
                self._secret = self._fetch_secret(self._secret_arn)
            answer = self._exchange(self._token_url, self._client_id, self._secret, self._scope)
            self._token = str(answer["access_token"])
            self._expires_at = self._clock() + float(answer.get("expires_in", 3600))
            return self._token


def _secret_value(secret_arn: str) -> str:
    import boto3

    return boto3.client("secretsmanager", region_name=REGION).get_secret_value(SecretId=secret_arn)[
        "SecretString"
    ]


def _client_credentials(token_url: str, client_id: str, secret: str, scope: str) -> dict[str, Any]:
    import base64
    import urllib.parse

    form = {"grant_type": "client_credentials", **({"scope": scope} if scope else {})}
    basic = base64.b64encode(f"{client_id}:{secret}".encode()).decode()
    request = urllib.request.Request(
        token_url,
        data=urllib.parse.urlencode(form).encode(),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Authorization": f"Basic {basic}",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read())


# ---------------------------------------------------------------- prompt


def system_prompt(
    context: dict[str, Any], *, fallback: str = "", extra: list[str] | None = None
) -> str:
    """The agent's instructions from the C2 context.

    Skills are not pasted in: the AgentSkills plugin lists each skill's name and
    description and loads its instructions on activation (amendment 2026-11-10).
    """
    version = context.get("agentVersion") or {}
    sections = [str(version.get("instructions") or "").strip() or fallback]
    sections.extend(s for s in (extra or []) if s)
    return "\n\n".join(s for s in sections if s)


def history_text(context: dict[str, Any]) -> str:
    """The last user message's text parts, for a run with no AG-UI input (task runs)."""
    messages = (context.get("history") or {}).get("messages") or []
    for message in reversed(messages):
        if message.get("role") == "user":
            return "\n\n".join(
                str((p.get("payload") or {}).get("text") or "")
                for p in message.get("parts") or []
                if p.get("type") == "text"
            ).strip()
    return ""


# ---------------------------------------------------------------- recorder


class AgUiRecorder:
    """Filter the AG-UI stream to the C3 profile and record the turn through C2."""

    def __init__(
        self,
        c2: C2Client,
        *,
        model_profile_id: str | None,
        trace_id: str = "",
        dropped: Callable[[str], None] | None = None,
        skills: list[dict[str, Any]] | None = None,
    ) -> None:
        self._c2 = c2
        self._model = model_profile_id
        self._trace = trace_id
        self._dropped = dropped or (lambda _event_type: None)
        # The run's skills by name, to report an activation (SkillActivated).
        self._skills = {str(s.get("name")): s for s in skills or [] if isinstance(s, dict)}
        self._parts: list[dict[str, Any]] = []
        self._text: dict[str, list[str]] = {}
        self._tool_args: dict[str, list[str]] = {}
        self._tool_names: dict[str, str] = {}
        # Each call's parsed arguments, for the generated-media parts its
        # result produces, and each job's sources from the call that started it.
        self._call_arguments: dict[str, Any] = {}
        self._job_sources: dict[str, list[str]] = {}
        self._outbox: list[dict[str, Any]] = []
        self._finished: dict[str, Any] | None = None
        self._error: dict[str, Any] | None = None
        self._next_part = 0
        # A child's open interrupt that get_delegation_result returned.
        self._relay: tuple[str, str, dict[str, Any]] | None = None

    def _part_id(self) -> str:
        self._next_part += 1
        return f"{self._c2.run_id}-p{self._next_part}"

    def start(self) -> None:
        self._c2.add_event("RunStarted", trace_id=self._trace)
        self._c2.flush()

    def observe(self, event: dict[str, Any]) -> dict[str, Any] | None:
        """The event to stream, or None when it is outside the C3 profile."""
        try:
            check_event(event)
        except ProfileViolation:
            self._dropped(str(event.get("type")))
            return None
        kind = event["type"]
        if kind == "TEXT_MESSAGE_CONTENT":
            self._text.setdefault(event.get("messageId", ""), []).append(
                str(event.get("delta") or "")
            )
        elif kind == "TEXT_MESSAGE_END":
            text = "".join(self._text.pop(event.get("messageId", ""), []))
            if text:
                self._parts.append(
                    part("text", {"text": text, "format": "markdown"}, part_id=self._part_id())
                )
        elif kind == "TOOL_CALL_START":
            call_id = event.get("toolCallId", "")
            self._tool_names[call_id] = str(event.get("toolCallName") or "")
            self._tool_args[call_id] = []
            self._c2.add_event(
                "ToolInvocationStarted",
                {"toolCallId": call_id, "toolName": self._tool_names[call_id]},
                trace_id=self._trace,
            )
        elif kind == "TOOL_CALL_ARGS":
            self._tool_args.setdefault(event.get("toolCallId", ""), []).append(
                str(event.get("delta") or "")
            )
        elif kind == "TOOL_CALL_END":
            call_id = event.get("toolCallId", "")
            raw = "".join(self._tool_args.pop(call_id, []))
            try:
                arguments = json.loads(raw) if raw else {}
            except ValueError:
                arguments = {"raw": raw}
            name = self._tool_names.get(call_id, "")
            self._call_arguments[call_id] = arguments
            self._skill_activated(name, arguments)
            self._parts.append(
                part(
                    "tool.call",
                    {
                        "toolCallId": call_id,
                        "toolId": name,
                        "gatewayToolName": name,
                        "arguments": arguments,
                    },
                    part_id=self._part_id(),
                )
            )
        elif kind == "TOOL_CALL_RESULT":
            self._close_assistant_message()
            call_id = event.get("toolCallId", "")
            result = part(
                "tool.result",
                {"toolCallId": call_id, "status": "ok", "content": str(event.get("content") or "")},
                part_id=self._part_id(),
            )
            self._c2.add_message("tool", [result])
            if self._tool_names.get(call_id, "").endswith("get_delegation_result"):
                self._note_relay(call_id, event.get("content"))
            self._c2.add_event(
                "ToolInvocationCompleted",
                {"toolCallId": call_id, "status": "ok"},
                trace_id=self._trace,
            )
            self._generated_media(call_id, event.get("content"))
        elif kind == "CUSTOM":
            shown = renderable(event.get("value") or {})
            self._parts.append(shown)
            event = {**event, "value": shown}
        elif kind == "RUN_FINISHED":
            self._finished = event
        elif kind == "RUN_ERROR":
            self._error = event
        return event

    def _skill_activated(self, tool_name: str, arguments: Any) -> None:
        """The model loaded a skill: report it once per call (skill_activated audit)."""
        if tool_name != "skills" or not isinstance(arguments, dict):
            return
        skill = self._skills.get(str(arguments.get("skill_name") or ""))
        if skill is None:
            return
        self._c2.add_event(
            "SkillActivated",
            {
                "skillId": str(skill.get("skillId") or ""),
                "name": str(skill.get("name") or ""),
                "version": str(skill.get("version") or ""),
            },
            trace_id=self._trace,
        )

    def drain(self) -> list[dict[str, Any]]:
        """Events the last observed event produced, to stream right after it."""
        extra, self._outbox = self._outbox, []
        return extra

    def _generated_media(self, call_id: str, content: Any) -> None:
        """One media.generated part per output of a job a generation tool returned."""
        arguments = self._call_arguments.pop(call_id, {})
        kind = tool_kind(self._tool_names.get(call_id, ""))
        if kind is None:
            return
        for job in jobs_in(content):
            job_id = str(job["jobId"])
            if kind == "generate":
                self._job_sources[job_id] = source_asset_ids(arguments)
            sources = self._job_sources.get(job_id, [])
            for payload in payloads_for(job, tool_call_id=call_id, sources=sources):
                envelope = part("media.generated", payload, part_id=self._part_id())
                self._parts.append(envelope)
                self._outbox.append(ml_part_event(envelope))

    def _close_assistant_message(self) -> None:
        if not self._parts:
            return
        self._c2.add_message("assistant", self._parts, model_profile_id=self._model)
        self._c2.add_event("MessageCompleted", {"parts": len(self._parts)}, trace_id=self._trace)
        self._parts = []

    def usage(
        self,
        provider_model_id: str,
        input_tokens: int,
        output_tokens: int,
        *,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
    ) -> None:
        if input_tokens or output_tokens:
            self._c2.add_usage(provider_model_id, input_tokens, output_tokens)
            event = {"inputTokens": int(input_tokens), "outputTokens": int(output_tokens)}
            # How much of the input the prompt cache served or stored, on the run's
            # event so the saving is visible; the priced usage above is unchanged.
            if cache_read_tokens or cache_write_tokens:
                event["cacheReadInputTokens"] = int(cache_read_tokens)
                event["cacheWriteInputTokens"] = int(cache_write_tokens)
            self._c2.add_event("UsageReported", event, trace_id=self._trace)

    def _note_relay(self, call_id: str, content: Any) -> None:
        """Keep the child's open interrupt, if the delegation result carries one."""
        try:
            body = json.loads(content) if isinstance(content, str) else (content or {})
        except ValueError:
            return
        data = body.get("data", body) if isinstance(body, dict) else {}
        interrupt = data.get("interrupt") if isinstance(data, dict) else None
        if isinstance(interrupt, dict) and interrupt.get("interruptId") and data.get("childRunId"):
            self._relay = (call_id, str(data["childRunId"]), interrupt)

    def _relay_pause(self) -> dict[str, Any]:
        """Pause on a copy of the child's interrupt, under our own id."""
        call_id, child_run_id, interrupt = self._relay  # type: ignore[misc]
        kind = str(interrupt.get("kind") or "approval")
        relay_id = f"{self._c2.run_id}-relay-{self._next_part + 1}"
        if kind == "approval":
            card = part(
                "media.approval",
                {
                    "interruptId": relay_id,
                    "actionId": interrupt.get("actionId") or interrupt["interruptId"],
                    "summary": interrupt.get("summary") or interrupt.get("message") or "",
                    "effectClass": interrupt.get("effectClass") or "unknown",
                    "resources": list(interrupt.get("resources") or []),
                    "url": interrupt.get("url") or "",
                    "expiresAt": interrupt.get("expiresAt") or "",
                },
                part_id=self._part_id(),
            )
        else:
            card = part(
                "media.input",
                {
                    "interruptId": relay_id,
                    "message": interrupt.get("message") or "",
                    "responseSchema": interrupt.get("responseSchema"),
                    "url": interrupt.get("url") or "",
                    "expiresAt": interrupt.get("expiresAt") or "",
                },
                part_id=self._part_id(),
            )
        self._parts.append(card)
        self._close_assistant_message()
        return self._c2.pause_flush(
            _INTERRUPT_EVENT.get(kind, "InputRequired"),
            {
                "message": str(interrupt.get("message") or ""),
                "toolCallId": call_id,
                "expiresAt": interrupt.get("expiresAt"),
            },
            interrupt_id=relay_id,
            relayed_from={"runId": child_run_id, "interruptId": str(interrupt["interruptId"])},
            trace_id=self._trace,
        )

    def finish(self, *, failed_reason: str | None = None) -> dict[str, Any] | None:
        """Record the end: the pause flush on an interrupt, else the terminal batch."""
        interrupt = _interrupt_of(self._finished)
        if interrupt is None and failed_reason is None and self._relay is not None:
            return self._relay_pause()
        self._close_assistant_message()
        if interrupt is not None and failed_reason is None:
            event_type = _INTERRUPT_EVENT.get(str(interrupt.get("reason") or ""), "InputRequired")
            interrupt_id = str(interrupt.get("id") or "")
            return self._c2.pause_flush(
                event_type,
                {
                    "message": str(interrupt.get("message") or ""),
                    "toolCallId": interrupt.get("toolCallId"),
                    "expiresAt": interrupt.get("expiresAt"),
                },
                interrupt_id=interrupt_id,
                action_id=interrupt_id if event_type == "ApprovalRequested" else None,
                trace_id=self._trace,
            )
        if failed_reason is not None or self._error is not None:
            reason = failed_reason or str((self._error or {}).get("code") or "runtime-error")
            return self._c2.flush(terminal={"status": "failed", "reason": reason})
        outcome = ((self._finished or {}).get("outcome") or {}).get("type")
        if outcome == "cancelled" or self._c2.cancelled:
            return self._c2.flush(terminal={"status": "cancelled", "reason": "cancelled"})
        return self._c2.flush(terminal={"status": "completed", "reason": None})


def _interrupt_of(finished: dict[str, Any] | None) -> dict[str, Any] | None:
    outcome = (finished or {}).get("outcome") or {}
    if outcome.get("type") != "interrupt":
        return None
    interrupts = outcome.get("interrupts") or (
        [outcome["interrupt"]] if outcome.get("interrupt") else []
    )
    return interrupts[0] if interrupts else None


_CURRENT_REDACTOR: contextvars.ContextVar[RunRedactor | None] = contextvars.ContextVar(
    "fabric_run_redactor", default=None
)


class _CurrentRunScrub(logging.Filter):
    """Scrub with whichever run is current; installed once per handler."""

    def filter(self, record: logging.LogRecord) -> bool:
        redactor = _CURRENT_REDACTOR.get()
        if redactor is not None:
            record.msg = redactor.scrub(record.getMessage())
            record.args = ()
        return True


_SCRUB = _CurrentRunScrub()


def install_log_scrubbing(*loggers: logging.Logger) -> None:
    """Attach the scrub filter to every handler of the given loggers (and root).

    Handler filters see records propagated from child loggers, which a logger's
    own filter does not. Installing is idempotent.
    """
    for log in (logging.getLogger(), *loggers):
        for handler in log.handlers:
            if _SCRUB not in handler.filters:
                handler.addFilter(_SCRUB)


def new_redactor(count: Callable[[str, dict[str, str]], None] | None = None) -> RunRedactor:
    """A run's redactor, made current for this turn's log lines."""
    redactor = RunRedactor(count=count)
    _CURRENT_REDACTOR.set(redactor)
    return redactor
