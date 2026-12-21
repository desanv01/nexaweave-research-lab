"""Only explicitly configured loopback models may see eligible excerpts."""
import json
import math
import os
import time

import httpx

from .local_transport import local_endpoint


def options():
    values = {}
    for role in ("EMBEDDING", "RERANKER"):
        prefix = "KNOWLEDGE_RESEARCH_" + role + "_"
        url, model = os.getenv(prefix + "BASE_URL"), os.getenv(prefix + "MODEL")
        if not url or not model:
            continue
        try:
            local_endpoint(url)
            dimension = int(os.environ[prefix + "DIMENSION"]) if role == "EMBEDDING" else 1
            if 1 <= dimension <= 4096 and 1 <= len(model.strip()) <= 128:
                values[role] = (url.rstrip("/"), model, dimension)
        except (ValueError, KeyError):
            continue
    return values


class LocalModels:
    def __init__(self, deadline):
        self.config = options()
        self.deadline = deadline
        self.usage = {"local_embedding_inputs": 0, "local_reranking_inputs": 0}

    def post(self, role, path, payload):
        url, model, _ = self.config[role]
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        with httpx.Client(timeout=remaining, trust_env=False, follow_redirects=False) as client:
            with client.stream("POST", url + path, json=dict(payload, model=model)) as response:
                response.raise_for_status()
                buf = bytearray()
                for chunk in response.iter_bytes(chunk_size=32768):
                    buf.extend(chunk)
                    if len(buf) > 4000000 or time.monotonic() >= self.deadline:
                        raise ValueError("local response exceeded limits")
        data = json.loads(buf)
        if data.get("model", model) != model:
            raise ValueError("model identity changed")
        return data

    def embed(self, texts):
        result = []
        dimension = self.config["EMBEDDING"][2]
        for start in range(0, len(texts), 16):
            part = texts[start:start + 16]
            rows = self.post("EMBEDDING", "/embeddings", {"input": part, "encoding_format": "float"})["data"]
            if len(rows) != len(part):
                raise ValueError("incomplete embeddings")
            for i, row in enumerate(rows):
                vector = row["embedding"]
                if (type(row["index"]) is not int or row["index"] != i or type(vector) is not list
                        or len(vector) != dimension or not all(type(x) in (float, int) and math.isfinite(x) for x in vector)):
                    raise ValueError("invalid embeddings")
                result.append(vector)
            self.usage["local_embedding_inputs"] += len(part)
        return result

    def rerank(self, question, documents):
        rows = self.post("RERANKER", "/rerank", {"query": question, "documents": documents})["results"]
        if any(type(r["index"]) is not int for r in rows) or sorted(r["index"] for r in rows) != list(range(len(documents))):
            raise ValueError("incomplete reranking")
        self.usage["local_reranking_inputs"] += len(documents)
        return [r["relevance_score"] for r in sorted(rows, key=lambda r: r["index"])]
