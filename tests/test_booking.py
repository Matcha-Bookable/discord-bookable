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
import webhook  # noqa: E402

BOOKING = 77


def text(call):
    return call.kwargs["embed"].description


class Boom(Exception):
    """Raised by the test's msg.edit at the end of the waiting time."""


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
        with self.assertLogs("discord_bookable", "WARNING"):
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

    async def ended(self, reason, status="started"):
        main.booker[BOOKING] = main.booking(5, BOOKING, "sgp", self.msg)
        main.booker[BOOKING].setStatus(status)
        main.BookingAmount = 1
        with patch.object(main.client, "fetch_channel", AsyncMock(return_value=self.channel)):
            await main.ServerIsEmpty(5, BOOKING, reason)
        self.assertEqual((main.booker, main.BookingAmount), ({}, 0))
        embed = self.channel.send.call_args.kwargs["embed"]
        return embed.title, embed.description, embed.footer.text

    async def test_crashed_server_says_so(self):
        self.assertEqual(await self.ended("crashed"), (
            "**Crashed**", "Your server crashed and has been closed.\nPlease book again.", "Apologies"))

    async def test_crash_before_ready_is_not_started(self):
        # The last one: the agent knows better than the "started" the bot saw.
        for reason, status in (("crashed", "starting"), ("not_started", "starting"), ("not_started", "started")):
            with self.subTest(reason=reason, status=status):
                self.assertEqual(await self.ended(reason, status), (
                    "**Bookings**",
                    "Your server could not be started and has been closed.\nPlease try booking again.",
                    "Apologies"))

    async def test_unknown_or_missing_reason_keeps_the_empty_message(self):
        for reason in (None, "empty", "other"):
            with self.subTest(reason=reason):
                self.assertEqual(await self.ended(reason), (
                    "**Empty**",
                    "The server has been closed due to inactivity.\nThank you for using our service.",
                    "Have a nice day"))

    async def test_webhook_passes_the_reason_on(self):
        main.booker[BOOKING] = main.booking(5, BOOKING, "sgp", self.msg)
        cog = webhook.WebhookServer(None)
        server_is_empty = AsyncMock()
        cog.set_globals(main.booker, AsyncMock(), server_is_empty)
        await cog.checkout_bookable({"bookingID": BOOKING, "status": "stopping", "reason": "crashed"})
        server_is_empty.assert_awaited_once_with(5, BOOKING, "crashed")

    async def test_started_then_removed_leaves_reply_alone(self):
        def start_then_end():
            main.booker[BOOKING].setStatus("started")
            return main.ServerIsEmpty(5, BOOKING)

        self.on_sleep = start_then_end
        await self.book()
        self.assertFalse(any("could not be started" in text(c) for c in self.msg.edit.call_args_list))
        self.api.StopMatchaBooking.assert_not_awaited()
        self.assertEqual((main.booker, main.BookingAmount), ({}, 0))

    async def test_removed_during_last_check_counts_once(self):
        async def check(_bookingid):
            await main.ServerIsEmpty(5, BOOKING)
            return None

        self.api.manualDetailsCheck = AsyncMock(side_effect=check)
        await self.book()
        self.assertIn("could not be started", text(self.msg.edit.call_args))
        self.api.StopMatchaBooking.assert_not_awaited()
        self.assertEqual((main.booker, main.BookingAmount), ({}, 0))

    async def test_failed_edit_at_the_end_still_stops_the_server(self):
        def edit(*_, **kwargs):
            if "timed out" in kwargs["embed"].description:
                raise Boom()

        self.msg.edit.side_effect = edit
        with self.assertLogs("discord_bookable", "ERROR"):
            await self.book()
        self.api.StopMatchaBooking.assert_awaited_once_with(BOOKING)
        self.assertEqual((main.booker, main.BookingAmount), ({}, 0))

    async def test_reply_is_edited_before_a_slow_stop(self):
        events = []

        async def slow_stop(_bookingid):
            events.append(("stop", self.now - self.interaction.created_at))
            self.now += timedelta(minutes=5)  # the API can take minutes
            return 0

        def record_edit(*_, **kwargs):
            if "timed out" in kwargs["embed"].description:
                events.append(("edit", self.now - self.interaction.created_at))

        self.msg.edit.side_effect = record_edit
        self.api.StopMatchaBooking.side_effect = slow_stop
        with self.assertLogs("discord_bookable", "WARNING"):
            await self.book()
        self.assertEqual([name for name, _ in events], ["edit", "stop"])
        edited_after = events[0][1]
        self.assertLess(edited_after, timedelta(minutes=14, seconds=15))
        self.assertEqual(main.BookingAmount, 0)

    async def test_ended_booking_without_address_counts_once(self):
        self.api.manualDetailsCheck = AsyncMock(return_value={"status": "ended"})
        with self.assertLogs("discord_bookable", "WARNING"):
            await self.book()
        self.assertIn("timed out", text(self.msg.edit.call_args))
        self.assertEqual((main.booker, main.BookingAmount), ({}, 0))


    async def _started_during_last_check(self, answer):
        async def check(_bookingid):
            main.booker[BOOKING].setStatus("started")
            return answer

        self.api.manualDetailsCheck = AsyncMock(side_effect=check)
        with patch.object(main, "sendServerDetails", AsyncMock()) as send:
            await self.book()
        send.assert_not_awaited()
        self.api.StopMatchaBooking.assert_not_awaited()
        self.assertFalse(any("timed out" in text(c) for c in self.msg.edit.call_args_list))
        self.assertEqual(main.BookingAmount, 1)
        self.assertIn(BOOKING, main.booker)

    async def test_started_during_last_check_no_answer(self):
        await self._started_during_last_check(None)

    async def test_started_during_last_check_with_details(self):
        await self._started_during_last_check({"status": "started", "address": "192.0.2.1", "port": 27015})


if __name__ == "__main__":
    unittest.main()
