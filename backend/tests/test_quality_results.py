from types import SimpleNamespace

import pytest

from app.config import Config
from app.knowledge_read_app import create_read_app
from app.services.knowledge_read_facade import ReadHostSettings
from app.services.quality_results import create_record, digest, encode


@pytest.mark.parametrize("mode", ["graphiti_readonly", "research_local"])
def test_quality_release(tmp_path, monkeypatch, mode):
    revision = "1" * 64
    current = dict(mode=mode, can_initialize=False, revision=revision, project_id="p", graph_id="g")
    access = SimpleNamespace(count=0, deny_after=None)

    def read(*args):
        access.count += 1
        if access.deny_after is not None and access.count > access.deny_after:
            return "source_denied"
        return current.copy()

    settings = ReadHostSettings("x", "x", "secret", "owner", "g", {}, {}, read)
    monkeypatch.setattr(ReadHostSettings, "from_config", classmethod(lambda cls, cfg: settings))
    app = create_read_app(Config, mode=mode, facade=SimpleNamespace())
    app.config.update(NEXAWEAVE_QUALITY_FILE=None, NEXAWEAVE_QUALITY_SHA256=None)
    api = app.test_client()
    path = "/api/projects/quality"
    auth = {"Authorization": "Bearer secret", "X-Project-Revision": revision}
    assert api.get(path, headers=auth).json["data"] is None
    result = dict(version=1, sample=dict(positive=1, complete_support=1), workload="a"*64, candidate="b"*40, baseline="c"*40,
                  hardware="d"*64, model=None, profile="local",
                  metrics=[dict(name="calls", candidate=0, baseline=None, status="insufficient")],
                  attempts=[dict(operation="search", status="completed", elapsed_ms=12.5, attempt=1,
                                 receipt=None, ranks=dict(lexical=[2], embedding=[1], graph=None, hybrid=[1]))])
    with pytest.raises(ValueError):
        create_record(revision, dict(result, prompt="secret"))
    with pytest.raises(ValueError):
        create_record(revision, dict(result, attempts=result["attempts"] * 2))
    file = tmp_path / "quality"
    raw, pin = create_record(revision, result)
    file.write_bytes(raw)
    app.config.update(NEXAWEAVE_QUALITY_FILE=str(file), NEXAWEAVE_QUALITY_SHA256=pin)
    key = digest(encode(result))
    summary = api.get(path, headers=auth).json["data"]
    assert summary["encoded"].encode() == encode(result) and summary["digest"] == key
    assert api.get(path, headers={"Authorization": "Bearer secret"}).status_code == 403
    assert api.get(path + "/stale/json", headers=auth).status_code == 409
    for kind in ("json", "markdown"):
        url = f"{path}/{key}/{kind}"
        reply = api.get(url, headers=auth)
        assert digest(reply.data) == reply.headers["X-Content-SHA256"]
        assert digest(reply.data) == summary["digest" if kind == "json" else "markdown_sha256"]
        assert reply.json == result if kind == "json" else key.encode() in reply.data
        access.deny_after = access.count + 1
        denied = api.get(url, headers=auth)
        assert denied.status_code == 403 and key.encode() not in denied.data
        assert "Content-Disposition" not in denied.headers
        access.deny_after = None
    current["revision"] = "2"*64
    assert api.get(path, headers={**auth, "X-Project-Revision": current["revision"]}).status_code == 503
    current["revision"] = revision
    file.write_bytes(raw + b" ")
    assert api.get(path, headers=auth).status_code == 503
