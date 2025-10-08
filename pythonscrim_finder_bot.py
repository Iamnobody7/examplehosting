import os
import webserver
import sqlite3
import asyncio
from datetime import datetime
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

import webserver

load_dotenv()

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
if not DISCORD_TOKEN:
    raise RuntimeError("DISCORD_TOKEN missing. Put it in a .env file or environment variables.")

# ---------- Config ----------
REGIONS = [
    "Asia", "Europe", "North America", "South America", "Oceania", "Middle East & Africa"
]
# ---------- End Config ----------

intents = discord.Intents.default()
intents.message_content = False
intents.guilds = True
intents.members = True

bot = commands.Bot(command_prefix="!", intents=intents)
tree = bot.tree

DB_PATH = "scrim_finder.db"
LOCK = asyncio.Lock()


def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
    CREATE TABLE IF NOT EXISTS teams (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        team_name TEXT UNIQUE,
        captain_id INTEGER,
        region TEXT,
        tier TEXT,
        verified INTEGER DEFAULT 0,
        proof_url TEXT,
        created_at TEXT
    )
    """)
    c.execute("""
    CREATE TABLE IF NOT EXISTS scrims (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        team_name TEXT,
        captain_id INTEGER,
        region TEXT,
        tier TEXT,
        time_text TEXT,
        created_at TEXT,
        matched INTEGER DEFAULT 0,
        match_with TEXT
    )
    """)
    conn.commit()
    conn.close()


async def add_team_to_db(team_name: str, captain_id: int, region: str, tier: str, proof_url: Optional[str], verified: int = 0):
    async with LOCK:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("""
        INSERT OR REPLACE INTO teams (team_name, captain_id, region, tier, verified, proof_url, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (team_name, captain_id, region, tier, verified, proof_url, datetime.utcnow().isoformat()))
        conn.commit()
        conn.close()


async def get_team(team_name: str):
    async with LOCK:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("SELECT team_name, captain_id, region, tier, verified, proof_url FROM teams WHERE team_name = ?", (team_name,))
        row = c.fetchone()
        conn.close()
        return row


async def add_scrim(team_name: str, captain_id: int, region: str, tier: str, time_text: str):
    async with LOCK:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("""
        INSERT INTO scrims (team_name, captain_id, region, tier, time_text, created_at, matched)
        VALUES (?, ?, ?, ?, ?, ?, 0)
        """, (team_name, captain_id, region, tier, time_text, datetime.utcnow().isoformat()))
        conn.commit()
        conn.close()


async def find_match(region: str, tier: str, time_text: str, exclude_team: str):
    async with LOCK:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("""
        SELECT id, team_name, captain_id FROM scrims
        WHERE region = ? AND tier = ? AND time_text = ? AND matched = 0 AND team_name != ?
        ORDER BY created_at ASC
        LIMIT 1
        """, (region, tier, time_text, exclude_team))
        row = c.fetchone()
        conn.close()
        return row


async def mark_matched(scrim_id: int, match_with: str):
    async with LOCK:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("UPDATE scrims SET matched = 1, match_with = ? WHERE id = ?", (match_with, scrim_id))
        conn.commit()
        conn.close()


async def list_waiting_scrims(region: Optional[str] = None, tier: Optional[str] = None):
    async with LOCK:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        sql = "SELECT team_name, time_text, region, tier, created_at FROM scrims WHERE matched = 0"
        params = []
        if region and tier:
            sql += " AND region = ? AND tier = ?"
            params.extend((region, tier))
        elif region:
            sql += " AND region = ?"
            params.append(region)
        elif tier:
            sql += " AND tier = ?"
            params.append(tier)
        c.execute(sql, params)
        rows = c.fetchall()
        conn.close()
        return rows


# ---------- Helpers ----------
def is_admin(interaction: discord.Interaction) -> bool:
    return interaction.user.guild_permissions.manage_guild


def region_choices():
    return [app_commands.Choice(name=r, value=r) for r in REGIONS]


def tier_choices():
    return [app_commands.Choice(name="T1", value="T1"), app_commands.Choice(name="T2", value="T2")]


