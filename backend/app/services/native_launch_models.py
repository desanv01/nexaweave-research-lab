"""Spawn-picklable parameters; CAMEL backends are constructed in owned child.

Transport is cooperative and MUST have finite timeout, disabled SDK retries,
and a non-streaming maximum-token policy. Hosted I/O is parent-only.
"""
import asyncio
from dataclasses import dataclass
import json
import logging
import re
import threading
import time
from urllib.parse import urlsplit
from .native_launch_client import validate_limits


_INTERVIEW_CLEANUP_SECONDS = 3
_INTERVIEW_OUTPUT_BYTES = 4096
_LOCAL_RESPONSE_BYTES = 2097152


class NativeModelBoundExceeded(RuntimeError):
    def __init__(self):
        super().__init__('native_model_bound_exceeded')


def _unexpected_model_error(error):
    """Record code symbols only. Never format an exception, traceback or frame."""
    if isinstance(error, (NativeModelBoundExceeded, asyncio.CancelledError, EOFError)):
        return
    trace = error.__traceback__
    while trace is not None and trace.tb_next is not None:
        trace = trace.tb_next
    function = trace.tb_frame.f_code.co_name if trace is not None else "unknown"
    kind = type(error).__name__
    if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,63}", function):
        function = "unknown"
    if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,63}", kind):
        kind = "unknown"
    logging.getLogger(__name__).warning("native_model_failure class=%s function=%s", kind, function)


class _ManagedNativeBackend:
    def __call__(self, *, timeout_seconds, max_tokens, max_retries, deadline, max_input_bytes,
                 platforms=('twitter',), channel=None):
        if not self.configured() or type(max_retries) is not int or max_retries != 0:
            raise NativeModelBoundExceeded()
        hosted = type(self) is ManagedHostedNativeBackend
        if hosted and channel is None:
            raise NativeModelBoundExceeded()
        from camel.models import BaseModelBackend
        from camel.utils.token_counting import BaseTokenCounter

        endpoint = None if hosted else f'http://127.0.0.1:{self.port}/v1'
        model_name = self.model

        class ByteTokenCounter(BaseTokenCounter):
            # Conservative local byte count with no tokenizer download.
            def count_tokens_from_messages(self, messages):
                return len(_local_json(messages))

            def encode(self, value):
                return list(value.encode('utf-8'))

            def decode(self, values):
                return bytes(values).decode('utf-8', errors='replace')

        class ManagedModel(BaseModelBackend):
            def __init__(self):
                super().__init__(model_type='gpt-4o-mini', model_config_dict={
                    'max_tokens': max_tokens, 'stream': False,
                })
                self._timeout, self._max_retries, self._url = timeout_seconds, max_retries, endpoint
                self._counter = ByteTokenCounter()

            @property
            def token_counter(self):
                return self._counter

            def _run(self, messages, response_format=None, tools=None):
                try:
                    asyncio.get_running_loop()
                except RuntimeError:
                    return asyncio.run(self._arun(messages, response_format, tools))
                raise NativeModelBoundExceeded()

            async def _arun(self, messages, response_format=None, tools=None):
                request = dict(model=model_name, messages=messages, max_tokens=max_tokens, stream=False)
                if response_format is not None:
                    request['response_format'] = response_format
                if tools is not None:
                    request['tools'] = tools
                raw = _local_json(request)
                remaining = min(timeout_seconds, deadline - time.monotonic())
                if len(raw) > max_input_bytes or remaining <= 0:
                    raise NativeModelBoundExceeded()
                if channel is not None:
                    return await channel.complete(raw, min(deadline, time.monotonic() + remaining))
                # Standalone adapters may exercise an in-memory HTTP transport.
                # Real loopback I/O requires admission in the owning parent.
                return await _completion(endpoint, model_name, raw, remaining)

        return {platform: ManagedModel() for platform in platforms}


@dataclass(frozen=True)
class ManagedLocalNativeBackend(_ManagedNativeBackend):
    """Keep the original fields and pickled configuration fingerprint."""

    port: int
    model: str

    def configured(self):
        return (type(self.port) is int and 1 <= self.port <= 65535
                and type(self.model) is str
                and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,127}', self.model) is not None)


