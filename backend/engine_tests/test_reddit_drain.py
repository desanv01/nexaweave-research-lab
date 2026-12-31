"""The owned Reddit writer and its close share one absolute deadline."""

import asyncio
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.services import native_reddit_checkpoint as reddit


@pytest.mark.asyncio
async def test_reddit_close_respects_common_deadline():
    db = Mock()
    closed = []
    blocked = asyncio.Event()

    async def running():
        try:
            await blocked.wait()
        except asyncio.CancelledError:
            # A stuck writer must not turn cancellation into an unbounded wait.
            await blocked.wait()

    writer = asyncio.create_task(running())

    async def close():
        closed.append(asyncio.current_task())
        await writer

    env = SimpleNamespace(platform=SimpleNamespace(db=db), platform_task=writer, close=close)
    deadline = monotonic() + 0.2
    with pytest.raises(TimeoutError):
        await reddit._close(env, deadline)
    assert monotonic() < deadline + 0.15
    assert len(closed) == 1 and closed[0].cancelled() and writer.cancelled()
    db.close.assert_called_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize("restored", [False, True], ids=["producer", "restored"])
async def test_reddit_near_expiry_does_not_start_writer(tmp_path, monkeypatch, restored):
    inputs = Mock(side_effect=AssertionError("drain reserve spent on work"))
    monkeypatch.setattr(reddit, "_inputs", inputs)
    checkpoint, output = tmp_path / "checkpoint", tmp_path / "output"
    deadline = monotonic() + reddit._DRAIN_SECONDS / 2
    with pytest.raises(TimeoutError, match="Reddit checkpoint deadline"):
        if restored:
            await reddit.restore_reddit_checkpoint(
                None, None, producer_request=None, producer_pid=1, checkpoint_dir=checkpoint,
                expected_digest="0" * 64, child_dir=output, deadline=deadline,
            )
        else:
            await reddit.produce_reddit_checkpoint(
                None, None, output, checkpoint_dir=checkpoint, deadline=deadline,
            )
    inputs.assert_not_called()
    assert not output.exists() and not checkpoint.exists()
