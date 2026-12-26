from aiohttp import web
import json
import asyncio
from discord.ext import commands
from datetime import datetime
import os
from dotenv import load_dotenv
from logging_config import setup_logger
from logging import Logger

load_dotenv()
logger: Logger = setup_logger()

WEBHOOK_PORT = int(os.getenv("WEBHOOK_PORT"))

#
#   CREDITS: https://gist.github.com/crrapi/c8465f9ce8b579a8ca3e78845309b832?permalink_comment_id=3431065#gistcomment-3431065
#   Not going to lie, i have no idea how to tackle with this until searching it up
#

class WebhookServer(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.site = None

        self.booker = None
        self.sendServerDetails = None
        self.ServerIsEmpty = None
    
    def set_globals(self, booker_dict, send_server_details_func, server_is_empty_func):
        """Set global variables from main.py to avoid circular imports"""
        self.booker = booker_dict
        self.sendServerDetails = send_server_details_func
        self.ServerIsEmpty = server_is_empty_func

    async def webhook_handler(self, request):
        """Handle incoming POST requests to the webhook endpoint"""
        try:
            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            
            logger.info("Webhook POST received at %s", timestamp)
            logger.debug("Webhook headers: %s", dict(request.headers))
            
            # Validate bearer token if configured
            expected_bearer = os.getenv("WEBHOOK_BEARER")
            if expected_bearer:
                auth_header = request.headers.get("Authorization", "")
                if not auth_header.startswith("Bearer "):
                    logger.warning("Webhook request missing Authorization header")
                    return web.json_response({"error": "Unauthorized"}, status=401)
                
                provided_token = auth_header[7:]  # Remove "Bearer " prefix
                if provided_token != expected_bearer:
                    logger.warning("Webhook request with invalid bearer token")
                    return web.json_response({"error": "Unauthorized"}, status=401)
            
            # Webhook will receives JSON
            data = await request.json()
            logger.debug("Webhook JSON: %s", json.dumps(data, indent=2))

            await self.checkout_bookable(data)
            
            return web.json_response({"message": "Webhook received"})
            
        except Exception:
            logger.exception("Error processing webhook request")
            return web.json_response({"error": "Internal server error"}, status=500)

    async def health_handler(self, request):
        return web.json_response({"status": "healthy"})


    async def checkout_bookable(self, data):
        """
        Process the incoming webhook data.
        
        Args:
            data (dict): The JSON data received from the webhook.
        """
        bookingid = int(data.get("bookingID"))

        # Check if booking exists in our records and isn't one that has already been delivered
        if bookingid not in self.booker:
            logger.warning("Received webhook for unknown/duplicated booking ID: %s", bookingid)
            return

        booked = self.booker[bookingid] # keep the object: the booking can end while we wait or send

        # The API repeats this webhook after 30 seconds, and stops when it gets an answer. So a repeat
        # waits for the message that is being sent: if that one fails, the repeat has to deliver it
        if data.get("status") == "started":
            await booked.waitWhileSending()
            if self.booker.get(bookingid) is not booked:
                return

        # requires the received json to be started and status for the booker is starting
        if data.get("status") == "started" and booked.getStatus() == "starting":
            serverDetails = data.get("details", {})
            details = {
                "address": serverDetails.get("address"),
                "port": serverDetails.get("port"),
                "stv_port": serverDetails.get("stv_port"),
                "sdr_ipv4": serverDetails.get("sdr_ipv4"),
                "sdr_port": serverDetails.get("sdr_port"),
                "sv_password": serverDetails.get("sv_password"),
                "instance": data.get("instance"),
                "region": booked.getRegion(),
                "bookingid": bookingid
            }

            await booked.deliver(self.booker, self.sendServerDetails(
                booked.getDiscordID(),
                booked.getMessageObject(),
                details
            ))

            logger.info("Booking %s started for user %s", bookingid, booked.getDiscordID())

        # If received duplicated webhook, ignore
        elif data.get("status") == "started":
            return
        
        else:
            # Check if booking still exists before processing server empty notification
            if bookingid in self.booker:
                await self.ServerIsEmpty(self.booker[bookingid].getDiscordID(), bookingid, data.get("reason"))
            else:
                logger.warning("Received server empty webhook for unknown/expired booking ID: %s", bookingid)

    @web.middleware
    async def error_middleware(self, request, handler):
        """Middleware to handle protocol errors and HTTP/2 requests"""
        try:
            # Check for HTTP/2 PRI method (HTTP/2 preface)
            if request.method == "PRI":
                logger.warning("Rejected HTTP/2 request from %s", request.remote)
                return web.Response(status=505, text="HTTP/2 not supported")
            
            response = await handler(request)
            return response
        except web.HTTPException as ex:
            raise
        except Exception:
            logger.exception("Error in middleware processing request")
            return web.json_response({"error": "Internal server error"}, status=500)

    async def webserver(self):
        """Start the aiohttp web server"""
        app = web.Application(middlewares=[self.error_middleware])
        app.router.add_post('/webhook', self.webhook_handler)
        app.router.add_get('/health', self.health_handler)
        
        runner = web.AppRunner(app)
        await runner.setup()
        self.site = web.TCPSite(runner, '0.0.0.0', WEBHOOK_PORT)
        await self.bot.wait_until_ready()
        logger.info("Starting webhook server on port %s", WEBHOOK_PORT)
        logger.info("Health endpoint available at: http://localhost:%s/health", WEBHOOK_PORT)
        await self.site.start()

    def cog_unload(self):
        """Cleanup when cog is unloaded"""
        if self.site:
            asyncio.ensure_future(self.site.stop())

async def setup(bot):
    """Setup function for the cog"""
    webhook_cog = WebhookServer(bot)
    await bot.add_cog(webhook_cog)
    bot.loop.create_task(webhook_cog.webserver())
    return webhook_cog