@dataclass(frozen=True)
class ManagedHostedNativeBackend(_ManagedNativeBackend):
    """Explicit parent-only Flash route. No endpoint, key or lookup in the child."""

    model: str
    terms_sha256: str

    def configured(self):
        return (type(self.model) is str and self.model == 'deepseek-flash'
                and type(self.terms_sha256) is str
                and re.fullmatch(r'[0-9a-f]{64}', self.terms_sha256) is not None)


async def _completion(endpoint, model_name, raw, remaining, *, requests=None, return_wire=False):
    import httpx
    from .research_transport import _json

    deadline = time.monotonic() + remaining
    if requests is not None:
        from .native_metering import GenerationRequests
        if type(requests) is not GenerationRequests:
            raise NativeModelBoundExceeded()
        admission, raw = requests.begin(endpoint, model_name, raw, deadline)
    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise NativeModelBoundExceeded()
        async with asyncio.timeout(remaining):
            transport = httpx.AsyncHTTPTransport(retries=0, trust_env=False)
            async with httpx.AsyncClient(transport=transport, timeout=remaining,
                                         trust_env=False, follow_redirects=False) as client:
                if requests is None and type(transport) is not httpx.MockTransport:
                    raise NativeModelBoundExceeded()
                key = 'local' if requests is None else requests.credential(deadline)
                async with client.stream('POST', endpoint + '/chat/completions', content=raw, headers={
                    'Authorization': 'Bearer ' + key,
                    'Content-Type': 'application/json',
                    'Accept-Encoding': 'identity',
                }) as reply:
                    if (reply.status_code != 200
                            or reply.headers.get('content-encoding', 'identity') != 'identity'
                            or reply.headers.get('content-type', '').split(';', 1)[0] != 'application/json'):
                        raise NativeModelBoundExceeded()
                    body = bytearray()
                    async for chunk in reply.aiter_raw(chunk_size=16384):
                        if len(body) + len(chunk) > _LOCAL_RESPONSE_BYTES:
                            raise NativeModelBoundExceeded()
                        body.extend(chunk)
        # The managed native parent must not import any provider SDK. Meter
        # the same strict JSON that the child validates as a ChatCompletion.
        data = _json(body)
        if (type(data.get('model')) is not str or not data['model']
                or type(data.get('choices')) is not list
                or requests is not None and requests.hosted and (
                    type(data.get('id')) is not str or not 0 < len(data['id']) <= 512)):
            raise NativeModelBoundExceeded()
        if not return_wire:
            from openai.types.chat.chat_completion import ChatCompletion
            result = ChatCompletion.model_validate(data)
    except BaseException as error:
        if requests is not None:
            requests.failure(admission)
        if isinstance(error, Exception):
            _unexpected_model_error(error)
            raise NativeModelBoundExceeded() from None
        raise
    if requests is not None:
        requests.success(admission, data)
    if data['model'] != model_name or not data['choices']:
        raise NativeModelBoundExceeded()
    return bytes(body) if return_wire else result


