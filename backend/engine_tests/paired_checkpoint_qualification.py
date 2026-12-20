"""Opt-in three-process references, selected separately from the ordinary CI partition."""
from test_native_paired_checkpoint import _compare_checkpoint


def test_later_cut(tmp_path, monkeypatch):
    _compare_checkpoint(tmp_path, monkeypatch, 3, actors=3, cut=2, live=True)


def test_stop_request(tmp_path, monkeypatch):
    _compare_checkpoint(tmp_path, monkeypatch, 3, actors=3, cut=2, live=True, early_stop=True)


def test_long_horizon(tmp_path, monkeypatch):
    _compare_checkpoint(tmp_path, monkeypatch, 24, actors=8, cut=23)
