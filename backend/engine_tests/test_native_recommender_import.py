"""Exercise real pinned OASIS exports without initiating a vector/model call."""

from importlib.machinery import PathFinder, SourceFileLoader
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import random
import sys

import pytest


def test_guarded_owned_loader_preserves_native_algorithms_and_optional_exports(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    from app.services.native_recommender_import import DeferredRecommender, deferred_source
    from oasis.social_platform import recsys

    path = Path(recsys.__file__)
    original = path.read_bytes()
    assert deferred_source(original) is not None
    assert deferred_source(original + b"# drift\n") is None
    name = "oasis.social_platform.recsys_witness"
    spec = spec_from_file_location(name, path, loader=DeferredRecommender(SourceFileLoader(name, str(path))))
    owned = module_from_spec(spec)
    spec.loader.exec_module(owned)
    optional = {"torch", "device", "TfidfVectorizer", "tfidf_vectorizer", "cosine_similarity"}
    assert optional <= set(dir(owned)) and optional <= set(owned.__all__)
    posts = [dict(post_id=i, num_likes=i, num_dislikes=0, created_at="2026-01-01 00:00:00")
             for i in range(1, 8)]
    previous = random.getstate()
    try:
        for algorithm in ("rec_sys_random", "rec_sys_reddit"):
            random.seed(7)
            expected = getattr(recsys, algorithm)(posts, [[], []], 3)
            state = random.getstate()
            random.seed(7)
            assert getattr(owned, algorithm)(posts, [[], []], 3) == expected
            assert random.getstate() == state
    finally:
        random.setstate(previous)
    assert optional.isdisjoint(vars(owned))
    assert owned.torch is recsys.torch and owned.device == recsys.device
    assert owned.TfidfVectorizer is recsys.TfidfVectorizer
    assert type(owned.tfidf_vectorizer) is recsys.TfidfVectorizer
    assert owned.cosine_similarity is recsys.cosine_similarity
    assert "_optional_exports" not in vars(recsys) and path.read_bytes() == original


@pytest.mark.parametrize("broken", (False, True))
def test_finder_removes_itself_before_unrecognized_source_executes(tmp_path, monkeypatch, broken):
    from nexaweave_execution.native_process_worker import _RecommenderFinder

    path = tmp_path / "recsys.py"
    path.write_text("raise RuntimeError('unchanged')" if broken else "result = 42", encoding="ascii")
    finder = _RecommenderFinder()
    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))
    sys.meta_path.insert(sys.meta_path.index(PathFinder), finder)
    assert finder.find_spec("other", [str(tmp_path)]) is None
    spec = finder.find_spec("oasis.social_platform.recsys", [str(tmp_path)])
    assert finder not in sys.meta_path
    module = module_from_spec(spec)
    if broken:
        with pytest.raises(RuntimeError, match="unchanged"):
            spec.loader.exec_module(module)
    else:
        spec.loader.exec_module(module)
        assert module.result == 42
    assert type(module.__loader__) is SourceFileLoader
