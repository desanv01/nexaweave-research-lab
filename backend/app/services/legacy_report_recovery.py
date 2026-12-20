"""Local legacy report receipts. No transaction spans a model or graph call."""

import hashlib
import json
import os
import sqlite3
import tempfile
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

from ..utils.safe_paths import safe_path, validate_resource_id


class ReportConflict(Exception):
    """A retry cannot safely claim the requested work."""


class TurnRefused(ReportConflict):
    """Terminal no-effect result. The original key can never authorize work."""
    def __init__(self, reason):
        self.reason = reason
        detail = "The allowance was denied." if reason == "budget_denied" else "Preflight was refused."
        super().__init__(detail + " No model request was sent. Review a new turn to continue.")


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":"))


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def request_key(data, fallback):
    return validate_resource_id(data.get("operation_id", fallback))


def atomic_write(path, content):
    fd, name = tempfile.mkstemp(dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "wb") as tmp:
            tmp.write(content.encode())
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


class LegacyReports:
    """SQLite serializes admission across processes sharing the local reports root.

    A running claim never expires. A lost worker may already have incurred a
    charge. Only the original attempt can publish, and reads never start work.
    """

    def __init__(self, manager):
        self.manager = manager
        self.path = safe_path(manager.REPORTS_DIR, "_legacy_reports.sqlite3")

    @contextmanager
    def transaction(self):
        self.manager._ensure_reports_dir()
        for suffix in ("-journal", "-wal", "-shm"):
            safe_path(self.manager.REPORTS_DIR, "_legacy_reports.sqlite3" + suffix)
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS reports(
                report_id TEXT PRIMARY KEY, simulation_id TEXT, graph_id TEXT,
                plan TEXT, predecessor TEXT, task_id TEXT UNIQUE,
                state TEXT, bundle TEXT, checksum TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS requests(
                operation_id TEXT PRIMARY KEY, fingerprint TEXT, report_id TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS report_runs(
                report_id TEXT PRIMARY KEY, generation INTEGER NOT NULL, run_instance TEXT,
                context_hash TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS turns(
                operation_id TEXT PRIMARY KEY, report_id TEXT, position INTEGER,
                fingerprint TEXT, plan TEXT, history_hash TEXT, attempt TEXT, question TEXT,
                answer TEXT, checksum TEXT, UNIQUE(report_id, position))""")
            db.execute("""CREATE TABLE IF NOT EXISTS turn_admissions(
                operation_id TEXT PRIMARY KEY, report_id TEXT NOT NULL, position INTEGER NOT NULL,
                fingerprint TEXT NOT NULL, attempt TEXT NOT NULL, disposition TEXT NOT NULL
                CHECK(disposition IN ('admission_attempted','preflight_refused','budget_denied')))""")
            yield db

    def admit(self, data, plan, existing, create_task):
        simulation = data["simulation_id"]
        force = data.get("force_regenerate", False)
        generation, instance = plan.get("generation", 0), plan.get("run_instance")
        context_hash = digest({k: v for k, v in plan.items() if k != "locale"})
        predecessor = data.get("predecessor_report_id")
        if force:
            if not data.get("operation_id") or not predecessor:
                raise ReportConflict("Review the current report before requesting a replacement")
            validate_resource_id(predecessor)
        elif "predecessor_report_id" in data:
            raise ReportConflict("A predecessor is only valid for a deliberate replacement")
        fingerprint = digest([plan, {**data, "force_regenerate": force, "operation_id": None}])
        with self.transaction() as db:
            latest = db.execute("""SELECT r.*, b.generation, b.run_instance, b.context_hash FROM reports r
                LEFT JOIN report_runs b USING(report_id)
                WHERE simulation_id=? AND state!='deleted' ORDER BY r.rowid DESC LIMIT 1""",
                                (simulation,)).fetchone()
            if latest and latest["generation"] is None and generation:
                raise ReportConflict("The earlier report has no verified run identity")
            if latest and (latest["generation"] or 0, latest["run_instance"]) != (generation, instance):
                if latest["state"] == "generating":
                    raise ReportConflict("The earlier report is still unresolved")
                if (latest["generation"] or 0) >= generation:
                    raise ReportConflict("The simulation run identity changed")
                latest = None
            if latest and latest["context_hash"] not in (None, context_hash):
                raise ReportConflict("The original report context changed. Review the run again.")
            # An ordinary open follows a deliberate replacement. Explicit
            # operation IDs, including the original one, stay pinned forever.
            lineage = latest["predecessor"] if latest else None
            key = request_key(data, "generate_" + digest([fingerprint, lineage]))
            if db.execute("""SELECT 1 FROM turns WHERE operation_id=?
                    UNION ALL SELECT 1 FROM turn_admissions WHERE operation_id=?""", (key, key)).fetchone():
                raise ReportConflict("Operation already belongs to a conversation")
            saved = db.execute("SELECT * FROM requests WHERE operation_id=?", (key,)).fetchone()
            owner = False
            if saved:
                if saved["fingerprint"] != fingerprint:
                    raise ReportConflict("Operation inputs changed")
                report_id = saved["report_id"]
            else:
                if force and (not latest or latest["report_id"] != predecessor
                              or latest["state"] not in ("completed", "cached", "failed")):
                    raise ReportConflict("The reviewed report is no longer the current result")
                if latest and not force:
                    # A different tab, locale or request key cannot authorize
                    # more model work for the same simulation run.
                    report_id = latest["report_id"]
                elif (not generation and not instance and existing and existing.status.value == "completed"
                      and existing.graph_id == plan["graph_id"] and existing.markdown_content
                      and existing.simulation_requirement == plan["requirement"] and not force):
                    report_id = existing.report_id
                    db.execute("""INSERT INTO reports(report_id,simulation_id,graph_id,plan,state)
                        VALUES(?,?,?,?,'cached')""", (report_id, simulation, plan["graph_id"], digest(plan)))
                else:
                    # The request is reserved inside this transaction before allocating IDs.
                    db.execute("INSERT INTO requests VALUES(?,?,NULL)", (key, fingerprint))
                    report_id = "report_" + uuid.uuid4().hex[:24]
                    task = create_task(report_id)
                    db.execute("""INSERT INTO reports(report_id,simulation_id,graph_id,plan,
                        predecessor,task_id,state) VALUES(?,?,?,?,?,?,'generating')""",
                               (report_id, simulation, plan["graph_id"], digest(plan), predecessor, task))
                    owner = True
                db.execute("INSERT OR IGNORE INTO report_runs VALUES(?,?,?,?)",
                           (report_id, generation, instance, context_hash))
                if owner:
                    db.execute("UPDATE requests SET report_id=? WHERE operation_id=?", (report_id, key))
                else:
                    db.execute("INSERT INTO requests VALUES(?,?,?)", (key, fingerprint, report_id))
            row = db.execute("SELECT * FROM reports WHERE report_id=?", (report_id,)).fetchone()
            return self._status(row, key, fingerprint), owner

    def _status(self, row, key=None, fingerprint=None):
        if row["state"] == "deleted":
            raise ReportConflict("This report has been deleted")
        completed = row["state"] in ("completed", "cached")
        return dict(simulation_id=row["simulation_id"], report_id=row["report_id"],
                    task_id=row["task_id"], predecessor_report_id=row["predecessor"],
                    status="completed" if completed else row["state"], already_generated=completed,
                    operation_id=key, fingerprint=fingerprint, plan_hash=row["plan"])

    def status(self, data):
        if not os.path.exists(self.path):
            return None
        with self.transaction() as db:
            key = data.get("operation_id")
            conditions, values = [], []
            for field in ("task_id", "report_id", "simulation_id"):
                if field in data:
                    conditions.append(field + "=?")
                    values.append(validate_resource_id(data[field]))
            if "expected_generation" in data or "expected_run_instance" in data:
                generation = data.get("expected_generation")
                instance = data.get("expected_run_instance")
                if (type(generation) is not int or generation < 0 or "expected_run_instance" not in data
                        or not data.get("simulation_id") or (generation and not instance)):
                    raise ReportConflict("Incomplete simulation identity")
                if instance is not None:
                    validate_resource_id(instance)
                conditions.append("""report_id IN (SELECT report_id FROM report_runs
                                      WHERE generation=? AND run_instance IS ?)""")
                values.extend([generation, instance])
            fingerprint = None
            if "operation_id" in data:
                claim = db.execute("SELECT * FROM requests WHERE operation_id=?",
                                   (validate_resource_id(key),)).fetchone()
                if not claim:
                    return None
                conditions.append("report_id=?")
                values.append(claim["report_id"])
                fingerprint = claim["fingerprint"]
            if not conditions:
                return None
            if not any(field in data for field in ("operation_id", "task_id", "report_id")):
                conditions.append("state!='deleted'")
            row = db.execute("SELECT * FROM reports WHERE " + " AND ".join(conditions)
                             + " ORDER BY rowid DESC LIMIT 1", values).fetchone()
            return self._status(row, key, fingerprint) if row else None

    def fail(self, report_id, task):
        with self.transaction() as db:
            db.execute("""UPDATE reports SET state='failed'
                WHERE report_id=? AND task_id=? AND state='generating'""", (report_id, task))

    def seal(self, report, task):
        """Commit the verified final bundle before publishing meta/progress files."""
        meta = report.to_dict()
        sections = self.manager.get_generated_sections(report.report_id)
        expected = (meta.get("outline") or {}).get("sections", [])
        if (meta["status"] != "completed" or not meta["markdown_content"].strip()
                or not expected or len(sections) != len(expected)
                or any(section["section_index"] != i or not entry["content"].strip()
                       for i, (section, entry) in enumerate(zip(sections, expected), 1))):
            raise ReportConflict("Report is incomplete")
        contents = [section["content"] for section in sections]
        for section, actual in zip(report.outline.sections, contents):
            cleaned = self.manager._clean_section_content(section.content, section.title)
            expected_text = f"## {section.title}\n\n{cleaned}\n\n".replace("\r\n", "\n").replace("\r", "\n")
            if not cleaned or actual != expected_text:
                raise ReportConflict("Report section differs from the generated output")
        if self.manager.render_markdown(report.outline, contents) != report.markdown_content:
            raise ReportConflict("Report differs from its sections")
        bundle = dict(meta=meta, sections=contents, task_id=task)
        with self.transaction() as db:
            if db.execute("""UPDATE reports SET state='completed',bundle=?,checksum=?
                    WHERE report_id=? AND task_id=? AND simulation_id=? AND graph_id=?
                    AND state='generating'""", (encode(bundle), digest(bundle), report.report_id,
                    task, report.simulation_id, report.graph_id)).rowcount != 1:
                raise ReportConflict("Report attempt no longer owns publication")

    def recover(self, report_id):
        """Restore interrupted projections from the sealed result. Never infer a
        successful work item from plausible-looking markdown or a log line.
        """
        if not os.path.exists(self.path):
            return
        with self.transaction() as db:
            row = db.execute("SELECT * FROM reports WHERE report_id=?", (report_id,)).fetchone()
            if not row or row["state"] != "completed":
                return
            bundle = json.loads(row["bundle"])
            meta = bundle["meta"]
            if (digest(bundle) != row["checksum"] or bundle["task_id"] != row["task_id"]
                    or meta["report_id"] != report_id
                    or meta["simulation_id"] != row["simulation_id"]
                    or meta["graph_id"] != row["graph_id"]):
                raise ReportConflict("Invalid report receipt")
            manager = self.manager
            manager._ensure_report_folder(report_id)
            sections = meta["outline"]["sections"]
            progress = dict(status="completed", progress=100, current_section=None,
                            message="Completed", updated_at=meta["completed_at"],
                            completed_sections=[s["title"] for s in sections])
            files = [(manager._get_section_path(report_id, i), content)
                     for i, content in enumerate(bundle["sections"], 1)]
            files.extend([(manager._get_outline_path(report_id), encode(meta["outline"])),
                          (manager._get_report_markdown_path(report_id), meta["markdown_content"]),
                          (manager._get_report_path(report_id), encode(meta)),
                          (manager._get_progress_path(report_id), encode(progress))])
            for path, content in files:
                if not os.path.exists(path) or Path(path).read_bytes() != content.encode():
                    atomic_write(path, content)

    def delete(self, report_id):
        with self.transaction() as db:
            if (db.execute("SELECT 1 FROM reports WHERE report_id=? AND state='generating'",
                           (report_id,)).fetchone() or
                    db.execute("SELECT 1 FROM turns WHERE report_id=? AND answer IS NULL",
                               (report_id,)).fetchone()):
                raise ReportConflict("The original operation is still unresolved")
            deleted = self.manager.delete_report(report_id)
            removed = db.execute("""UPDATE reports SET state='deleted',bundle=NULL
                WHERE report_id=? AND state!='deleted'""", (report_id,)).rowcount
            db.execute("UPDATE turns SET question=NULL, answer='' WHERE report_id=?", (report_id,))
            return deleted or bool(removed)

    @staticmethod
    def _answer_checksum(row, answer):
        return digest([row["report_id"], row["plan"], row["attempt"], row["history_hash"],
                       row["position"], row["question"], row["fingerprint"], answer])

    @staticmethod
    def _answer(row):
        if not row["answer"]:
            raise ReportConflict("Check the original conversation turn before continuing")
        answer = json.loads(row["answer"])
        if LegacyReports._answer_checksum(row, answer) != row["checksum"]:
            raise ReportConflict("Invalid conversation receipt")
        return answer

    def claim_turn(self, data, report, locale):
        history = data.get("chat_history", [])
        plan = digest(report.to_dict())
        question = data["message"]
        previous = digest(history)
        inputs = {**data, "operation_id": None, "chat_history": history}
        fingerprint = digest([plan, locale, inputs])
        key = request_key(data, "turn_" + digest(inputs))
        with self.transaction() as db:
            if db.execute("SELECT 1 FROM requests WHERE operation_id=?", (key,)).fetchone():
                raise ReportConflict("Operation already belongs to a report")
            admission = db.execute("SELECT * FROM turn_admissions WHERE operation_id=?", (key,)).fetchone()
            if admission:
                if admission['fingerprint'] != fingerprint or admission['report_id'] != report.report_id:
                    raise ReportConflict("Turn inputs changed")
                if admission['disposition'] in ('preflight_refused', 'budget_denied'):
                    raise TurnRefused(admission['disposition'])
            saved = db.execute("SELECT * FROM turns WHERE operation_id=?", (key,)).fetchone()
            if admission and (not saved or saved['attempt'] != admission['attempt']
                              or saved['position'] != admission['position']):
                raise ReportConflict("Turn ownership changed")
            if saved:
                if saved["fingerprint"] != fingerprint:
                    raise ReportConflict("Turn inputs changed")
                return key, None, self._answer(saved)
            if db.execute("SELECT 1 FROM reports WHERE report_id=? AND state='deleted'",
                          (report.report_id,)).fetchone():
                raise ReportConflict("This report has been deleted")
            rows = db.execute("""SELECT * FROM turns WHERE report_id=?
                ORDER BY position DESC LIMIT 5""", (report.report_id,)).fetchall()
            position = rows[0]["position"] + 1 if rows else 0
            expected = []
            for row in reversed(rows):
                expected.extend([dict(role="user", content=row["question"]),
                                 dict(role="assistant", content=self._answer(row)["response"])])
            if (data.get("position", position) != position or history[-10:] != expected
                    or any(row["plan"] != plan for row in rows)):
                raise ReportConflict("Conversation changed. Reopen this report before continuing.")
            attempt = uuid.uuid4().hex
            db.execute("INSERT INTO turns VALUES(?,?,?,?,?,?,?,?,NULL,NULL)",
                       (key, report.report_id, position, fingerprint, plan, previous, attempt, question))
            return key, attempt, None

    def record_turn_admission(self, key, report_id, attempt, fingerprint, disposition):
        """Fence a single admission or atomically retire its proven unsent tail.

        Only the original worker may record a reserve denial. A preflight
        refusal cannot overwrite an earlier attempt to reserve. Unknown
        PostgreSQL outcomes leave both the fence and pending turn intact.
        """
        identity = (key, report_id, attempt, fingerprint)
        with self.transaction() as db:
            if disposition == 'budget_denied':
                updated = db.execute("""UPDATE turn_admissions SET disposition='budget_denied'
                    WHERE operation_id=? AND report_id=? AND attempt=? AND fingerprint=?
                    AND disposition='admission_attempted'""", identity)
            elif disposition in ('admission_attempted', 'preflight_refused'):
                updated = db.execute("""INSERT INTO turn_admissions
                    SELECT operation_id, report_id, position, fingerprint, attempt, ?
                    FROM turns WHERE operation_id=? AND report_id=? AND attempt=? AND fingerprint=?
                    AND answer IS NULL AND checksum IS NULL
                    ON CONFLICT(operation_id) DO NOTHING""", (disposition, *identity))
            else:
                raise ReportConflict("Unknown turn disposition")
            if updated.rowcount != 1:
                raise ReportConflict("Turn ownership changed")
            if disposition != 'admission_attempted':
                removed = db.execute("""DELETE FROM turns WHERE operation_id=? AND report_id=?
                    AND attempt=? AND fingerprint=? AND answer IS NULL AND checksum IS NULL
                    AND position=(SELECT position FROM turn_admissions WHERE operation_id=?)
                    AND position=(SELECT MAX(position) FROM turns WHERE report_id=?)""",
                    (*identity, key, report_id))
                if removed.rowcount != 1:
                    raise ReportConflict("Turn ownership changed")

    def answer(self, key, attempt, result):
        if not isinstance(result.get("response"), str) or not result["response"].strip():
            raise ReportConflict("No verified answer available")
        with self.transaction() as db:
            row = db.execute("""SELECT * FROM turns WHERE operation_id=? AND attempt=?
                AND answer IS NULL""", (key, attempt)).fetchone()
            if not row:
                raise ReportConflict("Turn ownership changed")
            result = {**result, "operation_id": key, "position": row["position"],
                      "report_id": row["report_id"]}
            db.execute("UPDATE turns SET answer=?, checksum=? WHERE operation_id=?",
                       (encode(result), self._answer_checksum(row, result), key))
            return result

    def history(self, report):
        history = []
        plan = digest(report.to_dict())
        with self.transaction() as db:
            for row in db.execute("""SELECT * FROM turns WHERE report_id=?
                    AND answer IS NOT NULL ORDER BY position""", (report.report_id,)):
                if row["plan"] != plan or row["position"] != len(history) // 2:
                    raise ReportConflict("Conversation does not match the report")
                history.extend([dict(role="user", content=row["question"]),
                                dict(role="assistant", content=self._answer(row)["response"])])
        return history
