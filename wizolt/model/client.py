"""wizolt model client: provider request protocols, streaming, and retry policy."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import json
import re
import threading
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, TypeVar

from wizolt.agent.hooks import UiHooks
from wizolt.agent.prompts import COMPACTION_REQUEST_EVENT, MEMORY_REQUEST_EVENT

# Aliased because the module name `anthropic` shadows the third-party SDK package of the same
# name imported inside function bodies.
from wizolt.base import (
    HTTP_USER_AGENT,
    MODEL_REQUEST_RETRIES,
    PROVIDER_ORIGIN_KEY,
    SEARCH_SOURCES_KEY,
    SESSION_EVENT_KEY,
    Billing,
    Json,
    ModelError,
    ModelOutputTruncated,
    ModelRequestRetry,
    ModelResponseTimeout,
    ModelStreamIncomplete,
    ModelUsage,
    Text,
    ToolCall,
    ToolError,
    builtin_tool_label,
)
from wizolt.config import ProviderConfig
from wizolt.image import IMAGE_REFS_KEY, ImageInputs
from wizolt.model import resilience, responses
from wizolt.model.anthropic import AnthropicWire
from wizolt.model.chat import ChatWire
from wizolt.model.protocol import WireProtocol, cut_off_call
from wizolt.model.responses import ResponsesWire
from wizolt.providers.compat import (
    ResolvedProvider,
    builtin_tools_issue,
)
from wizolt.utils.headers import render_header
from wizolt.utils.json_repair import JsonRepair

if TYPE_CHECKING:
    # The provider SDKs cost ~0.8s to import and are not needed until the first request;
    # the runtime imports below keep them off the startup path (see MCPManager for the same pattern).
    from anthropic import AsyncAnthropic
    from openai import AsyncOpenAI

from wizolt.session import AgentState, QueuedInput, Session
from wizolt.tools import (
    Tool,
    tool_payload,
)

_ResultT = TypeVar("_ResultT")


def prompt_value(value: object) -> object:
    """Strip secrets and inline image bytes from a payload tree before measuring its size.

    Encrypted reasoning, signatures, and base64 image data would otherwise dominate the byte count
    they are meant to inflate, so they are dropped (or blanked for inline data) before the estimate.
    api-agnostic, so it lives here rather than in any wire.
    """

    if isinstance(value, list):
        return [prompt_value(item) for item in value]
    if not isinstance(value, dict):
        return value
    kind = value.get("type")
    clean: Json = {}
    for key, item in value.items():
        if key in ("encrypted_content", "signature"):
            continue
        if key == "data" and kind in ("reasoning.encrypted", "redacted_thinking"):
            continue
        if (key == "data" and kind == "base64") or (key in ("image_url", "url") and isinstance(item, str) and item.startswith("data:")):
            clean[key] = ""
        else:
            clean[key] = prompt_value(item)
    return clean


@dataclass(frozen=True)
class PreparedRequest:
    messages: list[Json]
    tools: list[Json]
    pending: list[QueuedInput]
    turn_messages: list[Json]
    # Exact semantic messages whose raw image occurrences entered this request since the last
    # accepted main-model request (opening attachment, claimed queued attachment, or a ViewImage
    # observation from the current tool loop). Eligibility for 400 learning requires at least one
    # of these; the fallback observes exactly these and nothing older.
    current_image_messages: tuple[Json, ...] = ()


class _RequestLease:
    """Keep callbacks inside the lifetime of the provider attempt that produced them.

    A stream callback can arrive after its request has already lost -- a total-response timeout
    fired, or the attempt was cancelled -- and publishing it then would attribute one request's
    text to whatever is on screen now. The lease is per attempt and is set in the attempt's own
    context, so an expired attempt's callbacks are rejected by identity rather than by a mutable
    flag that a later request would have to clear."""

    def __init__(self) -> None:
        self.active = True


# Tasks inherit context, including a parent's lease. call_client installs a fresh lease before
# invoking each wire, so a child/sibling attempt never reuses that inherited callback authority.
_active_lease: contextvars.ContextVar[_RequestLease | None] = contextvars.ContextVar("wizolt_model_request_lease", default=None)


# Some chat endpoints enable server-side tools outside the tools array.
PROVIDER_TOOL_FIELDS = ("tools", "functions", "enable_search", "web_search_options", "mcp_servers")


class ModelClient:
    """Send one request over the selected provider protocol and normalize the reply.

    Chat Completions, Responses, and Anthropic Messages all return the same (assistant message, tool
    calls, text) triple, so callers never learn which ran. History stays one normalized model;
    continuation data such as reasoning blocks round-trips through namespaced opaque fields, because
    providers verify that what they produced comes back unchanged — flattening it into text breaks
    the next request.

    Retries are invisible to the caller: bounded backoff on transport and 5xx failures, with progress
    published through session state for the status bar. A missing model or a refused modality is a
    decision rather than a glitch and surfaces at once. Streaming is the same call, not a second path.

    One request is one asyncio task: each provider attempt runs as a child task the client holds
    only while it is in flight, so cancelling the caller cancels the attempt, and the attempt's
    own `finally` closes the client it used on the loop that used it.
    """

    _JSON_FENCE_RE: ClassVar[re.Pattern] = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.IGNORECASE | re.DOTALL)

    def __init__(self, session: Session, *, allow_provider_tools: bool = True):
        self.session = session
        self.allow_provider_tools = allow_provider_tools
        # Guards only the active-attempt control metadata below, so a manual retry arriving from the
        # UI thread can claim the exact attempt now in flight without touching request state itself.
        self._attempt_lock = threading.Lock()
        self._attempt: asyncio.Task | None = None
        self._attempt_loop: asyncio.AbstractEventLoop | None = None
        # True once the UI has claimed the current attempt (recalling a follow-up the request
        # already took). A claimed attempt can no longer publish a result, even if the provider
        # answered in the race before cancellation ran.
        self._attempt_claimed = False
        # The presentation seam (see wizolt.agent.hooks). An agent shares its own instance with this
        # client, so on_stream, on_builtin_call and on_retry_wait are wired where the rest are.
        self.hooks = UiHooks()
        # The effective model the last compaction summary ran on; "" when the last compaction fell
        # back to deterministic trimming or never ran. Recorded on the HistorySegment by callers.
        self.last_compaction_model = ""
        self.sent_provider: ProviderConfig | None = None
        self.last_turn_route: tuple[str, str] | None = None
        # model.request bookkeeping: the last logical request's ID, the one a manual retry replaces,
        # and whether a response-replacing plugin currently owns what the user sees.
        self._last_request = ""
        self._retry_of = (0, "")  # (turn it was claimed in, request it replaces)
        self.preview_suppressed = False
        self._wires: dict[str, WireProtocol] = {
            "chat": ChatWire(self),
            "responses": ResponsesWire(self),
            "anthropic": AnthropicWire(self),
        }

    def resolved(self, provider: ProviderConfig) -> ResolvedProvider:
        return self.session.policy.resolve(provider)

    def apply_request(self, params: Json, provider: ProviderConfig, resolved: ResolvedProvider, *, wire: str) -> Json:
        """Run the resolved request recipe over a body this client assembled."""

        params = self.session.policy.apply_request(params, provider, resolved, wire=wire)
        if not self.allow_provider_tools:
            # Keep local schemas, tool_choice and parallel_tool_calls identical
            # on a fork. A standalone extraction has no tools to choose from.
            extra = params.get("extra_body")
            if isinstance(extra, dict):
                for key in PROVIDER_TOOL_FIELDS:
                    if extra.get(key) is not False:
                        extra.pop(key, None)
                if not params.get("tools"):
                    for key in ("tool_choice", "parallel_tool_calls", "function_call"):
                        extra.pop(key, None)
        return params

    def retry_active_request(self) -> bool:
        """Claim the exact provider attempt now in flight for a manual retry; report whether it took.

        Thread-safe by construction: the claim and the task/loop capture happen together under the
        attempt lock, and the cancellation itself is scheduled on the loop that owns the task. A
        `False` return means there was nothing to resend -- no attempt, or one already claimed --
        and nothing about the request or the session's retry counters has changed.

        This is not turn cancellation. The turn's own task is untouched; only this attempt ends,
        and `request` re-enters its loop with the same messages."""

        with self._attempt_lock:
            task, loop = self._attempt, self._attempt_loop
            if task is None or loop is None or task.done() or self._attempt_claimed:
                return False
            self._attempt_claimed = True
        # RuntimeError here means the owning loop is already gone, which the attempt's own
        # completion path handles; the claim still stands, so no result can be published.
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(task.cancel)
        return True

    async def close(self) -> None:
        """Release what this client still owns: the in-flight attempt, if there is one.

        Idempotent, and an ownership check rather than a best-effort close: the attempt's clients
        belong to the loop that created them, so a foreign loop closing them would leave httpx
        connections bound to a loop nobody will run again."""

        with self._attempt_lock:
            task, loop = self._attempt, self._attempt_loop
        if task is None or loop is None or task.done():
            return
        if loop is not asyncio.get_running_loop():
            raise RuntimeError("ModelClient.close() must run on the loop that owns the active request")
        task.cancel()
        with contextlib.suppress(BaseException):
            await task

    def provider_origin(self, provider: ProviderConfig | None = None) -> str:
        """Identity of the endpoint that issues — and alone can verify — a provider echo.

        Everything that decides who can verify the ciphertext belongs here. A hostname alone does
        not: two local gateways separated only by port, or two entries on one host holding keys for
        different organizations, would share an identity and defeat the check. The full base URL
        covers scheme, port, and path routing; the key and configured headers are fingerprinted so
        credentials never reach a snapshot. Changing either costs one turn of reasoning continuity.
        """
        provider = provider if provider is not None else self.session.config.provider
        issuer = json.dumps(
            {"key": provider.key, "headers": sorted((name.lower(), value) for name, value in provider.headers.items())},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        credential = hashlib.sha256(issuer.encode("utf-8")).hexdigest()[:12] if provider.key or provider.headers else "-"
        return f"{self.resolved(provider).base_url}/{provider.model.lower()}#{credential}"

    @staticmethod
    def replayable_echo(message: Json, origin: str) -> bool:
        """Whether this turn's provider echo may be replayed to the endpoint now in use.

        Sending another issuer's ciphertext back is a verification failure, not a silent drop, so a
        mismatch falls through to rebuilding the turn from its normalized text and tool calls — the
        same degradation a protocol switch already takes. Turns recorded before origins were stamped
        carry no identity and stay replayable: an unmarked session is almost always still on the
        provider that wrote it, and dropping thinking blocks mid tool loop would break it outright.
        """
        saved = message.get(PROVIDER_ORIGIN_KEY)
        return not isinstance(saved, str) or not saved or saved == origin

    @staticmethod
    def latest_user_position(messages: list[Json]) -> int:
        """Index of the message that ends the current turn for reasoning replay, or -1.

        Exposed rather than inlined because compaction places its appended instruction relative to
        this exact boundary: whether that instruction counts as the boundary decides whether the
        summary request strips the same reasoning the live request did, and a second expression of
        the rule is how that came apart twice.

        A message carrying COMPACTION_REQUEST_EVENT is excluded -- see Compactor.request, which
        marks its instruction only when the live projection's own boundary already falls inside
        the slice it is appending to."""
        return max(
            (
                index
                for index, message in enumerate(messages)
                if message.get("role") == "user"
                and not ImageInputs.is_tool_observation(message)
                and message.get(SESSION_EVENT_KEY) not in (COMPACTION_REQUEST_EVENT, MEMORY_REQUEST_EVENT, "memory_recall")
            ),
            default=-1,
        )

    def estimated_request_tokens(self, messages: list[Json], tools: list[Json] | None = None) -> int:
        """Estimate the actual protocol payload instead of wizolt's normalized history."""

        resolved = self.resolved(self.session.config.provider)
        # Measuring a payload must never fail on it: an entry this wire rejects is the request's
        # error to raise, not something that should break the status bar, /status, or resume.
        builtin = self.builtin_tools(resolved, strict=False)
        # Payload builders would otherwise expand every local image to base64 merely to throw the
        # bytes away below. Labels preserve the surrounding wire shape; image tiles are added once.
        projected = [{key: value for key, value in message.items() if key != IMAGE_REFS_KEY} for message in messages]
        payload = self.wire(self.session.config.provider).estimation_payload(projected, tools, builtin)
        chars = len(json.dumps(prompt_value(payload), ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        # A text-only route never projects raw image blocks, so its tiles must not count against
        # the budget either; labels and the asset-context line are already inside `chars`.
        images = self.session.images.estimated_tokens(messages) if not self.session.image_route.is_text_only() else 0
        return (chars + 3) // 4 + images

    async def call_client(
        self, client: AsyncOpenAI | AsyncAnthropic, request: Callable[[], Awaitable[_ResultT]], *, response_timeout: float | None = None
    ) -> _ResultT:
        """Run one provider call under the total-response deadline and close its client afterwards.

        The deadline bounds generation, not connection: a stream that keeps arriving forever is
        exactly what it is for, so it wraps the whole await rather than any single read. The client
        is closed in `finally` on this loop -- the one that opened it -- on every ending, including
        cancellation, so no connection outlives the attempt that owns it."""

        response_timeout = self.session.config.provider.response_timeout if response_timeout is None else response_timeout
        lease = _RequestLease()
        token = _active_lease.set(lease)
        try:
            try:
                async with asyncio.timeout(response_timeout or None):
                    return await request()
            except TimeoutError:
                raise ModelResponseTimeout(
                    f"Model response exceeded provider.response_timeout={response_timeout:g}s; set it to 0 to disable the total-generation limit"
                ) from None
            # ModelStreamIncomplete is raised by the Responses stream reassembler and must reach
            # the retry classifier as itself: flattening it here would lose the retry decision.
            except (ModelResponseTimeout, ModelStreamIncomplete):
                raise
            except Exception as error:
                raise ModelError(str(error)) from error
        finally:
            _active_lease.reset(token)
            lease.active = False
            with contextlib.suppress(Exception):
                await client.close()

    def _request_active(self) -> bool:
        lease = _active_lease.get()
        if lease is None:
            return True
        return lease.active

    def _raise_if_request_inactive(self) -> None:
        if not self._request_active():
            raise asyncio.CancelledError

    def _request_callback(self, callback: Callable[[], None]) -> None:
        lease = _active_lease.get()
        if lease is None:
            callback()
            return
        if lease.active:
            callback()

    async def request(self, messages: list[Json], tools: list[Json] | None = None, *, reason: str = "normal") -> tuple[Json, list[ToolCall], str]:
        """One agent-step request: the ``turn`` purpose of the logical ``model.request`` boundary.

        ``reason`` is ``normal``, ``image_fallback`` or ``tool_correction``. Transport retries run
        inside the boundary and reuse the transformed request; a manual retry starts a new
        logical request linked to the one it replaces through ``retry_of``.
        """
        self.sent_provider = None
        if missing := self.session.missing_config():
            raise ModelError("missing config: " + ", ".join(missing))
        tools = tools if tools is not None else Tool.resolved_schemas(self.session)
        config = self.session.config
        # A retry links only within the turn that claimed it: one whose turn ended before the
        # rebuilt request went out replaces nothing in a later turn.
        (claimed_in, retry_of), self._retry_of = self._retry_of, (0, "")
        retry_of = retry_of if claimed_in == self.session.state.round_count else ""
        self._last_request = ""  # Set only when interception sees this request; never a stale one.
        try:
            return await self.logical(
                "turn",
                messages,
                tools,
                provider=config.provider,
                entry=config.active_provider,
                send=lambda provider: self._transport_request(messages, tools, None if provider is config.provider else provider),
                reason=reason,
                retry_of=retry_of,
            )
        except ModelRequestRetry:
            self._retry_of = (self.session.state.round_count, self._last_request)  # The rebuilt request names it.
            raise

    async def logical(
        self,
        purpose: str,
        messages: list[Json],
        tools: list[Json] | None,
        *,
        provider: ProviderConfig,
        entry: str,
        send: Callable[[ProviderConfig], Awaitable[tuple[Json, list[ToolCall], str]]],
        reason: str = "normal",
        retry_of: str = "",
    ) -> tuple[Json, list[ToolCall], str]:
        """Route one model request through ``model.request`` interception exactly once."""
        from wizolt.model.interception import client_request

        def remember(identity: str) -> None:
            self._last_request = identity

        return await client_request(
            self, purpose, messages, tools, provider=provider, entry=entry, send=send, reason=reason, retry_of=retry_of, on_request=remember
        )

    @contextlib.contextmanager
    def suppressed_preview(self):
        """While a response-replacing plugin may rewrite the answer, show progress, not tokens."""
        previous, self.preview_suppressed = self.preview_suppressed, True
        try:
            yield
        finally:
            self.preview_suppressed = previous

    async def _transport_request(self, messages: list[Json], tools: list[Json] | None, provider: ProviderConfig | None) -> tuple[Json, list[ToolCall], str]:
        """The provider attempts behind one logical request, with bounded transport retries."""
        route = provider if provider is not None else self.session.config.provider
        self.last_turn_route = (route.model, self.resolved(route).api)
        state = self.session.state
        state.model_retry_reason = ""
        try:
            attempt = 0
            while True:
                state.current_model_attempt = attempt + 1
                state.current_model_call_started_at = time.monotonic()
                state.stream_started_at = state.stream_chars = 0
                # UI state, never a control signal: a new attempt is under way, so the previous
                # manual retry has landed and the next one may be offered. What a cancelled attempt
                # meant is decided by the attempt's own claim, not by this flag.
                state.manual_model_retry_requested = False
                try:
                    result = await self._attempt_request(messages, tools, provider)
                    self.sent_provider = route
                    return result
                except ModelError as error:
                    retryable = resilience.retryable_error(error)
                    if attempt >= MODEL_REQUEST_RETRIES or not retryable:
                        if attempt:
                            raise ModelError(f"{error} (after {attempt + 1} attempts)") from error
                        raise
                    state.current_model_attempt = attempt + 2
                    state.model_retry_reason = resilience.retry_reason(error)
                    state.model_retry_count += 1
                    await self._wait_before_retry(resilience.retry_delay(error, attempt), state)
                finally:
                    state.current_model_call_started_at = 0.0
                    # Cleared, not kept: a rate with no stream behind it would freeze on the divider
                    # for the length of the tool call that follows.
                    state.stream_started_at = 0.0
                attempt += 1
        finally:
            state.current_model_attempt = 0
            state.model_retry_reason = ""

    async def _attempt_request(
        self, messages: list[Json], tools: list[Json] | None, provider: ProviderConfig | None = None
    ) -> tuple[Json, list[ToolCall], str]:
        """Run one provider attempt as a child task this client can name from another thread.

        The child exists so a manual retry has something exact to claim: a request the user asked to
        send again must not be able to publish, and the turn's own cancellation must not be readable
        as a retry. So the two dispositions are separated by construction -- the parent's cancellation
        is checked before the child's outcome is interpreted and again before a result is published,
        and only a claim made under the attempt lock turns a cancelled child into a retry."""

        loop = asyncio.get_running_loop()
        task = loop.create_task(self.api_request(messages, tools) if provider is None else self.api_request(messages, tools, provider=provider))
        with self._attempt_lock:
            self._attempt = task
            self._attempt_loop = loop
            self._attempt_claimed = False
        parent_cancelled: asyncio.CancelledError | None = None
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError as error:
            # The turn was cancelled while this attempt was in flight. The child does not get to
            # outlive it: cancel it and wait for the provider client to be closed before unwinding.
            parent_cancelled = error
            task.cancel()
            with contextlib.suppress(BaseException):
                await task
        finally:
            with self._attempt_lock:
                claimed = self._attempt_claimed
                self._attempt = None
                self._attempt_loop = None
                self._attempt_claimed = False
        if parent_cancelled is not None:
            raise parent_cancelled
        self._raise_if_parent_cancelled()
        if claimed:
            # Including the narrow race where the provider answered before the cancellation ran:
            # the user asked for this attempt to be resent, so its result is discarded.
            raise ModelRequestRetry()
        if task.cancelled():
            # The child was cancelled without a claim, which can only mean the cancellation came
            # from outside this attempt; carry it as one rather than inventing a disposition.
            raise asyncio.CancelledError
        if error := task.exception():
            raise error
        self._raise_if_parent_cancelled()
        return task.result()

    @staticmethod
    def _raise_if_parent_cancelled() -> None:
        """Turn a cancellation already requested on this task into one, before publishing anything.

        `asyncio.wait` returns normally when the child finishes even if the parent was cancelled in
        the same iteration; the CancelledError would only be delivered at the next await, which may
        be after a provider result has been handed to the caller."""

        current = asyncio.current_task()
        if current is not None and current.cancelling():
            raise asyncio.CancelledError

    async def _wait_before_retry(self, delay: float, state: AgentState) -> None:
        """Wait out the backoff, publishing it as facts: model_retry_until (monotonic deadline, the
        renderer formats it) and the on_retry_wait phase hook. The retry decision is unchanged (see
        retryable_error); only the pacing is here. The sleep is an ordinary cancellable await, so a
        turn cancelled during a backoff ends here rather than after the deadline."""
        on_retry_wait = self.hooks.on_retry_wait
        if on_retry_wait is not None:
            on_retry_wait(True)
        try:
            state.model_retry_until = time.monotonic() + delay
            await asyncio.sleep(max(0.0, delay))
        finally:
            state.model_retry_until = 0.0
            if on_retry_wait is not None:
                on_retry_wait(False)

    def output_cap_label(self, provider: ProviderConfig, *, fallback: str) -> str:
        """Name the cap the request actually carried, and where it came from.

        An unconfigured cap is not always absent: a host whose unspecified default would cut an
        ordinary turn short has one documented in the catalog, and naming `provider.max_tokens` for
        it would point at a setting the user never wrote."""

        if provider.max_tokens > 0:
            return f"provider.max_tokens={provider.max_tokens}"
        catalog_cap = self.resolved(provider).output_max_tokens
        return f"the documented output limit for this endpoint ({catalog_cap})" if catalog_cap > 0 else fallback

    def truncated_output_error(self, usage: Any) -> ModelOutputTruncated:
        """Report a generation the provider cut off at the output cap before it produced anything.

        Reasoning counts against that cap on the Responses and Anthropic wires, so a high effort can
        consume the whole budget and return neither text nor a tool call. The turn then fails with
        nothing to show, which is indistinguishable from an empty answer unless the cap is named.
        A truncation that still carried text is left alone: the partial answer is visible, and the
        cut is its own evidence."""
        provider = self.session.config.provider
        cap = self.output_cap_label(provider, fallback="the provider's own default output limit")
        completion = ModelUsage.field(usage, "completion_tokens", "output_tokens")
        reasoning = ModelUsage.field(usage, "completion_tokens_details.reasoning_tokens", "output_tokens_details.reasoning_tokens")
        spent = f" after {completion} output tokens" if completion else ""
        spent += f" ({reasoning} of them reasoning)" if reasoning else ""
        return ModelOutputTruncated(f"Model output was truncated at {cap}{spent}. Raise provider.max_tokens, or lower provider.reasoning.")

    def empty_length_error(self, usage: Any) -> ModelError:
        """`finish_reason=length` with nothing generated on the Chat wire is ambiguous: the output may
        have hit the cap, or the input may have exceeded the model's context window (some
        OpenAI-compatible providers report the latter as `length` too). Only the cap case is verifiable
        from usage; anything else names both settings instead of pushing max_tokens blindly."""
        provider = self.session.config.provider
        completion = ModelUsage.field(usage, "completion_tokens", "output_tokens")
        sent_cap = self.resolved(provider).output_max_tokens
        if sent_cap > 0 and completion >= sent_cap:
            return self.truncated_output_error(usage)
        cap = self.output_cap_label(provider, fallback="the provider's default output cap")
        spent = f" after {completion} output tokens" if completion else ""
        return ModelError(
            f"Generation stopped empty with `finish_reason=length`{spent}: either the output hit {cap} or "
            f"the input exceeded the model's context window. Check provider.max_tokens and runtime.max_context_tokens."
        )

    def _record_usage(self, usage: Any, billing: Billing = Billing.MAIN, *, provider: ProviderConfig | None = None) -> None:
        """Add a completed request to session usage, keeping the budget it was prepared against so the
        status fill uses the request-time denominator instead of today's configuration.

        `billing` routes a secondary-request cost onto its own counter and its own last-request
        snapshot. A summary request goes to its own counter and account: it can be billed at a
        different price, and its prefix reuse is worth reading on its own -- it rides the cached
        prefix deliberately, and blending the two would hide whether that worked. A vision
        observation joins the main totals but must not overwrite the main counter's last-request
        ctx/cache snapshot the status bar reads."""
        if billing == Billing.MEMORY:
            if self.session.memory is not None:
                self.session.memory.usage.add(usage, self.session.request_token_budget())
            return
        counter = self.session.compaction_usage if billing == Billing.COMPACTION else self.session.usage
        counter.add(usage, self.session.request_token_budget(), touch_last=billing != Billing.VISION)
        # Only a main request pairs with the turn estimate the status anchor holds; a summary or
        # vision request measured a different payload and would teach the factor the wrong ratio.
        # A rerouted request (a `model.request` interceptor changed the provider) was estimated and
        # keyed for the configured route, so its report counts another model's tokenizer: skip it.
        if billing == Billing.MAIN:
            config = self.session.config.provider
            sent = provider if provider is not None else config
            if (sent.api, sent.model) == (config.api, config.model):
                self.session.calibrate_context_estimate(counter.last_prompt_tokens)

    def wire(self, provider: ProviderConfig) -> WireProtocol:
        """The adapter for a provider's wire api, selected once per request.

        A direct lookup rather than a chat fallback: `resolve()` only ever yields one of the three
        wire names -- `provider.api` is checked against PROVIDER_API_CHOICES wherever it is set
        (config load, /api, the [worker] and [compaction] overrides) and `auto` resolves through
        the catalog to one of them. An unknown key here would be a bug worth raising, not a
        request quietly sent on the wrong wire."""
        return self._wires[self.resolved(provider).api]

    async def api_request(
        self,
        messages: list[Json],
        tools: list[Json] | None,
        *,
        allow_stream: bool = True,
        response_timeout: float | None = None,
        provider: ProviderConfig | None = None,
        json_object: bool = False,
        billing: Billing = Billing.MAIN,
    ) -> tuple[Json, list[ToolCall], str]:
        provider = provider if provider is not None else self.session.config.provider
        return await self.wire(provider).request(
            messages,
            tools,
            provider=provider,
            allow_stream=allow_stream,
            response_timeout=response_timeout,
            json_object=json_object,
            billing=billing,
        )

    def _emit_stream(self, kind: str, delta: str) -> None:
        # Counted here rather than at each protocol's stream reader: this is the one funnel every
        # API shape passes through, and reasoning deltas are part of what the wait is made of.
        state = self.session.state
        if not state.stream_started_at:
            state.stream_started_at = time.monotonic()
        state.stream_chars += len(delta)
        # A response-replacing plugin may rewrite this answer: progress counts, tokens stay hidden.
        if self.hooks.on_stream is not None and not self.preview_suppressed:
            self._request_callback(lambda: self.hooks.on_stream(kind, delta) if self.hooks.on_stream is not None else None)

    @classmethod
    def parse_json_object(cls, text: str) -> Json:
        text = cls.strip_json_fence(Text.clean(text).strip())
        if not text:
            raise ModelError("compactor returned empty output")
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            # The lenient reader (json_repair in miniature, wizolt/utils/json_repair.py) takes
            # over here: the compaction summary plainly meant to be an object, so one is read out
            # of it before the compactor is asked to try again.
            data = JsonRepair.first_object(text)
        if isinstance(data, dict):
            return data
        raise ModelError("compactor returned invalid JSON: " + Tool.compact(text, 200))

    @staticmethod
    def strip_json_fence(text: str) -> str:
        match = ModelClient._JSON_FENCE_RE.match(text)
        return (match.group(1) if match else text).strip()

    @staticmethod
    def request_headers(provider: ProviderConfig, catalog_headers: Mapping[str, str], session_id: str) -> dict[str, str]:
        """Default headers for one entry: wizolt's own, the catalog's, then the entry's `headers`.

        Both wires share this so a header configured for an entry follows it across a `/provider`
        switch and into the worker and compaction entries, which are copies of it. Templates expand
        per session: a subagent sends its own `{session_id}`, keeping its cached prefix apart."""
        variables = {"session_id": session_id}
        headers = {"User-Agent": HTTP_USER_AGENT}
        for name, value in [*catalog_headers.items(), *provider.headers.items()]:
            # httpx treats header names case-insensitively, but the OpenAI SDK starts with its own
            # exact-cased User-Agent. Keep that spelling so a configured override replaces it
            # instead of coexisting with it under a differently cased key.
            headers["User-Agent" if name.lower() == "user-agent" else name.lower()] = render_header(value, variables)
        return headers

    def client(self, provider: ProviderConfig | None = None) -> AsyncOpenAI:
        provider = provider if provider is not None else self.session.config.provider
        if missing := self.session.missing_config():
            raise ModelError("missing config: " + ", ".join(missing))
        # lazy import: keeps the ~0.8s provider SDK import off the startup path (see the TYPE_CHECKING block above)
        from openai import AsyncOpenAI

        resolved = self.resolved(provider)
        return AsyncOpenAI(
            api_key=provider.key,
            base_url=resolved.base_url,
            timeout=provider.timeout,
            max_retries=0,
            default_headers=self.request_headers(provider, resolved.headers, self.session.uid),
        )

    def anthropic_client(self, provider: ProviderConfig | None = None) -> AsyncAnthropic:
        provider = provider if provider is not None else self.session.config.provider
        if missing := self.session.missing_config():
            raise ModelError("missing config: " + ", ".join(missing))
        resolved = self.resolved(provider)
        url = resolved.base_url.rstrip("/")
        # lazy import: keeps the ~0.8s provider SDK import off the startup path (see the TYPE_CHECKING block above)
        from anthropic import AsyncAnthropic

        return AsyncAnthropic(
            api_key=provider.key,
            base_url=url.removesuffix("/v1"),
            timeout=provider.timeout,
            max_retries=0,
            default_headers=self.request_headers(provider, resolved.headers, self.session.uid),
        )

    def report_builtin_call(self, name: str, detail: object) -> None:
        if self.hooks.on_builtin_call is not None:
            label = builtin_tool_label(name)
            text = str(detail or "").strip()
            self._request_callback(lambda: self.hooks.on_builtin_call(label, text) if self.hooks.on_builtin_call is not None else None)

    @staticmethod
    def collect_sources(*groups: Any) -> list[Json]:
        """Flatten provider-side search sources into `{"url", "title"}` records, first mention wins.

        Every host reports the same two facts under a different name, so the shapes are normalized
        here rather than at each call site. A record without a URL is dropped: it cannot be shown
        as a source, and a title alone would suggest attribution that isn't there."""
        sources: dict[str, Json] = {}
        for group in groups:
            for raw in group or []:
                item = raw if isinstance(raw, dict) else responses.dump_message_item(raw)
                if not isinstance(item, dict):
                    continue
                # Some Responses/Chat source records nest the common fields under `url_citation`.
                nested = item.get("url_citation")
                if isinstance(nested, dict):
                    item = nested
                url = str(item.get("url") or "")
                if url and url not in sources:
                    sources[url] = {"url": url, "title": str(item.get("title") or "")}
        return list(sources.values())

    def has_provider_tools(self, route: ProviderConfig) -> bool:
        """Count only active builtins and request extensions that can run remotely."""
        if any(key in route.extra_body and route.extra_body[key] is not False for key in PROVIDER_TOOL_FIELDS):
            return True
        return bool(self.builtin_tools(self.resolved(route), strict=False))

    def builtin_tools(self, resolved: ResolvedProvider | None = None, *, strict: bool = True) -> list[Json]:
        """Provider-side tool entries, copied so a request cannot mutate the loaded config.

        These reach every protocol's `tools` array unchanged. Each host expresses its builtin
        tools in the shape of the active protocol, so one pass-through serves all of them.

        Documented providers restrict which wire may carry each provider-native entry. Entries
        outside that wire stay configured but inactive, so switching models never requires
        destructive config edits. A malformed or unsupported entry on the active wire still fails
        locally. Unknown hosts keep the generic pass-through.

        ``strict=False`` reports the same entries without raising, for read-only accounting such as
        token estimation: refusing an unsupported entry belongs to the request that would send it,
        not to the status bar, `/status`, or the resume that merely measures the payload.
        """

        if not self.allow_provider_tools:
            return []
        provider = self.session.config.provider
        entries = provider.builtin_tools
        if not entries:
            return []
        resolved = resolved or self.resolved(provider)
        issue = builtin_tools_issue(resolved, entries)
        if issue is not None:
            if issue.reason == "wire":
                return []
            if not strict:
                return [dict(entry) for entry in entries]
            raise ModelError(
                f"provider.builtin_tools {', '.join(issue.configured)} are not supported on the {resolved.api} wire "
                f"for {provider.model or '(no model)'} ({resolved.host or 'this provider'}) yet; "
                f"supported provider tools: {', '.join(issue.supported_entries) or '(none)'}"
            )
        return [dict(entry) for entry in entries]

    def prompt_cache_key(self, provider: ProviderConfig, tools: list[Json] | None) -> str:
        """The routing hint for prefix caching, or "" when the entry does not define one.

        It steers which machine serves a request so that requests sharing a prefix land together;
        it does not pin routing and never substitutes for a byte-identical prefix. Everything that
        changes the rendered prefix therefore belongs in the key -- notably the tool set below.
        See design/DESIGN.md "Cache epochs and breakpoints"."""
        configured = provider.prompt_cache_key
        if configured == "off":
            return ""
        if configured != "auto":
            return configured
        resolved = self.resolved(provider)
        if not resolved.prompt_cache_key:
            return ""
        tool_names: list[str] = []
        for schema in tools or []:
            raw_function = schema.get("function")
            function = raw_function if isinstance(raw_function, dict) else {}
            tool_names.append(str(function.get("name") or schema.get("name") or "(unknown)"))
        # Builtin tools are part of the cached prefix too: enabling search changes the tool block
        # the host renders ahead of the system prompt, so it must change the cache key with it.
        tool_names.extend(str(entry.get("type") or "(unknown)") for entry in self.builtin_tools(resolved))
        payload = {
            "api": resolved.api,
            "cwd": self.session.cwd,
            "host": resolved.host,
            "model": provider.model,
            "tools": ",".join(sorted(tool_names)) or "(none)",
        }
        digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        return "wizolt-" + digest[:24]

    def apply_provider_params(self, params: Json, provider: ProviderConfig, resolved: ResolvedProvider | None = None) -> None:
        resolved = resolved or self.resolved(provider)
        # Provider-declared extra body first, so the recipe engine's path merge keeps the user's
        # configured fields authoritative on key conflicts outside the managed path.
        if provider.extra_body:
            params["extra_body"] = {**provider.extra_body, **(params.get("extra_body") or {})}
        # Some native APIs fix or reject temperature for all or part of their thinking modes.
        if provider.temperature is not None and not resolved.suppress_temperature:
            params["temperature"] = provider.temperature
        self.apply_request(params, provider, resolved, wire=resolved.api)

    def assistant_message(self, message: Any) -> Json:
        content = self.message_field(message, "content")
        if not content and (refusal := self.message_field(message, "refusal")):
            # A Chat refusal is the answer, not an absence of one: without this the durable
            # assistant message would carry no text while the turn's answer (the wire's content
            # fallback) shows the refusal, and the transcript would drop what was actually said.
            content = str(refusal)
        data: Json = {"role": "assistant", "content": content}
        # `encrypted_content` is the sealed form of the same reasoning, and the half the model
        # actually reads back: a host that returns both treats the plaintext as a summary and
        # ignores it once the sealed block is present. It is replayed verbatim or not at all.
        for key in ("reasoning_content", "reasoning", "encrypted_content"):
            value = self.message_field(message, key)
            if value:
                data[key] = Text.value(value)
        raw_details = self.message_field(message, "reasoning_details") or []
        details = [item for item in (responses.dump_message_item(raw) for raw in raw_details) if item]
        if details:
            data["reasoning_details"] = details
        # Chat citations hang annotations off the message. Sources reported elsewhere in the
        # response stay where the provider put them.
        if sources := self.collect_sources(self.message_field(message, "annotations")):
            data[SEARCH_SOURCES_KEY] = sources
        tool_calls: list[Json] = []
        for call in self.message_field(message, "tool_calls") or []:
            function = self.message_field(call, "function")
            tool_calls.append(
                {
                    "id": str(self.message_field(call, "id") or ""),
                    "type": "function",
                    "function": {
                        "name": str(self.message_field(function, "name") or ""),
                        "arguments": str(self.message_field(function, "arguments") or "{}"),
                    },
                }
            )
        if tool_calls:
            data["tool_calls"] = tool_calls
        return data

    @staticmethod
    def message_field(message: Any, key: str) -> Any:
        if isinstance(message, dict):
            return message.get(key)
        value = getattr(message, key, None)
        if value is not None:
            return value
        extra = getattr(message, "model_extra", None)
        if isinstance(extra, dict) and key in extra:
            return extra[key]
        if hasattr(message, "model_dump"):
            dumped = message.model_dump(mode="json")
            if isinstance(dumped, dict):
                return dumped.get(key)
        return None

    def tool_calls(self, message: Any) -> list[ToolCall]:
        calls = []
        for raw in self.message_field(message, "tool_calls") or []:
            function = self.message_field(raw, "function")
            call_id = str(self.message_field(raw, "id") or "")
            name = str(self.message_field(function, "name") or "")
            arguments = str(self.message_field(function, "arguments") or "{}")
            try:
                # strict=False so literal newlines in argument strings (e.g. a multi-line
                # git commit message) parse instead of dropping the call's args.
                payload = json.loads(arguments, strict=False)
            except json.JSONDecodeError:
                calls.append(cut_off_call(call_id, name))
                continue
            calls.append(self.tool_call(call_id, name, payload))
        return calls

    @classmethod
    def tool_call(cls, call_id: str, name: str, payload: object) -> ToolCall:
        # payload_args may reject malformed arguments (e.g. Bash with an empty command). Capture that
        # error on the call so it is replayed as a tool result during execution, letting the model
        # self-correct, rather than escaping to abort the entire agent turn.
        try:
            return ToolCall(id=call_id, name=name, args=tool_payload(name, payload), payload=payload if isinstance(payload, dict) else None)
        except ToolError as error:
            return ToolCall(id=call_id, name=name, args=[], error=str(error))