# ---------- Slash commands ----------
@tree.command(name="help", description="Get help about Scrim Finder bot")
async def help_command(interaction: discord.Interaction):
    embed = discord.Embed(title="Scrim Finder Help", color=discord.Color.blurple())
    embed.add_field(name="/register", value="Register your team (team name, region, tier, proof for T1).", inline=False)
    embed.add_field(name="/scrim", value="Post a scrim time (automatically finds a match).", inline=False)
    embed.add_field(name="/list", value="List waiting scrims. Optional filters: region, tier.", inline=False)
    embed.add_field(name="/verify", value="Admin: verify a team as T1/T2.", inline=False)
    embed.add_field(name="/addteam", value="Admin: add or edit a team manually.", inline=False)
    await interaction.response.send_message(embed=embed, ephemeral=True)


@tree.command(name="register", description="Register your team")
@app_commands.describe(team_name="Team name (unique)", region="Team region", tier="T1 or T2")
@app_commands.choices(region=[app_commands.Choice(name=r, value=r) for r in REGIONS],
                      tier=[app_commands.Choice(name="T1", value="T1"), app_commands.Choice(name="T2", value="T2")])
async def register(interaction: discord.Interaction, team_name: str, region: str, tier: str):
    # Check if T1 -> require proof (attachment)
    proof_url = None
    # If user attached a file in the interaction, attachments are not part of the command options.
    # So instruct user to attach proof immediately after running the command if T1.
    if tier == "T1":
        # Prompt user to upload proof as attachment; accept an URL as well
        await interaction.response.send_message(
            "T1 registration requires proof of tournament wins. Reply here with your screenshot(s) or paste a link in this channel. "
            "Type `skip` to cancel registration.", ephemeral=True)
        try:
            def check(m: discord.Message):
                return m.author.id == interaction.user.id and m.channel == interaction.channel

            msg = await bot.wait_for('message', timeout=120.0, check=check)
            if msg.content.lower().strip() == "skip":
                await interaction.followup.send("Registration canceled.", ephemeral=True)
                return
            if msg.attachments:
                proof_url = msg.attachments[0].url
            else:
                # accept first URL in message or entire message as url
                proof_url = msg.content.strip()
        except asyncio.TimeoutError:
            await interaction.followup.send("Timed out waiting for proof. Registration canceled.", ephemeral=True)
            return

    # Save to DB as unverified if T1; T2 auto unverified (admin can verify)
    verified = 0
    await add_team_to_db(team_name=team_name, captain_id=interaction.user.id, region=region, tier=tier, proof_url=proof_url, verified=verified)
    await interaction.followup.send(f"Team **{team_name}** registered as **{tier}** in **{region}**. Waiting for admin verification." if tier == "T1" else f"Team **{team_name}** registered as **{tier}** in **{region}**.", ephemeral=True)


@tree.command(name="scrim", description="Post scrim availability to find a match")
@app_commands.describe(team_name="Your registered team name", region="Region", tier="Tier", time_text="Time (e.g., 2025-10-10 13:00 or 1 PM)")
@app_commands.choices(region=[app_commands.Choice(name=r, value=r) for r in REGIONS],
                      tier=[app_commands.Choice(name="T1", value="T1"), app_commands.Choice(name="T2", value="T2")])
async def scrim(interaction: discord.Interaction, team_name: str, region: str, tier: str, time_text: str):
    # Validate team exists and captain matches
    team = await get_team(team_name)
    if not team:
        await interaction.response.send_message("Team not found. Ask an admin to add it or use /register.", ephemeral=True)
        return
    stored_captain_id = team[1]
    verified_status = team[4]
    if stored_captain_id != interaction.user.id:
        await interaction.response.send_message("Only the registered team captain can post scrims for this team.", ephemeral=True)
        return
    if tier == "T1" and verified_status != 1:
        await interaction.response.send_message("Your team is not verified as T1 yet. Admin must verify your team with /verify.", ephemeral=True)
        return

    # Add scrim to DB
    await add_scrim(team_name=team_name, captain_id=interaction.user.id, region=region, tier=tier, time_text=time_text)
    # Try to find a match
    match = await find_match(region=region, tier=tier, time_text=time_text, exclude_team=team_name)
    if match:
        # match[0] = id, match[1] = other team name, match[2] = other captain id
        other_scrim_id, other_team_name, other_captain_id = match
        # mark matched
        # mark the other scrim as matched and also mark current scrim - naive approach: mark matched for other only
        await mark_matched(other_scrim_id, team_name)
        # Create a thread in the channel where command was used
        channel = interaction.channel
        thread_name = f"scrim-{team_name}-vs-{other_team_name}-{datetime.utcnow().strftime('%Y%m%d%H%M')}"
        thread = await channel.create_thread(name=thread_name, type=discord.ChannelType.public_thread, auto_archive_duration=60)
        # notify both captains
        try:
            other_member = await interaction.guild.fetch_member(other_captain_id)
        except Exception:
            other_member = None
        mention_other = other_member.mention if other_member else other_team_name
        msg = (f"Match found!\n**{team_name}** vs **{other_team_name}**\n"
               f"Time: {time_text}\nRegion: {region}\nTier: {tier}\n\n"
               f"{interaction.user.mention} and {mention_other}, this thread is created to coordinate your scrim.")
        await thread.send(msg)
        await interaction.response.send_message(f"Match found with **{other_team_name}** — a thread {thread.mention} was created.", ephemeral=True)
    else:
        await interaction.response.send_message("No immediate match found. Your scrim has been posted and will be matched when another team posts the same time/region/tier.", ephemeral=True)


