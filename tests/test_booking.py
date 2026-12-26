"""How a booking that is still starting can end. Run: python -m unittest discover tests"""
import asyncio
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


class Base(unittest.IsolatedAsyncioTestCase):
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


class Starting(Base):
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


SERVER = {
    "address": "192.0.2.1", "port": 27015, "stv_port": 27020, "sdr_ipv4": "169.254.1.2", "sdr_port": 40000,
    "sv_password": "join", "instance": "sgp-x", "region": "sgp", "bookingid": BOOKING}
STARTED = {"bookingID": BOOKING, "status": "started", "instance": "sgp-x", "details": SERVER}


class Delivery(Base):
    """The message with the server details has to reach the player once."""

    def setUp(self):
        super().setUp()
        self.player = SimpleNamespace(send=AsyncMock())
        for patched in (patch.object(main.client, "get_user", lambda _: self.player),
                        patch.dict(main.g_regions, sgp={"fullname": "Singapore"})):
            patched.start()
            self.addCleanup(patched.stop)
        self.cog = webhook.WebhookServer(None)
        self.cog.set_globals(main.booker, main.sendServerDetails, main.ServerIsEmpty)

    def starting(self):
        main.booker[BOOKING] = main.booking(5, BOOKING, "sgp", self.msg)
        main.BookingAmount = 1
        return main.booker[BOOKING]

    async def slowly(self, *_, **__):
        """Plays Discord: the first message takes until the test sets self.fate."""
        self.player.send.side_effect = None
        await self.fate

    async def begin(self):
        """A webhook whose message is still being sent."""
        self.fate = asyncio.get_running_loop().create_future()
        self.player.send.side_effect = self.slowly
        sending = asyncio.create_task(self.cog.checkout_bookable(STARTED))
        await asyncio.wait([sending], timeout=0.01)
        self.player.send.assert_awaited_once()
        return sending

    async def repeat(self):
        """v1 repeats twice when it waits too long. An answer now would make it stop."""
        repeats = [asyncio.create_task(self.cog.checkout_bookable(STARTED)) for _ in range(2)]
        done, _ = await asyncio.wait(repeats, timeout=0.01)
        self.assertFalse(done, "answered before the first message was out")
        return asyncio.wait_for(asyncio.gather(*repeats, return_exceptions=True), 1)

    async def test_webhooks_at_the_same_time_send_one_message(self):
        booked = self.starting()
        sending = await self.begin()
        repeats = await self.repeat()
        self.fate.set_result(None)
        await sending
        self.assertEqual(await repeats, [None, None])
        self.player.send.assert_awaited_once()
        self.assertEqual(booked.getStatus(), "started")

    async def test_repeats_deliver_once_when_the_first_message_fails_late(self):
        booked = self.starting()
        sending = await self.begin()
        repeats = await self.repeat()
        self.fate.set_exception(Boom())
        with self.assertRaises(Boom):
            await sending
        self.assertEqual(await repeats, [None, None])
        self.assertEqual(self.player.send.await_count, 2)
        self.assertEqual(booked.getStatus(), "started")

    async def test_last_repeat_delivers_when_two_messages_fail_late(self):
        booked = self.starting()
        sending = await self.begin()
        repeats = await self.repeat()
        first, self.fate = self.fate, asyncio.get_running_loop().create_future()
        self.player.send.side_effect = self.slowly
        first.set_exception(Boom())
        with self.assertRaises(Boom):
            await sending
        await asyncio.sleep(0.01)
        self.assertEqual(self.player.send.await_count, 2)
        self.fate.set_exception(Boom())
        failed, delivered = await repeats
        self.assertIsInstance(failed, Boom)
        self.assertIsNone(delivered)
        self.assertEqual(self.player.send.await_count, 3)
        self.assertEqual(booked.getStatus(), "started")

    async def test_booking_that_ends_while_a_repeat_waits(self):
        for late in (None, Boom()):
            with self.subTest(late=late):
                self.starting()
                self.player.send.reset_mock()
                sending = await self.begin()
                repeats = await self.repeat()
                with patch.object(main.client, "fetch_channel", AsyncMock(return_value=self.channel)):
                    await asyncio.wait_for(self.cog.checkout_bookable({"bookingID": BOOKING, "status": "stopping"}), 1)
                self.fate.set_exception(late) if late else self.fate.set_result(None)
                await asyncio.wait([sending])
                self.assertEqual(sending.exception(), late)
                self.assertEqual(await repeats, [None, None])
                self.player.send.assert_awaited_once()

    async def test_booking_that_ends_right_after_the_first_message_failed(self):
        async def fail(**_):
            self.player.send.side_effect = None
            await self.fate
            # The first thing that happens after this task: before a repeat goes on
            asyncio.get_running_loop().call_soon(main.booker.clear)
            raise Boom()

        self.starting()
        with patch.object(self, "slowly", fail):
            sending = await self.begin()
        repeats = await self.repeat()
        self.fate.set_result(None)
        with self.assertRaises(Boom):
            await sending
        self.assertEqual(await repeats, [None, None])
        self.player.send.assert_awaited_once()

    async def test_failed_message_is_sent_by_a_repeat(self):
        booked = self.starting()
        self.player.send.side_effect = [Boom(), None]
        with self.assertRaises(Boom): # v1 gets an error and repeats
            await self.cog.checkout_bookable(STARTED)
        self.assertEqual(booked.getStatus(), "starting")
        await self.cog.checkout_bookable(STARTED)
        await self.cog.checkout_bookable(STARTED)
        self.assertEqual(self.player.send.await_count, 2)
        self.assertEqual(booked.getStatus(), "started")

    async def test_message_that_is_cancelled_is_sent_by_a_repeat(self):
        booked = self.starting()
        sending = await self.begin()
        sending.cancel() # aiohttp can do that when v1 no longer waits for the answer
        await asyncio.wait([sending])
        self.assertEqual(booked.getStatus(), "starting")
        await self.cog.checkout_bookable(STARTED)
        self.assertEqual(self.player.send.await_count, 2)
        self.assertEqual(booked.getStatus(), "started")

    async def test_reply_that_cannot_be_edited_sends_no_second_message(self):
        booked = self.starting()
        self.msg.edit.side_effect = Boom()
        with self.assertLogs("discord_bookable", "ERROR"):
            await self.cog.checkout_bookable(STARTED)
        await self.cog.checkout_bookable(STARTED)
        self.player.send.assert_awaited_once()
        self.assertEqual(booked.getStatus(), "started")

    async def test_manual_delivery_counts_as_started(self):
        self.api.manualDetailsCheck = AsyncMock(return_value=SERVER)
        await self.book()
        self.api.StopMatchaBooking.assert_not_awaited()
        await self.cog.checkout_bookable(STARTED)
        self.player.send.assert_awaited_once()
        with patch.object(main.client, "fetch_channel", AsyncMock(return_value=self.channel)):
            await self.cog.checkout_bookable({"bookingID": BOOKING, "status": "stopping", "reason": "crashed"})
        self.assertIn("crashed", text(self.channel.send.call_args))

    async def test_webhook_during_the_manual_delivery(self):
        async def send(**_):
            self.player.send.side_effect = None
            self.webhook = asyncio.create_task(self.cog.checkout_bookable(STARTED))
            await asyncio.wait([self.webhook], timeout=0.01)

        self.player.send.side_effect = send
        self.api.manualDetailsCheck = AsyncMock(return_value=SERVER)
        await self.book()
        await asyncio.wait_for(self.webhook, 1)
        self.player.send.assert_awaited_once()

    async def test_book_goes_on_when_the_message_fails_late(self):
        waits = []

        async def on_sleep():
            waits.append(True)
            if len(waits) == 1:
                self.sending = await self.begin()
            elif len(waits) == 4:
                self.fate.set_exception(Boom())
                with self.assertRaises(Boom):
                    await self.sending

        self.on_sleep = on_sleep
        self.api.manualDetailsCheck = AsyncMock(return_value=SERVER)
        await self.book()
        self.assertEqual(self.player.send.await_count, 2)
        self.assertEqual(main.booker[BOOKING].getStatus(), "started")
        self.api.StopMatchaBooking.assert_not_awaited()

    async def test_book_waits_for_a_message_that_is_still_sent_at_the_end(self):
        async def on_sleep():
            if self.now - self.interaction.created_at > timedelta(minutes=14):
                if not self.fate.done():
                    self.fate.set_result(None)
                    await self.sending
            elif self.now - self.interaction.created_at > timedelta(minutes=13) and not self.sending:
                self.sending = await self.begin()

        self.sending = None
        self.on_sleep = on_sleep
        await self.book()
        self.player.send.assert_awaited_once()
        self.api.manualDetailsCheck.assert_not_awaited()
        self.assertIn("sent to you", text(self.msg.edit.call_args))

    async def test_server_that_ends_while_the_message_is_sent(self):
        async def on_sleep():
            sending = await self.begin()
            await self.cog.checkout_bookable({"bookingID": BOOKING, "status": "stopping", "reason": "crashed"})
            self.fate.set_exception(Boom())
            with self.assertRaises(Boom):
                await sending

        self.on_sleep = on_sleep
        await self.book()
        self.assertIn("crashed", text(self.channel.send.call_args))
        self.assertFalse(any("could not be started" in text(c) for c in self.msg.edit.call_args_list))
        self.assertEqual((main.booker, main.BookingAmount), ({}, 0))

    async def test_unbook_while_the_message_is_sent(self):
        booked = self.starting()
        sending = await self.begin()
        booked.setStatus("unbooking")
        self.fate.set_exception(Boom())
        with self.assertRaises(Boom):
            await sending
        self.assertEqual(booked.getStatus(), "unbooking")


if __name__ == "__main__":
    unittest.main()