class ManagedPreparationChat:
    """Synchronous BoundedChat transport. Each request owns and closes its socket."""

    def __init__(self, port, model, authorize, *, terms_sha256=None):
        from types import SimpleNamespace
        if not callable(authorize):
            raise NativeModelBoundExceeded()
        self.terms_sha256 = terms_sha256
        if terms_sha256 is not None:
            from .research_transport import FLASH_URL
            if port is not None or not ManagedHostedNativeBackend(model, terms_sha256).configured():
                raise NativeModelBoundExceeded()
            self._endpoint = FLASH_URL.removesuffix('/chat/completions')
        else:
            if not ManagedLocalNativeBackend(port, model).configured():
                raise NativeModelBoundExceeded()
            self._endpoint = f"http://127.0.0.1:{port}/v1"
        self.chat = SimpleNamespace(completions=self)
        self._model, self._allow = model, authorize
        self._closed = threading.Event()
        self._requests = None

    def bind_requests(self, requests):
        if (self._requests is not None or self._closed.is_set()
                or requests.endpoint != self._endpoint or requests.model != self._model
                or requests.terms_sha256 != self.terms_sha256):
            raise NativeModelBoundExceeded()
        self._requests = requests

    def create(self, *, model, messages, max_tokens, timeout, response_format=None, temperature=None):
        if (model != self._model or type(max_tokens) is not int or not 1 <= max_tokens <= 4096
                or type(timeout) not in (int, float) or not 0 < timeout <= 15
                or self._closed.is_set() or self._allow() is not True
                or self.terms_sha256 is not None and self._requests is None):
            raise NativeModelBoundExceeded()
        request = dict(model=model, messages=messages, max_tokens=max_tokens, stream=False)
        if response_format is not None:
            request["response_format"] = response_format
        if temperature is not None:
            request["temperature"] = temperature
        raw = _local_json(request)
        if len(raw) > 262144 + 4096:
            raise NativeModelBoundExceeded()
        options = {} if self._requests is None else {'requests': self._requests}
        result = asyncio.run(_completion(self._endpoint, model, raw, timeout, **options))
        used = getattr(result.usage, 'completion_tokens', None)
        if used is not None and (type(used) is not int or not 0 <= used <= max_tokens):
            raise NativeModelBoundExceeded()
        return result

    def close(self):
        self._closed.set()


def _local_json(value):
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise NativeModelBoundExceeded() from None


def validate_transport(backend, *, mode, timeout_seconds, max_tokens):
    """Inspect the returned CAMEL transport, not just factory arguments."""
    timeout=getattr(backend,'_timeout',None)
    retries=getattr(backend,'_max_retries',None)
    config=getattr(backend,'model_config_dict',None)
    if (type(timeout) not in (int,float) or not 0<timeout<=timeout_seconds
            or type(retries) is not int or retries!=0 or type(config) is not dict
            or type(config.get('max_tokens')) is not int or not 1<=config['max_tokens']<=max_tokens
            or config.get('stream',False) is not False):
        raise NativeModelBoundExceeded()
    endpoints=[getattr(backend,name,None) for name in ('_url','_base_url')]
    if mode in ('scripted', 'hosted'):
        if (any(value is not None for value in endpoints)
                or any(getattr(backend,name,None) is not None for name in ('_client','_async_client','_api_key'))):
            raise NativeModelBoundExceeded()
    elif mode=='local':
        if not any(value is not None for value in endpoints):
            raise NativeModelBoundExceeded()
        for endpoint in endpoints:
            if endpoint is None:continue
            try:
                if type(endpoint) is not str or len(endpoint)>2048 or not endpoint.isascii():raise ValueError
                url=urlsplit(endpoint)
                if (url.scheme not in {'http','https'} or url.hostname not in {'127.0.0.1','::1'}
                        or url.username is not None or url.password is not None or url.query or url.fragment
                        or url.port is not None and not 1<=url.port<=65535):raise ValueError
            except ValueError:
                raise NativeModelBoundExceeded() from None
    else:
        raise NativeModelBoundExceeded()


