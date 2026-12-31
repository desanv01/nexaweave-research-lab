"""Owned OASIS channels with one notification per waiting native action."""

import asyncio

from oasis.social_platform.channel import Channel


class NativeReplyChannel(Channel):
    """Keep the native requests, IDs and reply store, avoiding 100 ms polling."""

    def __init__(self):
        super().__init__()
        self._readers = {}

    async def pending_replies(self):
        return bool(self._readers or await self.send_dict.keys())

    async def send_to(self, message):
        await super().send_to(message)
        reader = self._readers.get(message[0])
        if reader is not None and not reader.done():
            reader.set_result(None)

    async def read_from_send_queue(self, message_id):
        if message_id in self._readers:
            raise RuntimeError("duplicate native reply reader")
        # Register before checking the store. A prequeued or racing reply is
        # consumed exactly once. Cancellation leaves late replies in send_dict
        # for the native idle/checkpoint checks to see.
        ready = asyncio.get_running_loop().create_future()
        self._readers[message_id] = ready
        try:
            message = await self.send_dict.pop(message_id, None)
            if message is None:
                await ready
                message = await self.send_dict.pop(message_id, None)
            if message is None or message[0] != message_id:
                raise RuntimeError("missing or mismatched native reply")
            return message
        finally:
            del self._readers[message_id]


def reddit_platform(db_path):
    """Use the pinned OasisEnv Reddit preset with our owned channel."""
    from oasis.social_platform.platform import Platform

    return Platform(db_path=db_path, channel=NativeReplyChannel(), recsys_type="reddit",
                    allow_self_rating=True, show_score=True, max_rec_post_len=100,
                    refresh_rec_post_count=5)
