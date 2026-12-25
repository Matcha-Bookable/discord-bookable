# literally the only time i think oop is useful
import asyncio
from requests import Response
from discord import WebhookMessage

class booking:
    """
    Represents a booking by user.
    """
    
    def __init__(self, discordid: int, bookingid: int, region: str, msg: WebhookMessage):
        self.discordID = discordid
        self.bookingID = bookingid
        self.region = region
        self.msg = msg

        self.status = "starting" # type: str
        self.idle = asyncio.Event() # not set while the server details are on their way to the player
        self.idle.set()
    
    def setStatus(self, status: str):
        self.status = status

    def getStatus(self):
        return self.status

    def isSending(self):
        return not self.idle.is_set()

    async def waitWhileSending(self):
        while self.isSending(): # again, because another one who waited may be sending now
            await self.idle.wait()

    async def deliver(self, booker: dict, message):
        """
        Awaits the message with the server details, and sees to it that there is only one.

        The status is "started" before the message is out, because the API repeats its webhook
        when we take too long. If sending fails, the status goes back, so that a repeated
        webhook or the last check of /book can deliver the details.
        """
        self.setStatus("started")
        self.idle.clear()
        try:
            await message
        except BaseException: # also when it is cancelled
            # Meanwhile the player may have unbooked, or the server may have ended
            if self.getStatus() == "started" and booker.get(self.bookingID) is self:
                self.setStatus("starting")
            raise
        finally:
            self.idle.set()

    def getDiscordID(self):
        return self.discordID
    
    def getRegion(self):
        return self.region
    
    def getMessageObject(self):
        return self.msg
    