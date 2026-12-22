"""How a booking that is still starting can end. Run: python -m unittest discover tests"""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.update(GUILD="1", CHANNEL_ID="2", MAX_BOOKABLE="5", WEBHOOK_PORT="3000", PROVIDER="", PROVIDER_NAME="")
sys.path.insert(0, str(Path(__file__).parent.parent))

import main  # noqa: E402

BOOKING = 77


def text(call):
    return call.kwargs["embed"].description


class Starting(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        main.booker.clear()
        main.BookingAmount = 0
        self.now = datetime(2026, 12, 22, 6, tzinfo=timezone.utc)
        self.msg = AsyncMock()
        self.interaction = MagicMock(created_at=self.now)
        self.interaction.user = SimpleNamespace(id=5, send=AsyncMock())
        self.interaction.response.defer = AsyncMock()
        self.interaction.followup.send = AsyncMock(return_value=self.msg)
        self.channel = AsyncMock()
        self.on_sleep = lambda: None
        self.api = SimpleNamespace(
            CreateMatchaBooking=AsyncMock(side_effect=self.create),
            manualDetailsCheck=AsyncMock(return_value=None),
            StopMatchaBooking=AsyncMock())

    async def create(self, *_):
        self.now += timedelta(minutes=1)  # v1 needs a while to make the server
        return 200, SimpleNamespace(json=lambda: {"booking": {"bookingID": BOOKING}})

    async def sleep(self, seconds):
        self.now += timedelta(seconds=seconds)
        self.assertLess(self.now - self.interaction.created_at, timedelta(minutes=20), "never gave up")
        result = self.on_sleep()
        if result is not None:
            await result

    async def book(self):
        with patch.object(main, "api", self.api), patch.object(main.asyncio, "sleep", self.sleep), \
                patch.object(main.discord.utils, "utcnow", lambda: self.now), \
                patch.object(main.client, "fetch_channel", AsyncMock(return_value=self.channel)):
            await main.book.callback(self.interaction, "sgp")

    async def test_gives_up_while_discord_still_accepts_edits(self):
        await self.book()
        waited = self.now - self.interaction.created_at
        self.assertGreater(waited, timedelta(minutes=13))
        # Checking once more can take 40 seconds, and edits stop at 15 minutes.
        self.assertLess(waited, timedelta(minutes=14, seconds=15))
        self.api.StopMatchaBooking.assert_awaited_once_with(BOOKING)
        self.assertIn("timed out", text(self.msg.edit.call_args))
        self.assertEqual(main.BookingAmount, 0)

    async def test_server_that_could_not_start(self):
        ended = []

        def end_once():
            if not ended:
                ended.append(True)
                return main.ServerIsEmpty(5, BOOKING)

        self.on_sleep = end_once
        await self.book()
        self.api.StopMatchaBooking.assert_not_awaited()
        self.assertIn("could not be started", text(self.msg.edit.call_args))
        self.assertIn("could not be started", text(self.channel.send.call_args))
        self.assertEqual((main.booker, main.BookingAmount), ({}, 0))

    async def test_empty_server_keeps_its_message(self):
        self.on_sleep = lambda: main.booker[BOOKING].setStatus("started")
        await self.book()
        with patch.object(main.client, "fetch_channel", AsyncMock(return_value=self.channel)):
            await main.ServerIsEmpty(5, BOOKING)
        self.assertIn("inactivity", text(self.channel.send.call_args))


if __name__ == "__main__":
    unittest.main()
