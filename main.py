import discord
from discord.ext import commands
from discord import app_commands, WebhookMessage
from discord import Embed

from datetime import datetime, timedelta
from dotenv import load_dotenv
import os
import asyncio

import api
from details import booking
from logging_config import setup_logger
from logging import Logger

load_dotenv()
logger: Logger = setup_logger()

intents = discord.Intents.all()
client = commands.Bot(command_prefix='/', intents=intents)

PROVIDER = os.getenv("PROVIDER")
PROVIDER_NAME = os.getenv("PROVIDER_NAME")
GUILD = discord.Object(int(os.getenv("GUILD")))
CHANNEL = int(os.getenv("CHANNEL_ID"))
MAX_BOOKABLE = int(os.getenv("MAX_BOOKABLE"))

# A server that has to update TF2 first can need more than ten minutes. Discord
# accepts edits to the reply for 15 minutes, counted from the command, and the
# last check below can take 40 seconds.
BOOKING_LIMIT = timedelta(minutes=13, seconds=30)

# Global variables
g_regions = {}
regions = []
booker = {}
BookingAmount = 0
choices = []


# For choices init
async def GetBookableChoices():
    global choices
    for region in regions:
        choices.append(app_commands.Choice(name=region["name"], value=region["code"]))

        # save into g_regions variable
        g_regions[region["code"]] = {
            "fullname": region["name"]
        }

        if len(choices) >= 25:  # Discord limit
            break
    return

# --------------------------------------------------- DISCORD EVENTS / COMMANDS --------------------------------------------------- #

#
#   On ready
#
@client.event
async def on_ready():
    logger.info('Logged on as %s', client.user)

    await client.tree.sync(guild=GUILD) # Sync commands

#
#   SLASHCOMMAND: /status <region:OPT>
#
@client.tree.command(name="status", description="List all of the bookable locations.", guild=GUILD)
@app_commands.choices(region=choices)
async def status(interaction: discord.Interaction, region: str = None):
    await interaction.response.defer() # might just remove this and have a placeholder

    bookings = await api.FetchBookableAvailability(PROVIDER)

    # Setup base embed
    embed = Embed(
            timestamp   = datetime.now(),
            color       = 0x4c7c2c,
            title       = f"**Status - {PROVIDER_NAME}**",
            description = f"Total Capacity: `{BookingAmount}/{MAX_BOOKABLE}` booked"
        )
    embed.set_footer(text="Regards")

    try:
        # Retrieve the quotas and occupancy of each region
        if region:
            # Show specific region if requested
            if region in bookings:
                region_data = bookings[region]
                total = region_data["quota"]
                available = region_data["available"]

                embed.add_field(
                    name=f"{region_data['name']}",
                    value=f"`{available}`/`{total}` `available`",
                    inline=True
                )

        else:
            # Show all regions
            for _, region_data in bookings.items():
                # Regions with zero quota should not appear in the embed
                if region_data["quota"] == 0:
                    continue
                
                total = region_data["quota"]
                available = region_data["available"]
                
                embed.add_field(
                    name=f"{region_data['name']}",
                    value=f"`{available}`/`{total}` `available`",
                    inline=True
                )
        
        await interaction.followup.send(content=f"<@{interaction.user.id}>", embed=embed)
        
    except Exception as e:
        logger.exception("Error in /status command")
        error_embed = Embed(
            title="Error",
            description=f"An error has occured: {str(e)}",
            color=0x7c2c4c
        )

        await interaction.followup.send(content=f"<@{interaction.user.id}>", embed=error_embed)