@tree.command(name="list", description="List waiting scrims")
@app_commands.describe(region="Optional region filter", tier="Optional tier filter")
@app_commands.choices(region=[app_commands.Choice(name="Any", value="Any")] + [app_commands.Choice(name=r, value=r) for r in REGIONS],
                      tier=[app_commands.Choice(name="Any", value="Any"), app_commands.Choice(name="T1", value="T1"), app_commands.Choice(name="T2", value="T2")])
async def list_cmd(interaction: discord.Interaction, region: str = "Any", tier: str = "Any"):
    region_filter = None if region == "Any" else region
    tier_filter = None if tier == "Any" else tier
    rows = await list_waiting_scrims(region_filter, tier_filter)
    if not rows:
        await interaction.response.send_message("No waiting scrims found for that filter.", ephemeral=True)
        return
    lines = []
    for r in rows:
        lines.append(f"**{r[0]}** — {r[1]} — {r[2]} — {r[3]}")
    text = "\n".join(lines)
    await interaction.response.send_message(f"Waiting scrims:\n{text}", ephemeral=True)


# Admin verify
@tree.command(name="verify", description="Admin: verify a team as T1 or T2")
@app_commands.describe(team_name="Team name", tier="T1 or T2")
@app_commands.choices(tier=[app_commands.Choice(name="T1", value="T1"), app_commands.Choice(name="T2", value="T2")])
async def verify(interaction: discord.Interaction, team_name: str, tier: str):
    if not is_admin(interaction):
        await interaction.response.send_message("You must be a server admin (Manage Server) to use this.", ephemeral=True)
        return
    row = await get_team(team_name)
    if not row:
        await interaction.response.send_message("Team not found.", ephemeral=True)
        return
    # update team tier and set verified=1
    async with LOCK:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("UPDATE teams SET tier = ?, verified = 1 WHERE team_name = ?", (tier, team_name))
        conn.commit()
        conn.close()
    await interaction.response.send_message(f"Team **{team_name}** set to **{tier}** and verified.", ephemeral=True)


# Admin add team manually
@tree.command(name="addteam", description="Admin: add or edit a team manually")
@app_commands.describe(team_name="Team name", captain="Captain (member)", region="Region", tier="Tier", verified="Set verified (yes/no)", proof_url="Optional proof URL")
@app_commands.choices(region=[app_commands.Choice(name=r, value=r) for r in REGIONS],
                      tier=[app_commands.Choice(name="T1", value="T1"), app_commands.Choice(name="T2", value="T2")])
async def addteam(interaction: discord.Interaction, team_name: str, captain: discord.Member, region: str, tier: str, verified: str = "no", proof_url: Optional[str] = None):
    if not is_admin(interaction):
        await interaction.response.send_message("You must be a server admin (Manage Server) to use this.", ephemeral=True)
        return
    v = 1 if verified.lower() in ("yes", "y", "true", "1") else 0
    await add_team_to_db(team_name=team_name, captain_id=captain.id, region=region, tier=tier, proof_url=proof_url, verified=v)
    await interaction.response.send_message(f"Team **{team_name}** added/updated (verified={bool(v)}).", ephemeral=True)


# ---------- On ready ----------
@bot.event
async def on_ready():
    init_db()
    # Sync commands
    try:
        synced = await tree.sync()
        print(f"Synced {len(synced)} command(s).")
    except Exception as e:
        print("Error syncing commands:", e)
    print(f"Bot ready. Logged in as {bot.user} (ID: {bot.user.id})")


# ---------- Run ----------
webserver.keep_alive()
if __name__ == "__main__":
    bot.run(DISCORD_TOKEN)