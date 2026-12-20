"""Fixed installed one-frame bootstrap. No Graphiti/model imports on cold paths."""
import sys
from pathlib import Path


def serve_once(host, input_stream, output_stream):
    from nexaweave_knowledge.stdio import _read_exact, PipeProtocolError
    from nexaweave_knowledge.source_ingestion_host import MAX_BYTES, ENVELOPE_OVERHEAD
    length = int.from_bytes(_read_exact(input_stream, 4), "big")
    if not 0 < length <= MAX_BYTES + ENVELOPE_OVERHEAD:
        raise PipeProtocolError
    raw = _read_exact(input_stream, length)
    if input_stream.read(1) != b"":
        raise PipeProtocolError
    body = host.dispatch(raw)
    if type(body) is not bytes or not 0 < len(body) <= MAX_BYTES + ENVELOPE_OVERHEAD:
        raise PipeProtocolError
    view = memoryview(len(body).to_bytes(4, "big") + body)
    while view:
        written = output_stream.write(view)
        if type(written) is not int or written <= 0:
            raise PipeProtocolError
        view = view[written:]
    output_stream.flush()


def main():
    try:
        from nexaweave_knowledge.source_ingestion_host import SourceIngestionHost, IngestionSettings
        directory = Path(__file__).resolve().parent
        if directory.name != "nexaweave_knowledge" or "site-packages" not in directory.parts:
            raise ValueError
        for name, module in tuple(sys.modules.items()):
            for package in ("nexaweave_knowledge", "nexaweave_storage", "nexaweave_execution"):
                if name == package or name.startswith(package + "."):
                    file = getattr(module, "__file__", None)
                    expected = directory.parent / package
                    if file is None or not Path(file).resolve().is_relative_to(expected):
                        raise ValueError
        if any(name in sys.modules for name in ("nexaweave_knowledge.provider", "graphiti_core", "neo4j", "camel", "openai")):
            raise ValueError
        # Only the protected execution launcher can provide these tariff fields.
        # Status, graph verification and read children do not receive them.
        import os
        if (os.environ.get("KNOWLEDGE_OPERATING_PROFILE") == "hybrid"
                and os.environ.get("KNOWLEDGE_METER_HOSTED_ALLOWED") == "1"):
            for name in ("HOSTED_ALLOWED", "HOSTED_EXPIRES_UTC", "PRICE_GENERATION",
                         "PRICE_EMBEDDING", "PRICE_RERANKING"):
                if "KNOWLEDGE_METER_" + name in os.environ:
                    os.environ["NEXAWEAVE_" + name] = os.environ["KNOWLEDGE_METER_" + name]
        serve_once(SourceIngestionHost(IngestionSettings.from_environment()), sys.stdin.buffer, sys.stdout.buffer)
        return 0
    except Exception:
        print("knowledge ingestion unavailable", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
