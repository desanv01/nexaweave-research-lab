"""Operator CLI. Only local trusted paths. Nothing is executed from an archive."""
from __future__ import annotations

import argparse
import json
import sys
from uuid import uuid5, NAMESPACE_URL

from nexaweave_storage.research_bundle_cli import _path, _read, _write_new
from nexaweave_storage.portable_legacy import (
    legacy_import, retained_documents, write_legacy_files,
)

from .research_package import MAX_SIZE, PIN, pack, require, sha, unpack
from .research_transfer import service


def _legacy(args):
    records = []
    docs, blobs = [], {}
    for kind, paths in args.record:
        files = {}
        for path in paths:
            p = _path(path)
            require(p.name not in files)
            files[p.name] = _read(p,single_link=True)
        records.append(legacy_import(kind,files))
    roots = [r for r in records if r["kind"] in ("project","retained")]
    require(len(roots) == 1)
    base = roots[0]
    if base["kind"] == "retained":
        meta = base["metadata"]["project"]
        docs,blobs = retained_documents(base)
    else:
        meta = base["metadata"]
    display = meta["display_id"]
    graph = meta["snapshot"]["graph_id"]
    simulations = {r["identity"] for r in records if r["kind"] in ("twitter","reddit","paired")}
    for r in records:
        m = r["metadata"]
        if r["kind"] in ("twitter","reddit","paired"):
            require(m["project_id"] == display and graph and graph == m["graph_id"])
        if r["kind"] == "report":
            require(graph and graph == m["graph_id"] and (not simulations or m["simulation_id"] in simulations))
    identity = uuid5(NAMESPACE_URL,"nexaweave:legacy:"+str(base["sha256"]))
    row = dict(revision=1, created_at=meta["snapshot"]["created_at"],
               **{k:meta[k] for k in ("snapshot","evidence","digest")})
    # The retained record itself carries its origin revision. Never invent prior revisions.
    losses = {"historical_records_only", *(v for r in records for v in r["warnings"])}
    if meta["evidence"]:
        losses.add("historical_references_unverified")
    project = dict(project_id=meta.get("project_id",str(identity)), workspace_id=meta.get(
        "workspace_id",str(uuid5(identity,"workspace"))), display_id=display, revision=1, revisions=[row],
        scope="full",omissions=sorted(losses))
    return pack(dict(project=project,documents=docs,graphs=[],history={},legacy=records),blobs)


def _run(args):
    if args.command == "legacy":
        args.record = [(row[0], row[1:]) for row in args.record]
        return _legacy(args)
    if args.command in ("inspect","restore","extract-legacy"):
        raw = _read(_path(args.input),limit=MAX_SIZE,single_link=True)
        if args.command == "inspect":
            return unpack(raw,args.sha256)[2]
        require(PIN.fullmatch(args.sha256))
        if args.command == "extract-legacy":
            records = unpack(raw,args.sha256)[0]["legacy"]
            require(0 <= args.index < len(records))
            write_legacy_files(records[args.index], _path(args.output))
            return {"status":"extracted","index":args.index}
    from .knowledge_read_facade import ReadHostSettings
    with service(ReadHostSettings.from_config({})) as ops:
        if args.command == "catalog":
            return ops.catalog()
        if args.command == "export":
            return ops.export(args.revision,args.source)
        if args.command == "restore":
            return ops.stage(raw,args.sha256,args.after)
        return ops.operation(args.command,args.operation_id)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    commands = parser.add_subparsers(dest="command",required=True)
    for op in ("inspect","catalog","export","restore","resume","cancel","open","status","reexport","legacy","extract-legacy"):
        p = commands.add_parser(op,allow_abbrev=False)
        if op == "restore":
            p.add_argument("--after",help="Cancelled operation ID for an explicit new restore")
        if op in ("inspect","restore","extract-legacy"):
            p.add_argument("--input",required=True)
            p.add_argument("--sha256",required=op != "inspect")
        if op in ("export","reexport","legacy","extract-legacy","open"):
            p.add_argument("--output",required=True)
        if op in ("open","resume","cancel","status","reexport"):
            p.add_argument("--operation-id",required=True)
        if op == "export":
            p.add_argument("--revision",type=int,required=True)
            p.add_argument("--source",action="append")
        if op == "legacy":
            p.add_argument("--record",nargs="+",action="append",required=True)
        if op == "extract-legacy":
            p.add_argument("--index",type=int,required=True)
    args = parser.parse_args(argv)
    try:
        result = _run(args)
        if args.command == "open":
            result = json.dumps(result,ensure_ascii=False,allow_nan=False).encode()
        if isinstance(result,bytes):
            if args.command != "open":
                unpack(result)
            _write_new(_path(args.output),result)
            result = {"sha256":sha(result),"bytes":len(result)}
        print(json.dumps({"ok":True,"result":result}))
        return 0
    except Exception:
        print(json.dumps({"ok":False,"error":"transfer_refused"}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
