"""Authenticated review of saved evidence. A replay has no dispatch authority."""
from contextlib import nullcontext
from functools import partial
import hashlib
import json
import os
from uuid import uuid5

from .investigation_report import _connect, _encode, _hash, _profile, _require, _uuid
from .review_artifacts import anchor, external
from . import review_research, research_transport as transport


_FIELDS = {"operation_id", "kind", "parent", "question", "language", "claim_id", "investigation_ids"}
_VERDICTS = {"supported", "contradicted", "insufficient"}


class Reviews:
    def __init__(self, settings, reader, reports, followups):
        from nexaweave_storage.report_reviews import ReviewStore
        self.settings, self.reader = settings, reader
        self.facades = reports, followups
        self.graph = settings.display_graph_id
        self.connect = partial(_connect, settings)
        self.store = ReviewStore(self.connect)
        self.catalogue = self.lookup("catalogue")
        _require(self.catalogue["project_id"] == settings.scope["project_id"])
        self.scope = dict(principal=settings.principal, display_graph_id=self.graph,
                          project_revision=self.catalogue["project_revision"],
                          **{k: settings.scope[k] for k in ("project_id", "workspace_id", "graph_id")})
        self.cache = {}

    def lookup(self, operation, **kw):
        return self.reader.execute("research", self.graph, dict(
            schema_version=4, operation=operation, display_graph_id=self.graph, **kw))

    def reopen(self, key):
        _uuid(key)
        if key not in self.cache:
            item = self.lookup("reopen", operation_id=key)
            _require(item["project_revision"] == self.scope["project_revision"]
                     and item["project_id"] == self.scope["project_id"]
                     and item["display_graph_id"] == self.graph and item["operation_id"] == key)
            self.cache[key] = item
        return self.cache[key]

    def document(self, target, depth=0):
        _require(type(target) is dict and depth <= 12)
        if target["kind"] != "review":
            doc, pin = external(self.settings, target, self.reader, self.facades, self.reopen)
            return anchor(doc, target, self.scope, pin)
        _require(set(target) == {"kind", "operation_id"})
        row = self.store.get(self.scope, target["operation_id"])
        _require(row and row["status"] == "completed")
        saved = row["request"]
        data, _, pin = self.inputs(saved["args"], depth)
        _require(pin == saved["snapshot"])
        doc = row["result"]
        _require(doc["binding_sha256"] == pin and doc["target"] == target)
        review_research.replay(data, saved["args"]["question"], saved["args"]["language"], doc)
        return dict(doc, receipt_sha256=row["receipt_sha256"])

    def inputs(self, args, depth=0):
        ids, kind = args["investigation_ids"], args["kind"]
        _require(set(args) == _FIELDS and type(ids) is list and 1 <= len(ids) <= 8
                 and len(set(ids)) == len(ids) and args["language"] in ("en", "ms", "zh")
                 and kind in ("report", "challenge", "revision")
                 and type(args["question"]) is str and 0 < len(args["question"]) <= 2000
                 and args["question"].strip() and "\x00" not in args["question"])
        _uuid(args["operation_id"])
        data = [self.reopen(i) for i in ids]
        review_research.validate_inputs(data)
        parent = None
        if kind == "report":
            _require(args["parent"] is None and args["claim_id"] is None)
        else:
            parent = self.document(args["parent"], depth+1)
            if kind == "challenge":
                _require(args["claim_id"] and (not parent["investigation_ids"] or ids == parent["investigation_ids"]))
            if args["claim_id"]:
                claim, = [c for c in parent["claims"] if c["id"] == args["claim_id"]]
                parent["selected_claim"] = claim
        return data, parent, _hash([self.scope, args, data, parent and parent["target_key"]])

    def assess(self, doc, payload):
        _require(set(payload) - {"ref_verdicts"} == {
            "target", "claim_id", "intent_id", "expected", "verdict", "reason", "refs"})
        claim, = [c for c in doc["claims"] if c["id"] == payload["claim_id"]]
        refs = payload["refs"]
        choices = payload.get("ref_verdicts", {})
        evidence = {r["id"]: r for r in doc["evidence"]}
        _require(type(refs) is list and len(refs) == len(set(refs)) and set(refs) <= evidence.keys()
                 and type(choices) is dict and choices.keys() <= set(refs)
                 and all(v in _VERDICTS for v in choices.values())
                 and payload["verdict"] in _VERDICTS and len(payload["reason"]) <= 1000
                 and (refs or payload["verdict"] == "insufficient"))
        binding = dict(target=doc["target"], digest=doc["digest"], snapshot_sha256=doc["binding_sha256"],
                       scope=self.scope, claim=claim, offset_unit=doc["offset_unit"],
                       refs=refs, ref_verdicts=choices,
                       evidence_sha256={k: _hash(evidence[k]) for k in refs})
        self.store.save(self.scope, payload["intent_id"], doc["target_key"], claim["id"], binding,
                        payload["verdict"], payload["reason"], payload["expected"])

    def read(self, target):
        doc = self.document(target)
        doc["history"] = self.store.history(self.scope, doc["target_key"])
        doc["manifest"] = dict(schema_version=1, profile="nexaweave.review", scope=self.scope,
                               artifact_sha256=doc["digest"], record_sha256=_hash(doc),
                               evidence_sha256=_hash(doc["evidence"]), tools_sha256=_hash(doc["tools"]),
                               assessment_receipts=[row["receipt_sha256"] for row in doc["history"]])
        return doc

    def execute(self, payload):
        from nexaweave_storage.report_reviews import ReviewConflict
        args = payload.copy()
        operation = args.pop("operation")
        if operation in ("save", "plan", "start"):
            _require(os.environ.get("NEXAWEAVE_REPORT_REVIEW_WRITES", "1") == "1")
        if operation == "catalogue" and not args:
            return dict(investigations=self.catalogue["saved"], recent=self.store.recent(self.scope))
        if operation in ("read", "export") and set(args) == {"target"}:
            return self.read(args["target"])
        if operation == "save":
            self.assess(self.document(args["target"]), args)
            self.cache.clear()
            return self.read(args["target"])
        if operation == "cancel" and set(args) == {"operation_id"}:
            key = args["operation_id"]
            row = self.store.get(self.scope, key)
            if row and row["status"] == "reserved":
                row = self.store.finish(self.scope, key, "uncertain", dict(reason="cancelled"))
            _require(row)
            return dict(status=row["status"])
        _require(operation in ("plan", "start"))
        expected = args.pop("plan_sha256") if operation == "start" else None
        key = args["operation_id"]
        target = dict(kind="review", operation_id=key)
        existing = self.store.get(self.scope, key)
        if existing:
            if (existing["request"]["args"] != args or existing["request"]["plan_sha256"] != expected
                    or existing["status"] != "completed"):
                raise ReviewConflict()
            return self.read(target)
        data, parent, pin = self.inputs(args)
        return Dispatch(self, args, pin).run(operation, expected, data, parent, target)


