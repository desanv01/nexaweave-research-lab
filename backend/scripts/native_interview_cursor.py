"""Command-scoped reply selection for all three guided native runners."""
import json
import os
import sqlite3


class InterviewCursor:
    def begin(self, platform, interviews):
        """Bind this command to the last committed trace position, never wall time."""
        from contextlib import closing
        from pathlib import Path

        path = Path(self.simulation_dir, platform + "_simulation.db").resolve(strict=True)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            cursor, = conn.execute("SELECT coalesce(max(rowid),0) FROM trace").fetchone()
        pending = {}
        for item in interviews:
            actor = item["agent_id"]
            if type(actor) is not int or actor in pending or type(item["prompt"]) is not str:
                raise ValueError("invalid actor assignment")
            pending[actor] = (path, path.stat(), cursor, item["prompt"])
        if not hasattr(self, "_interview_cursors"):
            self._interview_cursors = {}
        self._interview_cursors[platform] = pending

    def result(self, agent_id, platform):
        """Keep a gap when this speaker did not produce one matching new reply."""
        from contextlib import closing

        result = {"agent_id": agent_id, "response": None, "timestamp": None}
        pending = getattr(self, "_interview_cursors", {}).get(platform, {}).pop(agent_id, None)
        if pending is None:
            return result
        path, identity, cursor, prompt = pending
        try:
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
                rows = conn.execute(
                    "SELECT info,created_at FROM trace WHERE rowid>? AND action=? AND user_id=? "
                    "ORDER BY rowid LIMIT 2", (cursor, "interview", agent_id)
                ).fetchall()
            if len(rows) != 1 or not os.path.samestat(identity, path.stat()):
                return result
            info = json.loads(rows[0][0])
            if (type(info) is dict and info.get("prompt") == prompt
                    and isinstance(info.get("response"), str) and info["response"].strip()):
                result.update(response=info["response"], timestamp=rows[0][1])
        except (OSError, sqlite3.Error, ValueError, TypeError):
            pass
        return result
