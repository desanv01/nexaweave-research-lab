"""Defer unused personalized recommender dependencies in one owned interpreter.

Excerpts from camel-oasis 0.2.5, Copyright 2023 CAMEL-AI.org, Apache-2.0.
See docs/licenses/camel-oasis-0.2.5-LICENSE.txt. This in-memory adaptation
applies only to the reviewed, already patched file. Never write vendor caches.
"""

from hashlib import sha256


_PIN = "632e411baaba7cf2c6855993905b95a6d3b64c95f6b53049b050e6ebe32ef8e7"
_EAGER = """import torch
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
"""
_DEFERRED = '''_optional_exports = ("torch", "TfidfVectorizer", "cosine_similarity",
                     "tfidf_vectorizer", "device")


def _load_personalized_dependencies():
    if all(key in globals() for key in _optional_exports):
        return
    import torch
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity
    globals().setdefault("torch", torch)
    globals().setdefault("TfidfVectorizer", TfidfVectorizer)
    globals().setdefault("cosine_similarity", cosine_similarity)
    globals().setdefault("tfidf_vectorizer", TfidfVectorizer())
    globals().setdefault("device", "cuda" if torch.cuda.is_available() else "cpu")

'''


def deferred_source(raw):
    source = raw.replace(b"\r\n", b"\n")
    if sha256(source).hexdigest() != _PIN:
        return None
    text = source.decode("utf-8")
    # Only these three functions use the deferred globals. Preserve their
    # bodies, native random/Reddit algorithms and existing lazy vector exports.
    edits = (
        (_EAGER, _DEFERRED),
        ("tfidf_vectorizer = TfidfVectorizer()\n", ""),
        ('\ndevice = torch.device("cuda" if torch.cuda.is_available() else "cpu")\n', "\n"),
        ("device = 'cuda' if torch.cuda.is_available() else 'cpu'\n", ""),
        ("def load_model(model_name):\n", "def load_model(model_name):\n    _load_personalized_dependencies()\n"),
        ("    global model\n", "    global model\n    _load_personalized_dependencies()\n"),
        ("    global twhin_model, twhin_tokenizer\n",
         "    global twhin_model, twhin_tokenizer\n    _load_personalized_dependencies()\n"),
        ("def __getattr__(name):\n", "def __getattr__(name):\n"
         "    if name in _optional_exports:\n"
         "        _load_personalized_dependencies()\n"
         "        return globals()[name]\n"),
        ("        return names\n", "        return names + [key for key in _optional_exports if key not in names]\n"),
        ("return sorted(set(globals()) |", "return sorted(set(globals()) | set(_optional_exports) |"),
    )
    for before, after in edits:
        if text.count(before) != 1:
            return None
        text = text.replace(before, after, 1)
    return text


class DeferredRecommender:
    """Use Python's normal module object and generation of import metadata."""

    def __init__(self, original):
        self.original = original

    def create_module(self, spec):
        return self.original.create_module(spec)

    def exec_module(self, module):
        loader = self.original
        module.__spec__.loader = module.__loader__ = loader
        try:
            source = deferred_source(loader.get_data(loader.path))
        except OSError:
            source = None
        if source is None:
            loader.exec_module(module)
            return
        exec(compile(source, loader.path, "exec", dont_inherit=True), vars(module))