class Dispatch:
    def __init__(self, session, args, pin):
        from nexaweave_execution.budget import BudgetLedger
        from nexaweave_execution.spending import SpendingLedger
        from nexaweave_knowledge.contracts import KnowledgeScope
        self.session, self.args, self.pin = session, args, pin
        self.key = args["operation_id"]
        self.role = "FOLLOWUP" if args["kind"] == "challenge" else "REPORT"
        self.profile = self.authorized()
        account, limit, policy, terms = self.profile
        self.policy = policy
        self.ceiling = min(limit, 2 * policy.maximum(65536 + 512, 4096))
        self.plan = _hash(["review-v1", pin, str(account), terms, policy.fingerprint, self.ceiling])
        self.budget = BudgetLedger(session.connect)
        self.ledger = SpendingLedger(session.connect)
        self.project = KnowledgeScope.model_validate_json(json.dumps(session.settings.scope))
        self.account = (session.settings.principal, account)
        self.receipts = []
        self.calls = []

    def authorized(self):
        s = self.session
        profile = _profile(self.role)
        hosts = [getattr(f, "host", None) for f in s.facades]
        last = int(self.role == "FOLLOWUP")
        for host in hosts[:last+1]:
            _require(host and host.principal == s.settings.principal and host.scope_dto == s.settings.scope
                     and host.display_graph_id == s.graph and host.account_id == profile[0]
                     and host.authorize() is True)
        _require(hosts[last].ceiling == profile[1])
        return profile

    def checkpoint(self):
        s = self.session
        s.cache.clear()
        _require(self.authorized() == self.profile and s.inputs(self.args)[2] == self.pin
                 and s.store.get(s.scope, self.key)["status"] == "reserved")

    def complete(self, messages):
        from nexaweave_execution.metering import _usage
        raw = _encode(dict(model=transport.FLASH, messages=messages, stream=False, temperature=0,
                           response_format={"type": "json_object"}, thinking={"type": "disabled"},
                           max_tokens=4096))
        _require(len(raw) <= 65536 and len(self.calls) < 2)
        key = transport._key()
        self.checkpoint()
        body = hashlib.sha256(raw).hexdigest()
        token = uuid5(self.owner[-1], "review-pass-" + str(len(self.calls)))
        from nexaweave_execution.budget import BudgetLedger
        from nexaweave_execution.spending import SpendingLedger
        with self.session.connect() as db, db.transaction():
            def shared():
                return nullcontext(db)

            if not self.calls:
                BudgetLedger(shared).start(*self.owner)
            ledger = SpendingLedger(shared)
            auth = ledger.reserve(*self.owner, token, policy=self.policy, input_sha256=body,
                                  input_tokens=len(raw)+512, output_tokens=4096)
            ledger.before_send(auth)
        self.calls.append(auth.call_id)
        try:
            _require(self.authorized() == self.profile and
                     self.session.store.get(self.session.scope, self.key)["status"] == "reserved")
            reply = transport._json(transport._send(transport.FLASH_URL, key, raw, review=True))
            _require(type(reply["id"]) is str and 0 < len(reply["id"]) <= 512 and reply["model"])
            usage = _usage(reply, self.policy)
            self.ledger.response(auth, **usage)
            estimate = self.policy.cost(usage["input_tokens"], usage["output_tokens"],
                                        cached_tokens=usage["cached_tokens"])
            self.receipts.append(dict(call_id=str(token), input_sha256=body,
                                      provider_sha256=usage["provider_id_sha256"], estimated_microusd=estimate,
                                      maximum_microusd=auth.maximum, model=transport.FLASH,
                                      tariff_sha256=self.policy.fingerprint, input_tokens=usage["input_tokens"],
                                      output_tokens=usage["output_tokens"], cached_tokens=usage["cached_tokens"]))
            choice, = reply["choices"]
            _require(choice["finish_reason"] == "stop" and choice["message"]["role"] == "assistant")
            return choice["message"]["content"]
        except BaseException:
            self.ledger.failure(auth)
            raise

    def run(self, operation, expected, data, parent, target):
        from nexaweave_execution.budget import BudgetLedger
        from nexaweave_execution.spending import SpendingLedger
        from nexaweave_storage.report_reviews import ReviewConflict, ReviewStore
        s = self.session
        if operation == "plan":
            coverage = []
            for item in data:
                coverage.append(" · ".join([item["operation_id"], item["effective"], item["known"]]))
                coverage.extend(c["source_name"] + " · " + c["evidence_id"] for c in item["citations"])
                coverage.extend(e["platform"] + " · " + str(e["round"]) + " · " + e["id"] for e in item["events"])
            available = self.ledger.summary(self.account[0], self.project.project_id)["available"]
            return dict(plan_sha256=self.plan, model=transport.FLASH, ceiling_microusd=self.ceiling,
                        available_microusd=None if available is None else int(available),
                        description="2 × DeepSeek Flash · 4096 tokens",
                        coverage=coverage)
        _require(self.plan == expected)
        parent_id = (parent["target"]["operation_id"] if parent and parent["target"]["kind"] == "review"
                     else None)
        request = dict(kind=self.args["kind"], args=self.args, plan_sha256=self.plan, snapshot=self.pin)
        operation_id = _uuid(self.key)
        with s.connect() as db, db.transaction():
            def shared():
                return nullcontext(db)

            created, _ = ReviewStore(shared).reserve(s.scope, self.key, request, parent_id)
            if not created:
                raise ReviewConflict()
            ledger = BudgetLedger(shared)
            row = ledger.reserve_prepared(*self.account, self.project, operation_id, self.plan, self.ceiling)
            self.owner = (*self.account, operation_id, row.attempt_id)
        try:
            result = review_research.generate(self.args["kind"], self.args["question"], self.args["language"],
                                              data, parent, self.complete)
            result.update(parent_id=parent_id, question=self.args["question"], kind=self.args["kind"],
                          selections=[dict(request=item["request"], coverage=item["coverage"],
                                           effective=item["effective"], known=item["known"],
                                           digest=item["digest"]) for item in data],
                          previous_target=self.args["parent"], challenged_claim=self.args["claim_id"],
                          investigation_ids=self.args["investigation_ids"],
                          cost=dict(estimated_microusd=sum(i["estimated_microusd"] for i in self.receipts),
                                    ceiling_microusd=self.ceiling,
                                    held_microusd=sum(i["maximum_microusd"] for i in self.receipts),
                                    calls=len(self.calls), receipts=self.receipts))
            anchor(result, target, s.scope, self.pin)
            review_research.replay(data, self.args["question"], self.args["language"], result)
            _require(len(_encode(result)) < 1800000)
            proof = _hash([self.plan, result])
            self.checkpoint()
            with s.connect() as db, db.transaction():
                def publish():
                    return nullcontext(db)

                ReviewStore(publish).finish(s.scope, self.key, "completed", result)
                BudgetLedger(publish).settle_prepared(*self.account, self.project, operation_id,
                                                       row.attempt_id, self.plan, proof)
                SpendingLedger(publish).close(*self.owner, call_ids=tuple(self.calls), evidence_sha256=proof)
        except BaseException:
            if self.calls:
                self.budget.mark_uncertain(*self.owner, "dispatch_uncertain")
                self.ledger.close(*self.owner, call_ids=tuple(self.calls), evidence_sha256=_hash([self.plan, "failed"]))
            else:
                self.budget.release_undispatched(*self.owner)
            # Cancellation may already have fenced publication. The independent
            # spending ledger retains per-call receipts even for a late reply.
            if s.store.get(s.scope, self.key)["status"] == "reserved":
                s.store.finish(s.scope, self.key, "uncertain" if self.calls else "refused",
                               dict(reason="interrupted", receipts=self.receipts))
            raise
        return s.read(target)