#
#   SLASHCOMMAND: /book <region>
#
@client.tree.command(name="book", description="Book a server in a location", guild=GUILD)
@app_commands.choices(region=choices)
async def book(interaction: discord.Interaction, region: str):
    await interaction.response.defer()

    user = interaction.user

    # ACK
    embed = Embed(
            timestamp   = datetime.now(),
            color       = 0x2c4c7c,
            title       = "**Bookings**",
            description = "Your request is being processed.\nThis message will be updated accordingly later.\nIf this message fails to update, please try again later."
        )
        
    embed.set_footer(text="Regards")
    msg = await interaction.followup.send(content=f"<@{interaction.user.id}>", embed=embed, wait=True)

    tempID = user.id # using discord snowflake as temp, unique and literally impossible to reach

    global booker, BookingAmount
    if not isinstance(booker, dict):
        booker = {}

    if tempID in booker: # If the tempID exists: the request is still being processed
        embed = Embed(
            timestamp   = datetime.now(),
            color       = 0x7c2c4c,
            title       = "**Bookings**",
            description = "You have a request being processed.\nPlease wait till it has finished."
        )
        embed.set_footer(text="Regards")
        await msg.edit(content=f"<@{interaction.user.id}>", embed=embed)
        return

    booker[tempID] = booking(None, None, None, None)  # Temporary booking object

    bookingid = None
    for b_id, b_obj in booker.items():
        if b_obj.getDiscordID() == user.id:
            embed = Embed(
                timestamp   = datetime.now(),
                color       = 0x7c2c4c,
                title       = "**Bookings**",
                description = "You have already booked a server.\nPlease unbook the server before booking a new one."
            )
            embed.set_footer(text="Regards")
            await msg.edit(content=f"<@{interaction.user.id}>", embed=embed)
            del booker[tempID]
            return
    try:
        # Send an invalid message to test if the user has DM disabled
        await user.send()

    except discord.Forbidden:
        embed = Embed(
                timestamp   = datetime.now(),
                color       = 0x7c2c4c,
                title       = "**Bookings**",
                description = "Please enable Direct Messages before booking for a server."
            )
        
        embed.set_footer(text="Apologies")
        await msg.edit(content=f"<@{interaction.user.id}>", embed=embed)
        del booker[tempID]
        return
    
    except discord.HTTPException:
        # Has DM enabled
        pass

    # Check if it exceeds the MAX_BOOKABLE
    if BookingAmount >= MAX_BOOKABLE:
        embed = Embed(
            timestamp   = datetime.now(),
            color       = 0x7c2c4c,
            title       = "**Bookings**",
            description = "The total server capacity has been reached.\nPlease try again later."
        )
        embed.set_footer(text="Apologies")
        await msg.edit(content=f"<@{interaction.user.id}>", embed=embed)
        del booker[tempID]
        return

    # Create the request in the background
    status, data = await api.CreateMatchaBooking(str(user.id), region, PROVIDER) # Attempt to book

    del booker[tempID]

    match status:
        case 200:
            # Successful
            embed = Embed(
                timestamp   = datetime.now(),
                color       = 0x2c4c7c,
                title       = "**Bookings**",
                description = "Your server is being booked, this may take some time.\nServer details will be sent to you via private message."
            )
            embed.set_footer(text="Have fun")
            await msg.edit(content=f"<@{interaction.user.id}>", embed=embed)

        case 301:
            # Duplicated (Tried booking from 2 different bots with the same Backend)
            embed = Embed(
                timestamp   = datetime.now(),
                color       = 0x7c2c4c,
                title       = "**Bookings**",
                description = "You have a separate booking currently.\nPlease unbook from the other bookable before attempting."
            )
            embed.set_footer(text="Regards")
            await msg.edit(content=f"<@{interaction.user.id}>", embed=embed)
            return
        
        case 302:
            # The region is full
            embed = Embed(
                timestamp   = datetime.now(),
                color       = 0x7c2c4c,
                title       = "**Bookings**",
                description = "This region has no available servers.\nPlease try again later."
            )
            embed.set_footer(text="Apologies")
            await msg.edit(content=f"<@{interaction.user.id}>", embed=embed)
            return
        
        case 0:
            # API configuration error or connection failure
            embed = Embed(
                timestamp   = datetime.now(),
                color       = 0x7c2c4c,
                title       = "**Bookings**",
                description = "Service temporarily unavailable.\nThis could be due to a configuration issue or network problem.\nPlease try again later or contact the admins."
            )
            embed.set_footer(text="Apologies")
            await msg.edit(content=f"<@{interaction.user.id}>", embed=embed)
            return
        
        case _:
            # Unknown issue, most likely backend status 500
            embed = Embed(
                timestamp   = datetime.now(),
                color       = 0x7c2c4c,
                title       = "**Bookings**",
                description = "An Interal Server Errors has occured.\nPlease try again later."
            )
            embed.set_footer(text=f"Status Code: {status}")
            await msg.edit(content=f"<@{interaction.user.id}>", embed=embed)
            return

    # Store the datas
    response_data = data.json()
    bookingid = response_data.get("booking", {}).get("bookingID")

    if not isinstance(booker, dict):
        booker = {}
    booker[bookingid] = booking(user.id, bookingid, region, msg)
    BookingAmount += 1

    #
    #   DISCORD INTERACTION WEBHOOK TOKEN IS ONLY VALID FOR 15 MINUTES!!!!!
    #

    # timeout for webhook
    timeout = False
    booked = booker[bookingid] # keep the object: /unbook or a closing server can remove it while we wait
    while True:
        if bookingid not in booker: # removed while we waited, see ServerIsEmpty and /unbook
            if booked.getStatus() == "starting": # it never started, so tell the player
                embed = Embed(
                    timestamp   = datetime.now(),
                    color       = 0x7c2c4c,
                    title       = "**Bookings**",
                    description = "The server could not be started.\nPlease try booking again."
                )
                embed.set_footer(text=f"Apologies ({region.upper()})")
                await msg.edit(content=f"<@{interaction.user.id}>", embed=embed)
            break
        elif booked.isSending(): # "started" already, but if sending fails it is up to us again
            pass
        elif booked.getStatus() == "started": # webhook went through
            break
        elif booked.getStatus() == "starting" and timeout:
            # We should perform one last fetch in case there were issues delivering the webhook
            details = await api.manualDetailsCheck(bookingid)
            if bookingid not in booker or booked.getStatus() != "starting":
                # removed or started during the check: the top of the loop handles both
                continue
            if details and details.get("address"):
                await booked.deliver(booker, sendServerDetails(user.id, booked.getMessageObject(), details))
                break
            else:
                logger.warning("BookingID: %s's webhook and manual check were not successful...", bookingid)

                # Count the booking as gone first, then tell the player (stopping the server can take
                # minutes, and Discord only accepts the edit for 15 minutes), then stop the server
                del booker[bookingid]
                BookingAmount -= 1

                embed = Embed(
                    timestamp   = datetime.now(),
                    color       = 0x7c2c4c,
                    title       = "**Bookings**",
                    description = "The request has timed out.\nPlease try booking again later."
                )
                embed.set_footer(text=f"Apologies ({region.upper()})")
                try:
                    await msg.edit(content=f"<@{interaction.user.id}>", embed=embed)
                except Exception:
                    logger.exception("BookingID: %s could not edit the reply after the timeout", bookingid)

                # Stop the server in every case, even when the edit failed
                await api.StopMatchaBooking(bookingid)
                break

        elif timeout: # future proof heh
            break

        # Wait 10 seconds before checking
        await asyncio.sleep(10)
        
        if discord.utils.utcnow() - interaction.created_at > BOOKING_LIMIT:
            timeout = True