class SharedCallBoundary:
    def __init__(self, limits, *, clock=time.monotonic):
        self.limits = dict(validate_limits(limits))
        self.clock, self.deadline = clock, clock() + limits['max_run_seconds']
        self.lock, self.calls = threading.Lock(), 0

    def admit(self, messages, response_format, tools):
        try:
            size = len(json.dumps({'messages':messages,'response_format':response_format,'tools':tools},
                                 ensure_ascii=False,allow_nan=False,separators=(',',':')).encode('utf-8'))
        except (ValueError,TypeError,UnicodeError,RecursionError):
            raise NativeModelBoundExceeded() from None
        with self.lock:
            if self.clock() >= self.deadline or self.calls >= self.limits['max_calls'] or size > self.limits['max_input_bytes']:
                raise NativeModelBoundExceeded()
            self.calls += 1

    def accept(self, response, counter, *, hosted=False):
        # Streaming would escape the response/deadline boundary.
        try:
            if self.clock() >= self.deadline or not hasattr(response,'choices'):
                raise ValueError
            usage = getattr(response,'usage',None)
            count = getattr(usage,'completion_tokens',None)
            messages = []
            for choice in response.choices:
                message = choice.message
                messages.append(message.model_dump(exclude_none=True))
            if hosted:
                # The managed counter measures UTF-8 bytes including tool framing.
                # Require provider usage for tokens and bound message bytes separately.
                if (len(messages) != 1 or type(count) is not int or count <= 0
                        or response.choices[0].finish_reason not in ('stop', 'tool_calls')
                        or len(_local_json(messages)) > 4096 + 16 * self.limits['max_output_tokens']):
                    raise ValueError
            else:
                measured = counter.count_tokens_from_messages(messages)
                if type(measured) is not int or not 0 <= measured <= self.limits['max_output_tokens']:
                    raise ValueError
                if count is None:
                    count = measured
            if type(count) is not int or not 0 <= count <= self.limits['max_output_tokens']:
                raise ValueError
            # Bound tool arguments/content as well as reported usage.
            raw = response.model_dump_json().encode('utf-8')
            if len(raw) > 2097152:
                raise ValueError
            return response
        except (ValueError,TypeError,AttributeError,UnicodeError):
            raise NativeModelBoundExceeded() from None


class _AuditedScriptedInterview:
    """One private scripted reply through the run's shared admission."""

    def __init__(self, model, response, boundary, timeout):
        self.model = model
        self.response = response
        self.boundary = boundary
        self.timeout = timeout

    async def answer(self, actor, prompt, deadline):
        boundary = self.boundary
        # Leave time on both original deadlines for the owning session to close.
        end = min(deadline, boundary.deadline) - _INTERVIEW_CLEANUP_SECONDS
        response = self.response
        if response is None or end - boundary.clock() < self.timeout:
            raise NativeModelBoundExceeded()
        name = actor.user_info.name
        persona = actor.user_info.profile["other_info"]["user_profile"]
        if type(name) is not str or type(persona) is not str:
            raise NativeModelBoundExceeded()
        messages = [
            {"role": "system", "content": (
                f"Answer in plain text as Twitter actor {actor.social_agent_id}, {name}. "
                f"Persona: {persona}"
            )},
            {"role": "user", "content": prompt},
        ]
        boundary.admit(messages, None, None)
        self.response = None
        if end - boundary.clock() < self.timeout:
            raise NativeModelBoundExceeded()
        return response


def _validate_scripted_reply(reply, limits):
    # Bound UTF-8 bytes conservatively by the shared output ceiling.
    # A fixed reply needs no call to a backend or its token counter.
    limit = min(_INTERVIEW_OUTPUT_BYTES, limits["max_output_tokens"])
    try:
        if (type(reply) is not str or not 1 <= len(reply) <= limit
                or not reply.strip() or "\x00" in reply or len(reply.encode("utf-8")) > limit):
            raise ValueError
    except ValueError:
        raise NativeModelBoundExceeded() from None


def run_transient_twitter_interview(runner, model, actor, agent_id, prompt, deadline):
    capability = getattr(model, "_audited_interview", None)
    if (type(capability) is not _AuditedScriptedInterview or capability.model is not model
            or actor.social_agent_id != agent_id or actor.env.action.agent_id != agent_id
            or len(actor.model_backend.models) != 1 or actor.model_backend.models[0] is not model):
        raise NativeModelBoundExceeded()
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise NativeModelBoundExceeded()
    return runner.run(capability.answer(actor, prompt, deadline))


