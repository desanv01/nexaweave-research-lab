"""Private append-only interaction journal, independent of simulation traces."""

from datetime import datetime, timezone
from hashlib import sha256
import json
import sqlite3
from uuid import UUID, uuid4

from .native_recording_contracts import HEX, canonical


def digest(value):
    return sha256(canonical(value)).hexdigest()


class ActorTrace:
    """The enclosing owner seals the returned rows. No text is kept here."""

    def __init__(self):
        self._id = str(uuid4())
        self._db = sqlite3.connect(":memory:")
        self._db.execute(
            "CREATE TABLE interaction (position INTEGER PRIMARY KEY, "
            "command TEXT UNIQUE NOT NULL, evidence BLOB NOT NULL)"
        )

    def position(self):
        return self._db.execute("SELECT COALESCE(MAX(position),0) FROM interaction").fetchone()[0]

    def append(self, evidence, command_id, prompt_sha256, answer, before):
        if (type(command_id) is not str or str(UUID(command_id)) != command_id
                or type(prompt_sha256) is not str or not HEX.fullmatch(prompt_sha256)
                or type(answer) is not str or not answer.strip() or "\x00" in answer
                or len(answer.encode("utf-8")) > 4096):
            raise ValueError("invalid actor response")
        if before != self.position():
            raise ValueError("stale actor trace")
        data = dict(evidence, schema_version=1, trace_id=self._id, before=before,
                    position=before + 1, command_id=command_id, prompt_sha256=prompt_sha256,
                    at=datetime.now(timezone.utc).isoformat(),
                    answer_sha256=sha256(answer.encode("utf-8")).hexdigest())
        raw = canonical(data)
        try:
            with self._db:
                cursor = self._db.execute("INSERT INTO interaction(command,evidence) VALUES(?,?)",
                                          (command_id, raw))
                row = self._db.execute(
                    "SELECT position, evidence FROM interaction WHERE command=? AND position>?",
                    (command_id, before),
                ).fetchone()
                if cursor.lastrowid != before + 1 or row != (before + 1, raw):
                    raise ValueError("actor trace mismatch")
        except sqlite3.IntegrityError:
            raise ValueError("duplicate actor command") from None
        return dict(json.loads(row[1]), trace_sha256=sha256(row[1]).hexdigest())

    def close(self):
        self._db.close()