#
#   SLASHCOMMAND: /unbook
#
@client.tree.command(name="unbook", description="Unbook your server", guild=GUILD)
async def unbook(interaction: discord.Interaction):
    await interaction.response.defer()

    user = interaction.user

    embed = Embed(
        timestamp   = datetime.now(),
        color       = 0x2c4c7c,
        title       = "**Bookings**",
        description = "Your unbook request is being processed.\nThis message will be updated accordingly later.\nIf this message fails to update, please try again later."
    )
    embed.set_footer(text="Regards")
    msg = await interaction.followup.send(content=f"<@{interaction.user.id}>", embed=embed, wait=True)

    global booker, BookingAmount
    if not isinstance(booker, dict):
        booker = {}

    bookingid = None
    for b_id, b_obj in booker.items():
        if b_obj.getDiscordID() == user.id:
            bookingid = b_id
            break

    if bookingid is None:
        embed = Embed(
            timestamp   = datetime.now(),
            color       = 0x7c2c4c,
            title       = "**Bookings**",
            description = "You haven't booked a server yet.\nPlease book a server first."
        )
        embed.set_footer(text="Regards")
        await msg.edit(content=f"<@{interaction.user.id}>", embed=embed)
        return

    if booker[bookingid].getStatus() == "unbooking": # an unbook request is being processed
        embed = Embed(
            timestamp   = datetime.now(),
            color       = 0x7c2c4c,
            title       = "**Bookings**",
            description = "Your server is being closed right now.\nPlease wait for it to finish."
        )
        embed.set_footer(text="Regards")
        await msg.edit(content=f"<@{interaction.user.id}>", embed=embed)
        return
    
    elif booker[bookingid].getStatus() == "starting": # the server is starting
        embed = Embed(
            timestamp   = datetime.now(),
            color       = 0x7c2c4c,
            title       = "**Bookings**",
            description = "You may close the server after it has started.\nPlease wait for it to finish."
        )
        embed.set_footer(text="Regards")
        await msg.edit(content=f"<@{interaction.user.id}>", embed=embed)
        return

    booker[bookingid].setStatus("unbooking")

    status = await api.StopMatchaBooking(bookingid)

    if status == 200 or status == 404: # Sometimes i lose tracking lol
        embed = Embed(
            timestamp   = datetime.now(),
            color       = 0x4c7c2c,
            title       = "**Bookings**",
            description = "Your server has been closed.\nThank you for using our service."
        )
        embed.set_footer(text="Have a nice day")
        await msg.edit(content=f"<@{interaction.user.id}>", embed=embed)

    elif status == 409: # Server is being closed by the backend
        embed = Embed(
            timestamp   = datetime.now(),
            color       = 0x7c2c4c,
            title       = "**Bookings**",
            description = "Your server is being closed.\nPlease wait till it has finished."
        )
        embed.set_footer(text="Regards")
        await msg.edit(content=f"<@{interaction.user.id}>", embed=embed)
        return

    else:
        embed = Embed(
            timestamp   = datetime.now(),
            color       = 0x7c2c4c,
            title       = "**Bookings**",
            description = f"An Internal Server Error has occured.\nPlease try again later or contact the admins.\nThis will usually be automatically resolved in a while."
        )

        embed.set_footer(text=f"Status Code: {status}")
        await msg.edit(content=f"<@{interaction.user.id}>", embed=embed)

    if bookingid in booker: # garbage collect
        del booker[bookingid]
        BookingAmount -= 1