@dataclass(frozen=True)
class BoundedNativeModelFactory:
    platforms: tuple
    limits: dict
    backend_factory: object
    mode: str = 'scripted'
    transport_timeout_seconds: int = 15
    sdk_retries: int = 0
    cooperative_transport: bool = False

    def configured(self):
        try:
            validate_limits(self.limits)
            return (self.platforms in (('twitter',),('reddit',),('twitter','reddit'))
                and callable(self.backend_factory)
                and ((self.mode == 'scripted' and not isinstance(self.backend_factory, _ManagedNativeBackend))
                     or (self.mode == 'local' and type(self.backend_factory) is ManagedLocalNativeBackend
                         and self.backend_factory.configured())
                     or (self.mode == 'hosted' and type(self.backend_factory) is ManagedHostedNativeBackend
                         and self.backend_factory.configured()))
                and type(self.transport_timeout_seconds) is int and 1 <= self.transport_timeout_seconds <= 15
                and type(self.sdk_retries) is int and self.sdk_retries == 0 and self.cooperative_transport is True)
        except (ValueError,TypeError):
            return False

    def __call__(self, *, audited_scripted_interview=None, channel=None):
        if not self.configured():
            raise NativeModelBoundExceeded()
        if audited_scripted_interview is not None:
            if self.mode != 'scripted' or 'twitter' not in self.platforms:
                raise NativeModelBoundExceeded()
            _validate_scripted_reply(audited_scripted_interview, self.limits)
        from camel.models import BaseModelBackend
        from camel.utils.token_counting import BaseTokenCounter
        boundary = SharedCallBoundary(self.limits)
        transport = dict(timeout_seconds=min(self.transport_timeout_seconds, self.limits['max_run_seconds']),
                         max_tokens=self.limits['max_output_tokens'], max_retries=0)
        if self.mode in ('local', 'hosted'):
            transport.update(deadline=boundary.deadline, max_input_bytes=boundary.limits['max_input_bytes'],
                             platforms=self.platforms, channel=channel)
        models = self.backend_factory(**transport)
        if type(models) is not dict or set(models) != set(self.platforms):
            raise NativeModelBoundExceeded()

        class BoundedModel(BaseModelBackend):
            def __init__(self, backend):
                if not isinstance(backend,BaseModelBackend) or not isinstance(backend.token_counter,BaseTokenCounter):
                    raise NativeModelBoundExceeded()
                validate_transport(backend,mode=self_mode,timeout_seconds=transport_seconds,
                                   max_tokens=boundary.limits['max_output_tokens'])
                config = dict(backend.model_config_dict)
                if (type(config.get('max_tokens')) is not int or not 1<=config['max_tokens']<=boundary.limits['max_output_tokens']
                        or config.get('stream',False) is not False):
                    raise NativeModelBoundExceeded()
                config['max_tokens'] = boundary.limits['max_output_tokens']
                config['stream'] = False
                super().__init__(model_type=backend.model_type,model_config_dict=config)
                self.backend = backend

            @property
            def token_limit(self):
                # CAMEL uses this limit to build input memory. Its default
                # instead reads max_tokens, which caps the provider's reply.
                # The managed counter measures bytes. Full messages + tools
                # still pass the separate child and parent wire checks.
                if self_mode == 'hosted':
                    return boundary.limits['max_input_bytes']
                return super().token_limit

            @property
            def token_counter(self):
                return self.backend.token_counter

            def _run(self,messages,response_format=None,tools=None):
                boundary.admit(messages,response_format,tools)
                result = self.backend.run(messages, response_format=response_format, tools=tools)
                return boundary.accept(result, self.token_counter, hosted=self_mode == 'hosted')

            async def _arun(self,messages,response_format=None,tools=None):
                boundary.admit(messages,response_format,tools)
                result = await self.backend.arun(messages, response_format=response_format, tools=tools)
                return boundary.accept(result, self.token_counter, hosted=self_mode == 'hosted')

        self_mode=self.mode
        transport_seconds=min(self.transport_timeout_seconds,self.limits['max_run_seconds'])
        wrapped = {platform:BoundedModel(model) for platform,model in models.items()}
        if audited_scripted_interview is not None:
            twitter = wrapped['twitter']
            twitter._audited_interview = _AuditedScriptedInterview(
                twitter, audited_scripted_interview, boundary, transport_seconds,
            )
        return wrapped
