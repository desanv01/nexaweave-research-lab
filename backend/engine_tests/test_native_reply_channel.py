"""Exercise the owned reply path using the installed OASIS queue and store."""

import asyncio
from contextlib import closing
from time import monotonic
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize("paired", [False, True])
def test_native_reply_routing_and_cancellation(tmp_path, monkeypatch, paired):
    monkeypatch.chdir(tmp_path)
    from app.services.native_paired_rounds import PairedWriterChannel
    from app.services.native_reddit_checkpoint import _idle
    from app.services.native_reply_channel import NativeReplyChannel

    async def exchange():
        channel = PairedWriterChannel() if paired else NativeReplyChannel()
        platform = SimpleNamespace(channel=channel, db=SimpleNamespace(in_transaction=False))
        ids = []
        for actor in range(4):
            request = (actor, None, "refresh")
            key = await channel.write_to_receive_queue(request)
            assert await channel.receive_from() == (key, request)
            ids.append(key)
        assert len(set(ids)) == 4
        replies = [(key, actor, {"success": True}) for actor, key in enumerate(ids)]
        await channel.send_to(replies[0])
        assert await channel.read_from_send_queue(ids[0]) is replies[0]

        readers = [asyncio.create_task(channel.read_from_send_queue(key)) for key in ids[1:]]
        await asyncio.sleep(0)
        with pytest.raises(ValueError, match="pending"):
            await _idle(platform)
        with pytest.raises(RuntimeError, match="duplicate"):
            await channel.read_from_send_queue(ids[1])
        await channel.send_to(replies[2])
        await asyncio.sleep(0)
        # One event loop turn is enough, even with other pending requests.
        assert readers[1].done() and readers[1].result() is replies[2]
        assert not readers[0].done() and not readers[2].done()
        readers[0].cancel()
        with pytest.raises(asyncio.CancelledError):
            await readers[0]
        await channel.send_to(replies[1])
        assert await channel.send_dict.keys() == [ids[1]]
        assert await channel.read_from_send_queue(ids[1]) is replies[1]

        # Cancellation after notification must leave the unconsumed reply
        # visible, too. The checkpoint fence must never see a false drain.
        await channel.send_to(replies[3])
        readers[2].cancel()
        with pytest.raises(asyncio.CancelledError):
            await readers[2]
        assert await channel.send_dict.keys() == [ids[3]]
        with pytest.raises(ValueError, match="pending"):
            await _idle(platform)
        assert await channel.read_from_send_queue(ids[3]) is replies[3]
        await _idle(platform)

    asyncio.run(asyncio.wait_for(exchange(), 2))


def test_reddit_owned_preset_matches_installed_default(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    import oasis
    from app.services.native_reddit_checkpoint import _PRESET
    from app.services.native_reply_channel import NativeReplyChannel, reddit_platform

    default = oasis.make(agent_graph=None, platform=oasis.DefaultPlatformType.REDDIT,
                         database_path=str(tmp_path / "default.db"), semaphore=1)
    with closing(default.platform.db):
        path = str(tmp_path / "owned.db")
        platform = reddit_platform(path)
        with closing(platform.db):
            owned = oasis.make(agent_graph=None, platform=platform, database_path=path, semaphore=1)
            assert owned.platform_type == default.platform_type == oasis.DefaultPlatformType.REDDIT
            assert owned.channel is platform.channel and type(owned.channel) is NativeReplyChannel
            assert platform.recsys_type == default.platform.recsys_type
            for name, value in _PRESET.items():
                assert getattr(platform, name) == getattr(default.platform, name) == value


def test_reddit_expired_deadline_stops_before_opening_inputs(tmp_path, monkeypatch):
    from app.services import native_reddit_checkpoint as native

    def unexpected(*args):
        pytest.fail("expired command must not touch preparation")

    monkeypatch.setattr(native, "_inputs", unexpected)
    with pytest.raises(TimeoutError):
        asyncio.run(native.produce_reddit_checkpoint(
            None, None, tmp_path / "producer", checkpoint_dir=None, deadline=monotonic() - 1))
    with pytest.raises(TimeoutError):
        asyncio.run(native.restore_reddit_checkpoint(
            None, None, producer_request=None, producer_pid=1, expected_digest=None,
            checkpoint_dir=None, child_dir=tmp_path / "restored", deadline=monotonic() - 1))
    assert not (tmp_path / "producer").exists() and not (tmp_path / "restored").exists()
