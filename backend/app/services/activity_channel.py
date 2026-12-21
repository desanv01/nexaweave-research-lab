"""Bounded activity channel. Only the parent holds the journal connection."""
from __future__ import annotations

import json
import threading
from contextlib import contextmanager

# One session per spawned process. The native session may use its own loop thread.
_channel = None
_MAX_FRAME = 512 * 1024


class ActivityDeliveryError(RuntimeError):
    pass


def publish(event):
    if _channel is not None:
        _channel.publish(event)


class _Sender:
    def __init__(self, pipe):
        self.pipe = pipe
        self.batch = []
        self.seq = 1
        self.size = 0
        self.failed = False
        self.lock = threading.RLock()

    def publish(self, event):
        with self.lock:
            raw = json.dumps(event, allow_nan=False, ensure_ascii=False,
                             separators=(',', ':')).encode()
            if len(raw) > 32768:
                self.failed = True
                raise ActivityDeliveryError()
            if self.size + len(raw) > _MAX_FRAME - 128:
                self.flush()
            self.batch.append(raw)
            self.size += len(raw)
            if (len(self.batch) >= 32 or 'intervention' in event.get('data', {})
                    or event['kind'] in ('round_start', 'round_end')
                    or event.get('native_id') is not None or event.get('outcome') in ('committed', 'uncertain')):
                self.flush()

    def flush(self):
        with self.lock:
            if self.failed:
                raise ActivityDeliveryError()
            if not self.batch:
                return
            # Never resend an uncertain frame. Reconciliation uses the persisted sequence.
            self.failed = True
            self.pipe.send_bytes(self.seq.to_bytes(8, 'big') + b'[' + b','.join(self.batch) + b']')
            next_seq = self.seq + len(self.batch)
            if not self.pipe.poll(12) or self.pipe.recv_bytes(8) != next_seq.to_bytes(8, 'big'):
                raise ActivityDeliveryError()
            self.seq = next_seq
            self.batch.clear()
            self.size = 0
            self.failed = False


@contextmanager
def attached(pipe):
    global _channel
    if _channel is not None:
        raise ActivityDeliveryError()
    _channel = _Sender(pipe)
    try:
        yield
    finally:
        try:
            _channel.flush()
        finally:
            _channel = None
            pipe.close()


class ActivityEndpoint:
    """One parent reader per spawned instance. No caller-supplied run identifiers."""

    def __init__(self, journal, request):
        self.journal, self.request = journal, request
        self.parent = self.child = self.thread = None

    def open(self, context, attempt, instance):
        self.parent, self.child = context.Pipe(duplex=True)
        self.thread = threading.Thread(target=self._receive, args=(attempt, instance),
                                       name='native-activity', daemon=True)
        return self.child

    def spawned(self):
        self.child.close()
        self.thread.start()

    def _receive(self, attempt, instance):
        seq = 1
        try:
            while True:
                raw = self.parent.recv_bytes(_MAX_FRAME)
                if len(raw) < 11 or int.from_bytes(raw[:8], 'big') != seq:
                    return
                events = json.loads(raw[8:].decode('utf-8'))
                if type(events) is not list or not 1 <= len(events) <= 32:
                    return
                saved = self.journal.append_many(self.request, attempt, instance, seq, events)
                if len(saved) != len(events):
                    return
                seq += len(events)
                self.parent.send_bytes(seq.to_bytes(8, 'big'))
        except (EOFError, OSError):
            pass
        except Exception:
            # Closing the channel fails the child operation, including terminal flush.
            # Never send database diagnostics or private evidence to the child.
            return
        finally:
            self.parent.close()

    def close(self):
        if self.child is not None:
            self.child.close()
        if self.thread is not None and self.thread.ident is not None:
            self.thread.join(5)
            if self.thread.is_alive():
                return False
        if self.parent is not None:
            self.parent.close()
        return True