#
#   FUNCTION: Manually triggered to deliever the server details
#
async def sendServerDetails(userid: int, msg: WebhookMessage, details: dict):
    connectString = f"connect {details["address"]}:{details["port"]}; password \"{details["sv_password"]}\""
    sdrString = f"connect {details["sdr_ipv4"]}:{details["sdr_port"]}; password \"{details["sv_password"]}\""
    stvString = f"connect {details["address"]}:{details["stv_port"]}"
    instanceName = details["instance"]
    region = f"{g_regions[details["region"]]["fullname"]} ({details["region"].upper()})"
    # Should probably turn this into an environment variable instead in the future
    reminder = "Please enter the server first to obtain the host status.\nUse `!host` as the host to control the functionalities of the server (Maps, Config etc).\n\nUse `!votemenu` to change configs and maps.\nUse `!sdr` to receive SDR connect string in-game.\nServer will close if there are less than 2 players for 4 minutes."

    # Send DM embed to user
    embed_dm = Embed(
        timestamp   = datetime.now(),
        color       = 0x4c7c2c,
        title       = "**Bookings**",
        description = "Your server is ready!"
    )
    embed_dm.set_footer(text="Have fun")

    embed_dm.add_field(
            name="Connect String",
            value=f"```{connectString}```",
            inline=False
        )
    
    embed_dm.add_field(
            name="SDR Connect String",
            value=f"```{sdrString}```",
            inline=False
        )
    
    embed_dm.add_field(
            name="SourceTV Details",
            value=f"```{stvString}```",
            inline=False
        )
    
    embed_dm.add_field(
            name="Server (ID)",
            value=f"`{instanceName} ({details["bookingid"]})`",
            inline=True
        )
    
    embed_dm.add_field(
            name="Provider",
            value=f"`{PROVIDER_NAME}`",
            inline=True
        )
    
    embed_dm.add_field(
            name="Region",
            value=f"`{region}`",
            inline=True
        )
    
    embed_dm.add_field(
            name="Reminder",
            value=f"{reminder}",
            inline=False
        )
    
    
    user = client.get_user(userid)
    if user is None:
        user = await client.fetch_user(userid) # backup
    
    await user.send(embed=embed_dm)

    # Confirmation embed
    embed = Embed(
                timestamp   = datetime.now(),
                color       = 0x4c7c2c,
                title       = "**Bookings**",
                description = "Server details have been sent to you via private message."
            )
    embed.set_footer(text=f"{g_regions[details["region"]]["fullname"]} ({details["region"].upper()})")
    try:
        await msg.edit(content=f"<@{userid}>", embed=embed)
    except Exception:
        # The player has the details, so this must not count as failed and send them again
        logger.exception("BookingID: %s could not edit the reply after sending the details", details["bookingid"])

