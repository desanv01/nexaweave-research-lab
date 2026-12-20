"""Per-launch ownership and shutdown for the installed research listener."""
import asyncio
from contextlib import asynccontextmanager
from threading import Lock
import time
from weakref import WeakSet


class ManagedRecovery:
    """Fence all admissions once, then finish under the same monotonic deadline."""

    def __init__(self, *, clock=time.monotonic):
        self._clock = clock
        self._lock = Lock()
        self._deadline = None
        self._fence_failed = False
        self._owners = WeakSet()
        self._calls = set()

    def begin(self):
        with self._lock:
            if self._deadline is not None:
                return
            # HTTP and late calls, two 20s worker grace periods, native
            # drain and worker exit, preparation grace, and verification.
            self._deadline = self._clock() + 150
            owners = tuple(self._owners)
        for owner in owners:
            try:
                owner.fence_start()
            except Exception:
                # Still stop the listener and let the registry account for
                # every owner, including the one that failed its first fence.
                self._fence_failed = True

    def remaining(self):
        with self._lock:
            return max(0, self._deadline - self._clock())

    def admitting(self):
        with self._lock:
            return self._deadline is None

    def guard(self, allowed):
        def check():
            return self.admitting() and allowed() is True and self.admitting()
        return check

    def supervisor_factory(self, create):
        def make(request):
            if not self.admitting():
                raise RuntimeError("managed admission closed")
            owner = create(request)
            # The factory may have been blocked during begin(). Return the
            # fenced owner to Temporal so its retained registry can close it.
            with self._lock:
                closed = self._deadline is not None
                if not closed:
                    self._owners.add(owner)
            if closed:
                owner.fence_start()
            return owner
        return make

    def listener(self, app):
        def admit(environ, start_response):
            if not self.admitting():
                start_response("503 Service Unavailable", [
                    ("Content-Type", "application/json"), ("Cache-Control", "no-store"),
                ])
                return [b'{"success":false,"error":{"code":"busy"}}']
            return app(environ, start_response)
        return admit

    def track(self, future):
        # A caller timeout does not cancel a submitted workflow. Keep the
        # original future until it finishes, without retaining private DTOs.
        with self._lock:
            self._calls.add(future)
        future.add_done_callback(self._finished)

    def _finished(self, future):
        with self._lock:
            self._calls.discard(future)

    async def late_replies(self):
        # HTTP handlers have joined. No further listener calls can be added.
        with self._lock:
            calls = tuple(self._calls)
        if calls:
            done, pending = await asyncio.wait(
                [asyncio.wrap_future(call) for call in calls], timeout=min(12, self.remaining()))
            for task in done:
                if not task.cancelled():
                    task.exception()  # Original operation owns its durable outcome.
            if pending:
                raise RuntimeError("managed scheduler cleanup pending")

    async def drain_native(self, worker):
        self.begin()
        result = await worker.drain_retained(wait_seconds=min(30, self.remaining()))
        if (self._fence_failed or result.admission_closed is not True or result.complete is not True
                or type(result.retained_count) is not int or type(result.closed_count) is not int
                or result.retained_count < 0 or result.closed_count != result.retained_count
                or result.pending_run_ids != () or self.remaining() <= 0):
            raise RuntimeError("managed native owner drain incomplete")

    @asynccontextmanager
    async def workers(self, stack):
        """Keep the serving failure as primary even when an exit callback fails."""
        primary = None
        try:
            async with asyncio.timeout(None) as timeout:
                async with stack:
                    try:
                        yield stack
                    except BaseException as error:
                        primary = error
                        raise
                    finally:
                        self.begin()
                        timeout.reschedule(asyncio.get_running_loop().time() + self.remaining())
                if self.remaining() <= 0:
                    raise RuntimeError("managed shutdown deadline exceeded")
        except BaseException as error:
            if primary is not None and error is not primary:
                primary.add_note("managed worker cleanup pending")
                raise primary from None
            raise