#
#   FUNCTION: Notify the user that the server has ended and is unbooked
#
async def ServerIsEmpty(userid: int, bookingid: int, reason: str | None = None):
    neverStarted = False
    if bookingid in booker: # process the data first, prevent duplicated embed
        neverStarted = booker[bookingid].getStatus() == "starting"
        del booker[bookingid] # garbage collect
        global BookingAmount
        BookingAmount -= 1

    channel = await client.fetch_channel(CHANNEL)

    embed = Embed(
                timestamp   = datetime.now(),
                color       = 0x2c7c7c,
                title       = "**Empty**",
                description = "The server has been closed due to inactivity.\nThank you for using our service."
            )
    embed.set_footer(text="Have a nice day")

    if reason == "crashed":
        embed.title = "**Crashed**"
        embed.description = "Your server crashed and has been closed.\nPlease book again."
        embed.set_footer(text="Apologies")

    # after "crashed": a server that crashed before it was ready never started
    if neverStarted or reason == "not_started":
        embed.title = "**Bookings**"
        embed.description = "Your server could not be started and has been closed.\nPlease try booking again."
        embed.set_footer(text="Apologies")
    await channel.send(content=f"<@{userid}>", embed=embed)


# ------------------------------- STARTER ------------------------------- #

webhook_cog = None

async def setup_webhook():
    """Setup the webhook cog"""
    global webhook_cog
    from webhook import setup
    webhook_cog = await setup(client)
    
    # Set the global variables in webhook module
    webhook_cog.set_globals(booker, sendServerDetails, ServerIsEmpty)

async def run_bot():
    """Run the Discord bot"""
    logger.info("Starting Discord bot...")

    try:
        # Fetch available regions for choices
        global regions
        regions = await api.FetchBookableRegions(PROVIDER)
        
        if not regions:
            logger.error("Unable to fetch data from API.")
            raise SystemExit("API connection failed")
        
        await GetBookableChoices()
        
        if not choices:
            logger.error("Unable to create objects for choices.")
            raise SystemExit("Discord API failure (choice object)")
            
        logger.info("Successfully loaded %d regions", len(regions))
        
    except Exception as e:
        logger.error("Error during bot initialisation: %s", e)
        raise SystemExit(f"Bot initialisation failed: {e}")

    # Setup webhook cog before starting the bot
    async with client:
        await setup_webhook()
        await client.start(os.getenv("BOT_TOKEN"))

def main():
    try:
        asyncio.run(run_bot())
    except SystemExit as e:
        logger.error("Bot terminated: %s", e)
        exit(1)
    except KeyboardInterrupt:
        logger.info("Shutting down via KeyboardInterrupt")
    except Exception as e:
        logger.error("Unexpected error: %s", e, exc_info=True)
        exit(1)

if __name__ == "__main__":
    main()