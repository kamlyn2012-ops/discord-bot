
import time
time.sleep(20)  # Katabump DNS warm-up

# ============================
# Standard Library Imports
# ============================
import subprocess
import os
import socket
import sys
import json
import random
import uuid
import asyncio
import re
import aiohttp
from collections import defaultdict, deque
from datetime import datetime, timedelta, UTC
from pathlib import Path

socket.setdefaulttimeout(60)
libs = os.path.join(os.path.dirname(os.path.abspath(__file__)), "libs")
os.makedirs(libs, exist_ok=True)
subprocess.check_call([sys.executable, "-m", "pip", "install", "discord.py", "--target", libs, "--upgrade", "--quiet"])
if libs not in sys.path:
    sys.path.insert(0, libs)

# ============================
# Check for single instance (socket bind)
# ============================
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    s.bind(("127.0.0.1", 65432))  # choose any free port
except OSError:
    print("⚠️ Another instance is running. Exiting.")
    sys.exit(0)

# Logging startup
print(f"Bot started in process {os.getpid()}")

# ============================
# Discord Library Imports
# ============================
import discord
from discord.ext import commands
from discord.ui import View, Button, Modal, TextInput
from discord import app_commands, ButtonStyle, Interaction, AuditLogAction
from discord.ext import tasks

# ============================
# Environment Variable Loader
# ============================
from dotenv import load_dotenv

# === Load token from .env ===
load_dotenv()
"""
Environment-driven configuration.
Set these variables in a `.env` file or your environment:
 - DISCORD_TOKEN or TOKEN
 - ADMIN_IDS (comma-separated)
 - OWNER_ID, YOUR_ID, LOG_CHANNEL_ID, MM_LOG_CHANNEL_ID, MM_ALLOWED_ROLE_ID, PROFIT_ROLE_ID
 - SERVER1_ID, SERVER1_REQUIRED_ROLE_ID, SERVER2_ID, SERVER2_REQUIRED_ROLE_ID
"""

def env_int(name, default=None):
    v = os.getenv(name)
    if v is None or v == "":
        return default
    try:
        return int(v)
    except ValueError:
        return default

def env_int_list(name, default=""):
    v = os.getenv(name)
    if not v:
        v = default
    if not v:
        return []
    return [int(x.strip()) for x in str(v).split(",") if x.strip()]

TOKEN = os.getenv("DISCORD_TOKEN") or os.getenv("TOKEN")
if not TOKEN:
    raise ValueError("Bot token not found! Set DISCORD_TOKEN or TOKEN in your .env or environment")

# Admins / owner
ADMIN_IDS = env_int_list("ADMIN_IDS", "")
ADMIN_ID = ADMIN_IDS[0] if ADMIN_IDS else env_int("ADMIN_ID", None)
OWNER_ID = env_int("OWNER_ID", ADMIN_ID)
YOUR_ID = env_int("YOUR_ID", OWNER_ID)

# Channels / roles (use per-guild configuration; set env defaults to None)
LOG_CHANNEL_ID = env_int("LOG_CHANNEL_ID", None)
NOTIFY_USER_ID = env_int("NOTIFY_USER_ID", OWNER_ID)
MM_LOG_CHANNEL_ID = env_int("MM_LOG_CHANNEL_ID", None)
MM_ALLOWED_ROLE_ID = env_int("MM_ALLOWED_ROLE_ID", None)
PROFIT_ROLE_ID = env_int("PROFIT_ROLE_ID", None)

# Server specific ids and required role ids (migrate to per-guild configuration)
SERVER1_ID = env_int("SERVER1_ID", None)
SERVER1_REQUIRED_ROLE_ID = env_int("SERVER1_REQUIRED_ROLE_ID", None)
SERVER2_ID = env_int("SERVER2_ID", None)
SERVER2_REQUIRED_ROLE_ID = env_int("SERVER2_REQUIRED_ROLE_ID", None)


intents = discord.Intents.default()

# 🔥 CRITICAL — REQUIRED FOR YOUR LOGGING BOT
intents.guilds = True                # channels, roles, audit logs
intents.members = True               # joins, leaves, role updates, nick changes
intents.message_content = True       # deleted/edited message content
intents.messages = True              # message events
intents.guild_messages = True        # message events in guilds
intents.reactions = True             # optional, but you had it
intents.bans = True                  # ban / unban events
intents.invites = True               # some audit log categories
intents.presences = True             # optional but recommended
intents.typing = False               # not needed

bot = commands.Bot(command_prefix=["."], intents=intents, help_command=None)
@bot.command()
async def debugroles(ctx):
    await ctx.send(str([r.id for r in ctx.author.roles]))
# === Files / Constants ===
DATA_FILE = "profits.json"
VOUCH_FILE = "vouches.json"
PROFIT_FILE = "profits.json"
MONTHLY_FILE = "monthly_profit.json"
WARN_FILE = "warns.json"
AFK_FILE = "/home/container/afk.json"  # kept as you had
# Anti-nuke config file
ANTINUKE_CONFIG_FILE = Path("antinuke_config.json")

# Persistent per-guild configuration file (stores server-specific IDs and emojis)
GUILD_CONFIG_FILE = Path("guild_configs.json")
GUILD_CONFIGS = {}

def load_guild_configs():
    global GUILD_CONFIGS
    if GUILD_CONFIG_FILE.exists():
        try:
            with open(GUILD_CONFIG_FILE, "r", encoding="utf-8") as f:
                GUILD_CONFIGS = json.load(f)
        except Exception:
            GUILD_CONFIGS = {}
    else:
        GUILD_CONFIGS = {}
    return GUILD_CONFIGS

def save_guild_configs():
    try:
        with open(GUILD_CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(GUILD_CONFIGS, f, indent=2)
    except Exception:
        pass

def get_guild_config(guild_id: int):
    gid = str(guild_id)
    return GUILD_CONFIGS.get(gid, {})

def set_guild_config_value(guild_id: int, key: str, value):
    gid = str(guild_id)
    if gid not in GUILD_CONFIGS:
        GUILD_CONFIGS[gid] = {}
    GUILD_CONFIGS[gid][key] = value
    save_guild_configs()

# helper to resolve a configured channel id by key (falls back to None)
def resolve_channel(guild: discord.Guild, key: str):
    cfg = get_guild_config(guild.id)
    val = cfg.get("channels", {}).get(key)
    try:
        return int(val) if val else None
    except Exception:
        return None

# helper to resolve a configured role id by key
def resolve_role(guild: discord.Guild, key: str):
    cfg = get_guild_config(guild.id)
    val = cfg.get("roles", {}).get(key)
    try:
        return int(val) if val else None
    except Exception:
        return None

load_guild_configs()


# Emoji and mention helpers
def set_guild_config_item(guild_id: int, section: str, key: str, value):
    """Set a nested guild config section (e.g. 'roles' or 'channels')."""
    gid = str(guild_id)
    if gid not in GUILD_CONFIGS:
        GUILD_CONFIGS[gid] = {}
    if section not in GUILD_CONFIGS[gid] or not isinstance(GUILD_CONFIGS[gid].get(section), dict):
        GUILD_CONFIGS[gid][section] = {}
    GUILD_CONFIGS[gid][section][key] = value
    save_guild_configs()


def guild_emoji_str(guild: discord.Guild, name: str, animated: bool = False) -> str:
    """Return a guild-specific emoji string for `name`.

    Behavior:
    - If the guild config contains an entry under `emojis[name]`, return an appropriate
      string. Supported stored formats are:
    - an integer emoji ID (e.g. <emoji-id>)
      - a full custom emoji tag ("<:name:id>" or "<a:name:id>")
      - a Unicode emoji character ("✅")
    - If no mapping exists, return an empty string (no hardcoded fallbacks).
    """
    if not guild:
        return ""
    cfg = get_guild_config(guild.id)
    val = None
    try:
        val = cfg.get("emojis", {}).get(name)
    except Exception:
        val = None
    if not val:
        return ""
    # If stored as numeric id, try to resolve to custom emoji
    try:
        if isinstance(val, int) or (isinstance(val, str) and val.isdigit()):
            eid = int(val)
            emoji = discord.utils.get(guild.emojis, id=eid)
            return str(emoji) if emoji else f"<:{name}:{eid}" if not animated else f"<a:{name}:{eid}"
    except Exception:
        pass
    # If stored looks like a full emoji tag or unicode, return as-is
    return str(val)


# -------------------------
# /configure command group
# -------------------------
configure = app_commands.Group(name="configure", description="Configure server-specific roles/channels/emojis")


@configure.command(name="role")
@app_commands.describe(key="Configuration key (e.g. staff, quarantine)", role="Role to set for this key")
async def configure_role(interaction: discord.Interaction, key: str, role: discord.Role):
    if not interaction.user.guild_permissions.manage_guild and not interaction.user.guild_permissions.administrator:
        await interaction.response.send_message("You don't have permission to configure this server.", ephemeral=True)
        return
    if role.guild.id != interaction.guild.id:
        await interaction.response.send_message("That role does not belong to this server.", ephemeral=True)
        return
    set_guild_config_item(interaction.guild.id, "roles", key, role.id)
    await interaction.response.send_message(f"Saved role `{key}` → {role.mention}", ephemeral=True)


@configure.command(name="channel")
@app_commands.describe(key="Configuration key (e.g. logs, tickets)", channel="Channel to set for this key")
async def configure_channel(interaction: discord.Interaction, key: str, channel: discord.abc.GuildChannel):
    if not interaction.user.guild_permissions.manage_guild and not interaction.user.guild_permissions.administrator:
        await interaction.response.send_message("You don't have permission to configure this server.", ephemeral=True)
        return
    if channel.guild.id != interaction.guild.id:
        await interaction.response.send_message("That channel does not belong to this server.", ephemeral=True)
        return
    set_guild_config_item(interaction.guild.id, "channels", key, channel.id)
    await interaction.response.send_message(f"Saved channel `{key}` → {channel.mention}", ephemeral=True)


@configure.command(name="category")
@app_commands.describe(key="Configuration key (e.g. tickets)", category="Category to set for this key")
async def configure_category(interaction: discord.Interaction, key: str, category: discord.CategoryChannel):
    if not interaction.user.guild_permissions.manage_guild and not interaction.user.guild_permissions.administrator:
        await interaction.response.send_message("You don't have permission to configure this server.", ephemeral=True)
        return
    if category.guild.id != interaction.guild.id:
        await interaction.response.send_message("That category does not belong to this server.", ephemeral=True)
        return
    set_guild_config_item(interaction.guild.id, "categories", key, category.id)
    await interaction.response.send_message(f"Saved category `{key}` → {category.name}", ephemeral=True)


@configure.command(name="emoji")
@app_commands.describe(key="Emoji key (e.g. success, error)", emoji_input="Emoji to save (custom or unicode)")
async def configure_emoji(interaction: discord.Interaction, key: str, emoji_input: str):
    """Save an emoji mapping. Accepts custom emoji tags like <a:name:id>, a numeric id, or Unicode emoji."""
    if not interaction.user.guild_permissions.manage_guild and not interaction.user.guild_permissions.administrator:
        await interaction.response.send_message("You don't have permission to configure this server.", ephemeral=True)
        return
    # Try to parse custom emoji
    m = re.match(r"^<?a?:?([a-zA-Z0-9_]+):?(\d+)>?$", emoji_input)
    if m:
        # group 2 may be the id
        name = m.group(1)
        eid = m.group(2)
        # store numeric id (resolve at runtime)
        set_guild_config_item(interaction.guild.id, "emojis", key, int(eid))
        await interaction.response.send_message(f"Saved emoji `{key}` → <:{name}:{eid}>", ephemeral=True)
        return
    # Otherwise store the raw input (unicode emoji)
    set_guild_config_item(interaction.guild.id, "emojis", key, emoji_input)
    await interaction.response.send_message(f"Saved emoji `{key}` → {emoji_input}", ephemeral=True)


@configure.command(name="show")
async def configure_show(interaction: discord.Interaction):
    cfg = get_guild_config(interaction.guild.id)
    if not cfg:
        await interaction.response.send_message("No configuration saved for this server yet.", ephemeral=True)
        return
    # Pretty-print JSON limited to safe length
    pretty = json.dumps(cfg, indent=2)
    if len(pretty) > 1900:
        pretty = pretty[:1900] + "\n... (truncated)"
    await interaction.response.send_message(f"```{pretty}```", ephemeral=True)

# Register the configure command group with the bot tree
try:
    bot.tree.add_command(configure)
except Exception:
    pass
    


def configured_channel_mention(guild: discord.Guild, key: str, fallback_name: str) -> str:
    """Return a guild-configured channel mention for `key`, or a readable fallback prompting admin to configure it."""
    try:
        cid = resolve_channel(guild, key)
        if cid:
            ch = guild.get_channel(int(cid))
            if ch:
                return ch.mention
    except Exception:
        pass
    return f"#{fallback_name} (configure with /configure-channel {key})"

def role_mention(guild: discord.Guild, key: str) -> str:
    cfg = get_guild_config(guild.id)
    try:
        rid = cfg.get("roles", {}).get(key)
        if rid:
            return f"<@&{int(rid)}>"
    except Exception:
        pass
    return f"@{key}"

# NOTE: channel/role/owner IDs are configured via environment variables at the top
# e.g., LOG_CHANNEL_ID, OWNER_ID, MM_LOG_CHANNEL_ID, MM_ALLOWED_ROLE_ID
# ---------- JSON helper functions (single unified versions) ----------
def load_json_safe(filename):
    """Load JSON safely, return {} on error or missing file."""
    if not os.path.exists(filename):
        return {}
    try:
        with open(filename, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def save_json_safe(filename, data):
    with open(filename, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4)

# Backwards-compatible names (so other code using load_json/save_json continues to work)
load_json = load_json_safe
save_json = save_json_safe

# Simple helpers for older functions kept for context
def load_data():
    return load_json(DATA_FILE)

def save_data(data):
    save_json(DATA_FILE, data)

# ============================================================
# ROLE CHECK HELPERS (supports both servers)
# ============================================================
def has_required_role(ctx):
    if ctx.guild is None:
        return False

    # Prefer per-guild configured required role
    cfg = get_guild_config(ctx.guild.id)
    required_role_id = None
    # common keys: 'required_role', 'server_required'
    for k in ("required_role", "server_required"):
        try:
            required_role_id = int(cfg.get("roles", {}).get(k)) if cfg.get("roles", {}).get(k) else None
        except Exception:
            required_role_id = None
        if required_role_id:
            break

    # fallback to previously-set SERVER1_REQUIRED_ROLE_ID / SERVER2_REQUIRED_ROLE_ID only if set (env)
    if not required_role_id:
        if ctx.guild.id == SERVER1_ID and SERVER1_REQUIRED_ROLE_ID:
            required_role_id = SERVER1_REQUIRED_ROLE_ID
        elif ctx.guild.id == SERVER2_ID and SERVER2_REQUIRED_ROLE_ID:
            required_role_id = SERVER2_REQUIRED_ROLE_ID

    if not required_role_id:
        return False

    return any(r.id == required_role_id for r in ctx.author.roles)


def role_check():
    return commands.check(has_required_role)


# Decorator factory: require a configured role key (per-guild)
def requires_role_config(role_key: str):
    def predicate(ctx):
        if not ctx.guild:
            return False
        # resolve role id from guild config
        try:
            cfg = get_guild_config(ctx.guild.id)
            rid = cfg.get("roles", {}).get(role_key)
            if rid:
                rid = int(rid)
            else:
                # no configured role
                return False
        except Exception:
            return False
        return any(r.id == rid for r in ctx.author.roles)
    return commands.check(predicate)


def has_profit_role(ctx):
    if ctx.guild is None:
        return False
    required_role_id = PROFIT_ROLE_ID
    return discord.utils.get(ctx.author.roles, id=required_role_id) is not None


def profit_role_check():
    return commands.check(has_profit_role)


def has_add_role(ctx):
    if ctx.guild is None:
        return False

    # Same logic as has_required_role (some servers use different ids)
    ADD_SERVER1_ID = env_int("ADD_SERVER1_ID", None)
    ADD_SERVER1_REQUIRED_ROLE_ID = env_int("ADD_SERVER1_REQUIRED_ROLE_ID", SERVER1_REQUIRED_ROLE_ID)
    if ctx.guild.id == ADD_SERVER1_ID:
        required_role_ids = [ADD_SERVER1_REQUIRED_ROLE_ID]
    elif ctx.guild.id == SERVER2_ID:
        required_role_ids = [SERVER2_REQUIRED_ROLE_ID]
    else:
        required_role_ids = []

    return any(discord.utils.get(ctx.author.roles, id=r) for r in required_role_ids)


def add_role_check():
    return commands.check(has_add_role)

@bot.command()
async def search(ctx, member: discord.Member):


    # ===========================================
    # 😈 Special case: searching YOU
    # ===========================================
    if member.id == YOUR_ID:
        embed = discord.Embed(
            title="🔒 Access Denied",
            description=(
                f"{ctx.author.mention} attempted to access **{member.mention}**.\n\n"
                "> This profile is restricted.\n"
                "> Unauthorized access is not permitted."
            ),
            color=discord.Color.from_rgb(150, 0, 0)
        )

        embed.set_image(url=get_asset("screenshot_2026_07_03"))

        embed.set_thumbnail(url=get_asset("devil_flame") or "https://cdn3.emoji.gg/emojis/6666-devil-flame.gif")

        embed.set_footer(
            text="Request logged • Monitoring enabled",
            icon_url=member.display_avatar.url
        )

        await ctx.send(embed=embed)
        return

    # ===========================================
    # Normal profit search
    # ===========================================
    data = load_data()
    user_id = str(member.id)

    if user_id not in data:
        embed = discord.Embed(
            description=f"No profit data found for {member.mention}.",
            color=discord.Color.red()
        )
        await ctx.send(embed=embed)
        return

    user_data = data[user_id]
    profit = user_data.get("profit", 0)
    limit = user_data.get("limit", 0)
    history = user_data.get("history", [])

    # ===========================================
    # Limit display
    # ===========================================
    if limit == float("inf"):
        limit_display = guild_emoji_str(ctx.guild,'infinite')
        progress_bar = "████████████████████"
        percent_display = "∞"
    else:
        percent = min((profit / limit) if limit > 0 else 0, 1)
        filled = int(percent * 20)

        limit_display = f"${limit:,.2f}"
        progress_bar = "█" * filled + "░" * (20 - filled)
        percent_display = f"{percent*100:.1f}%"

    # ===========================================
    # Ranking
    # ===========================================
    sorted_users = sorted(
        data.items(),
        key=lambda x: x[1].get("profit", 0),
        reverse=True
    )

    rank = next(
        (i + 1 for i, (uid, _) in enumerate(sorted_users) if uid == user_id),
        "N/A"
    )

    # ===========================================
    # Embed
    # ===========================================
    embed = discord.Embed(
        title=f"Profit Report — {member.display_name}",
        color=discord.Color.from_rgb(255, 213, 0)
    )

    embed.set_thumbnail(url=member.display_avatar.url)

    embed.add_field(
        name="Total Profit",
        value=f"$ {profit:,.2f}",
        inline=False
    )

    embed.add_field(
        name="Profit Limit",
        value=limit_display,
        inline=False
    )

    embed.add_field(
        name="Server Rank",
        value=f"#{rank} / {len(sorted_users)}",
        inline=False
    )

    embed.add_field(
        name="Progress Toward Limit",
        value=f"{progress_bar}\n{percent_display} reached",
        inline=False
    )

    # ===========================================
    # History
    # ===========================================
    if history:
        logs = []

        for h in history[-5:]:
            try:
                user = await bot.fetch_user(int(h.get("updated_by", 0)))
                updater = user.display_name
            except:
                updater = "Unknown"

            logs.append(f"{h['timestamp']} • ${h['value']:,.2f} • {updater}")

        embed.add_field(
            name="Recent Profit Changes",
            value="\n".join(logs),
            inline=False
        )

    embed.set_footer(text=f"User ID: {member.id}")
    embed.timestamp = discord.utils.utcnow()

    await ctx.send(embed=embed)

# Profit (role-protected)
@bot.command(name="setprofit")
@profit_role_check()
async def set_profit(ctx, member: discord.Member, amount: float):
    data = load_data()
    user_id = str(member.id)
    if user_id not in data:
        data[user_id] = {"profit": 0, "limit": 0, "history": []}
    data[user_id]["profit"] = amount
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    data[user_id]["history"].append({
        "timestamp": timestamp,
        "value": amount,
        "updated_by": str(ctx.author.id)
    })
    save_data(data)
    await ctx.send(f"{ctx.author.display_name} updated profit for {member.mention} to ${amount:.2f}")


@bot.command(name="setlimit")
@profit_role_check()
async def set_limit(ctx, target: str, amount: str):
    data = load_data()

    # ---------- parse amount ----------
    is_infinity = amount.lower() in ["inf", "infinity", "∞"]

    # 🔒 Only allow specific user to set infinity
    if is_infinity and ctx.author.id != OWNER_ID:
        return await ctx.send(
            embed=discord.Embed(
                description=f"{guild_emoji_str(ctx.guild,'XXX')} Only the bot owner can set limits to infinity.",
                color=discord.Color.red()
            )
        )

    if is_infinity:
        limit_value = float("inf")
        display_amount = guild_emoji_str(ctx.guild,'infinite')
    else:
        try:
            limit_value = float(amount)
            display_amount = f"${limit_value:.2f}"
        except ValueError:
            return await ctx.send(
                embed=discord.Embed(
                    description=f"{guild_emoji_str(ctx.guild,'XXX')} Please enter a valid number or `infinity`.",
                    color=discord.Color.red()
                )
            )

    updated_members = []

    # =======================
    # USER TARGET
    # =======================
    try:
        member = await commands.MemberConverter().convert(ctx, target)

        uid = str(member.id)
        if uid not in data:
            data[uid] = {"profit": 0, "limit": 0, "history": []}

        data[uid]["limit"] = limit_value
        save_data(data)

        embed = discord.Embed(
            title=f"{guild_emoji_str(ctx.guild,'verifygolden')} Limit Updated",
            description=(
                f"**User:** {member.mention}\n"
                f"**New Limit:** {display_amount}"
            ),
            color=discord.Color.green()
        )
        embed.set_footer(text=f"Updated by {ctx.author}")

        return await ctx.send(embed=embed)

    except commands.BadArgument:
        pass  # not a member → continue to role logic

    # =======================
    # ROLE TARGET
    # =======================
    if not target.isdigit():
        return await ctx.send(
            embed=discord.Embed(
                description=f"{guild_emoji_str(ctx.guild,'XXX')} Invalid user or role ID.",
                color=discord.Color.red()
            )
        )

    role = ctx.guild.get_role(int(target))
    if not role:
        return await ctx.send(
            embed=discord.Embed(
                description=f"{guild_emoji_str(ctx.guild,'XXX')} Role not found.",
                color=discord.Color.red()
            )
        )

    # Apply logic
    for member in ctx.guild.members:
        if member.bot:
            continue

        has_role = role in member.roles
        is_highest = member.top_role.id == role.id

        # RULES
        if is_infinity:
            if not has_role:
                continue
        else:
            if not is_highest:
                continue

        uid = str(member.id)
        if uid not in data:
            data[uid] = {"profit": 0, "limit": 0, "history": []}

        data[uid]["limit"] = limit_value
        updated_members.append(member)

    # ---------- NO ONE QUALIFIED ----------
    if not updated_members:
        embed = discord.Embed(
            title="⚠ No Users Updated",
            description=(
                f"No members qualified for this action.\n\n"
                f"**Role:** {role.mention}\n"
                f"**Rule Applied:** "
                f"{'Anyone with role' if is_infinity else 'Highest role only'}"
            ),
            color=discord.Color.orange()
        )
        return await ctx.send(embed=embed)

    # ---------- SAVE & REPORT ----------
    save_data(data)

    member_list = "\n".join(m.mention for m in updated_members[:20])
    if len(updated_members) > 20:
        member_list += f"\n…and {len(updated_members) - 20} more"

    embed = discord.Embed(
        title=f"{guild_emoji_str(ctx.guild,'verifygolden')} Limit Applied",
        description=(
            f"**Role:** {role.mention}\n"
            f"**New Limit:** {display_amount}\n"
            f"**Users Updated ({len(updated_members)}):**\n{member_list}"
        ),
        color=discord.Color.green()
    )
    embed.set_footer(text=f"Updated by {ctx.author}")

    await ctx.send(embed=embed)


# ============================================================
# SERVER INFO / RULES / FAQ / TOS / MISC EMBEDS (kept intact)
# ============================================================
@bot.command(name="rule")
@requires_role_config("required_role")
async def send_rules(ctx):
    # Use configured channel mentions when available; fall back to readable placeholders
    safety_ch = configured_channel_mention(ctx.guild, 'safety_tips', 'safety-tips')
    feedback_ch = configured_channel_mention(ctx.guild, 'feedback', 'feedback')
    request_ch = configured_channel_mention(ctx.guild, 'requests', 'requests')
    report_ch = configured_channel_mention(ctx.guild, 'reports', 'reports')

    faqs = [
        ("1. What is Cross-Trading?",
         "Cross-trading refers to exchanging items, accounts, or currency between different games. "
         "Ensure your trade complies with all server rules before proceeding."),

        ("2. How Do I Trade Safely?",
         "Use a trusted middleman for high-value trades, keep all communication within the server, "
         "and verify user identities before completing any transaction."),

        ("3. How Can I Avoid Scams?",
         f"Review {safety_ch} for safety tips. Avoid rushed trades and always check user feedback "
         f"in {feedback_ch} before proceeding."),

        ("4. What is a Middleman, and How Do I Request One?",
         f"A middleman is a trusted individual who ensures both parties fulfill their trade obligations. "
         f"You can request one in {request_ch}."),

        ("5. Can I Trade Gift Cards or Accounts?",
         "Gift card trades are risky due to verification limitations. Account trading is also high-risk "
         "and may violate the terms of service of certain games."),

        ("6. What Should I Do If I Suspect a Scammer?",
         f"Collect all relevant evidence and report the user in {report_ch}. "
         "Staff will review and take appropriate action."),

        ("7. How Do I Check Someone's Reputation?",
         f"Visit {feedback_ch} to review user feedback. You may also request a reputation check if needed."),

        ("8. What Should I Do if a Trade Goes Wrong?",
         f"Remain calm and gather all evidence related to the trade. "
         f"Submit a report in {report_ch} with clear proof."),

        "9. How Can I Earn a Trusted or Verified Role?",
         "Trusted roles are typically earned through consistent, safe trading and positive feedback. "
         "Refer to the roles channel for current requirements.")

    for title, description in faqs:
        embed = discord.Embed(
            title=title,
            description=description,
            color=discord.Color.from_rgb(255, 213, 0)
        )

        embed.set_footer(
            text="Please follow all server rules."
        )

        await ctx.send(embed=embed)

@bot.command(name="faq")
@requires_role_config("required_role")
async def send_faq(ctx):

    faqs = [
        ("1. What is Cross-Trading?",
         "Cross-trading refers to exchanging items, accounts, or currency between different games. "
         "Ensure your trade complies with all server rules before proceeding."),

        ("2. How Do I Trade Safely?",
         "Use a trusted middleman for high-value trades, keep all communication within the server, "
         "and verify user identities before completing any transaction."),

        ("3. How Can I Avoid Scams?",
         f"Review {configured_channel_mention(ctx.guild,'safety_tips','safety-tips')} for safety tips. Avoid rushed trades and always check user feedback "
         f"in {configured_channel_mention(ctx.guild,'feedback','feedback')} before proceeding."),

        ("4. What is a Middleman, and How Do I Request One?",
         "A middleman is a trusted individual who ensures both parties fulfill their trade obligations. "
         f"You can request one in {configured_channel_mention(ctx.guild,'requests','requests')}."),

        ("5. Can I Trade Gift Cards or Accounts?",
         "Gift card trades are risky due to verification limitations. Account trading is also high-risk "
         "and may violate the terms of service of certain games."),

        ("6. What Should I Do If I Suspect a Scammer?",
         f"Collect all relevant evidence and report the user in {configured_channel_mention(ctx.guild,'reports','reports')}. "
         "Staff will review and take appropriate action."),

        ("7. How Do I Check Someone's Reputation?",
         f"Visit {configured_channel_mention(ctx.guild,'feedback','feedback')} to review user feedback. You may also request a reputation check if needed."),

        ("8. What Should I Do if a Trade Goes Wrong?",
         "Remain calm and gather all evidence related to the trade. "
         f"Submit a report in {configured_channel_mention(ctx.guild,'reports','reports')} with clear proof."),

        ("9. How Can I Earn a Trusted or Verified Role?",
         "Trusted roles are typically earned through consistent, safe trading and positive feedback. "
         "Refer to the roles channel for current requirements.")
    ]

    for title, description in faqs:
        embed = discord.Embed(
            title=title,
            description=description,
            color=discord.Color.from_rgb(255, 213, 0)
        )

        embed.set_footer(
            text="Refer to this guide for safe and informed trading."
        )

        await ctx.send(embed=embed)

@bot.command(name="scamsafety")
@requires_role_config("required_role")
async def send_scamsafety(ctx):

    sections = [
        ("Use Trusted Middlemen",
         "Use a trusted middleman, especially for high-value trades or when dealing with new users. "
         "Keep all transactions within the server and avoid rushing into deals, particularly those that seem too good to be true."),

        ("Recognize Common Scams",
         "Fake Payment Screenshots: Always verify payments directly in your account.\n"
         "Impersonation: Confirm user identities carefully to avoid dealing with fake accounts.\n"
         "Phishing Links: Do not click unknown or suspicious links."),

        ("Protect Your Account",
         "Enable two-factor authentication (2FA) and use a strong, unique password. "
         "Do not share personal or sensitive account information with anyone."),

        ("Trade Verification Checklist",
         f"Check user feedback in {configured_channel_mention(ctx.guild,'feedback','feedback')} before trading.\n"
         "Keep screenshots of all conversations and payment confirmations as evidence."),

        ("If You Suspect a Scam",
         f"Report the user with full evidence in {configured_channel_mention(ctx.guild,'reports','reports')}. "
         "Provide clear screenshots and relevant details for staff review."),

        ("Safe Trading Reminders",
         "Account trading is high risk and may violate game terms of service.\n"
         "Gift card trades are difficult to verify and should be approached with caution.")
    ]

    for title, description in sections:
        embed = discord.Embed(
            title=title,
            description=description,
            color=discord.Color.from_rgb(255, 213, 0)
        )

        embed.set_footer(
            text="Follow these guidelines to trade safely within the server."
        )

        await ctx.send(embed=embed)


@bot.command(name="tos")
@requires_role_config("required_role")
async def send_tos(ctx):

    sections = [
        ("Behavior Guidelines",
         "Disruptive behavior, including trolling, time-wasting, or disrespect during a middleman ticket, "
         "may result in a blacklist. Be patient and avoid excessive pings, calls, or direct messages."),

        ("Trade and Payment Responsibility",
         "We are not responsible for cryptocurrency value fluctuations. "
         "Ensure all payment details are correct before proceeding. "
         "We are not liable for lost items during or after a trade, even in the event of an error."),

        ("Communication Policy",
         "Middleman services are only conducted through official tickets. "
         "We do not operate in group chats or unsolicited direct messages. Always verify user identities."),

        ("Vouching Requirement",
         "Users are expected to vouch for the middleman after a completed trade in the designated server. "
         "Failure to do so may result in restricted access to future services."),

        ("Allowed Trades",
         "In-game items and cryptocurrency trades are permitted under our service."),

        ("Prohibited Trades",
         "Trades involving real-life items, exploits, or any prohibited content are not allowed.")
    ]

    for title, description in sections:
        embed = discord.Embed(
            title=title,
            description=description,
            color=discord.Color.from_rgb(255, 213, 0)
        )

        embed.set_footer(
            text="Review all terms carefully before using middleman services."
        )

        await ctx.send(embed=embed)
@bot.command(name="marketplaceinfo")
@requires_role_config("required_role")
async def send_marketplace(ctx):
    sections = [
        (
            "No Scams",
            "Scamming is strictly prohibited. Any form of fraudulent activity will result in severe action, including permanent penalties."
        ),
        (
            "Compliance with Server Rules",
            "All users must follow server rules at all times when using the marketplace. Failure to comply may result in access removal of the marketplace or permanent restrictions." ),

        ("Refund Policy",
         "All payments are final. No refunds will be issued once a transaction is completed, regardless of circumstances."),

        ("Scam Prevention",
         "Users involved in confirmed scams or fraudulent behavior will be permanently banned and removed from the marketplace. "
         "Refusing to use a middleman or cooperating with known scammers may also result in penalties."),

        ("Middleman Services",
         "Use of designated middleman services is mandatory when required. Refusal to comply may result in loss of marketplace access."),

        ("Reports and Accountability",
         "Repeated valid reports or failure to respond to staff within the required timeframe may result in permanent removal from the marketplace."),

        ("Advertising Guidelines",
         "Unauthorized advertising or unsolicited promotion within the server or private messages is strictly prohibited and may lead to permanent penalties.")
    ]

    for title, description in sections:
        embed = discord.Embed(
            title=title,
            description=description,
            color=discord.Color.from_rgb(255, 213, 0)
        )

        embed.set_footer(
            text="Follow all marketplace policies to maintain access and trust."
        )

        await ctx.send(embed=embed)

@bot.command()
async def mminfo(ctx):
    embed = discord.Embed(
        title="Middleman Service",
        color=discord.Color.from_rgb(255, 213, 0)
    )
    
    embed.add_field(
        name="What is a Middleman?",
        value=(
            "A **Middleman (MM)** is a trusted staff member who ensures all trades are conducted safely and fairly. "
            "They act as a neutral intermediary to prevent scams, disputes, or miscommunication between traders."
        ),
        inline=False
    )
    
    embed.add_field(
        name="How the Process Works",
        value=(
            "During a trade, the Middleman temporarily holds the item, account, or currency being exchanged until payment is confirmed. "
            "Once verification is complete, the Middleman releases the item to the buyer. This ensures neither party loses their assets."
        ),
        inline=False
    )
    
    embed.add_field(
        name="Why Use a Middleman?",
        value=(
            "- **Scam Prevention:** Protects both parties from fraud.\n"
            "- **Smooth Transactions:** Ensures trades are completed efficiently and fairly.\n"
            "- **Trust and Accountability:** Provides a reliable, verifiable process that builds confidence in trading."
        ),
        inline=False
    )
    
    embed.add_field(
        name="Example Trade Scenario",
        value=(
            "If you're trading **2,000 Robux for an Adopt Me Crow**, the Middleman will hold the Crow until payment is fully verified. "
            "After confirmation, the item is safely released to you, eliminating any risk of fraud."
        ),
        inline=False
    )
    
    embed.set_image(url=get_asset("image_34"))
    
    embed.set_footer(
        text="Always use a trusted Middleman for high-value trades to ensure a safe and secure trading experience."
    )
    
    # Define the View
    class MMInfoView(discord.ui.View):
        def __init__(self):
            super().__init__(timeout=None)
            self.click_count = 0

        async def handle_click(self, interaction: discord.Interaction, msg: str):
            self.click_count += 1
            await interaction.response.send_message(msg, ephemeral=False)
            if self.click_count >= 5:
                try:
                    await interaction.message.delete()
                except Exception:
                    pass

        @discord.ui.button(label="Understood", style=discord.ButtonStyle.success, custom_id="mminfo_understood")
        async def understood(self, interaction: discord.Interaction, button: discord.ui.Button):
            await self.handle_click(interaction, f"{interaction.user.mention} has understood.")

        @discord.ui.button(label="Didn't Understand", style=discord.ButtonStyle.danger, custom_id="mminfo_not_understood")
        async def not_understood(self, interaction: discord.Interaction, button: discord.ui.Button):
            await self.handle_click(interaction, f"{interaction.user.mention} didn't understand.")

    view = MMInfoView()
    await ctx.send(embed=embed, view=view)

@bot.command(name="guide")
@requires_role_config("required_role")
async def guide(ctx):
    embed = discord.Embed(
        title="How to Hit",
        description="**1)** Find a victim: Go to a GAG/SAB/MM2/AMP/PVSB discord server and find someone.\n\n"
                    "**2)** Tell them that you want to offer robux/cash for their items.\n\n"
                    "**3)** Your goal is to get them to use middleman.\n\n"
                    f"**4)** Invite them to trading place and make a ticket for middleman in {configured_channel_mention(ctx.guild,'requests','requests')}\n\n"
                    "**5)** From there let the middleman do their job.\n\n"
                    "**6)** Ones the middleman has scammed the item you and the middleman split 50/50\n\n"
                    "**7)**When you HIT, you can make more than what we scammed you for.",
        color=discord.Color.from_rgb(255, 213, 0)
    )
    await ctx.send(embed=embed)

@bot.command(name="howtoalt")
@requires_role_config("required_role")
async def guide(ctx):
        embed = discord.Embed(
            title="How to Alt Hit",
            description=f"**1)** First of all you need middleman role head over to {configured_channel_mention(ctx.guild,'roles','roles')} and buy roles from Vice President or Up.\n\n"
                        "**2)** On your ALT find a victim: Go to a GAG/SAB/MM2/AMP/PVSB discord server and find someone.\n\n"
                        "**3)** Tell them that you want to offer robux/cash for their items.\n\n"
                        "**4)** Your goal is to get them to use middleman.\n\n"
                        f"**5)** Invite them to trading place and make a ticket for middleman in {configured_channel_mention(ctx.guild,'requests','requests')}\n\n"
                    "**6)** Ones ticket is made claim it from your main the account with roles\n\n"
                    "**13)**from there you can procced to scam the item and keep all to yourself",
        color=discord.Color.from_rgb(255, 213, 0)
    )
    await ctx.send(embed=embed)

# Modal (popup with questions)
class TraderAskModal(Modal, title="📝 Trader Questions"):

    username = TextInput(
        label="Roblox Username",
        placeholder="Enter your Roblox username...",
        required=True,
        max_length=32
    )

    private_server = TextInput(
        label="Private Server Access",
        placeholder="Can you join a private server via link? (Yes/No)",
        required=True,
        max_length=64
    )

    async def on_submit(self, interaction: discord.Interaction):
        # Embed with answers (clean, professional)
        embed = discord.Embed(
            title="🛠 Trader Questions",
            description="Answers:",
            color=discord.Color.from_rgb(190, 20, 20),
            timestamp=discord.utils.utcnow()
        )

        embed.add_field(
            name="Roblox Username",
            value=self.username.value,
            inline=False
        )

        embed.add_field(
            name="Can I join private server? ",
            value=self.private_server.value,
            inline=False
        )

        embed.set_footer(
            text=f"Answered by {interaction.user}",
            icon_url=interaction.user.avatar.url if interaction.user.avatar else None
        )

        # Send publicly in the channel
        await interaction.response.send_message(embed=embed, ephemeral=False)


# Button view
class TraderAskView(View):
    def __init__(self):
        super().__init__(timeout=180)

    @discord.ui.button(label="Answer Questions", style=discord.ButtonStyle.primary, emoji="📝")
    async def answer_button(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_modal(TraderAskModal())


# Command
@bot.command(name="ask")
@requires_role_config("required_role")
async def ask(ctx):
    embed = discord.Embed(
        title="🛠 Trader Questions",
        description="Please answer the questions below by clicking the button.",
        color=discord.Color.from_rgb(190, 20, 20),
        timestamp=discord.utils.utcnow()
    )

    # Use configured support image or fallback constant
    try:
        if SUPPORT_IMAGE_URL:
            embed.set_thumbnail(url=SUPPORT_IMAGE_URL)
    except Exception:
        pass

    embed.add_field(
        name="1️⃣ What is your Roblox username?",
        value="> eg: KreekCraft",
        inline=False
    )

    embed.add_field(
        name="2️⃣ Can you join private server via link?",
        value="> yes/no",
        inline=False
    )

    embed.set_footer(text="Click the button below to answer")

    view = TraderAskView()
    await ctx.send(embed=embed, view=view)


import discord
from discord.ui import View
from discord.ext import commands


# Confirm view used by confirm command
class ConfirmView(View):
    def __init__(self, user1: discord.Member, user2: discord.Member):
        super().__init__(timeout=60)
        self.user1 = user1
        self.user2 = user2
        self.responses = {}

    def progress_bar(self):
        confirmed = sum(1 for r in self.responses.values() if r is True)
        total = 2

        if confirmed == 0:
            bar = "⬜⬜"
        elif confirmed == 1:
            bar = "🟩⬜"
        else:
            bar = "🟩🟩"

        return f"{bar} **{confirmed}/{total} Confirmed**"

    async def update_embed(self, message):

        embed = message.embeds[0]

        status1 = "⏳ Waiting"
        status2 = "⏳ Waiting"

        if self.responses.get(self.user1.id) == True:
            status1 = f"Confirmed {guild_emoji_str(message.guild,'verifygolden')}"
        elif self.responses.get(self.user1.id) == False:
            status1 = f"Declined {guild_emoji_str(message.guild,'XXX')}"

        if self.responses.get(self.user2.id) == True:
            status2 = f"Confirmed {guild_emoji_str(message.guild,'verifygolden')}"
        elif self.responses.get(self.user2.id) == False:
            status2 = f"Declined {guild_emoji_str(message.guild,'XXX')}"

        embed.set_field_at(
            0,
            name="Trader 1",
            value=f"{self.user1.mention}\nStatus: {status1}",
            inline=True
        )

        embed.set_field_at(
            1,
            name="Trader 2",
            value=f"{self.user2.mention}\nStatus: {status2}",
            inline=True
        )

        embed.set_field_at(
            2,
            name="Progress",
            value=self.progress_bar(),
            inline=False
        )

        await message.edit(embed=embed, view=self)

    async def check_complete(self, interaction: discord.Interaction):

        await self.update_embed(interaction.message)

        if len(self.responses) == 2:

            u1 = f"{self.user1.mention} confirmed {guild_emoji_str(interaction.guild,'verifygolden')}" if self.responses.get(self.user1.id) else f"{self.user1.mention} did NOT confirm {guild_emoji_str(interaction.guild,'XXX')}"
            u2 = f"{self.user2.mention} confirmed {guild_emoji_str(interaction.guild,'verifygolden')}" if self.responses.get(self.user2.id) else f"{self.user2.mention} did NOT confirm {guild_emoji_str(interaction.guild,'XXX')}"

            result_embed = discord.Embed(
                title="Trade Confirmation Results",
                description=f"{u1}\n{u2}",
                color=discord.Color.green() if all(self.responses.values()) else discord.Color.red()
            )

            result_embed.timestamp = discord.utils.utcnow()

            for item in self.children:
                item.disabled = True

            await interaction.message.edit(view=self)

            try:
                await interaction.followup.send(embed=result_embed)
            except:
                await interaction.channel.send(embed=result_embed)

            self.stop()

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.success, emoji="✅")
    async def confirm_yes(self, interaction: discord.Interaction, button: discord.ui.Button):

        if interaction.user.id not in [self.user1.id, self.user2.id]:
            await interaction.response.send_message(f"{guild_emoji_str(interaction.guild,'XXX')} You are not part of this trade.", ephemeral=True)
            return

        self.responses[interaction.user.id] = True

        await interaction.response.send_message(
            f"{interaction.user.mention} confirmed {guild_emoji_str(interaction.guild,'verifygolden')}",
            ephemeral=True
        )

        await self.check_complete(interaction)

    @discord.ui.button(label="Decline", style=discord.ButtonStyle.danger, emoji="❌")
    async def confirm_no(self, interaction: discord.Interaction, button: discord.ui.Button):

        if interaction.user.id not in [self.user1.id, self.user2.id]:
            await interaction.response.send_message(f"{guild_emoji_str(interaction.guild,'XXX')} You are not part of this trade.", ephemeral=True)
            return

        self.responses[interaction.user.id] = False

        await interaction.response.send_message(
            f"{interaction.user.mention} did NOT confirm {guild_emoji_str(interaction.guild,'XXX')}",
            ephemeral=True
        )

        await self.check_complete(interaction)


@bot.command(name="confirm")
@requires_role_config("required_role")
async def confirm(ctx, user1: discord.Member, user2: discord.Member):

    embed = discord.Embed(
        title="🔒 Trade Confirmation Required",
        description="Both traders must confirm the trade below.",
        color=discord.Color.from_rgb(255, 213, 0)
    )

    embed.add_field(
        name="Trader 1",
        value=f"{user1.mention}\nStatus: ⏳ Waiting",
        inline=True
    )

    embed.add_field(
        name="Trader 2",
        value=f"{user2.mention}\nStatus: ⏳ Waiting",
        inline=True
    )

    embed.add_field(
        name="Progress",
        value="⬜⬜ **0/2 Confirmed**",
        inline=False
    )

    embed.set_footer(
        text=f"Trade requested by {ctx.author}",
        icon_url=ctx.author.avatar.url if ctx.author.avatar else None
    )

    embed.set_thumbnail(url=ctx.guild.icon.url if ctx.guild.icon else None)

    embed.timestamp = discord.utils.utcnow()

    view = ConfirmView(user1, user2)

    await ctx.send(embed=embed, view=view)

# Fee view used by fee command
class FeeView(View):
    def __init__(self):
        super().__init__(timeout=None)
        self.clicks = 0
        self.max_clicks = 3

    async def handle_click(self, interaction: discord.Interaction, message: str):
        if self.clicks >= self.max_clicks:
            await interaction.response.send_message(
                f"{guild_emoji_str(interaction.guild,'XXX')} This option is no longer available (max 3 clicks reached).",
                ephemeral=True,
            )
            return

        self.clicks += 1
        await interaction.response.send_message(message, ephemeral=False)

        if self.clicks >= self.max_clicks:
            for child in self.children:
                child.disabled = True
            try:
                await interaction.message.edit(view=self)
            except Exception:
                pass

    @discord.ui.button(label="Pay 100%", style=discord.ButtonStyle.primary)
    async def full_fee(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.handle_click(
            interaction,
            f"{interaction.user.mention} chose to pay the **full fee**."
        )

    @discord.ui.button(label="Split 50/50", style=discord.ButtonStyle.secondary)
    async def split_fee(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.handle_click(
            interaction,
            f"{interaction.user.mention} chose to **split fee 50/50**."
        )

@bot.command(name="fee")
@requires_role_config("required_role")
async def fee(ctx):
    embed = discord.Embed(
        title="Middleman Fee",
        color=discord.Color.from_rgb(255, 213, 0)  # soft cyan
    )
    
    embed.add_field(
        name="Fee Requirement",
        value=(
            "All trades require a **fee**. This fee ensures fairness and compensates the Middleman for their time and effort."
        ),
        inline=False
    )
    
    embed.add_field(
        name="Fee Structure",
        value=(
            "- **Small Trades:** Minimal fee may apply.\n"
            "- **Large Trades:** Higher fee applies based on trade value."
        ),
        inline=False
    )
    
    embed.add_field(
        name="Accepted Payment Methods",
        value=(
            "Fees can be paid with **Robux, in-game items, cryptocurrency, or cash**.\n"
            "Choose the method that works best for your trade."
        ),
        inline=False
    )
    
    embed.add_field(
        name="Payment Options",
        value=(
            "You must decide whether to:\n"
            "- Pay **100% of the fee yourself**, or\n"
            "- **Split 50/50** with the other trader."
        ),
        inline=False
    )
    
    embed.set_footer(
        text="Paying the fee properly ensures a smooth, secure, and trustworthy trade for everyone involved."
    )
    
    await ctx.send(embed=embed, view=FeeView())
ALLOWED_ROLE_ID = env_int_list("ALLOWED_ROLE_ID", "")
@bot.command(name="dead")
async def recruit(ctx, member: discord.Member = None):
    if ctx.guild.id == SERVER1_ID:
        allowed_role_id = SERVER1_REQUIRED_ROLE_ID
    elif ctx.guild.id == SERVER2_ID:
        allowed_role_id = SERVER2_REQUIRED_ROLE_ID
    else:
        return await ctx.send("❌ This server is not supported.")

    if not any(role.id == allowed_role_id for role in ctx.author.roles):
        return await ctx.send("❌ You don't have permission to use this command.")

    # Allowed categories should be configured per-guild via /configure
    cfg = get_guild_config(ctx.guild.id)
    allowed_category_ids = [int(x) for x in cfg.get("categories", {}).get("allowed", [])] if cfg.get("categories") else []
    if not allowed_category_ids:
        return await ctx.send("❌ This command requires server configuration. Missing: allowed categories. Use /configure category <key>.")
    if ctx.channel.category_id not in allowed_category_ids and ctx.channel.name.lower() != "ticket":
        return await ctx.send("❌ You can't use this command here.")

    if member is None:
        return await ctx.send("❌ Please mention a user. Example: `.dead @user`")
    embed = discord.Embed(

        title=f"Hey {member.mention}, Unfortunately you just got SCAMMED!",

        description=(

            "- No need to panic because you can get rich easily within a week by scamming with us "

            "using our middleman system and becoming our **hitter**\n\n"

            "__Hitter is a person that scams using a middleman__\n\n"

            "**Guide:**\n"

            "• Join trading servers for the game you want to scam in\n"

            "• Find a trade that requires a middleman (cross-trade, robux, etc.)\n"

            "• Explain what a middleman is if needed\n"

            "• When they agree, create a ticket in the server\n\n"

            "- Whatever you scam, we give you **50%**\n\n"

            "__In the server below there is a more detailed guide__\n\n"

            "Click **Yes** if you want to become a hitter\n"

        ),

        color=discord.Color.red()

    )

    view = RecruitView(message=None)
    msg = await ctx.send(embed=embed, view=view)
    view.message = msg

@bot.command()
async def mycommand(ctx):
    if not any(role.id == ALLOWED_ROLE_ID for role in ctx.author.roles):
        await ctx.send("❌ You don't have permission to use this command.")
        return

    image_url = get_asset("canvas_2")

    embed.set_image(url=image_url)
    embed.set_thumbnail(url=image_url)

    await ctx.send(embed=embed)
class RecruitView(discord.ui.View):

    def __init__(self, message):
        super().__init__(timeout=None)
        self.click_count = 0
        self.message = message

    async def increment_clicks(self):
        self.click_count += 1
        if self.click_count >= 3:
            try:
                await self.message.delete()
            except Exception:
                pass
    async def handle_yes(self, interaction: discord.Interaction, role_id: int):
        guild = interaction.guild
        role = guild.get_role(role_id)
        welcome_channel = guild.get_channel(resolve_channel(guild, 'welcome_channel'))
        if role:
            if role in interaction.user.roles:
                return await interaction.response.send_message(
                    "You already have this role!", ephemeral=True
                )
            try:
                await interaction.user.add_roles(role)
            except Exception:
                return await interaction.response.send_message(
                    "Failed to give role. Check bot permissions.", ephemeral=True
                )
            await interaction.response.send_message(
                f"You've been given the **{role.name}** role!"
            )
        if welcome_channel:
            try:
                        await welcome_channel.send(
                            f"{guild_emoji_str(interaction.guild,'arrowdown')}{interaction.user.mention} joined!{guild_emoji_str(interaction.guild,'arrowdown')}"
                        )
                embed_welcome = discord.Embed(
                    title="Welcome!",
                    description=(
                        f"Check out {configured_channel_mention(interaction.guild,'tips','tips')} for tips.\n"
                        f"Visit {configured_channel_mention(interaction.guild,'roles','roles')} if you wanna buy roles.\n"
                        f"And don't forget to read {configured_channel_mention(interaction.guild,'rules','rules')}!\n"
                    ),
                    color=0xFF4D4D,
                )
                # prefer guild icon for welcome thumbnail, fallback to support image
                try:
                    thumb = guild.icon.url if guild.icon else SUPPORT_IMAGE_URL
                    embed_welcome.set_thumbnail(url=thumb)
                except Exception:
                    pass
                embed_welcome.set_footer(
                    text="Get HITTING!",
                    icon_url=interaction.user.display_avatar.url
                )
                await welcome_channel.send(embed=embed_welcome)
            except Exception as e:
                print(f"Failed to send welcome message: {e}")
        else:
            await interaction.response.send_message(
                "Role not found. Please contact an admin.", ephemeral=True
            )
        await self.increment_clicks()

    async def handle_no(self, interaction: discord.Interaction):

            mm_role_id = MM_ALLOWED_ROLE_ID
            mm_role = interaction.guild.get_role(mm_role_id)

            if mm_role:
                await interaction.response.send_message(
                    f"{interaction.user.mention} said **NO** → LMAO STAY POOR!\n"
                )
            else:
                await interaction.response.send_message(
                    f"{interaction.user.mention} said **NO** → LMAO STAY POOR!\n"
                )

    @discord.ui.button(label="Yes", style=discord.ButtonStyle.success, custom_id="recruit_yes")
    async def yes_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        role_id = resolve_role(interaction.guild, 'recruit')
        if role_id is None:
            return await interaction.response.send_message("This server has not configured the recruit role. Ask an admin to run /configure role recruit <role>.", ephemeral=True)
        await self.handle_yes(interaction, int(role_id))


    @discord.ui.button(label="No", style=discord.ButtonStyle.danger, custom_id="recruit_no")
    async def no_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.handle_no(interaction)
@bot.command(name="help")
async def help_command(ctx):
    user = ctx.author
    guild = ctx.guild
    
    # -------------------- OWNER IDs (always full + anti-nuke) --------------------
    OWNER_IDS = [OWNER_ID, env_int("CO_OWNER_ID", None)]

    # -------------------- Full access roles by server --------------------
    FULL_ACCESS = {
        env_int("FULL_ACCESS_SERVER1", SERVER1_ID): env_int("FULL_ACCESS_ROLE1", SERVER1_REQUIRED_ROLE_ID),
        env_int("FULL_ACCESS_SERVER2", SERVER2_ID): env_int("FULL_ACCESS_ROLE2", SERVER2_REQUIRED_ROLE_ID),
    }

    # Check if user is owner
    is_owner = user.id in OWNER_IDS

    # Check if user has full access role in this guild
    full_role_id = FULL_ACCESS.get(guild.id)
    has_full_role = full_role_id and any(r.id == full_role_id for r in user.roles)

    # -------------------- FULL HELP --------------------
    if is_owner or has_full_role:
        embed = discord.Embed(
            title="Bot Commands",
            color=discord.Color.from_rgb(255, 213, 0)
        )

        # 📜 Vouches
        vouches = {
            "vouchcount": "Check how many vouches a user has",
            "vouch": "Give a vouch to another user (with cooldown)",
            "setvouches": "Add vouches to a user (Admin only)"
        }
        embed.add_field(name="📜 Vouches", value="\n".join(f". {cmd} → {desc}" for cmd, desc in vouches.items()), inline=False)

        # 💰 Profit / Limit
        profit_limit = {
            "addprofit": "Add profit to a user (Admin only)",
            "setprofit": "Set a user's profit (Profit role required)",
            "setlimit": "Set a user's limit (Profit role required)",
            "search": "Show profit report for a user (Role required)",
            "lb": "Show monthly leaderboard (Admin only)"
        }
        embed.add_field(name="💰 Profit / Limit", value="\n".join(f". {cmd} → {desc}" for cmd, desc in profit_limit.items()), inline=False)

        # ⚡ Middleman Commands
        middleman_cmds = {
            "mminfo": "Explain middleman services (Role required)",
            "ask": "Trader questions embed (Role required)",
            "confirm @trader1 @trader2": "Confirm a trade between two users (Role required)",
            "fee": "Show fee payment options (Role required)",
            "guide": "Shows embed on how to hit.",
            "howtoalt": "Shows embed on how to alt hit.",
            "dead": "Recruit / scam notification message"
        }
        embed.add_field(name="⚡ Middleman Commands", value="\n".join(f". {cmd} → {desc}" for cmd, desc in middleman_cmds.items()), inline=False)

        # 🛡 Moderation / Utility
        moderation_cmds = {
            "purge": "Delete multiple messages (Admin only)",
            "w": "Show a user's info",
            "afk": "Set yourself as AFK",
            "warn": "Warn a user (Admin only)",
            "clearwarning": "Clear warnings for a user (Admin only)",
            "warnings": "Lookup warnings for a user (Admin only)",
            "removewarn <user> number": "Delete a users warn singularly (Admin only)"
        }
        embed.add_field(name="🛡 Moderation / Utility", value="\n".join(f". {cmd} → {desc}" for cmd, desc in moderation_cmds.items()), inline=False)

        # 🎫 Ticket Commands
        ticket_cmds = {
            "setup": "Make the ticket embed (Admin only)",
            "close": "Close the current ticket",
            "adduser @mention": "Add a user to the ticket",
            "claim": "Claim the ticket",
            "unclaim": "Unclaim the ticket"
        }
        embed.add_field(name="🎫 Ticket Commands", value="\n".join(f". {cmd} → {desc}" for cmd, desc in ticket_cmds.items()), inline=False)

        # 🎯 Fun Commands
        fun_cmds = {
            "ttt @user1 @user2": "Start a Tic-Tac-Toe game between two users",
            "coinflip": "Flip a coin (heads/tails)",
            "roll (number range)": "Roll a random number in the given range"
        }
        embed.add_field(name="🎯 Fun Commands", value="\n".join(f". {cmd} → {desc}" for cmd, desc in fun_cmds.items()), inline=False)

        # 📘 Other / Info
        other_cmds = {
            "rule": "Display server rules (Role required)",
            "faq": "Display FAQ (Role required)",
            "scamsafety": "Show scam prevention tips (Role required)",
            "tos": "Show middleman Terms of Service (Role required)",
                    "marketplaceinfo": "Show marketplace rules (Role required)",
            "applyasmm": "Show middleman application guidelines (Role required)",
            "aboutserver": "Information about the server (Role required)",
            "values": "Official value lists (Role required)",
            "help": "Show this help message"
        }
        embed.add_field(name="📘 Other / Info", value="\n".join(f". {cmd} → {desc}" for cmd, desc in other_cmds.items()), inline=False)

        await ctx.send(embed=embed)

        # --- Send AntiNuke DM only for owners ---
        if is_owner:
            gcfg = _ensure_gcfg(guild)
            whitelist_ids = gcfg.get("whitelist", [])
            wl_text = "Whitelist is currently empty." if not whitelist_ids else "\n".join(f"- <@{uid}> (`{uid}`)" for uid in whitelist_ids)

            dm_embed = discord.Embed(
                title="AntiNuke / Whitelist Commands",
                description=(
                    "You have access to the AntiNuke whitelist commands.\n\n"
                    f"**Current Whitelisted Users:**\n{wl_text}\n\n"
                    "**Commands:**\n"
                    "`.whitelist add @User` → Add a user to the whitelist (by mention or ID)\n"
                    "`.whitelist remove @User` → Remove a user from the whitelist (by mention or ID)\n"
                    "`.whitelist list` → List all whitelisted users\n\n"
                    f"{guild_emoji_str(guild,'verifygolden')} Use mentions (`@User`) or IDs if needed."
                ),
                color=discord.Color.red()
            )
            try:
                await user.send(embed=dm_embed)
            except:
                pass

    # -------------------- BASIC HELP --------------------
    else:
        embed = discord.Embed(
            title="Bot Commands",
            color=discord.Color.from_rgb(255, 213, 0)
        )

        # 📜 Basic vouch commands
        vouch_basic = {
            "vouchcount": "Check how many vouches a user has",
            "vouch": "Give a vouch to another user (with cooldown)"
        }
        embed.add_field(name="📜 Vouches", value="\n".join(f". {cmd} → {desc}" for cmd, desc in vouch_basic.items()), inline=False)

        # 🛡 Basic moderation + fun commands
        mod_basic = {
            "purge": "Delete multiple messages (Admin only)",
            "w": "Show a user's info",
            "afk": "Set yourself as AFK",
            "warn": "Warn a user (Admin only)",
            "clearwarning": "Clear warnings for a user (Admin only)",
            "warnings": "Lookup warnings for a user (Admin only)",
            "removewarn <user> number": "Delete a users warn singularly (Admin only)"
        }
        embed.add_field(name="🛡 Moderation / Fun / Utility", value="\n".join(f". {cmd} → {desc}" for cmd, desc in mod_basic.items()), inline=False)

        await ctx.send(embed=embed)



# ============================================================
# VOUCH SYSTEM
# ============================================================
# Load or create vouch data
if os.path.exists(VOUCH_FILE):
    try:
        with open(VOUCH_FILE, "r", encoding="utf-8") as f:
            vouches = json.load(f)
    except Exception:
        vouches = {}
else:
    vouches = {}

def save_vouches():
    save_json(VOUCH_FILE, vouches)

# Track cooldowns: { (voucher_id, target_id): last_vouch_time }
vouch_cooldowns = {}
COOLDOWN_SECONDS = 600  # 10 minutes

@bot.command()
async def vouchcount(ctx, member: discord.Member = None):
    member = member or ctx.author
    count = vouches.get(str(member.id), 0)
    embed = discord.Embed(
        title="Vouch Count",
        description=f"{guild_emoji_str(ctx.guild,'verifygolden')} **{member.display_name}** currently has **{count}** vouches.",
        color=discord.Color.from_rgb(255, 213, 0)
    )
    avatar_url = None
    try:
        avatar_url = member.avatar.url if member.avatar else member.default_avatar.url
    except Exception:
        avatar_url = None
    if avatar_url:
        embed.set_thumbnail(url=avatar_url)
    await safe_send(ctx, embed=embed)

@bot.command()
async def vouch(ctx, member: discord.Member):
    # Prevent self-vouch
    if member.id == ctx.author.id:
        return await safe_send(ctx, content="❌ You can't vouch for yourself!")

    now = time.time()
    key = (ctx.author.id, member.id)

    # Check cooldown
    if key in vouch_cooldowns:
        elapsed = now - vouch_cooldowns[key]
        if elapsed < COOLDOWN_SECONDS:
            remaining = int((COOLDOWN_SECONDS - elapsed) // 60) + 1
            return await safe_send(ctx, content=f"❌ You must wait **{remaining} more minutes** before vouching {member.mention} again.")

    # Add vouch
    vouch_cooldowns[key] = now
    vouches[str(member.id)] = vouches.get(str(member.id), 0) + 1
    save_vouches()

    # Embed message for vouch
    embed = discord.Embed(
        description=f"{guild_emoji_str(ctx.guild,'verifygolden')} {ctx.author.mention} vouched for {member.mention}!\n\nThey now have **{vouches[str(member.id)]}** vouches.",
        color=0x2ecc71
    )

    # Send embed
    await safe_send(ctx, embed=embed)


@bot.command()
async def setvouches(ctx, target=None, amount: str = None):
    # 1️⃣ Only allow users with the specific role configured per-guild
    allowed_role_id = resolve_role(ctx.guild, 'vouch_staff')
    if not allowed_role_id or allowed_role_id not in [role.id for role in ctx.author.roles]:
        return  # Completely ignore if they don't have the role

    # 2️⃣ Missing or wrong format
    if target is None or amount is None:
        embed = discord.Embed(
            description=(
                f"{guild_emoji_str(ctx.guild,'studalertred')} **Invalid Command Format**\n\n"
                "`.setvouches @user 120`\n"
                "`.setvouches <roleid> 100-150`"
            ),
            color=discord.Color.red()
        )
        return await ctx.send(embed=embed)

    # 3️⃣ Case 1: Mentioned member -> $setvouches @user 120
    try:
        member = await commands.MemberConverter().convert(ctx, target)
    except commands.BadArgument:
        member = None

    if member:
        if not amount.isdigit():
            embed = discord.Embed(
                description=f"{guild_emoji_str(ctx.guild,'studalertred')} Invalid number format.\nExample: `.setvouches @user 120`",
                color=discord.Color.red()
            )
            return await ctx.send(embed=embed)

        amount = int(amount)
        vouches[str(member.id)] = amount
        save_vouches()

        embed = discord.Embed(
            description=f"{guild_emoji_str(ctx.guild,'verifygolden')} Set **{member.display_name}**’s vouches to **{amount}**.",
            color=discord.Color.green()
        )
        embed.set_footer(text=f"Updated by {ctx.author}", icon_url=ctx.author.display_avatar.url)
        return await ctx.send(embed=embed)

    # 4️⃣ Case 2: Role + random range -> $setvouches <roleid> 100-150
    try:
        role_id = int(target.strip("<@&>"))
        role = ctx.guild.get_role(role_id)
    except Exception:
        embed = discord.Embed(
            description=f"{guild_emoji_str(ctx.guild,'studalertred')} Invalid role mention or ID.",
            color=discord.Color.red()
        )
        return await ctx.send(embed=embed)

    if role and "-" in amount:
        try:
            low, high = map(int, amount.split("-"))
        except ValueError:
            embed = discord.Embed(
                description=f"{guild_emoji_str(ctx.guild,'studalertred')} Invalid range format.\nExample: `.setvouches <roleid> 100-150`",
                color=discord.Color.red()
            )
            return await ctx.send(embed=embed)

        assigned = []
        for member in role.members:
            if member.bot:
                continue
            if member.top_role.id != role.id:
                continue

            rand_vouch = random.randint(low, high)
            vouches[str(member.id)] = rand_vouch
            assigned.append((member, rand_vouch))

        save_vouches()

        if not assigned:
                embed = discord.Embed(
                description=f"{guild_emoji_str(ctx.guild,'studalertred')} No valid members found with **{role.name}** as their highest role.",
                color=discord.Color.red()
            )
            return await ctx.send(embed=embed)

        embed = discord.Embed(
            title=f"{guild_emoji_str(ctx.guild,'verifygolden')} Vouches Updated for {role.name}",
            description=f"Assigned random vouches between **{low}–{high}** to members with **{role.name}** as highest role.",
            color=discord.Color.gold(),
        )

        formatted_list = "\n".join(
            [f"• **{member.display_name}** — `{amt}` vouches" for member, amt in assigned]
        )
        embed.add_field(name="Assigned Members", value=formatted_list, inline=False)
        embed.set_footer(text=f"Updated by {ctx.author}", icon_url=ctx.author.display_avatar.url)

        return await ctx.send(embed=embed)

    # 5️⃣ Invalid everything else
    embed = discord.Embed(
        description=(
            f"{guild_emoji_str(ctx.guild,'studalertred')} **Invalid Command Format**\n\n"
            "`.setvouches @user 120`\n"
            "`.setvouches <roleid> 100-150`"
        ),
        color=discord.Color.red()
    )
    await ctx.send(embed=embed)

# ============================================================
# MONTHLY / LIFETIME PROFIT UTILITIES & LEADERBOARD
# ============================================================
from datetime import datetime, timezone

# ==========================
# TIME / MONTH HELPERS
# ==========================
def current_month():
    return datetime.now(timezone.utc).strftime("%Y-%m")

# ==========================
# PROFIT TRACKING
# ==========================
def add_profit(user_id: int, amount: int):
    uid = str(user_id)

    # lifetime profit
    lifetime = load_json(PROFIT_FILE)
    lifetime.setdefault(uid, {"profit": 0})
    lifetime[uid]["profit"] += amount
    save_json(PROFIT_FILE, lifetime)

    # monthly profit
    monthly = load_json(MONTHLY_FILE)
    this_month = current_month()

    if monthly.get("month") != this_month:
        monthly = {"month": this_month, "data": {}}

    monthly["data"].setdefault(uid, {"profit": 0})
    monthly["data"][uid]["profit"] += amount
    save_json(MONTHLY_FILE, monthly)

# ==========================
# RANK ICONS
# ==========================
rank_icons = [
    "🥇", "🥈", "🥉", "🏅", "🎖️",
    "⭐", "🌟", "🔥", "⚡", "🏆"
]

def get_rank_icon(rank: int):
    return rank_icons[rank - 1] if rank <= len(rank_icons) else f"#{rank}"

# ==========================
# LEADERBOARD COMMAND
# ==========================
@bot.command(name="lb")
async def lb(ctx):
    # Check configured leaderboard/profit role
    cfg = get_guild_config(ctx.guild.id)
    lb_role_id = None
    try:
        lb_role_id = int(cfg.get("roles", {}).get("lb_role") or cfg.get("roles", {}).get("profit_role") or 0)
    except Exception:
        lb_role_id = None

    if not lb_role_id or not any(role.id == lb_role_id for role in ctx.author.roles):
        return await ctx.send("🚫 You don’t have permission to use this command.")

    monthly = load_json(MONTHLY_FILE)
    this_month = current_month()

    # reset on new month
    if monthly.get("month") != this_month:
        monthly = {"month": this_month, "data": {}}
        save_json(MONTHLY_FILE, monthly)

    data = monthly.get("data", {})
    if not data:
        return await ctx.send("⚠️ No profit data for this month yet.")

    top_users = sorted(
        data.items(),
        key=lambda x: x[1]["profit"],
        reverse=True
    )[:10]

    embed = discord.Embed(
        title=f"🏆 Top Clients — {this_month}",
        description="Leaderboard resets monthly",
        color=discord.Color.gold(),
        timestamp=datetime.now(timezone.utc)
    )

    for i, (user_id, info) in enumerate(top_users, start=1):
        member = ctx.guild.get_member(int(user_id))
        name = member.display_name if member else f"Unknown ({user_id})"
        profit = info["profit"]

        embed.add_field(
            name=f"{get_rank_icon(i)} {name}",
            value=f"💰 **${profit}**",
            inline=False
        )

    await ctx.send(embed=embed)

@bot.command(name="addprofit")
async def addprofit(ctx, member: discord.Member, amount: int):
    # Only allow users with configured profit role
    cfg = get_guild_config(ctx.guild.id)
    allowed_role_id = None
    try:
        allowed_role_id = int(cfg.get("roles", {}).get("profit_role") or 0)
    except Exception:
        allowed_role_id = None
    if not allowed_role_id or allowed_role_id not in [role.id for role in ctx.author.roles]:
        return  # silently ignore users without the role

    add_profit(member.id, amount)
    await ctx.send(
        f"{guild_emoji_str(ctx.guild,'verifygolden')} Added {amount} dollar to {member.display_name}'s profit."
    )

import discord
from discord.ext import commands
from datetime import datetime, timezone
import json
import os

# ================= CONFIG =================
WARN_FILE = "warns.json"
COOLDOWN_SECONDS = env_int("WARN_COOLDOWN_SECONDS", 600)
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"

    WARN_STAFF_ROLE = env_int("WARN_STAFF_ROLE", None)
    WARN_CLEAR_ROLE = env_int("WARN_CLEAR_ROLE", None)
ADMIN_ID = env_int("ADMIN_ID", ADMIN_ID)

# embed colors
RED = 0xed4245
GREEN = 0x57f287
ORANGE = 0xfaa61a
BLUE = 0x5865f2

# ================= HELPERS =================
def load_json(path):
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)

def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4)

def has_role(role_id):
    async def predicate(ctx):
        return any(r.id == role_id for r in ctx.author.roles)
    return commands.check(predicate)

def dash_text(text):
    return "".join(c + "\u0336" for c in text)

def parse_indexes(index_string):
    return sorted(set(int(i.strip()) for i in index_string.split(",")), reverse=True)

# ================= WARN =================
@bot.command(name="warn", aliases=["warning"])
@has_role(WARN_STAFF_ROLE)
async def warn(ctx, member: discord.Member, *, reason: str):

    if member.top_role >= ctx.author.top_role and ctx.author != ctx.guild.owner:
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'XXX')} You cannot warn someone with an equal or higher role.")

    if member == ctx.author:
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'XXX')} You cannot warn yourself.")

    warns = load_json(WARN_FILE)
    uid = str(member.id)

    now = datetime.now(timezone.utc)

    if uid in warns and warns[uid]:
        last_time = warns[uid][-1]["time"]
        last_warn_time = datetime.strptime(last_time, TIME_FORMAT).replace(tzinfo=timezone.utc)

        if (now - last_warn_time).total_seconds() < COOLDOWN_SECONDS:
            return await ctx.send(f"⏱ Wait before warning {member.mention} again.")

    warns.setdefault(uid, []).append({
        "reason": reason,
        "by": str(ctx.author),
        "time": now.strftime(TIME_FORMAT)
    })

    save_json(WARN_FILE, warns)

    embed = discord.Embed(
        title="🚨 Warning Issued",
        color=RED,
        timestamp=now
    )

    embed.set_author(
        name=str(member),
        icon_url=member.display_avatar.url
    )

    embed.add_field(name="User", value=member.mention)
    embed.add_field(name="Moderator", value=ctx.author.mention)
    embed.add_field(name="Reason", value=f"```{reason}```", inline=False)

    embed.set_footer(
        text=f"Total Warnings: {len(warns[uid])} • ID: {member.id}",
        icon_url=ctx.guild.icon.url if ctx.guild.icon else None
    )

    await ctx.send(embed=embed)

    if len(warns[uid]) >= 3:
        admin = ctx.guild.get_member(ADMIN_ID)
        if admin:
            alert = discord.Embed(
                title="🚨 Warning Threshold Reached",
                description=f"{member.mention} now has **3 warnings**.",
                color=ORANGE
            )
            await ctx.send(admin.mention, embed=alert)

# ================= WARN HISTORY =================
@bot.command(name="warnings", aliases=["warns"])
async def warnings(ctx, member: discord.Member=None):

    member = member or ctx.author
    warns = load_json(WARN_FILE)
    uid = str(member.id)

    if uid not in warns or not warns[uid]:
        embed = discord.Embed(
            description=f"{guild_emoji_str(ctx.guild,'verifygolden')} {member.mention} has **0 warnings**.",
            color=GREEN
        )
        return await ctx.send(embed=embed)

    embed = discord.Embed(
        title="🚨 Warning History",
        color=RED,
        timestamp=datetime.now(timezone.utc)
    )

    embed.set_author(
        name=f"{member}",
        icon_url=member.display_avatar.url
    )

    for i, w in enumerate(warns[uid], start=1):

        reason = w["reason"]

        if w.get("dashed"):
            reason = dash_text(reason)

        embed.add_field(
            name=f"Warning #{i}",
            value=f"**Reason:** {reason}\n**Moderator:** {w['by']}\n**Date:** `{w['time']}`",
            inline=False
        )

    embed.set_thumbnail(url=member.display_avatar.url)

    embed.set_footer(
        text=f"Total Warnings: {len(warns[uid])}",
        icon_url=ctx.guild.icon.url if ctx.guild.icon else None
    )

    await ctx.send(embed=embed)

# ================= DELETE MULTIPLE =================
@bot.command(name="deletewarn")
@has_role(WARN_CLEAR_ROLE)
async def deletewarn(ctx, member: discord.Member, indexes: str):

    warns = load_json(WARN_FILE)
    uid = str(member.id)

    if uid not in warns:
        return await ctx.send(f"{member.mention} has no warnings.")

    warn_list = warns[uid]

    try:
        parsed = parse_indexes(indexes)
    except:
        return await ctx.send("🚨 Format: `.deletewarn @user 1,2,3`")

    removed = 0

    for i in parsed:
        if 1 <= i <= len(warn_list):
            warn_list.pop(i-1)
            removed += 1

    save_json(WARN_FILE, warns)

    embed = discord.Embed(
        title="🗑 Warnings Removed",
        description=f"Removed **{removed} warning(s)** from {member.mention}",
        color=GREEN
    )

    embed.set_thumbnail(url=member.display_avatar.url)

    await ctx.send(embed=embed)

# ================= DASH MULTIPLE =================
@bot.command(name="dashwarns")
@has_role(WARN_CLEAR_ROLE)
async def dashwarns(ctx, member: discord.Member, indexes: str):

    warns = load_json(WARN_FILE)
    uid = str(member.id)

    if uid not in warns:
        return await ctx.send(f"{member.mention} has no warnings.")

    warn_list = warns[uid]

    try:
        parsed = parse_indexes(indexes)
    except:
        return await ctx.send("🚨 Format: `.dashwarns @user 1,2,3`")

    dashed = 0

    for i in parsed:
        if 1 <= i <= len(warn_list):
            warn_list[i-1]["dashed"] = True
            dashed += 1

    save_json(WARN_FILE, warns)

    embed = discord.Embed(
        title="Warnings Dashed",
        description=f"Dashed **{dashed} warning(s)** for {member.mention}",
        color=ORANGE
    )

    embed.set_thumbnail(url=member.display_avatar.url)

    await ctx.send(embed=embed)

# ================= CLEAR ALL =================
@bot.command(name="clearwarnings")
@has_role(WARN_CLEAR_ROLE)
async def clearwarnings(ctx, member: discord.Member):

    warns = load_json(WARN_FILE)

    if warns.pop(str(member.id), None) is None:
        return await ctx.send(f"{member.mention} had no warnings.")

    save_json(WARN_FILE, warns)

    embed = discord.Embed(
        title=f"{guild_emoji_str(ctx.guild,'verifygolden')} Warnings Cleared",
        description=f"All warnings removed for {member.mention}",
        color=GREEN
    )

    embed.set_thumbnail(url=member.display_avatar.url)

    await ctx.send(embed=embed)

# ================= WARN LEADERBOARD =================
class WarnPages(discord.ui.View):

    def __init__(self, pages):
        super().__init__(timeout=60)
        self.pages = pages
        self.page = 0

    async def update(self, interaction):
        await interaction.response.edit_message(embed=self.pages[self.page], view=self)

    @discord.ui.button(label="⬅ Previous", style=discord.ButtonStyle.secondary)
    async def prev(self, interaction, button):
        if self.page > 0:
            self.page -= 1
        await self.update(interaction)

    @discord.ui.button(label="Next ➡", style=discord.ButtonStyle.secondary)
    async def next(self, interaction, button):
        if self.page < len(self.pages)-1:
            self.page += 1
        await self.update(interaction)

@bot.command(name="checkwarns")
@commands.has_permissions(administrator=True)
async def checkwarns(ctx):

    warns = load_json(WARN_FILE)

    if not warns:
        return await ctx.send("🎉 No warnings recorded.")

    warn_list = [(int(uid), len(v)) for uid, v in warns.items()]
    warn_list.sort(key=lambda x: x[1], reverse=True)

    pages = []

    for i in range(0, len(warn_list), 10):

        embed = discord.Embed(
            title="Server Warnings",
            color=BLUE
        )

        for user_id, count in warn_list[i:i+10]:
            member = ctx.guild.get_member(user_id)

            embed.add_field(
                name=member.display_name if member else f"User {user_id}",
                value=f"🚨 **{count} warnings**",
                inline=False
            )

        pages.append(embed)

    for i, page in enumerate(pages):
        page.set_footer(text=f"Page {i+1}/{len(pages)}")

    view = WarnPages(pages)

    # send only ONE message
    message = await ctx.send(embed=pages[0], view=view)

    # attach message to view if your buttons use it
    view.message = message

    # Send first page with buttons
    await ctx.send(embed=pages[0], view=WarnPages(pages))
@bot.command(name="gcwarn")
@commands.has_permissions(administrator=True)
async def gcwarn(ctx):
    embed = discord.Embed(
        title="🚨 GC Middleman Notice",
        description=(
            "Kindly note that **we do NOT participate in GC Middleman** "
            "(Group Chat Middleman).\n\n"
            "If you encounter anyone engaging in this practice, please report immediately to "
            f"<@{OWNER_ID}>."
        ),
        color=discord.Color.red()
    )
    embed.set_footer(text="Your safety and security is our priority 💕")
    embed.set_thumbnail(url="https://cdn-icons-png.flaticon.com/512/564/564619.png")  # optional warning icon
    await ctx.send(embed=embed)




@bot.command(name="w")
async def whois(ctx, *, target: str = None):
    # -----------------------
    # USER HANDLING
    # -----------------------
    member = None
    role = None
    channel = None

    if ctx.message.mentions:
        member = ctx.message.mentions[0]

    elif target and target.isdigit():
        obj_id = int(target)
        member = ctx.guild.get_member(obj_id)
        if not member:
            role = ctx.guild.get_role(obj_id)
            if not role:
                channel = ctx.guild.get_channel(obj_id)

    elif target:
        member = discord.utils.find(
            lambda m: m.name.lower() == target.lower() or m.display_name.lower() == target.lower(),
            ctx.guild.members
        )
        if not member:
            role = discord.utils.find(lambda r: r.name.lower() == target.lower(), ctx.guild.roles)
            if not role:
                channel = discord.utils.find(lambda c: c.name.lower() == target.lower(), ctx.guild.channels)

    else:
        member = ctx.author

    # -----------------------
    # ROLE HANDLING
    # -----------------------
    if role:
        role_members = [m.mention for m in ctx.guild.members if role in m.roles]
        members_list = ", ".join(role_members) if role_members else "None"

        perms = [perm.replace("_", " ").title() for perm, value in role.permissions if value]
        perm_list = ", ".join(perms) if perms else "None"

        embed = discord.Embed(
            title=f"Role Info: {role.name}",
            color=role.color,
            timestamp=ctx.message.created_at
        )
        embed.add_field(name="Role ID", value=f"`{role.id}`", inline=False)
        embed.add_field(name="Color", value=str(role.color), inline=True)
        embed.add_field(name="Position", value=str(role.position), inline=True)
        embed.add_field(name="Mentionable?", value=str(role.mentionable), inline=True)
        embed.add_field(name="Hoisted?", value=str(role.hoist), inline=True)
        embed.add_field(name="Permissions", value=perm_list, inline=False)
        embed.add_field(name=f"Members with Role [{len(role_members)}]", value=members_list, inline=False)
        embed.set_footer(text=f"Requested by {ctx.author}", icon_url=ctx.author.display_avatar.url)

        await ctx.send(embed=embed)
        return

    # -----------------------
    # CHANNEL HANDLING
    # -----------------------
    if channel:
        perms_overwrites = []
        for target_obj, perms in channel.overwrites.items():
            allow = [p[0].replace("_", " ").title() for p in perms if p[1]]
            deny = [p[0].replace("_", " ").title() for p in perms if not p[1]]
            perms_overwrites.append(
                f"**{target_obj}**\nAllow: {', '.join(allow) if allow else 'None'}\n"
                f"Deny: {', '.join(deny) if deny else 'None'}"
            )

        overwrites_text = "\n\n".join(perms_overwrites) if perms_overwrites else "None"

        embed = discord.Embed(
            title=f"Channel Info: {channel.name}",
            color=discord.Color.from_rgb(255, 213, 0),
            timestamp=ctx.message.created_at
        )
        embed.add_field(name="Channel ID", value=f"`{channel.id}`", inline=False)
        embed.add_field(name="Category", value=channel.category.name if channel.category else "None", inline=True)
        embed.add_field(name="Type", value=str(channel.type).title(), inline=True)
        embed.add_field(name="NSFW?", value=str(getattr(channel, 'is_nsfw', False)), inline=True)
        embed.add_field(name="Topic", value=getattr(channel, 'topic', 'None'), inline=False)
        embed.add_field(name="Slowmode", value=f"{getattr(channel, 'slowmode_delay', 0)} seconds", inline=True)
        embed.add_field(name=f"Permission Overwrites [{len(perms_overwrites)}]", value=overwrites_text, inline=False)
        embed.set_footer(text=f"Requested by {ctx.author}", icon_url=ctx.author.display_avatar.url)

        await ctx.send(embed=embed)
        return

    # -----------------------
    # USER INFO EMBED
    # -----------------------
    if not member:
        error_embed = discord.Embed(
            title=f"{guild_emoji_str(ctx.guild,'developer')}  Not Found",
            description="I couldn’t find that user, role, or channel. Please check the ID or mention.",
            color=discord.Color.red()
        )
        error_embed.set_image(url="https://cdn.dribbble.com/users/285475/screenshots/2083086/dribbble_1.gif")
        error_embed.set_footer(text="Error Code: 404 • Not Found")
        await ctx.send(embed=error_embed)
        return

    joined_at = member.joined_at.strftime("%b %d, %Y • %H:%M:%S") if member.joined_at else "Unknown"
    created_at = member.created_at.strftime("%b %d, %Y • %H:%M:%S") if member.created_at else "Unknown"

    # -----------------------
    # ROLE DISPLAY WITH OVERFLOW HANDLING
    # -----------------------
    all_roles = [role.mention for role in reversed(member.roles) if role.name != "@everyone"]

    MAX_CHARS = 1024
    displayed_roles = []
    current_length = 0

    for r in all_roles:
        if current_length + len(r) + 2 > MAX_CHARS:
            break
        displayed_roles.append(r)
        current_length += len(r) + 2

    remaining = len(all_roles) - len(displayed_roles)

    role_list = ", ".join(displayed_roles)
    if remaining > 0:
        role_list += f"\n**+{remaining} more roles**"

    if not role_list:
        role_list = "None"

    # -----------------------
    # KEY PERMISSIONS
    # -----------------------
    key_perms = [
        ("administrator", "Administrator"),
        ("manage_channels", "Manage Channels"),
        ("manage_messages", "Manage Messages"),
        ("kick_members", "Kick Members"),
        ("ban_members", "Ban Members"),
        ("manage_roles", "Manage Roles"),
        ("manage_guild", "Manage Server"),
    ]
    perms = [name for attr, name in key_perms if getattr(member.guild_permissions, attr)]
    perm_list = ", ".join(perms) if perms else "None"

    # -----------------------
    # ACKNOWLEDGEMENTS
    # -----------------------
    if member == ctx.guild.owner:
        ack = f"{guild_emoji_str(ctx.guild,'server_owner')} Server Owner"
    elif member.guild_permissions.administrator:
        ack = f"{guild_emoji_str(ctx.guild,'admindbrown')} Administrator"
    elif member.guild_permissions.manage_guild:
        ack = f"{guild_emoji_str(ctx.guild,'developer')} Server Manager"
    else:
        ack = "None"

    embed = discord.Embed(
        title=f"{member.display_name}'s Profile",
        description=f"Here's what I found about **{member.mention}**",
        color=discord.Color.from_rgb(255, 213, 0),
        timestamp=ctx.message.created_at
    )
    embed.set_author(name=str(member), icon_url=member.display_avatar.url)
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.add_field(name=f"{guild_emoji_str(ctx.guild,'middleman')} User ID", value=f"`{member.id}`", inline=False)
    embed.add_field(name=f"{guild_emoji_str(ctx.guild,'emoji_113')} Joined Server", value=f"> {joined_at}", inline=True)
    embed.add_field(name=f"{guild_emoji_str(ctx.guild,'clocktime')} Account Created", value=f"> {created_at}", inline=True)
    embed.add_field(name=f"{guild_emoji_str(ctx.guild,'serverpartner')} Roles [{len(all_roles)}]", value=role_list, inline=False)
    embed.add_field(name=f"{guild_emoji_str(ctx.guild,'erm')} Key Permissions", value=perm_list, inline=False)
    embed.add_field(name=f"{guild_emoji_str(ctx.guild,'ingamemoderator')} Acknowledgements", value=ack, inline=False)
    embed.set_footer(text=f"Requested by {ctx.author}", icon_url=ctx.author.display_avatar.url)

    await ctx.send(embed=embed)


# ============================================================
# ANTI-NUKE LOGIC
# ============================================================

from collections import defaultdict, deque
from datetime import datetime, timezone
import asyncio
import json
import discord

DEFAULT_WINDOW = 30
CHANNEL_CHANGE_THRESHOLD = 6
BAN_THRESHOLD = 10
AUTOSTRIP_ON_THRESHOLD = True

# ==========================
# NEW SECURITY SETTINGS
# ==========================

LOCKDOWN_COOLDOWN = 120
OWNER_ALERT_ID = env_int("OWNER_ALERT_ID", OWNER_ID)

_last_lockdown = 0

_deleted_channels = {}
_deleted_roles = {}

_cfg = {}

# ==========================
# CONFIG LOAD / SAVE
# ==========================
def _load_config():
    global _cfg
    if ANTINUKE_CONFIG_FILE.exists():
        try:
            _cfg = json.loads(ANTINUKE_CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            _cfg = {}
    else:
        _cfg = {}
    return _cfg


def _save_config(cfg):
    try:
        ANTINUKE_CONFIG_FILE.write_text(
            json.dumps(cfg, indent=2),
            encoding="utf-8"
        )
    except Exception:
        pass


# ==========================
# GUILD CONFIG
# ==========================
def _ensure_gcfg(guild: discord.Guild):
    gid = str(guild.id)

    if gid not in _cfg:
        _cfg[gid] = {
            "log_channel": None,
            "whitelist": []
        }
        _save_config(_cfg)

    changed = False

    if "whitelist" not in _cfg[gid]:
        _cfg[gid]["whitelist"] = []
        changed = True

    if "log_channel" not in _cfg[gid]:
        _cfg[gid]["log_channel"] = None
        changed = True

    if changed:
        _save_config(_cfg)

    return _cfg[gid]


# ==========================
# COUNTERS
# ==========================
_counters = defaultdict(lambda: defaultdict(lambda: defaultdict(deque)))
_lock = asyncio.Lock()


# ==========================
# SERVER LOCKDOWN
# ==========================
async def _lockdown_server(guild: discord.Guild, reason: str):

    global _last_lockdown

    now = datetime.now(timezone.utc).timestamp()

    if now - _last_lockdown < LOCKDOWN_COOLDOWN:
        return

    _last_lockdown = now

    for channel in guild.text_channels:
        try:
            overwrite = channel.overwrites_for(guild.default_role)
            overwrite.send_messages = False
            await channel.set_permissions(guild.default_role, overwrite=overwrite)
        except Exception:
            pass

    await _antinuke_log(
        guild,
        f"🚨 SERVER LOCKDOWN ACTIVATED\nReason: {reason}"
    )

    try:
        user = await bot.fetch_user(OWNER_ALERT_ID)
        await user.send(
            f"🚨 AntiNuke lockdown triggered in **{guild.name}**\nReason: {reason}"
        )
    except Exception:
        pass


# ==========================
# LOGGING
# ==========================
async def _antinuke_log(guild: discord.Guild, text: str):
    try:
        target_ch = bot.get_channel(LOG_CHANNEL_ID)

        if target_ch is None:
            target_ch = guild.get_channel(LOG_CHANNEL_ID) or guild.system_channel

        content = f"<@{NOTIFY_USER_ID}> " + (f"<@{OWNER_ID}" if OWNER_ID else "Owner not configured") + f" {text}"

        embed = discord.Embed(
            description=text,
            color=discord.Color.red(),
            timestamp=datetime.now(timezone.utc)
        )

        if bot.user:
            embed.set_author(
                name="AntiNuke",
                icon_url=bot.user.avatar.url if bot.user.avatar else None
            )

        if target_ch:
            try:
                await target_ch.send(content=content, embed=embed)
            except Exception:
                try:
                    await target_ch.send(content)
                except Exception:
                    pass
    except Exception:
        pass


# ==========================
# AUDIT LOG FETCH
# ==========================
async def _get_audit_actor(
    guild: discord.Guild,
    action: discord.AuditLogAction,
    target=None,
    time_window=10
):
    try:
        async for entry in guild.audit_logs(limit=8, action=action):

            if target and getattr(entry.target, "id", None) != getattr(target, "id", None):
                continue

            if (datetime.now(timezone.utc) - entry.created_at).total_seconds() > time_window:
                continue

            return entry.user

    except Exception:
        return None

    return None


# ==========================
# PRUNE EVENTS
# ==========================
def _prune_deque(dq: deque, window: int):

    cutoff = datetime.now(timezone.utc).timestamp() - window

    while dq and dq[0] < cutoff:
        dq.popleft()


# ==========================
# STRIP ROLES
# ==========================
async def _strip_dangerous_roles(
    guild: discord.Guild,
    member: discord.Member,
    reason: str
):

    if not member or member == guild.owner or member == guild.me:
        return

    if member.top_role >= guild.me.top_role:
        return

    removed = []

    try:

        for role in list(member.roles)[1:]:

            perms = role.permissions

            if (
                perms.administrator
                or perms.manage_guild
                or perms.manage_roles
                or perms.ban_members
                or perms.kick_members
            ):

                try:
                    await member.remove_roles(
                        role,
                        reason=f"AntiNuke strip: {reason}"
                    )
                    removed.append(role.name)
                except Exception:
                    pass

        if removed:
            await _antinuke_log(
                guild,
                f"AntiNuke: removed roles {removed} from {member} ({member.id}) — reason: {reason}"
            )

    except Exception as e:

        await _antinuke_log(
            guild,
            f"AntiNuke: failed to strip roles from {member}: {e}"
        )


# ==========================
# REGISTER ACTION
# ==========================
async def _register_action(
    guild: discord.Guild,
    user_id: int,
    action_key: str,
    window=DEFAULT_WINDOW,
    threshold=None
):

    async with _lock:

        dq = _counters[guild.id][user_id][action_key]

        dq.append(datetime.now(timezone.utc).timestamp())

        _prune_deque(dq, window)

        count = len(dq)

        await _antinuke_log(
            guild,
            f"AntiNuke detected {action_key} by <@{user_id}> ({count}/{threshold})"
        )

        if threshold and count >= threshold:

            try:
                member = guild.get_member(user_id) or await guild.fetch_member(user_id)
            except Exception:
                member = None

            if AUTOSTRIP_ON_THRESHOLD:
                await _strip_dangerous_roles(
                    guild,
                    member,
                    f"{action_key} x{count} (threshold {threshold})"
                )

            await _lockdown_server(
                guild,
                f"{action_key} threshold exceeded by {user_id}"
            )

            dq.clear()


# ============================================================
# EVENTS
# ============================================================

@bot.event
async def on_guild_channel_create(channel):

    guild = channel.guild

    actor = await _get_audit_actor(
        guild,
        discord.AuditLogAction.channel_create,
        target=channel,
        time_window=8
    )

    if actor and not actor.bot:

        gcfg = _ensure_gcfg(guild)

        whitelist = [int(x) for x in gcfg.get("whitelist", [])]

        if actor.id not in whitelist:

            await _register_action(
                guild,
                actor.id,
                "channel_change",
                threshold=CHANNEL_CHANGE_THRESHOLD
            )


@bot.event
async def on_guild_channel_delete(channel):

    guild = channel.guild

    _deleted_channels[channel.id] = {
        "name": channel.name,
        "category": channel.category,
        "position": channel.position
    }

    actor = await _get_audit_actor(
        guild,
        discord.AuditLogAction.channel_delete,
        target=channel,
        time_window=8
    )

    if actor and not actor.bot:

        gcfg = _ensure_gcfg(guild)

        whitelist = [int(x) for x in gcfg.get("whitelist", [])]

        if actor.id not in whitelist:

            try:

                data = _deleted_channels[channel.id]

                new_channel = await guild.create_text_channel(
                    name=data["name"],
                    category=data["category"]
                )

                await new_channel.edit(position=data["position"])

                await _antinuke_log(
                    guild,
                    f"AntiNuke restored deleted channel **{data['name']}**"
                )

            except Exception:
                pass

            await _register_action(
                guild,
                actor.id,
                "channel_change",
                threshold=CHANNEL_CHANGE_THRESHOLD
            )


@bot.event
async def on_guild_role_delete(role):

    guild = role.guild

    _deleted_roles[role.id] = {
        "name": role.name,
        "permissions": role.permissions,
        "color": role.color,
        "hoist": role.hoist,
        "mentionable": role.mentionable
    }

    actor = await _get_audit_actor(
        guild,
        discord.AuditLogAction.role_delete,
        target=role,
        time_window=8
    )

    if not actor or actor.bot:
        return

    gcfg = _ensure_gcfg(guild)

    whitelist = [int(x) for x in gcfg.get("whitelist", [])]

    if actor.id in whitelist:
        return

    try:

        data = _deleted_roles[role.id]

        await guild.create_role(
            name=data["name"],
            permissions=data["permissions"],
            color=data["color"],
            hoist=data["hoist"],
            mentionable=data["mentionable"],
            reason="AntiNuke role restore"
        )

        await _antinuke_log(
            guild,
            f"AntiNuke restored deleted role **{data['name']}**"
        )

    except Exception:
        pass


@bot.event
async def on_member_ban(guild, user):

    actor = await _get_audit_actor(
        guild,
        discord.AuditLogAction.ban,
        target=user,
        time_window=8
    )

    if actor and not actor.bot:

        gcfg = _ensure_gcfg(guild)

        whitelist = [int(x) for x in gcfg.get("whitelist", [])]

        if actor.id not in whitelist:

            await _register_action(
                guild,
                actor.id,
                "mass_ban",
                threshold=BAN_THRESHOLD
            )


@bot.event
async def on_webhooks_update(channel):

    guild = channel.guild

    actor = await _get_audit_actor(
        guild,
        discord.AuditLogAction.webhook_create,
        time_window=6
    )

    if not actor or actor.bot:
        return

    gcfg = _ensure_gcfg(guild)

    whitelist = [int(x) for x in gcfg.get("whitelist", [])]

    if actor.id in whitelist:
        return

    try:

        webhooks = await channel.webhooks()

        deleted = []

        now_ts = datetime.now(timezone.utc).timestamp()

        for wh in webhooks:

            try:

                if wh.created_at and (now_ts - wh.created_at.timestamp()) < 60:

                    await wh.delete(reason="AntiNuke: webhook auto-delete")

                    deleted.append(wh.name)

            except Exception:
                pass

        await _antinuke_log(
            guild,
            f"AntiNuke: actor {actor} created webhook(s) in #{channel.name}; deleted: {deleted}"
        )

        await _register_action(
            guild,
            actor.id,
            "webhook_create",
            threshold=1
        )

    except Exception as e:

        await _antinuke_log(
            guild,
            f"AntiNuke: failed to handle webhooks in #{channel.name}: {e}"
        )


# ============================================================
# UNLOCKDOWN COMMAND
# ============================================================

@bot.command(name="unlockdown")
async def unlockdown(ctx):

    if ctx.author.id != OWNER_ALERT_ID:
        return

    guild = ctx.guild

    for channel in guild.text_channels:
        try:
            overwrite = channel.overwrites_for(guild.default_role)
            overwrite.send_messages = None
            await channel.set_permissions(guild.default_role, overwrite=overwrite)
        except Exception:
            pass

    await ctx.send("✅ Server lockdown removed. Channels restored.")


# ============================================================
# WHITELIST COMMANDS
# ============================================================

def _is_owner(ctx):
    return ctx.author.id == OWNER_ID


@bot.group(name="whitelist", invoke_without_command=True)
async def whitelist(ctx):

    if not _is_owner(ctx):
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'XXX')} You are not authorized to use whitelist commands.")

    await ctx.send("Available subcommands: add, remove, list")


@whitelist.command(name="add")
async def whitelist_add(ctx, user: discord.User):

    if not _is_owner(ctx):
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'XXX')} You are not authorized to use whitelist commands.")

    gcfg = _ensure_gcfg(ctx.guild)

    uid = int(user.id)

    if uid in gcfg.get("whitelist", []):
        return await ctx.send(f"🚨 {user.mention} is already whitelisted.")

    gcfg["whitelist"].append(uid)

    _save_config(_cfg)

    await ctx.send(
        f"{guild_emoji_str(ctx.guild,'verifygolden')} {user.mention} has been added to the whitelist."
    )


@whitelist.command(name="remove")
async def whitelist_remove(ctx, user: discord.User):

    if not _is_owner(ctx):
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'XXX')} You are not authorized to use whitelist commands.")

    gcfg = _ensure_gcfg(ctx.guild)

    uid = int(user.id)

    if uid not in gcfg.get("whitelist", []):
        return await ctx.send(f"🚨 {user.mention} is not in the whitelist.")

    gcfg["whitelist"].remove(uid)

    _save_config(_cfg)

    await ctx.send(
        f"{guild_emoji_str(ctx.guild,'verifygolden')} {user.mention} has been removed from the whitelist."
    )


@whitelist.command(name="list")
async def whitelist_list(ctx):

    if not _is_owner(ctx):
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'XXX')} You are not authorized to use whitelist commands.")

    gcfg = _ensure_gcfg(ctx.guild)

    ids = gcfg.get("whitelist", [])

    if not ids:
        return await ctx.send("Whitelist is empty.")

    lines = "\n".join(f"- <@{uid}> (`{uid}`)" for uid in ids)

    await ctx.send(f"**Whitelisted Users:**\n{lines}")

# ============================================================
# REACTIONS LOGGING EVENTS (Fixed & Upgraded)
# ============================================================
from discord import RawReactionActionEvent
from datetime import datetime, timezone

@bot.event
async def on_raw_reaction_add(payload: RawReactionActionEvent):
    if payload.user_id == bot.user.id:
        return

    guild = bot.get_guild(payload.guild_id)
    if not guild:
        return

    channel = bot.get_channel(LOG_CHANNEL_ID)
    try:
        msg_channel = bot.get_channel(payload.channel_id)
        message = await msg_channel.fetch_message(payload.message_id)
        author_name = message.author.name
        jump_url = message.jump_url
    except Exception:
        author_name = "Unknown"
        jump_url = "Unknown"

    embed = discord.Embed(
        title="📌 Reaction Added",
        color=0x00FF00,
        timestamp=datetime.now(timezone.utc)
    )
    embed.add_field(name="User", value=f"<@{payload.user_id}>", inline=True)
    embed.add_field(name="Emoji", value=str(payload.emoji), inline=True)
    embed.add_field(name="Message Author", value=author_name, inline=True)
    embed.add_field(name="Message", value=f"[Jump]({jump_url})", inline=False)
    embed.set_footer(text=f"Message ID: {payload.message_id} | Channel ID: {payload.channel_id}")

    if channel:
        try:
            await channel.send(embed=embed)
        except Exception:
            pass

@bot.event
async def on_raw_reaction_remove(payload: RawReactionActionEvent):
    if payload.user_id == bot.user.id:
        return

    channel = bot.get_channel(LOG_CHANNEL_ID)
    embed = discord.Embed(
        title=f"{CROSS} Reaction Removed",
        color=0xFFA500,
        timestamp=datetime.now(timezone.utc)
    )
    embed.add_field(name="User", value=f"<@{payload.user_id}>", inline=True)
    embed.add_field(name="Emoji", value=str(payload.emoji), inline=True)
    embed.set_footer(text=f"Message ID: {payload.message_id} | Channel ID: {payload.channel_id}")

    if channel:
        try:
            await channel.send(embed=embed)
        except Exception:
            pass

@bot.event
async def on_raw_reaction_clear(payload: RawReactionActionEvent):
    channel = bot.get_channel(LOG_CHANNEL_ID)
    embed = discord.Embed(
        title="⚠️ All Reactions Cleared",
        color=0xFFFF00,
        timestamp=datetime.now(timezone.utc)
    )
    embed.set_footer(text=f"Message ID: {payload.message_id} | Channel ID: {payload.channel_id}")

    if channel:
        try:
            await channel.send(embed=embed)
        except Exception:
            pass

# ============================================================
# ROLES & SERVER INFO
# ============================================================
@bot.command(name="roles")
async def roles(ctx):
    allowed_role_id = resolve_role(ctx.guild, 'staff')
    if not allowed_role_id or allowed_role_id not in [role.id for role in ctx.author.roles]:
        return  # silently ignore if user doesn't have the role

    guild = ctx.guild

    # Sort roles by position (highest first)
    roles_list = sorted(guild.roles, key=lambda r: r.position, reverse=True)

    # Remove @everyone
    roles_list = [role for role in roles_list if role.name != "@everyone"]

    # Split roles into chunks (cleaner display)
    chunk_size = 20
    chunks = [roles_list[i:i + chunk_size] for i in range(0, len(roles_list), chunk_size)]

    embed = discord.Embed(
        title=f"📜 Roles in {guild.name}",
        description=f"Total Roles: **{len(roles_list)}**",
        color=discord.Color.from_rgb(255, 213, 0)
    )

    for i, chunk in enumerate(chunks, start=1):
        embed.add_field(
            name=f"Role Group {i}",
            value="\n".join(role.mention for role in chunk),
            inline=False
        )

    embed.set_footer(text=f"Requested by {ctx.author}")

    await ctx.send(embed=embed)


CO_OWNER_ID = env_int("CO_OWNER_ID", None)  # Co-owner ID (configure via env or /configure-role)

# -------------------------
# Prefix Command
# -------------------------
@bot.command(name="serverinfo")
async def serverinfo(ctx):
    allowed_role_id = resolve_role(ctx.guild, 'staff')
    if not allowed_role_id or allowed_role_id not in [role.id for role in ctx.author.roles]:
        return  # silently ignore if user doesn't have the role

    guild = ctx.guild
    total_members = guild.member_count
    humans = len([m for m in guild.members if not m.bot])
    bots = total_members - humans
    roles_count = len(guild.roles)
    text_channels = len([c for c in guild.channels if isinstance(c, discord.TextChannel)])
    voice_channels = len([c for c in guild.channels if isinstance(c, discord.VoiceChannel)])
    categories = len([c for c in guild.channels if isinstance(c, discord.CategoryChannel)])

    # FORCE co-owner from ID
    co_owner = guild.get_member(CO_OWNER_ID)
    co_owner_name = co_owner.mention if co_owner else f"<@{CO_OWNER_ID}>"

    embed = discord.Embed(
        title=f"📊 Server Info: {guild.name}",
        color=discord.Color.from_rgb(255, 213, 0),
        timestamp=datetime.utcnow()
    )

    if guild.icon:
        embed.set_thumbnail(url=guild.icon.url)
    if guild.banner:
        embed.set_image(url=guild.banner.url)

    embed.add_field(
        name=f"{guild_emoji_str(guild,'owner_crown')} Owner",
        value=f"{guild.owner}",
        inline=True
    )
    embed.add_field(
        name=f"{guild_emoji_str(guild,'emoji0')} Co-Owner",
        value=co_owner_name,
        inline=True
    )
    embed.add_field(
        name=f"{guild_emoji_str(guild,'memberrole')} Members",
        value=f"Total: {total_members}\nHumans: {humans}\nBots: {bots}",
        inline=True
    )
    embed.add_field(
        name="🎨 Roles",
        value=f"{roles_count} roles",
        inline=True
    )
    embed.add_field(
        name="📁 Channels",
        value=f"Text: {text_channels}\nVoice: {voice_channels}\nCategories: {categories}",
        inline=True
    )
    embed.add_field(
        name=f"{guild_emoji_str(guild,'developer')} Verification Level",
        value=str(guild.verification_level).title(),
        inline=True
    )
    embed.add_field(
        name=f"{guild_emoji_str(guild,'nitro_ad')} Boosts",
        value=f"Level {guild.premium_tier} ({guild.premium_subscription_count} boosts)",
        inline=True
    )
    embed.add_field(
        name=f"{guild_emoji_str(guild,'emoji_113')} Created On",
        value=guild.created_at.strftime("%d %b %Y"),
        inline=True
    )

    await ctx.send(embed=embed)

# ==========================
# AFK + INVITE FILTER SYSTEM
# ==========================

import os
import json
import time
import discord
from discord.ext import commands
from datetime import timedelta

TICK = "✅"
CROSS = "❌"
WARNING = "🚨 "

AFK_FILE = "afk_data.json"


# -------------------------
# JSON HELPERS
# -------------------------
def load_json(filename):
    if not os.path.exists(filename):
        return {}
    try:
        with open(filename, "r", encoding="utf-8") as f:
            return json.load(f)
    except:
        return {}


def save_json(filename, data):
    with open(filename, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4)


# -------------------------
# TIME FORMATTER
# -------------------------
def format_duration(seconds):
    seconds = int(seconds)
    minutes, sec = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)

    if days:
        return f"{days}d {hours}h {minutes}m"
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {sec}s"
    return f"{sec}s"


# -------------------------
# INVITE CHECKER
# -------------------------
def contains_invite(text):
    if not text:
        return False
    t = text.lower()
    return (
        "discord.gg/" in t or
        "discord.com/invite/" in t or
        "discordapp.com/invite/" in t or
        ".gg/" in t
    )


# -------------------------
# AFK COMMAND
# -------------------------
@bot.command(name="afk")
async def afk(ctx, *, reason="AFK"):
    reason = discord.utils.escape_mentions(reason)

    data = load_json(AFK_FILE)
    data[str(ctx.author.id)] = {
        "reason": reason,
        "time": time.time()
    }

    save_json(AFK_FILE, data)

    await ctx.send(
        f"{TICK} {ctx.author.mention} is now AFK: **{reason}**"
    )


# -------------------------
# MESSAGE EVENT
# -------------------------
@bot.event
async def on_message(message):
    if message.author.bot:
        return

    # Ignore DMs (prevents crashes)
    if not message.guild:
        return

    afk_data = load_json(AFK_FILE)
    author_id = str(message.author.id)

    # 1 — Remove AFK when user returns
    if author_id in afk_data:
        duration = time.time() - afk_data[author_id]["time"]
        formatted = format_duration(duration)

        del afk_data[author_id]
        save_json(AFK_FILE, afk_data)

        await message.channel.send(
            f"{guild_emoji_str(message.guild,'poke_hi')} Welcome back {message.author.mention}! "
            f"You were AFK for **{formatted}**."
        )

    # 2 — Notify when mentioning AFK users
    for user in message.mentions:
        uid = str(user.id)
        if uid in afk_data:
            duration = time.time() - afk_data[uid]["time"]
            formatted = format_duration(duration)

            await message.channel.send(
                f"{WARNING} **{user.display_name}** is AFK: "
                f"{afk_data[uid]['reason']} (**{formatted} ago**)"
            )

    # 3 — Invite filter
    if contains_invite(message.content):
        if not message.author.guild_permissions.manage_guild:
            try:
                await message.delete()
                await message.channel.send(
                    f"{WARNING} {message.author.mention}, Discord invites are not allowed.",
                    delete_after=7
                )
            except:
                pass
            return

    # Process commands LAST
    await bot.process_commands(message)


# -------------------------
# MESSAGE EDIT EVENT
# -------------------------
@bot.event
async def on_message_edit(before, after):
    if after.author.bot:
        return

    if not after.guild:
        return

    if contains_invite(after.content):
        if not after.author.guild_permissions.manage_guild:
            try:
                await after.delete()
                await after.channel.send(
                    f"{WARNING} {after.author.mention}, Discord invites are not allowed.",
                    delete_after=7
                )
            except:
                pass


from datetime import datetime, timedelta
import discord
from discord.ext import commands
from discord import app_commands

# -----------------------
# Helper: parse duration
# -----------------------
def parse_duration(duration: str):
    try:
        units = {
            's': 1,
            'm': 60,
            'h': 3600,
            'd': 86400,
            'w': 604800
        }
        unit = duration[-1].lower()
        if unit not in units:
            return None
        value = int(duration[:-1])
        return timedelta(seconds=value * units[unit])
    except:
        return None


# -------------------------
# Cooldown tracking for ban only
# -------------------------
ban_cooldowns = {}  # moderator_id: last_ban_time

# Role ID required to use ban/unban
BAN_PERMISSION_ROLE_ID = env_int("BAN_PERMISSION_ROLE_ID", None)


# -------------------------
# PREFIX COMMAND: BAN
# -------------------------
@bot.command(name="ban")
async def ban(ctx, member: discord.Member = None, *, reason: str = None):

    if not any(role.id == BAN_PERMISSION_ROLE_ID for role in ctx.author.roles):
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'studalertred')} You do not have permission to use this command.")

    if member is None:
        return await ctx.send("Usage: `.ban <member> <reason>`")

    if not reason or reason.strip() == "":
        return await ctx.send("🚨  You must provide a reason for the ban.")

    # Cooldown (30 minutes)
    last_ban = ban_cooldowns.get(ctx.author.id)
    if last_ban and datetime.utcnow() - last_ban < timedelta(minutes=30):
        remaining = timedelta(minutes=30) - (datetime.utcnow() - last_ban)
        return await ctx.send(
            f"🚨  You can ban again in {str(remaining).split('.')[0]}."
        )

    # Safety checks
    if member.id == ctx.author.id:
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'studalertred')} You cannot ban yourself.")
    if member.id == ctx.bot.user.id:
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'studalertred')} You cannot ban the bot.")
    if member.top_role >= ctx.author.top_role:
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'studalertred')} Cannot ban someone with equal or higher role.")
    if member.top_role >= ctx.guild.me.top_role:
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'studalertred')} Cannot ban someone higher than me.")
    if not ctx.guild.me.guild_permissions.ban_members:
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'studalertred')} I don’t have permission to ban members.")

    try:
        await member.ban(reason=reason)
        ban_cooldowns[ctx.author.id] = datetime.utcnow()
        await ctx.send(
            f"{guild_emoji_str(ctx.guild,'verifygolden')} {member.mention} has been banned.\n📝 Reason: {reason}"
        )
    except Exception as e:
        await ctx.send(
            f"{guild_emoji_str(ctx.guild,'studalertred')} Could not ban {member.mention}. Error: `{e}`"
        )


# -------------------------
# PREFIX COMMAND: UNBAN
# -------------------------
@bot.command(name="unban")
async def unban(ctx, user: discord.User = None, *, reason: str = None):

    if not any(role.id == BAN_PERMISSION_ROLE_ID for role in ctx.author.roles):
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'studalertred')} You do not have permission to use this command.")

    if user is None:
        return await ctx.send("Usage: `.unban <user> <reason>`")

    if not reason or reason.strip() == "":
        return await ctx.send("🚨  You must provide a reason for the unban.")

    try:
        await ctx.guild.unban(user, reason=reason)
        await ctx.send(
            f"{guild_emoji_str(ctx.guild,'verifygolden')} {user.mention} has been unbanned.\n📝 Reason: {reason}"
        )
    except Exception as e:
        await ctx.send(
            f"{guild_emoji_str(ctx.guild,'studalertred')} Could not unban {user.mention}. Error: `{e}`"
        )


# -------------------------
# SLASH COMMAND: BAN
# -------------------------
@bot.tree.command(name="ban", description="Ban a member")
@app_commands.describe(member="Member to ban", reason="Reason for ban")
async def ban_slash(interaction: discord.Interaction, member: discord.Member, reason: str):

    if not any(role.id == BAN_PERMISSION_ROLE_ID for role in interaction.user.roles):
        return await interaction.response.send_message(
            f"{guild_emoji_str(interaction.guild,'studalertred')} You do not have permission.",
            ephemeral=True
        )

    if not reason or reason.strip() == "":
        return await interaction.response.send_message(
            "🚨 You must provide a reason.",
            ephemeral=True
        )

    last_ban = ban_cooldowns.get(interaction.user.id)
    if last_ban and datetime.utcnow() - last_ban < timedelta(minutes=30):
        remaining = timedelta(minutes=30) - (datetime.utcnow() - last_ban)
        return await interaction.response.send_message(
            f"🚨  You can ban again in {str(remaining).split('.')[0]}.",
            ephemeral=True
        )

    if member.id in (interaction.user.id, interaction.guild.me.id):
        return await interaction.response.send_message(
            f"{guild_emoji_str(interaction.guild,'studalertred')} Cannot ban this member.",
            ephemeral=True
        )

    if member.top_role >= interaction.user.top_role or member.top_role >= interaction.guild.me.top_role:
        return await interaction.response.send_message(
            f"{guild_emoji_str(interaction.guild,'studalertred')} Cannot ban due to role hierarchy.",
            ephemeral=True
        )

    try:
        await member.ban(reason=reason)
        ban_cooldowns[interaction.user.id] = datetime.utcnow()
        await interaction.response.send_message(
            f"{guild_emoji_str(ctx.guild,'verifygolden')} {member.mention} has been banned.\n📝 Reason: {reason}"
        )
    except Exception as e:
        await interaction.response.send_message(
            f"{guild_emoji_str(interaction.guild,'studalertred')} Could not ban {member.mention}. Error: `{e}`",
            ephemeral=True
        )


# -------------------------
# SLASH COMMAND: UNBAN
# -------------------------
@bot.tree.command(name="unban", description="Unban a member")
@app_commands.describe(user="User to unban", reason="Reason for unban")
async def unban_slash(interaction: discord.Interaction, user: discord.User, reason: str):

    if not any(role.id == BAN_PERMISSION_ROLE_ID for role in interaction.user.roles):
        return await interaction.response.send_message(
            f"{guild_emoji_str(interaction.guild,'studalertred')} You do not have permission.",
            ephemeral=True
        )

    if not reason or reason.strip() == "":
        return await interaction.response.send_message(
            "🚨 You must provide a reason.",
            ephemeral=True
        )

    try:
        await interaction.guild.unban(user, reason=reason)
        await interaction.response.send_message(
            f"{guild_emoji_str(ctx.guild,'verifygolden')} {user.mention} has been unbanned.\n📝 Reason: {reason}"
        )
    except Exception as e:
        await interaction.response.send_message(
            f"{guild_emoji_str(interaction.guild,'studalertred')} Could not unban {user.mention}. Error: `{e}`",
            ephemeral=True
        )


import time
from collections import defaultdict
import discord
from discord import app_commands

# ============================================================
# KICK COMMANDS
# ============================================================

KICK_PERMISSION_ROLE_ID = env_int("KICK_PERMISSION_ROLE_ID", None)  # Only users with this role can kick
last_kick_time = defaultdict(lambda: 0)  # user_id: timestamp
KICK_COOLDOWN = 1800  # 30 minutes


@bot.command(name="kick")
async def kick(ctx, member: discord.Member = None, *, reason: str = None):
    if not any(role.id == KICK_PERMISSION_ROLE_ID for role in ctx.author.roles):
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'studalertred')} You do not have permission to use this command.")

    now = time.time()
    remaining = int((KICK_COOLDOWN - (now - last_kick_time[ctx.author.id])) / 60)
    if remaining > 0:
        return await ctx.send(
            f"🚨  You must wait {remaining} more minutes before using kick again."
        )

    if member is None:
        return await ctx.send("Usage: `.kick <member> <reason>`")
    if not reason or reason.strip() == "":
        return await ctx.send("🚨  You must provide a reason for the kick.")

    if member.id == ctx.author.id:
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'studalertred')} You cannot kick yourself.")
    if member.id == ctx.bot.user.id:
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'studalertred')} You cannot kick the bot.")
    if member.top_role >= ctx.author.top_role:
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'studalertred')} Cannot kick someone with equal or higher role.")
    if member.top_role >= ctx.guild.me.top_role:
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'studalertred')} Cannot kick someone higher than me.")
    if not ctx.guild.me.guild_permissions.kick_members:
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'studalertred')} I don’t have permission to kick members.")

    try:
        await member.kick(reason=reason)
        last_kick_time[ctx.author.id] = now
        await ctx.send(
            f"{guild_emoji_str(ctx.guild,'verifygolden')} {member.mention} has been kicked.\n📝 Reason: {reason}"
        )
    except Exception as e:
        await ctx.send(
            f"{guild_emoji_str(ctx.guild,'studalertred')} Could not kick {member.mention}. Error: `{e}`"
        )


@bot.tree.command(name="kick", description="Kick a member")
@app_commands.describe(member="Member to kick", reason="Reason for kick")
async def kick_slash(interaction: discord.Interaction, member: discord.Member, reason: str):
    if not any(role.id == KICK_PERMISSION_ROLE_ID for role in interaction.user.roles):
        return await interaction.response.send_message(
            f"{guild_emoji_str(interaction.guild,'studalertred')} You do not have permission.",
            ephemeral=True
        )

    now = time.time()
    remaining = int((KICK_COOLDOWN - (now - last_kick_time[interaction.user.id])) / 60)
    if remaining > 0:
        return await interaction.response.send_message(
            f"🚨  You must wait {remaining} more minutes before using kick again.",
            ephemeral=True
        )

    if not reason or reason.strip() == "":
        return await interaction.response.send_message(
            "🚨  You must provide a reason.",
            ephemeral=True
        )

    if member.id in (interaction.user.id, interaction.guild.me.id):
        return await interaction.response.send_message(
            f"{guild_emoji_str(interaction.guild,'studalertred')} Cannot kick this member.",
            ephemeral=True
        )
    if member.top_role >= interaction.user.top_role:
        return await interaction.response.send_message(
            f"{guild_emoji_str(interaction.guild,'studalertred')} Cannot kick someone with equal or higher role.",
            ephemeral=True
        )
    if member.top_role >= interaction.guild.me.top_role:
        return await interaction.response.send_message(
            f"{guild_emoji_str(interaction.guild,'studalertred')} Cannot kick someone higher than me.",
            ephemeral=True
        )

    try:
        await member.kick(reason=reason)
        last_kick_time[interaction.user.id] = now
        await interaction.response.send_message(
            f"{guild_emoji_str(interaction.guild,'verifygolden')} {member.mention} has been kicked.\n📝 Reason: {reason}"
        )
    except Exception as e:
        await interaction.response.send_message(
            f"{guild_emoji_str(interaction.guild,'studalertred')} Could not kick {member.mention}. Error: `{e}`",
            ephemeral=True
        )


# ============================================================
# TIMEOUT COMMANDS
# ============================================================

import re
from datetime import timedelta
import discord
from discord import app_commands

TIMEOUT_PERMISSION_ROLE_ID = env_int("TIMEOUT_PERMISSION_ROLE_ID", None)


# ---------------- PARSE DURATION ----------------
def parse_duration(duration: str):
    match = re.fullmatch(r"(\d+)([smhdw])", duration.lower())
    if not match:
        return None

    value, unit = match.groups()
    value = int(value)

    return {
        "s": timedelta(seconds=value),
        "m": timedelta(minutes=value),
        "h": timedelta(hours=value),
        "d": timedelta(days=value),
        "w": timedelta(weeks=value),
    }[unit]


# ---------------- PREFIX TIMEOUT ----------------
@bot.command(name="to")
async def to(ctx, member: discord.Member = None, duration: str = None, *, reason: str = "No reason provided"):
    if not any(role.id == TIMEOUT_PERMISSION_ROLE_ID for role in ctx.author.roles):
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'studalertred')} You do not have permission to use this command.")

    if not member or not duration:
        return await ctx.send("`.to <member> <duration> [reason]`")

    td = parse_duration(duration)
    if not td:
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'studalertred')} Invalid duration! Use `10s`, `5m`, `2h`, `1d`, or `1w`.")

    if member.top_role >= ctx.author.top_role:
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'studalertred')} Cannot timeout someone with equal or higher role.")
    if member.top_role >= ctx.guild.me.top_role:
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'studalertred')} Cannot timeout someone higher than me.")

    try:
        await member.timeout(td, reason=reason)

        # DM USER
        try:
            await member.send(
                f"{guild_emoji_str(ctx.guild,'studalertred')} You have been **timed out** in **{ctx.guild.name}**\n"
                f"⏱ Duration: **{duration}**\n"
                f"📝 Reason: {reason}"
            )
        except discord.Forbidden:
            pass  # DM closed, ignore

        await ctx.send(
            f"{guild_emoji_str(ctx.guild,'verifygolden')} {member.mention} has been timed out for **{duration}**.\n📝 Reason: {reason}"
        )

    except discord.Forbidden:
        await ctx.send(f"{guild_emoji_str(ctx.guild,'studalertred')} I don’t have permission to timeout that member.")
    except Exception as e:
        await ctx.send(f"{guild_emoji_str(ctx.guild,'studalertred')} Error: `{e}`")


# ---------------- SLASH TIMEOUT ----------------
@bot.tree.command(name="to", description="Timeout a member")
@app_commands.describe(member="Member to timeout", duration="Duration", reason="Reason")
async def to_slash(interaction: discord.Interaction, member: discord.Member, duration: str, reason: str = "No reason provided"):
    if not any(role.id == TIMEOUT_PERMISSION_ROLE_ID for role in interaction.user.roles):
        return await interaction.response.send_message(f"{guild_emoji_str(interaction.guild,'studalertred')} You do not have permission.", ephemeral=True)

    td = parse_duration(duration)
    if not td:
        return await interaction.response.send_message(f"{guild_emoji_str(interaction.guild,'studalertred')} Invalid duration format.", ephemeral=True)

    if member.top_role >= interaction.user.top_role:
        return await interaction.response.send_message(f"{guild_emoji_str(interaction.guild,'studalertred')} Cannot timeout someone with equal or higher role.", ephemeral=True)
    if member.top_role >= interaction.guild.me.top_role:
        return await interaction.response.send_message(f"{guild_emoji_str(interaction.guild,'studalertred')} Cannot timeout someone higher than me.", ephemeral=True)

    try:
        await member.timeout(td, reason=reason)

        # DM USER
            try:
            await member.send(
                f"{guild_emoji_str(interaction.guild,'studalertred')} You have been **timed out** in **{interaction.guild.name}**\n"
                f"⏱ Duration: **{duration}**\n"
                f"📝 Reason: {reason}"
            )
        except discord.Forbidden:
            pass

        await interaction.response.send_message(
            f"{guild_emoji_str(interaction.guild,'verifygolden')} {member.mention} has been timed out for **{duration}**.\n📝 Reason: {reason}"
        )

    except Exception as e:
        await interaction.response.send_message(f"{guild_emoji_str(interaction.guild,'studalertred')} Error: `{e}`", ephemeral=True)


# ---------------- PREFIX REMOVE TIMEOUT ----------------
@bot.command(name="rto")
async def rto(ctx, member: discord.Member = None):
    if not any(role.id == TIMEOUT_PERMISSION_ROLE_ID for role in ctx.author.roles):
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'studalertred')} You do not have permission.")

    if not member:
        return await ctx.send("`.rto <member>`")

    try:
        await member.timeout(None)
        await ctx.send(
            f"{guild_emoji_str(ctx.guild,'verifygolden')} {member.mention} has been **removed from timeout**."
        )
    except Exception as e:
        await ctx.send(f"{guild_emoji_str(ctx.guild,'studalertred')} Error: `{e}`")


# ---------------- SLASH REMOVE TIMEOUT ----------------
@bot.tree.command(name="rto", description="Remove timeout from a member")
@app_commands.describe(member="Member to remove timeout")
async def rto_slash(interaction: discord.Interaction, member: discord.Member):
    if not any(role.id == TIMEOUT_PERMISSION_ROLE_ID for role in interaction.user.roles):
        return await interaction.response.send_message(f"{guild_emoji_str(interaction.guild,'studalertred')} You do not have permission.", ephemeral=True)

    try:
        await member.timeout(None)
        await interaction.response.send_message(
            f"{guild_emoji_str(interaction.guild,'verifygolden')} {member.mention} has been **removed from timeout**."
        )
    except Exception as e:
        await interaction.response.send_message(f"{guild_emoji_str(interaction.guild,'studalertred')} Error: `{e}`", ephemeral=True)



    import discord
from discord.ext import commands
from discord.utils import utcnow

# ============================================================
# 🛡️ ANTINUKE – AUTO BLOCK NEWLY ADDED BOTS
# ============================================================

ADMIN_ID = env_int("ADMIN_ID", None)  # Admin to DM


@bot.event
async def on_member_join(member: discord.Member):

    guild = member.guild

    # -------------------------
    # Only check bots
    # -------------------------
    if not member.bot:
        return

    try:

        me = guild.me

        # Permission check
        if not me.guild_permissions.kick_members:
            print(f"[AntiNuke] {guild_emoji_str(guild,'XXX')} Missing kick permission in {guild.name}")
            return

        # Role hierarchy check
        if member.top_role >= me.top_role:
            print(f"[AntiNuke] {guild_emoji_str(guild,'XXX')} Cannot kick bot {member} (role too high)")
            return

        # --------------------------------------------------
        # Find who added the bot
        # --------------------------------------------------

        added_by = None

        async for entry in guild.audit_logs(
            limit=8,
            action=discord.AuditLogAction.bot_add
        ):
            if entry.target and entry.target.id == member.id:
                added_by = entry.user
                break

        # --------------------------------------------------
        # Whitelist check
        # --------------------------------------------------

        gcfg = _ensure_gcfg(guild)
        whitelist = [int(x) for x in gcfg.get("whitelist", [])]

        if added_by and added_by.id in whitelist:
            return

        # --------------------------------------------------
        # Kick the bot immediately
        # --------------------------------------------------

        try:
            await member.kick(reason="AntiNuke: unauthorized bot added")
        except Exception:
            pass

        print(f"[AntiNuke] 🚫 Kicked unauthorized bot {member} in {guild.name}")

        # --------------------------------------------------
        # Ban the user who added it
        # --------------------------------------------------

        banned = False

        if added_by:

            if added_by != guild.owner and added_by != guild.me:

                try:

                    if added_by.top_role < me.top_role:

                        await guild.ban(
                            added_by,
                            reason="AntiNuke: unauthorized bot addition",
                            delete_message_days=0
                        )

                        banned = True

                except Exception:
                    pass

        # --------------------------------------------------
        # Classy embed alert
        # --------------------------------------------------

        embed = discord.Embed(
            title="🛡️ AntiNuke Bot Protection",
            color=discord.Color.red(),
            timestamp=datetime.now(timezone.utc)
        )

        embed.add_field(
            name="Bot Added",
            value=f"{member} (`{member.id}`)",
            inline=False
        )

        if added_by:
            embed.add_field(
                name="Added By",
                value=f"{added_by} (`{added_by.id}`)",
                inline=False
            )

        embed.add_field(
            name="Action Taken",
            value="🚫 Bot kicked\n🔨 Adder banned" if banned else "🚫 Bot kicked",
            inline=False
        )

        embed.set_footer(text="AntiNuke Security")

        # --------------------------------------------------
        # Send log to server
        # --------------------------------------------------

        try:
            await _antinuke_log(
                guild,
                f"🚫 Unauthorized bot **{member.name}** added and removed."
            )
        except Exception:
            pass

        # --------------------------------------------------
        # DM admin
        # --------------------------------------------------

        try:

            admin = await bot.fetch_user(ADMIN_ID)

            if admin:
                await admin.send(embed=embed)

        except Exception:
            pass

    except discord.Forbidden:
        print(f"[AntiNuke] {guild_emoji_str(guild,'XXX')} Forbidden: cannot kick bot in {guild.name}")

    except Exception as e:
        print(f"[AntiNuke] {guild_emoji_str(guild,'XXX')} Unexpected error: {e}")
# ============================================================
# ⚙️ /roleall command (Server 1 only, embed version, no pings)
# ============================================================
@bot.command(name="roleall")
async def roleall(ctx):
    allowed_role_id = resolve_role(ctx.guild, 'staff')
    if allowed_role_id is None:
        await ctx.send(f"{guild_emoji_str(ctx.guild,'XXX')} Configuration missing: server 'staff' role not set. Use `/configure` to set it.")
        return
    if allowed_role_id not in [role.id for role in ctx.author.roles]:
        return  # silently ignore if user doesn't have the role

    guild = bot.get_guild(SERVER_1_ID)
    if not guild:
        await ctx.send("⚠️ Bot is not connected to **Server 1**.")
        return

    role = guild.get_role(AUTOROLE_ID)
    if not role:
        await ctx.send(f"{guild_emoji_str(ctx.guild,'XXX')} Role not found in the server.")
        return

    me = guild.me
    if not me.guild_permissions.manage_roles or role.position >= me.top_role.position:
        await ctx.send(f"{guild_emoji_str(guild,'XXX')} Cannot assign **{role.name}** — missing permission or role too high.")
        return

    # Members needing the role
    members_to_give = [m for m in guild.members if not m.bot and role not in m.roles]
    total = len(members_to_give)

    if total == 0:
        embed = discord.Embed(
            title=f"{guild_emoji_str(guild,'verifygolden')} Everyone already has the role!",
            description=f"All members already have **{role.name}** in **{guild.name}**.",
            color=discord.Color.green()
        )
        await ctx.send(embed=embed)
        return

    # Start embed
    embed = discord.Embed(
        title=f"⚙️ Assigning Role in {guild.name}",
        description=f"Starting to give **{role.name}** to `{total}` members...",
        color=discord.Color.red()
    )
    msg = await ctx.send(embed=embed)

    given, failed = 0, 0
    start_time = time.time()

    # Role assignment loop
    for member in members_to_give:
        try:
            await member.add_roles(role, reason="RoleAll (Server 1)")
            given += 1
        except Exception:
            failed += 1

        # Update progress every 5 members
        if (given + failed) % 5 == 0 or (given + failed) == total:
            elapsed = int(time.time() - start_time)
            embed = discord.Embed(
                title=f"⚙️ Assigning Role in {guild.name}",
                description=(
                    f"**Role:** {role.name}\n\n"
                    f"{guild_emoji_str(guild,'verifygolden')} Given: `{given}/{total}`\n"
                    f"{guild_emoji_str(guild,'XXX')} Failed: `{failed}`\n"
                    f"⏱️ Elapsed: `{elapsed}s`"
                ),
                color=discord.Color.red()
            )
            await msg.edit(embed=embed)

        await asyncio.sleep(0.75)  # Rate-limit safe delay

    # Final summary
    elapsed = int(time.time() - start_time)
    embed = discord.Embed(
        title=f"{guild_emoji_str(guild,'verifygolden')} Role Assignment Complete ({guild.name})",
        description=(
            f"**Role:** {role.name}\n\n"
            f"{guild_emoji_str(guild,'verifygolden')} Given: `{given}`\n"
            f"{guild_emoji_str(guild,'XXX')} Failed: `{failed}`\n"
            f"⏱️ Duration: `{elapsed}s`\n\n"
            "🎯 All eligible members have been processed safely."
        ),
        color=discord.Color.green()
    )
    await msg.edit(embed=embed)

    await ctx.send(
        "🎉 Role assignment completed successfully for **Server 1!**",
        allowed_mentions=discord.AllowedMentions.none()
    )

from discord import Interaction, ButtonStyle
from discord.ui import View, Button
import discord

@bot.command()
async def av(ctx, member: discord.Member = None):
    member = member or ctx.author

    def avatar_embed():
        embed = discord.Embed(title=f"{member.display_name}'s Avatar")
        embed.set_image(url=member.display_avatar.url)
        embed.set_footer(
            text=f"Requested by {ctx.author} • {member}",
            icon_url=ctx.author.display_avatar.url
        )
        return embed

    embed = avatar_embed()

    class AvatarBannerView(View):
        def __init__(self, member: discord.Member):
            super().__init__(timeout=None)
            self.member = member
            self.showing_avatar = True
            self.no_banner = False
            self.banner_url = None

        async def fetch_banner(self):
            if self.banner_url is None:
                user = await bot.fetch_user(self.member.id)
                self.banner_url = user.banner.url if user.banner else None
            return self.banner_url

        @discord.ui.button(label="Banner", style=ButtonStyle.primary)
        async def toggle(self, interaction: Interaction, button: Button):

            # Optional: only allow original command user
            if interaction.user.id != ctx.author.id:
                return await interaction.response.send_message(
                    "This button isn’t for you lil bro 💀",
                    ephemeral=True
                )

            banner_url = await self.fetch_banner()

            # -------------------------
            # Show banner
            # -------------------------
            if self.showing_avatar:
                if banner_url:
                    new_embed = discord.Embed(
                        title=f"{self.member.display_name}'s Banner"
                    )
                    new_embed.set_image(url=banner_url)
                    new_embed.set_footer(
                        text=f"Requested by {ctx.author} • {self.member}",
                        icon_url=ctx.author.display_avatar.url
                    )

                    button.label = "Avatar"
                    self.showing_avatar = False

                    await interaction.response.edit_message(
                        embed=new_embed,
                        view=self
                    )

                else:
                    if not self.no_banner:
                        self.no_banner = True
                        button.disabled = True

                        await interaction.response.send_message(
                            f"💤 {self.member.mention}, u dont got a banner lmao!",
                            ephemeral=False
                        )

                        await interaction.message.edit(view=self)
                    else:
                        await interaction.response.defer()

            # -------------------------
            # Back to avatar
            # -------------------------
            else:
                button.label = "Banner"
                self.showing_avatar = True

                await interaction.response.edit_message(
                    embed=avatar_embed(),
                    view=self
                )

    await ctx.send(embed=embed, view=AvatarBannerView(member))


import discord
from discord.ext import commands
from discord.ui import View, Button
import random

# ================= CONFIG =================
    ALLOWED_CHANNEL = env_int("ALLOWED_CHANNEL", None)  # Only this channel

# -------------------- Coin Flip --------------------
@bot.command(name="coinflip")
async def coinflip(ctx):
    if ctx.channel.id != ALLOWED_CHANNEL:
        await ctx.send(f"🚨 You can only use this command in <#{ALLOWED_CHANNEL}>!")
        return

    result = random.choice(["Heads", "Tails"])
    gifs = {
        "Heads": [
            "https://media.giphy.com/media/3o6ZtaO9BZHcOjmErm/giphy.gif",
            "https://media.giphy.com/media/l41lFw057lAJQMwg0/giphy.gif"
        ],
        "Tails": [
            "https://media.giphy.com/media/3o6ZsY2jwEx9H2u5bq/giphy.gif",
            "https://media.giphy.com/media/xUPGcguWZHRC2HyBRS/giphy.gif"
        ]
    }
    chosen_gif = random.choice(gifs[result])

    embed = discord.Embed(
        title="🪙 Coin Flip",
        description=f"The coin landed on **{result}**!",
        color=discord.Color.gold()
    )
    embed.set_image(url=chosen_gif)
    embed.set_footer(text=f"Flipped by {ctx.author}", icon_url=ctx.author.avatar.url if ctx.author.avatar else None)

    await ctx.send(embed=embed)


# -------------------- Roll Command --------------------
def is_allowed_channel():
    async def predicate(ctx):
        return ctx.channel.id == ALLOWED_CHANNEL
    return commands.check(predicate)

@bot.command(name="roll")
@is_allowed_channel()
async def roll(ctx, range_input: str = None):
    if not range_input:
        await ctx.send("Please provide a range to roll! Example: `.roll 1-100`")
        return

    try:
        low, high = map(int, range_input.split('-'))
        if low > high:
            low, high = high, low
        number = random.randint(low, high)

        embed = discord.Embed(
            title="🎲 Roll",
            description=f"{ctx.author.mention} rolled a **{number}**!",
            color=discord.Color.blue()
        )
        await ctx.send(embed=embed)

    except ValueError:
        await ctx.send("Please use the correct format: `1-100`")

@roll.error
async def roll_error(ctx, error):
    if isinstance(error, commands.CheckFailure):
        await ctx.send(f"🚨 You can only use this command in <#{ALLOWED_CHANNEL}>!")


# -------------------- Tic Tac Toe --------------------
class TicTacToeButton(Button):
    def __init__(self, x, y):
        super().__init__(style=discord.ButtonStyle.secondary, label="\u200b", row=y)
        self.x = x
        self.y = y

    async def callback(self, interaction: discord.Interaction):
        view: TicTacToeView = self.view
        if interaction.user != view.current_player:
            await interaction.response.send_message("It's not your turn!", ephemeral=True)
            return

        if self.label != "\u200b":
            await interaction.response.send_message("This spot is already taken!", ephemeral=True)
            return

        self.label = view.current_symbol
        self.style = discord.ButtonStyle.green if view.current_symbol == "❌" else discord.ButtonStyle.red
        view.board[self.y][self.x] = view.current_symbol

        # Check for win
        if view.check_winner(view.current_symbol):
            for child in view.children:
                child.disabled = True
            await interaction.response.edit_message(content=f"{view.current_player.mention} wins!", view=view)
            view.stop()
            return

        # Check for tie
        if all(view.board[y][x] != "\u200b" for y in range(3) for x in range(3)):
            for child in view.children:
                child.disabled = True
            await interaction.response.edit_message(content="It's a tie!", view=view)
            view.stop()
            return

        # Switch player
        view.switch_player()
        await interaction.response.edit_message(content=f"It's {view.current_player.mention}'s turn ({view.current_symbol})", view=view)


class TicTacToeView(View):
    def __init__(self, player1, player2):
        super().__init__(timeout=60)
        self.player1 = player1
        self.player2 = player2
        self.current_player = random.choice([player1, player2])
        self.current_symbol = "❌" if self.current_player == player1 else "⭕"
        self.board = [["\u200b" for _ in range(3)] for _ in range(3)]

        for y in range(3):
            for x in range(3):
                self.add_item(TicTacToeButton(x, y))

    def switch_player(self):
        if self.current_player == self.player1:
            self.current_player = self.player2
            self.current_symbol = "⭕"
        else:
            self.current_player = self.player1
            self.current_symbol = "❌"

    def check_winner(self, symbol):
        b = self.board
        # Rows, columns, diagonals
        return any(
            all(b[y][x] == symbol for x in range(3)) or
            all(b[x][y] == symbol for x in range(3))
            for y in range(3)
        ) or all(b[i][i] == symbol for i in range(3)) or all(b[i][2-i] == symbol for i in range(3))


@bot.command(name="ttt")
@is_allowed_channel()
async def ttt(ctx, player1: discord.Member, player2: discord.Member):
    if player1.bot or player2.bot:
        await ctx.send("Bots cannot play Tic Tac Toe.")
        return

    view = TicTacToeView(player1, player2)
    await ctx.send(f"Tic Tac Toe started! {view.current_player.mention} goes first ({view.current_symbol})", view=view)

@ttt.error
async def ttt_error(ctx, error):
    if isinstance(error, commands.CheckFailure):
        await ctx.send(f"🚨 You can only use this command in <#{ALLOWED_CHANNEL}>!")


# -------------------- Minesweeper --------------------
class MineButton(Button):
    def __init__(self, x, y, view):
        super().__init__(style=discord.ButtonStyle.secondary, label="⬜", row=y)
        self.x = x
        self.y = y
        self.view_ref = view
        self.revealed = False

    async def callback(self, interaction: discord.Interaction):
        view: MinesweeperView = self.view_ref

        if interaction.user != view.player:
            await interaction.response.send_message("❌ Only the game starter can play!", ephemeral=True)
            return

        if self.revealed:
            await interaction.response.send_message("⚠️ This cell is already revealed!", ephemeral=True)
            return

        self.revealed = True

        if view.grid[self.y][self.x] == "M":
            self.label = "💣"
            self.style = discord.ButtonStyle.danger
            for child in view.children:
                child.disabled = True
            await interaction.response.edit_message(content="💥 You clicked a mine! Game Over!", view=view)
            view.stop()
            return

        self.label = "🟩"
        self.style = discord.ButtonStyle.success
        view.revealed_cells += 1

        if view.revealed_cells == view.total_safe_cells:
            for child in view.children:
                child.disabled = True
            await interaction.response.edit_message(content="🎉 You cleared all safe cells! You won!", view=view)
            view.stop()
            return

        await interaction.response.edit_message(view=view)


class MinesweeperView(View):
    def __init__(self, player, size, mines):
        super().__init__(timeout=300)
        self.player = player
        self.size = size
        self.mines = mines
        self.revealed_cells = 0
        self.total_safe_cells = size * size - mines

        self.grid = [["S" for _ in range(size)] for _ in range(size)]
        mine_positions = random.sample(range(size * size), mines)
        for pos in mine_positions:
            r, c = divmod(pos, size)
            self.grid[r][c] = "M"

        for y in range(size):
            for x in range(size):
                self.add_item(MineButton(x, y, self))


@bot.command(name="mines")
@is_allowed_channel()
async def mines(ctx):
    view = View(timeout=60)
    difficulty_options = {
        "Easy (3x3)": (3, 2),
        "Medium (5x5)": (5, 5),
        "Hard (7x7)": (7, 10),
        "Expert (10x10)": (10, 20)
    }

    for label, (size, mines_count) in difficulty_options.items():
        async def button_callback(interaction: discord.Interaction, size=size, mines_count=mines_count):
            if interaction.user != ctx.author:
                await interaction.response.send_message("❌ Only the command user can pick!", ephemeral=True)
                return
            game_view = MinesweeperView(ctx.author, size, mines_count)
            await interaction.response.edit_message(content="🕹 Minesweeper started! Click the cells carefully!", view=game_view)

        button = Button(label=label, style=discord.ButtonStyle.primary)
        button.callback = button_callback
        view.add_item(button)

    await ctx.send("Choose your difficulty:", view=view)


@mines.error
async def mines_error(ctx, error):
    if isinstance(error, commands.CheckFailure):
        await ctx.send(f"🚨 You can only use this command in <#{ALLOWED_CHANNEL}>!")

# ============================================================
# ⚙️ CONFIG (kept same IDs & emojis)
# ============================================================
GUILD_IDS = env_int_list("GUILD_IDS", "")
CATEGORY_ID = env_int("CATEGORY_ID", None)
LOG_CHANNEL_ID = env_int("LOG_CHANNEL_ID", LOG_CHANNEL_ID)
JOIN_LEAVE_CHANNEL_ID = env_int("JOIN_LEAVE_CHANNEL_ID", None)
ALLOWED_ROLE_ID = env_int_list("ALLOWED_ROLE_ID", "")
TICKET_COUNT = env_int("TICKET_COUNT", 0)
MIDDLEMAN_CHANNEL_ID = env_int("MIDDLEMAN_CHANNEL_ID", None)

active_claims = {}  # {staff_id: ticket_channel_id}


# ============================================================
# 🧩 Helper Functions
# ============================================================
def make_embed(title, description, color=discord.Color.blurple()):
    embed = discord.Embed(
        title=title,
        description=description,
        color=color,
        timestamp=discord.utils.utcnow()
    )
    embed.set_footer(text="Server Log")
    return embed


async def safe_send(ctx_or_channel, content=None, embed=None, **kwargs):
    """Send content or embed after replacing hardcoded custom-emoji tags (<:name:id> / <a:name:id>)
    with guild-configured emojis when possible.
    ctx_or_channel can be a `commands.Context` or a `discord.TextChannel`-like object.
    """
    guild = None
    if hasattr(ctx_or_channel, 'guild'):
        guild = ctx_or_channel.guild
    elif isinstance(ctx_or_channel, discord.TextChannel):
        guild = ctx_or_channel.guild

    def _render(text: str):
        if not text or not guild:
            return text
        # replace custom emoji tags like <a:name:123> or <:name:123>
        def _re(m):
            name = m.group(1)
            animated = m.group(0).startswith('<a:')
            return guild_emoji_str(guild, name, animated)

        text = re.sub(r'<a?:([A-Za-z0-9_]+):\d{17,20}>', _re, str(text))
        return text

    if content:
        content = _render(content)

    if embed:
        try:
            if embed.title:
                embed.title = _render(embed.title)
            if embed.description:
                embed.description = _render(embed.description)
            # mutate fields
            for f in embed.fields:
                f.name = _render(f.name)
                f.value = _render(f.value)
            if embed.footer and embed.footer.text:
                embed.set_footer(text=_render(embed.footer.text), icon_url=embed.footer.icon_url)
        except Exception:
            pass

    # Decide target
    target = ctx_or_channel
    # If ctx passed, prefer its send
    if hasattr(ctx_or_channel, 'send'):
        return await ctx_or_channel.send(content=content, embed=embed, **kwargs)
    else:
        return await ctx_or_channel.channel.send(content=content, embed=embed, **kwargs)


# Monkeypatch `Context.send` to route through `safe_send` so existing code is automatically sanitized.
try:
    _orig_ctx_send = commands.Context.send

    async def _patched_ctx_send(self, content=None, embed=None, **kwargs):
        return await safe_send(self, content=content, embed=embed, **kwargs)

    commands.Context.send = _patched_ctx_send
except Exception:
    pass

# Monkeypatch InteractionResponse.send_message and Interaction.followup.send where possible
try:
    from discord.interactions import InteractionResponse as _IR

    _orig_ir_send = _IR.send_message

    async def _patched_ir_send(self, content=None, embed=None, **kwargs):
        # Attempt to find parent Interaction to determine guild/channel context
        inter = getattr(self, 'interaction', None) or getattr(self, '_parent', None)
        if inter:
            return await safe_send(inter, content=content, embed=embed, **kwargs)
        return await _orig_ir_send(self, content=content, embed=embed, **kwargs)

    _IR.send_message = _patched_ir_send
except Exception:
    pass

try:
    from discord.interactions import Interaction as _I
    if hasattr(_I, 'followup'):
        _orig_followup_send = _I.followup.__class__.send

        async def _patched_followup_send(self, content=None, embed=None, **kwargs):
            inter = getattr(self, 'interaction', None) or getattr(self, '_parent', None)
            if inter:
                return await safe_send(inter, content=content, embed=embed, **kwargs)
            return await _orig_followup_send(self, content=content, embed=embed, **kwargs)

        _I.followup.__class__.send = _patched_followup_send
except Exception:
    pass

async def send_log(channel_id, embed, *, guild: discord.Guild = None, ping_here=False):
    """Send a log embed to a channel.

    `channel_id` may be an int or None. If None and `guild` is provided,
    this will try to resolve a configured 'log' channel for the guild.
    """
    target = None

    if isinstance(channel_id, int):
        target = bot.get_channel(channel_id) or (await (bot.fetch_channel(channel_id) if channel_id else None))

    if target is None and guild is not None:
        cfg_ch = resolve_channel(guild, "log")
        if cfg_ch:
            try:
                target = guild.get_channel(cfg_ch) or await bot.fetch_channel(cfg_ch)
            except Exception:
                target = None

    # fallback to guild.system_channel if available
    if target is None and guild is not None:
        target = guild.system_channel

    if not target:
        return

    try:
        if ping_here:
            await target.send(content="@here 🚨 **NUKE WARNING** 🚨", embed=embed)
        else:
            await target.send(embed=embed)
    except Exception:
        pass


# ---------------------------
# Slash: /configure
# ---------------------------
@bot.tree.command(name="configure", description="Configure server-specific resources for this bot")
@app_commands.describe(kind="What to configure: role, channel, category, emoji", name="Name or key for this configuration", value="Select the role/channel/category/emoji")
@app_commands.choices(kind=[
    app_commands.Choice(name="role", value="role"),
    app_commands.Choice(name="channel", value="channel"),
    app_commands.Choice(name="category", value="category"),
    app_commands.Choice(name="emoji", value="emoji"),
])
async def configure(interaction: discord.Interaction, kind: app_commands.Choice[str], name: str, value: str = None):
    # Simple permission guard
    if not interaction.user.guild_permissions.administrator and interaction.user.id != interaction.guild.owner_id:
        return await interaction.response.send_message("Only server administrators can run this command.", ephemeral=True)

    # We'll respond with a small interactive flow when possible
    guild = interaction.guild

    # guide: if value omitted we'll ask follow-up, but require value for now
    if not value:
        return await interaction.response.send_message("Please provide a value (ID or name). Example: `/configure role mm_role @Middleman`", ephemeral=True)

    # Normalize storage
    gid = guild.id
    cfg = get_guild_config(gid)

    if kind.value == "role":
        # attempt to resolve role by mention/id/name
        role = None
        try:
            # try mention or id
            if value.startswith("<@&") and value.endswith(">"):
                rid = int(value.strip("<@&>"))
                role = guild.get_role(rid)
            elif value.isdigit():
                role = guild.get_role(int(value))
            else:
                role = discord.utils.get(guild.roles, name=value)
        except Exception:
            role = None

        if not role:
            return await interaction.response.send_message(f"Role not found: {value}", ephemeral=True)

        GUILD_CONFIGS.setdefault(str(gid), {}).setdefault("roles", {})[name] = str(role.id)
        save_guild_configs()
        return await interaction.response.send_message(f"Saved role `{name}` → {role.mention}", ephemeral=True)

    if kind.value == "channel":
        ch = None
        try:
            if value.startswith("<#") and value.endswith(">"):
                cid = int(value.strip("<#>"))
                ch = guild.get_channel(cid)
            elif value.isdigit():
                ch = guild.get_channel(int(value))
            else:
                ch = discord.utils.get(guild.channels, name=value)
        except Exception:
            ch = None

        if not ch:
            return await interaction.response.send_message(f"Channel not found: {value}", ephemeral=True)

        GUILD_CONFIGS.setdefault(str(gid), {}).setdefault("channels", {})[name] = str(ch.id)
        save_guild_configs()
        return await interaction.response.send_message(f"Saved channel `{name}` → {ch.mention}", ephemeral=True)

    if kind.value == "category":
        cat = None
        try:
            if value.isdigit():
                cat = discord.utils.get(guild.categories, id=int(value))
            else:
                cat = discord.utils.get(guild.categories, name=value)
        except Exception:
            cat = None

        if not cat:
            return await interaction.response.send_message(f"Category not found: {value}", ephemeral=True)

        GUILD_CONFIGS.setdefault(str(gid), {}).setdefault("categories", {})[name] = str(cat.id)
        save_guild_configs()
        return await interaction.response.send_message(f"Saved category `{name}` → {cat.name}", ephemeral=True)

    if kind.value == "emoji":
        # accept emoji string or <:name:id>
        eid = None
        m = re.search(r"(\d{17,20})", value)
        if m:
            eid = m.group(1)
        else:
            # try to find by name among guild emojis
            emoji = discord.utils.get(guild.emojis, name=value)
            if emoji:
                eid = str(emoji.id)

        if not eid:
            return await interaction.response.send_message(f"Emoji not found or invalid: {value}", ephemeral=True)

        GUILD_CONFIGS.setdefault(str(gid), {}).setdefault("emojis", {})[name] = str(eid)
        save_guild_configs()
        return await interaction.response.send_message(f"Saved emoji `{name}` → <:{value}:{eid}>", ephemeral=True)

    await interaction.response.send_message("Unknown kind. Use role/channel/category/emoji.", ephemeral=True)


# --- Native selector variants for convenience (provide GUI selectors) ---
@bot.tree.command(name="configure-role", description="Configure a named role for this guild (native selector)")
@app_commands.describe(key="Configuration key (e.g. staff, required_role)", role="Role to assign for this key")
async def configure_role(interaction: discord.Interaction, key: str, role: discord.Role):
    if not interaction.user.guild_permissions.administrator and interaction.user.id != interaction.guild.owner_id:
        return await interaction.response.send_message("Only server administrators can run this.", ephemeral=True)
    gid = interaction.guild.id
    GUILD_CONFIGS.setdefault(str(gid), {}).setdefault("roles", {})[key] = str(role.id)
    save_guild_configs()
    await interaction.response.send_message(f"Saved role `{key}` → {role.mention}", ephemeral=True)


@bot.tree.command(name="configure-channel", description="Configure a named channel for this guild (native selector)")
@app_commands.describe(key="Configuration key (e.g. log, tickets)", channel="Channel to assign for this key")
async def configure_channel(interaction: discord.Interaction, key: str, channel: discord.TextChannel):
    if not interaction.user.guild_permissions.administrator and interaction.user.id != interaction.guild.owner_id:
        return await interaction.response.send_message("Only server administrators can run this.", ephemeral=True)
    gid = interaction.guild.id
    GUILD_CONFIGS.setdefault(str(gid), {}).setdefault("channels", {})[key] = str(channel.id)
    save_guild_configs()
    await interaction.response.send_message(f"Saved channel `{key}` → {channel.mention}", ephemeral=True)


@bot.tree.command(name="configure-category", description="Configure a named category for this guild (native selector)")
@app_commands.describe(key="Configuration key (e.g. tickets_cat)", category="Category to assign for this key")
async def configure_category(interaction: discord.Interaction, key: str, category: discord.CategoryChannel):
    if not interaction.user.guild_permissions.administrator and interaction.user.id != interaction.guild.owner_id:
        return await interaction.response.send_message("Only server administrators can run this.", ephemeral=True)
    gid = interaction.guild.id
    GUILD_CONFIGS.setdefault(str(gid), {}).setdefault("categories", {})[key] = str(category.id)
    save_guild_configs()
    await interaction.response.send_message(f"Saved category `{key}` → {category.name}", ephemeral=True)


@bot.tree.command(name="configure-emoji", description="Configure a named emoji for this guild (paste emoji or select custom)")
@app_commands.describe(key="Configuration key (e.g. verifygolden)", emoji="Emoji to store (custom emoji or unicode)")
async def configure_emoji(interaction: discord.Interaction, key: str, emoji: str):
    if not interaction.user.guild_permissions.administrator and interaction.user.id != interaction.guild.owner_id:
        return await interaction.response.send_message("Only server administrators can run this.", ephemeral=True)
    gid = interaction.guild.id
    eid = None
    # Try parse numeric id
    m = re.search(r"(\d{17,20})", emoji)
    if m:
        eid = m.group(1)
    else:
        # try lookup by name among guild emojis
        found = discord.utils.get(interaction.guild.emojis, name=emoji.strip(':'))
        if found:
            eid = str(found.id)

    if not eid:
        # For unicode emoji, store the literal string
        GUILD_CONFIGS.setdefault(str(gid), {}).setdefault("emojis", {})[key] = emoji
        save_guild_configs()
        return await interaction.response.send_message(f"Saved unicode emoji `{key}` → {emoji}", ephemeral=True)

    GUILD_CONFIGS.setdefault(str(gid), {}).setdefault("emojis", {})[key] = str(eid)
    save_guild_configs()
    await interaction.response.send_message(f"Saved emoji `{key}` → {emoji}", ephemeral=True)

async def fetch_audit_entry(guild: discord.Guild, action: discord.AuditLogAction, *, target=None, limit=25):
    try:
        async for entry in guild.audit_logs(limit=limit, action=action):
            if target and getattr(entry.target, "id", None) != getattr(target, "id", None):
                continue
            return entry
    except Exception:
        return None
    return None


# ============================================================
# 👥 Member Join / Leave + Bot Auto-kick detection
# ============================================================
@bot.event
async def on_member_join(member: discord.Member):
    # Bot auto-detect
    if member.bot:
        entry = await fetch_audit_entry(member.guild, discord.AuditLogAction.bot_add, target=member)
        moderator = entry.user if entry else "Unknown"

        embed = make_embed(
            "BOT ADDED TO SERVER",
            f"**Bot:** {member.mention}\n**Added by:** {moderator}\n⚠️ **CHECK PERMISSIONS IMMEDIATELY** ⚠️",
            discord.Color.red()
        )
        await send_log(LOG_CHANNEL_ID, embed, ping_here=True)
        return

    # Normal member join
    embed = make_embed(
        "Member Joined",
        f"**{member.mention}** joined the server.\nAccount created: {member.created_at.strftime('%Y-%m-%d %H:%M:%S')}",
        discord.Color.green()
    )
    embed.set_thumbnail(url=member.display_avatar.url)
    await send_log(JOIN_LEAVE_CHANNEL_ID, embed)

@bot.event
async def on_member_remove(member: discord.Member):
    days = None
    if member.joined_at:
        try:
            days = (discord.utils.utcnow() - member.joined_at).days
        except Exception:
            pass

    desc = f"**{member.mention}** left the server."
    if days is not None:
        desc += f"\nStayed for **{days} days**."
    embed = make_embed("Member Left", desc, discord.Color.red())
    embed.set_thumbnail(url=member.display_avatar.url)
    await send_log(JOIN_LEAVE_CHANNEL_ID, embed)


# ============================================================
# 🔨 Ban / Kick / Timeout Detection (prefix or bot command)
# ============================================================
@bot.event
async def on_message(message: discord.Message):
    if not message.guild or message.author.bot:
        return

    content = message.content.lower()
    parts = content.split()

    # -------------------------
    # Detect Ban Command
    # -------------------------
    if parts[0] in (".ban", "/ban", "$ban"):
        if len(parts) < 2:
            return
        target_id = parts[1].strip("<@!>")
        reason = " ".join(parts[2:]) if len(parts) > 2 else "No reason provided"
        embed = make_embed(
            "Ban Command Used",
            f"**Moderator:** {message.author.mention}\n"
            f"**Target:** <@{target_id}>\n"
            f"**Reason:** {reason}",
            discord.Color.red()
        )
        await send_log(LOG_CHANNEL_ID, embed)

    # -------------------------
    # Detect Timeout Command
    # -------------------------
    if parts[0] in (".to", "/to"):
        if len(parts) < 3:
            return
        target_id = parts[1].strip("<@!>")
        duration = parts[2]
        reason = " ".join(parts[3:]) if len(parts) > 3 else "No reason provided"
        embed = make_embed(
            "Timeout Command Used",
            f"**Moderator:** {message.author.mention}\n"
            f"**Target:** <@{target_id}>\n"
            f"**Duration:** {duration}\n"
            f"**Reason:** {reason}",
            discord.Color.red()
        )
        await send_log(LOG_CHANNEL_ID, embed)

    await bot.process_commands(message)


# ============================================================
# 📝 Message Delete / Purge
# ============================================================
@bot.event
async def on_message_delete(message: discord.Message):
    if not message.guild or message.author.bot:
        return

    deleter = "Unknown"
    try:
        async for entry in message.guild.audit_logs(limit=5, action=discord.AuditLogAction.message_delete):
            if entry.target.id == message.author.id and (discord.utils.utcnow() - entry.created_at).total_seconds() < 10:
                deleter = entry.user
                break
    except Exception:
        pass

    desc = (
        f"**Author:** {message.author.mention}\n"
        f"**Channel:** {message.channel.mention}\n"
        f"**Content:** {message.content or '*No content*'}\n"
        f"Deleted by: {deleter if isinstance(deleter, str) else deleter.mention}"
    )
    embed = make_embed("Message Deleted", desc, discord.Color.red())
    await send_log(LOG_CHANNEL_ID, embed)

@bot.event
async def on_bulk_message_delete(messages):
    if not messages or not messages[0].guild:
        return
    channel = messages[0].channel
    count = len(messages)

    moderator = "Unknown"
    try:
        async for entry in messages[0].guild.audit_logs(limit=5, action=discord.AuditLogAction.message_bulk_delete):
            if entry.extra.channel.id == channel.id and (discord.utils.utcnow() - entry.created_at).total_seconds() < 10:
                moderator = entry.user
                break
    except Exception:
        pass

    if count <= 20:
        content_preview = "\n".join([f"{m.author}: {m.content or '*No content*'}" for m in messages])
        desc = f"**{count} messages** purged in {channel.mention} by {moderator if isinstance(moderator, str) else moderator.mention}:\n{content_preview}"
    else:
        desc = f"**{count} messages** purged in {channel.mention} by {moderator if isinstance(moderator, str) else moderator.mention}."

    embed = make_embed("Bulk Message Purge", desc, discord.Color.red())
    await send_log(LOG_CHANNEL_ID, embed)


# ============================================================
# ⚙️ Channel & Role Changes
# ============================================================
async def log_audit_action(action_name, obj, action_type, color=discord.Color.blurple()):
    entry = await fetch_audit_entry(obj.guild, action_type, target=obj)
    moderator = entry.user if entry else "Unknown"
    name = getattr(obj, "name", str(obj))
    embed = make_embed(action_name, f"**{name}** affected by **{moderator}**.", color=color)
    await send_log(LOG_CHANNEL_ID, embed)

@bot.event
async def on_guild_channel_create(channel): await log_audit_action("Channel Created", channel, discord.AuditLogAction.channel_create, discord.Color.green())
@bot.event
async def on_guild_channel_delete(channel): await log_audit_action("Channel Deleted", channel, discord.AuditLogAction.channel_delete, discord.Color.red())
@bot.event
async def on_guild_channel_update(before, after): await log_audit_action("Channel Updated", after, discord.AuditLogAction.channel_update, discord.Color.blue())
@bot.event
async def on_guild_role_create(role): await log_audit_action("Role Created", role, discord.AuditLogAction.role_create, discord.Color.green())
@bot.event
async def on_guild_role_delete(role): await log_audit_action("Role Deleted", role, discord.AuditLogAction.role_delete, discord.Color.red())
@bot.event
async def on_guild_role_update(before, after): await log_audit_action("Role Updated", after, discord.AuditLogAction.role_update, discord.Color.blue())


# ============================================================
# 👤 Member Updates (Nickname / Role changes)
# ============================================================
@bot.event
async def on_member_update(before, after):
    # Nickname change
    if before.nick != after.nick:
        embed = make_embed(
            "Nickname Changed",
            f"**{after.mention}** changed nickname from **{before.nick or 'None'}** to **{after.nick or 'None'}**.",
            discord.Color.blue()
        )
        await send_log(LOG_CHANNEL_ID, embed)
        return

    # Role changes
    if before.roles != after.roles:
        entry = await fetch_audit_entry(after.guild, discord.AuditLogAction.member_role_update, target=after)
        moderator = entry.user if entry else "Unknown"
        added = [r.mention for r in after.roles if r not in before.roles]
        removed = [r.mention for r in before.roles if r not in after.roles]
        desc = f"**{after.mention}**’s roles updated by **{moderator}**."
        if added:
            desc += f"\nAdded: {', '.join(added)}"
        if removed:
            desc += f"\nRemoved: {', '.join(removed)}"
        embed = make_embed("Member Role Update", desc, discord.Color.blue())
        await send_log(LOG_CHANNEL_ID, embed)


#------------ GLOBAL ACTIVE CLAIM TRACKER ----------------
active_claims = {}  # {channel_id: user_id}


class MMRequestModal(Modal):
    def __init__(self):
        super().__init__(title="Middleman Request Form")

        self.trader_id = TextInput(
            label="Paste Other Trader's User ID",
            required=True,
            placeholder="Example: <emoji-id>"
        )

        self.your_side = TextInput(
            label="What's your side?",
            required=True,
            placeholder="Example: Ingame items"
        )

        self.their_side = TextInput(
            label="What's their side?",
            required=True,
            placeholder="Example: LTC / PayPal"
        )

        self.join = TextInput(
            label="Can you join private server?",
            required=True,
            placeholder="Yes or No"
        )

        self.add_item(self.trader_id)
        self.add_item(self.your_side)
        self.add_item(self.their_side)
        self.add_item(self.join)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)

        global TICKET_COUNT
        guild = interaction.guild
        category = discord.utils.get(guild.categories, id=CATEGORY_ID)
        log_channel = guild.get_channel(LOG_CHANNEL_ID)

        staff_roles = [guild.get_role(rid) for rid in ALLOWED_ROLE_ID]
        override_role = guild.get_role(MM_OVERRIDE_ROLE)

        # Create ticket name
        TICKET_COUNT += 1
        ticket_name = f"ticket-{TICKET_COUNT}"

        # Try fetch trader (ID, mention, username, nickname)
        trader_user = None
        input_value = self.trader_id.value.strip()

        # Try ID or mention
        try:
            user_id = int(input_value.replace("<@", "").replace("!", "").replace(">", ""))
            trader_user = await guild.fetch_member(user_id)
        except:
            pass

        # If not found, try username / display name
        if not trader_user:
            trader_user = discord.utils.find(
                lambda m: (
                    m.name.lower() == input_value.lower() or
                    m.display_name.lower() == input_value.lower() or
                    f"{m.name}#{m.discriminator}" == input_value
                ),
                guild.members
            )

        # =========================
        # ✅ Permissions (FIXED)
        # =========================
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True),
            interaction.user: discord.PermissionOverwrite(view_channel=True, send_messages=True),
        }

        if trader_user:
            overwrites[trader_user] = discord.PermissionOverwrite(view_channel=True, send_messages=True)

        if override_role:
            overwrites[override_role] = discord.PermissionOverwrite(view_channel=True, send_messages=True)

        for role in staff_roles:
            if role:
                overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True)

        for role in guild.roles:
            if role.permissions.administrator:
                overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True)

        # Create channel
        ticket_channel = await guild.create_text_channel(
            ticket_name,
            category=category,
            overwrites=overwrites
        )

        # 🔥 PING USERS (THIS WORKS)
        ping_text = interaction.user.mention
        if trader_user:
            ping_text += f" {trader_user.mention}"
        ping_text += " " + " ".join([r.mention for r in staff_roles if r])

        await ticket_channel.send(ping_text)

        # =========================
        # EMBED (FIXED LOCATION)
        # =========================
        user_avatar = interaction.user.display_avatar.url

        embed = discord.Embed(
            title="👋 · Ro-Mart's Middleman Service",
            description=(
                "Make sure to follow the steps and read the instructions thoroughly.\n"
                "Please explicitly state the trade details if the information below is inaccurate.\n"
                "By using this Middleman, you agree to our ToS.\n\n"
                "━━━━━━━━━━━━━━━━━━"
            ),
            color=discord.Color.from_rgb(15, 23, 42)
        )

        embed.add_field(
            name=f"@{interaction.user.display_name}'s side:",
            value=self.your_side.value,
            inline=False
        )

        if trader_user:
            embed.add_field(
                name=f"@{trader_user.display_name}'s side:",
                value=self.their_side.value,
                inline=False
            )
        else:
            embed.add_field(
                name="@Other Trader's side:",
                value=f"{self.their_side.value}\n🚨 Invalid user (add manually)",
                inline=False
            )

        embed.add_field(name="", value="━━━━━━━━━━━━━━━━━━", inline=False)

        embed.add_field(
            name="",
            value=f"**📌 Extra Info**\nPrivate Server: `{self.join.value}`",
            inline=False
        )

        embed.set_footer(text=f"Ticket ID: {TICKET_COUNT}")
        embed.set_thumbnail(url=user_avatar)

        view = TicketButtons(ticket_channel, interaction.user)
        await ticket_channel.send(embed=embed, view=view)

        await interaction.followup.send(
            f"{guild_emoji_str(interaction.guild,'verifygolden')} Ticket created: {ticket_channel.mention}",
            ephemeral=True
        )

        # Log
        if log_channel:
            log_embed = discord.Embed(
                title="📩 New Ticket",
                description=(
                    f"**Channel:** {ticket_channel.mention}\n"
                    f"**User:** {interaction.user.mention}\n"
                    f"**Your Side:** {self.your_side.value}\n"
                    f"**Their Side:** {self.their_side.value}"
                ),
                color=discord.Color.from_rgb(255, 213, 0)
            )
            log_embed.set_footer(text=f"Ticket ID: {TICKET_COUNT}")
            await log_channel.send(embed=log_embed)

# ---------------- TICKET BUTTONS ----------------
class TicketButtons(View):
    def __init__(self, channel, creator):
        super().__init__(timeout=None)
        self.channel = channel
        self.creator = creator

    @discord.ui.button(label="Close Ticket", style=discord.ButtonStyle.danger)
    async def close(self, interaction: discord.Interaction, button: Button):
        # ❌ must be claimed first
        if self.channel.id not in active_claims:
            return await interaction.response.send_message(
                f"{guild_emoji_str(interaction.guild,'studalertred')} This ticket must be claimed before closing.",
                ephemeral=True
            )

        claimer_id = active_claims[self.channel.id]

        # ❌ only claimer can close
        if interaction.user.id != claimer_id:
            claimer = interaction.guild.get_member(claimer_id)
            return await interaction.response.send_message(
                f"{guild_emoji_str(interaction.guild,'studalertred')} Only {claimer.mention if claimer else 'the claimer'} can close this ticket.",
                ephemeral=True
            )

        await interaction.response.send_message(
    f"{guild_emoji_str(interaction.guild,'studalertred')} {interaction.user.mention}\n"
    "Are you sure you want to close this ticket?",
    view=CloseConfirmView(self.channel, interaction.user),
    ephemeral=True
)

    @discord.ui.button(label="Claim Ticket", style=discord.ButtonStyle.green)
    async def claim(self, interaction: discord.Interaction, button: Button):
        guild = interaction.guild
        log_channel = guild.get_channel(LOG_CHANNEL_ID)
        staff_roles = [guild.get_role(rid) for rid in ALLOWED_ROLE_ID]
        member = interaction.user

        # Check staff
        if not any(role.id in ALLOWED_ROLE_ID for role in member.roles):
            return await interaction.response.send_message(
                f"{guild_emoji_str(interaction.guild,'studalertred')} You do not have permission to claim this ticket.",
                ephemeral=True
            )

        # Prevent claim stacking
        if self.channel.id in active_claims:
            claimed_id = active_claims[self.channel.id]
            claimer = guild.get_member(claimed_id)
            return await interaction.response.send_message(
                f"{guild_emoji_str(interaction.guild,'studalertred')} This ticket is already claimed by {claimer.mention if claimer else 'someone else'}.",
                ephemeral=True
            )

        # Update overwrites (same logic as yours)
        overwrites = self.channel.overwrites
        for role in staff_roles:
            if role:
                overwrites[role] = discord.PermissionOverwrite(view_channel=False)

        overwrites[guild.default_role] = discord.PermissionOverwrite(view_channel=False)
        overwrites[self.creator] = discord.PermissionOverwrite(
            view_channel=True, send_messages=True, attach_files=True
        )
        overwrites[member] = discord.PermissionOverwrite(
            view_channel=True, send_messages=True, attach_files=True
        )

        for role in guild.roles:
            if role.permissions.administrator:
                overwrites[role] = discord.PermissionOverwrite(
                    view_channel=True, send_messages=True
                )

        await self.channel.edit(overwrites=overwrites)

        # Track claim (global – prevents stacking)
        active_claims[self.channel.id] = member.id

        # Embed + view update (UNCHANGED TEXT)
        embed = discord.Embed(
            title=f"{guild_emoji_str(guild,'verifygolden')} Ticket Claimed",
            description=f"{member.mention} has claimed this ticket.\nAll other staff roles have been hidden.",
            color=discord.Color.green()
        )
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.set_footer(text=f"Ticket ID: {self.channel.name}")

        await interaction.response.send_message(embed=embed)
        await interaction.message.edit(
            view=ClaimedView(self.channel, self.creator, member)
        )

        # Log (UNCHANGED)
        if log_channel:
            log_embed = discord.Embed(
                title=f"{guild_emoji_str(guild,'verifygolden')} Ticket Claimed",
                description=f"**Ticket:** {self.channel.mention}\n**Claimed by:** {member.mention}",
                color=discord.Color.green()
            )
            await log_channel.send(embed=log_embed)
class CloseConfirmView(View):
    def __init__(self, channel, closer):
        super().__init__(timeout=30)
        self.channel = channel
        self.closer = closer  # User who clicked "Close Ticket"

    @discord.ui.button(label="Confirm Close", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: Button):
        if interaction.user.id != self.closer.id:
            return await interaction.response.send_message(
                f"{guild_emoji_str(interaction.guild,'studalertred')} Only {self.closer.mention} can confirm closing this ticket.",
                ephemeral=True
            )

        guild = interaction.guild

        # -------------------------------
        # Fetch transcript channel safely
        # -------------------------------
        try:
            transcript_channel = await guild.fetch_channel(TRANSCRIPT_CHANNEL_ID)
        except discord.NotFound:
            return await interaction.response.send_message(
                f"{guild_emoji_str(interaction.guild,'XXX')} Transcript channel not found (ID invalid). Ticket NOT deleted.",
                ephemeral=True
            )
        except discord.Forbidden:
            return await interaction.response.send_message(
                f"{guild_emoji_str(interaction.guild,'XXX')} Missing permission to access transcript channel. Ticket NOT deleted.",
                ephemeral=True
            )

        # -------------------------------
        # Inform user
        # -------------------------------
        await interaction.response.edit_message(
            content="📄 Generating transcript, please wait...",
            view=None
        )

        # -------------------------------
        # Fetch messages
        # -------------------------------
        messages = [msg async for msg in self.channel.history(limit=None, oldest_first=True)]
        user_message_counts = Counter(msg.author.display_name for msg in messages)

        # -------------------------------
        # Track claim/unclaim history
        # -------------------------------
        claim_history = []
        for msg in messages:
            # EMBED CLAIM/UNCLAIM
            for embed in msg.embeds:
                title = (embed.title or "").lower()
                desc = embed.description or ""
                if "ticket claimed" in title:
                    m = re.search(r"<@!?(\d+)> has claimed this ticket", desc)
                    if m:
                        claim_history.append(("claim", int(m.group(1)), msg.created_at))
                if "ticket unclaimed" in title:
                    m = re.search(r"<@!?(\d+)> has unclaimed this ticket", desc)
                    if m:
                        claim_history.append(("unclaim", int(m.group(1)), msg.created_at))
            # PLAIN TEXT CLAIM/UNCLAIM
            if msg.content:
                m = re.search(r"<@!?(\d+)> has claimed this ticket", msg.content)
                if m:
                    claim_history.append(("claim", int(m.group(1)), msg.created_at))
                m = re.search(r"<@!?(\d+)> has unclaimed this ticket", msg.content)
                if m:
                    claim_history.append(("unclaim", int(m.group(1)), msg.created_at))

        # -------------------------------
        # Determine final claimer
        # -------------------------------
        current_claimer = None
        for action, uid, _ in claim_history:
            if action == "claim":
                current_claimer = uid
            elif action == "unclaim" and current_claimer == uid:
                current_claimer = None

        # -------------------------------
        # Build transcript text
        # -------------------------------
        transcript_text = ""
        for msg in messages:
            transcript_text += f"{msg.author.display_name}:\n"
            if msg.content:
                for line in msg.content.splitlines():
                    transcript_text += f"  {line}\n"
            for embed in msg.embeds:
                transcript_text += "  ┌" + "─"*40 + "\n"
                if embed.title:
                    transcript_text += f"  │ Title: {embed.title}\n"
                if embed.description:
                    for line in embed.description.splitlines():
                        transcript_text += f"  │ {line}\n"
                for field in embed.fields:
                    transcript_text += f"  │ {field.name}: {field.value}\n"
                transcript_text += "  └" + "─"*40 + "\n"
            transcript_text += "\n"

        # -------------------------------
        # Append claim history
        # -------------------------------
        transcript_text += "\n==============================\n"
        transcript_text += "🔐 CLAIM / UNCLAIM HISTORY\n"
        transcript_text += "==============================\n"
        if not claim_history:
            transcript_text += "No claim activity recorded.\n"
        else:
            for i, (action, uid, ts) in enumerate(claim_history, 1):
                member = guild.get_member(uid)
                name = member.display_name if member else f"User {uid}"
                transcript_text += f"{i}. {name} → {'CLAIMED' if action=='claim' else 'UNCLAIMED'} at {ts}\n"

        # -------------------------------
        # Append current claimer
        # -------------------------------
        transcript_text += "\nCurrent claimer:\n"
        if current_claimer:
            member = guild.get_member(current_claimer)
            transcript_text += f"→ {member.display_name if member else f'User {current_claimer}'}\n"
        else:
            transcript_text += "→ No one currently has the ticket claimed.\n"

        # ------------------------------
        # Build summary embed
        # ------------------------------
        final_claimer_name = (
            guild.get_member(current_claimer).display_name
            if current_claimer and guild.get_member(current_claimer)
            else "None"
        )

        participants_text = "\n".join(
            f"- {name} — {count} messages" for name, count in user_message_counts.most_common()
        )

        summary_embed = discord.Embed(
            title=f"{guild_emoji_str(self.channel.guild,'channel_closed')} Channel Closed — {self.channel.name}",
            color=discord.Color.red()
        )

        summary_embed.add_field(name="Channel", value=self.channel.name, inline=False)
        summary_embed.add_field(name="Final Claimer", value=final_claimer_name, inline=True)
        summary_embed.add_field(name="Closed by", value=self.closer.display_name, inline=True)

        if claim_history:
            summary_embed.add_field(
                name="Claim History",
                value="\n".join(
                    f"{i}. <@{uid}> — {'CLAIMED' if action == 'claim' else 'UNCLAIMED'}"
                    for i, (action, uid, _) in enumerate(claim_history, 1)
                ),
                inline=False
            )
        else:
            summary_embed.add_field(
                name="Claim History",
                value="No claim activity recorded.",
                inline=False
            )

        summary_embed.add_field(
            name="Participants",
            value=participants_text or "No messages",
            inline=False
        )

        summary_embed.set_footer(
            text=datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC")
        )

        # ------------------------------
        # Send summary embed to transcript channel
        # ------------------------------
        await transcript_channel.send(embed=summary_embed)

        # ------------------------------
        # Delete ticket channel
        # ------------------------------
        if self.channel.id in active_claims:
            del active_claims[self.channel.id]

        await self.channel.delete()


class ClaimedView(View):
    def __init__(self, channel, creator, claimer):
        super().__init__(timeout=None)
        self.channel = channel
        self.creator = creator
        self.claimer = claimer

    # ---------------- CLOSE TICKET ----------------
    @discord.ui.button(label="Close Ticket", style=discord.ButtonStyle.danger)
    async def close(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_message(
            f"{guild_emoji_str(interaction.guild,'studalertred')} {interaction.user.mention}\n"
            "Are you sure you want to close this ticket?",
            view=CloseConfirmView(self.channel, interaction.user),
            ephemeral=True
        )

        # EVERYTHING below is safely inside async function

        if self.channel.id in active_claims:
            del active_claims[self.channel.id]

        # send transcript summary (only if defined)
        if transcript_channel and summary_embed:
            await transcript_channel.send(embed=summary_embed)

        # delete channel
        await self.channel.delete()

        # delete transcript file
        try:
            os.remove(file_name)
        except Exception:
            pass

    # ---------------- UNCLAIM TICKET ----------------
    @discord.ui.button(label="Unclaim Ticket", style=discord.ButtonStyle.secondary)
    async def unclaim(self, interaction: discord.Interaction, button: Button):
        guild = interaction.guild
        member = interaction.user
        log_channel = guild.get_channel(LOG_CHANNEL_ID)
        staff_roles = [guild.get_role(rid) for rid in ALLOWED_ROLE_ID]

        if member.id != self.claimer.id:
            return await interaction.response.send_message(
                f"{guild_emoji_str(interaction.guild,'studalertred')} Only {self.claimer.mention} can unclaim this ticket.",
                ephemeral=True
            )

        overwrites = self.channel.overwrites.copy()
        for role in staff_roles:
            if role:
                overwrites[role] = discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=True
                )

        await self.channel.edit(overwrites=overwrites)

        active_claims.pop(self.channel.id, None)

        embed = discord.Embed(
            title=f"{guild_emoji_str(interaction.guild,'ticket_unclaimed')} Ticket Unclaimed",
            description=f"{member.mention} has unclaimed this ticket. All staff can now access it again.",
            color=discord.Color.yellow()
        )
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.set_footer(text=f"Ticket ID: {self.channel.name}")

        await interaction.response.send_message(embed=embed)
        await interaction.message.edit(view=TicketButtons(self.channel, self.creator))

        if log_channel:
            log_embed = discord.Embed(
                title=f"{guild_emoji_str(interaction.guild,'ticket_unclaimed')} Ticket Unclaimed",
                    description=f"**Ticket:** {self.channel.mention}\n**Unclaimed by:** {member.mention}",
                    color=discord.Color.yellow()
                )
            await log_channel.send(embed=log_embed)


# ---------------- REQUEST BUTTON ----------------
class RequestButton(Button):
    def __init__(self):
        super().__init__(label="Request a Middleman", style=discord.ButtonStyle.blurple, custom_id="mm_request_button")

    async def callback(self, interaction: discord.Interaction):
        modal = MMRequestModal()
        await interaction.response.send_modal(modal)


class RequestPersistentView(View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(RequestButton())


# ---------------- SETUP MIDDLEMAN PANEL COMMAND ----------------
@bot.command(name="setup")
@commands.has_permissions(administrator=True)
async def setup_middleman_panel(ctx):
    await ctx.message.delete()

    embed = discord.Embed(
        title=f"ㅤ{guild_emoji_str(ctx.guild,'middleman_service')} Middleman Service {guild_emoji_str(ctx.guild,'middleman_service')}ㅤ",
        description="Welcome to the **Middleman Service**. This service ensures **secure and fair trades** between members.",
        color=discord.Color.from_rgb(255, 213, 0)
    )

    embed.add_field(
        name=f"{guild_emoji_str(ctx.guild,'studalertred')} How It Works",
        value=(
            "1️⃣ **Seller delivers the item/pet to the middleman.**\n"
            "2️⃣ **Buyer completes payment after verification.**\n"
            "3️⃣ **Middleman releases the item to the buyer once confirmed.**"
        ),
        inline=False
    )

    embed.add_field(
        name=f"{guild_emoji_str(ctx.guild,'studalertred')} Guidelines & Rules",
        value=(
            "• Both parties must **mutually agree** before initiating a middleman request.\n"
            "• **False or fraudulent requests** will result in penalties.\n"
            "• Clearly specify trades (e.g., `FR Frost Dragon > $20 USD`).\n"
            "• Follow instructions carefully to avoid delays."
        ),
        inline=False
    )

    embed.add_field(
        name="🚨 Reminder",
        value=(
            "• Middleman requests are **final and binding** once initiated.\n"
            "• Ensure all trade details are **accurate and transparent**.\n"
            "• Report any suspicious activity to staff immediately."
        ),
        inline=False
    )

    embed.set_image(url=get_asset("screenshot_2026_07_03"))
    embed.set_footer(text="Click the button below to initiate your Middleman request.")

    await ctx.send(embed=embed, view=RequestPersistentView())



# ---------------- TICKET COMMANDS ----------------
def is_ticket_staff():
    async def predicate(ctx):
        if not ctx.channel.name.startswith("ticket-"):
            await ctx.send(embed=discord.Embed(
                title=f"{guild_emoji_str(ctx.guild,'studalertred')} Command Unavailable",
                description="Use this command only inside a ticket.",
                color=discord.Color.red()))
            return False
        if not any(r.id in ALLOWED_ROLE_ID for r in ctx.author.roles):
            await ctx.send(embed=discord.Embed(
                title=f"{guild_emoji_str(ctx.guild,'studalertred')} Access Denied",
                description="You don't have permission to use this command.",
                color=discord.Color.red()))
            return False
        return True
    return commands.check(predicate)


    MM_OVERRIDE_ROLE = env_int("MM_OVERRIDE_ROLE", None)  # Override role (higher power)
    SPECIAL_ROLE_ID = env_int("SPECIAL_ROLE_ID", None)  # Role to lose/gain access on claim/unclaim

@bot.command()
@is_ticket_staff()
async def claim(ctx):
    channel = ctx.channel
    guild = ctx.guild
    claimer = ctx.author

    mm_override = guild.get_role(MM_OVERRIDE_ROLE)
    special_role = guild.get_role(SPECIAL_ROLE_ID)
    staff_roles = [guild.get_role(rid) for rid in ALLOWED_ROLE_ID]

    # 🔹 Check if claimer has override role (always allowed)
    is_override = mm_override in claimer.roles

    # ❌ Already claimed
    if channel.id in active_claims:
        claimed_user = guild.get_member(active_claims[channel.id])
        await ctx.send(
            embed=discord.Embed(
                title=f"{guild_emoji_str(ctx.guild,'studalertred')} Already Claimed",
                description=f"Ticket already claimed by {claimed_user.mention if claimed_user else 'someone else'}.",
                color=discord.Color.red()
            )
        )
        return

    overwrites = channel.overwrites

    # ⛔ Remove middleman role access
    overwrites[mm_override] = discord.PermissionOverwrite(view_channel=False)

    # ⛔ Remove special role access too
    overwrites[special_role] = discord.PermissionOverwrite(view_channel=False)

    # Give claimer access
    overwrites[claimer] = discord.PermissionOverwrite(
        view_channel=True,
        send_messages=True,
        attach_files=True
    )

    # 🔐 If override role claims → hide all normal staff
    if is_override:
        for role in staff_roles:
            if role:
                overwrites[role] = discord.PermissionOverwrite(view_channel=False)

    await channel.edit(overwrites=overwrites)

    active_claims[channel.id] = claimer.id

    await ctx.send(
        embed=discord.Embed(
            title=f"{guild_emoji_str(ctx.guild,'verifygolden')} Ticket Claimed",
            description=f"{claimer.mention} has claimed this ticket.\n{guild_emoji_str(ctx.guild,'studalertred')} **Middleman role removed from view.**",
            color=discord.Color.green()
        )
    )


@bot.command()
@is_ticket_staff()
async def unclaim(ctx):
    channel = ctx.channel
    guild = ctx.guild
    claimer = ctx.author

    mm_override = guild.get_role(MM_OVERRIDE_ROLE)
    special_role = guild.get_role(SPECIAL_ROLE_ID)

    # ⚠️ Not claimed
    if channel.id not in active_claims:
        await ctx.send(
            embed=discord.Embed(
                title=f"{guild_emoji_str(ctx.guild,'ticket_unclaimed')} Not Claimed",
                description="This ticket isn’t claimed.",
                color=discord.Color.gold()
            )
        )
        return

    # ❌ Can't unclaim if not the claimer
    if active_claims[channel.id] != claimer.id:
        claimed_user = guild.get_member(active_claims[channel.id])
        await ctx.send(
            embed=discord.Embed(
                title=f"{guild_emoji_str(ctx.guild,'studalertred')} You Cannot Unclaim",
                description=f"Claimed by {claimed_user.mention if claimed_user else 'someone else'}.",
                color=discord.Color.red()
            )
        )
        return

    overwrites = channel.overwrites

    # 🔓 Restore Middleman override role access
    overwrites[mm_override] = discord.PermissionOverwrite(
        view_channel=True,
        send_messages=True
    )

    # 🔓 Restore special role access
    overwrites[special_role] = discord.PermissionOverwrite(
        view_channel=True,
        send_messages=True
    )

    # 🔒 Remove claimer exclusive rights (fallback to ticket perms)
    overwrites[claimer] = discord.PermissionOverwrite(view_channel=True)

    await channel.edit(overwrites=overwrites)

    del active_claims[channel.id]

    await ctx.send(
        embed=discord.Embed(
            title=f"{guild_emoji_str(ctx.guild,'loadingicon')} Ticket Unclaimed",
            description=f"{claimer.mention} has unclaimed this ticket.\nMiddleman role access restored.",
            color=discord.Color.yellow()
        )
    )


from discord.ui import View, Button
from collections import Counter
from datetime import datetime
import discord
import asyncio
import os
import re

STAFF_ROLE_ID = env_int("STAFF_ROLE_ID", None)
TRANSCRIPT_CHANNEL_ID = env_int("TRANSCRIPT_CHANNEL_ID", None)


class CloseConfirmView(View):
    def __init__(self, ctx):
        super().__init__(timeout=30)
        self.ctx = ctx
        self.channel = ctx.channel
        self.guild = ctx.guild
        self.closer = ctx.author

    # ---------------- CONFIRM BUTTON ----------------
    @discord.ui.button(label="Confirm Close", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: Button):
        if interaction.user.id != self.closer.id:
            return await interaction.response.send_message(
                f"{guild_emoji_str(interaction.guild,'studalertred')} Only {self.closer.mention} can confirm this.",
                ephemeral=True
            )

        await interaction.response.edit_message(
            content="📄 Generating transcript, please wait...",
            view=None
        )

        # ---------------- FETCH TRANSCRIPT CHANNEL ----------------
        try:
            transcript_channel = await self.guild.fetch_channel(TRANSCRIPT_CHANNEL_ID)
        except discord.NotFound:
            return await interaction.followup.send(
                f"{guild_emoji_str(self.guild,'XXX')} Transcript channel not found (ID invalid). Ticket NOT deleted.",
                ephemeral=True
            )
        except discord.Forbidden:
            return await interaction.followup.send(
                "❌ Missing permission for transcript channel. Ticket NOT deleted.",
                ephemeral=True
            )

        # ---------------- FETCH MESSAGES ----------------
        messages = [msg async for msg in self.channel.history(limit=None, oldest_first=True)]
        user_message_counts = Counter(msg.author.display_name for msg in messages)

        # ---------------- CLAIM / UNCLAIM DETECTION ----------------
        claim_history = []

        for msg in messages:
            for embed in msg.embeds:
                title = (embed.title or "").lower()
                desc = embed.description or ""

                if "ticket claimed" in title:
                    match = re.search(r"<@!?(\d+)> has claimed this ticket", desc)
                    if match:
                        claim_history.append(("claim", int(match.group(1)), msg.created_at))

                if "ticket unclaimed" in title:
                    match = re.search(r"<@!?(\d+)> has unclaimed this ticket", desc)
                    if match:
                        claim_history.append(("unclaim", int(match.group(1)), msg.created_at))

            if msg.content:
                match = re.search(r"<@!?(\d+)> has claimed this ticket", msg.content)
                if match:
                    claim_history.append(("claim", int(match.group(1)), msg.created_at))

                match = re.search(r"<@!?(\d+)> has unclaimed this ticket", msg.content)
                if match:
                    claim_history.append(("unclaim", int(match.group(1)), msg.created_at))

        # ---------------- FINAL CLAIMER ----------------
        current_claimer = None
        for action, uid, _ in claim_history:
            if action == "claim":
                current_claimer = uid
            elif action == "unclaim" and current_claimer == uid:
                current_claimer = None

        # ---------------- SEND TRANSCRIPT / DELETE CHANNEL ----------------
        # Build your summary_embed here (like in previous code)
        # await transcript_channel.send(embed=summary_embed)
        # await self.channel.delete()

        # ------------------------------
        # BUILD TRANSCRIPT
        # ------------------------------
        transcript_text = ""

        for msg in messages:
            transcript_text += f"{msg.author.display_name}:\n"

            if msg.content:
                for line in msg.content.splitlines():
                    transcript_text += f"  {line}\n"

            for embed in msg.embeds:
                transcript_text += "  ┌" + "─" * 40 + "\n"
                if embed.title:
                    transcript_text += f"  │ Title: {embed.title}\n"
                if embed.description:
                    for line in embed.description.splitlines():
                        transcript_text += f"  │ {line}\n"
                for field in embed.fields:
                    transcript_text += f"  │ {field.name}: {field.value}\n"
                transcript_text += "  └" + "─" * 40 + "\n"

            transcript_text += "\n"

        transcript_text += "\n==============================\n"
        transcript_text += "🔐 CLAIM / UNCLAIM HISTORY\n"
        transcript_text += "==============================\n"

        if not claim_history:
            transcript_text += "No claim activity recorded.\n"
        else:
            for i, (action, uid, ts) in enumerate(claim_history, 1):
                member = self.guild.get_member(uid)
                name = member.display_name if member else f"User {uid}"
                transcript_text += f"{i}. {name} → {'CLAIMED' if action=='claim' else 'UNCLAIMED'} at {ts}\n"

        transcript_text += "\nCurrent claimer:\n"
        if current_claimer:
            member = self.guild.get_member(current_claimer)
            transcript_text += f"→ {member.display_name if member else f'User {current_claimer}'}\n"
        else:
            transcript_text += "→ No one currently has the ticket claimed.\n"

        # ------------------------------
        # SAVE & SEND FILE (GUARDED)
        # ------------------------------
        safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in self.channel.name)
        file_name = f"transcript_{safe_name}.txt"

        with open(file_name, "w", encoding="utf-8") as f:
            f.write(transcript_text)

        try:
            await transcript_channel.send(
                content=f"Transcript for #{self.channel.name}",
                file=discord.File(file_name)
            )
        except Exception as e:
            await interaction.followup.send(
                f"{guild_emoji_str(interaction.guild,'XXX')} Failed to upload transcript: `{e}`\nTicket NOT deleted.",
                ephemeral=True
            )
            return

        # ------------------------------
        # SUMMARY EMBED
        # ------------------------------
        final_claimer_name = (
            self.guild.get_member(current_claimer).display_name
            if current_claimer and self.guild.get_member(current_claimer)
            else "None"
        )

        participants_text = "\n".join(
            f"- {name} — {count} messages"
            for name, count in user_message_counts.most_common()
        )

        summary_embed = discord.Embed(
            title=f"{guild_emoji_str(self.channel.guild,'channel_closed')} Channel Closed — {self.channel.name}",
            color=discord.Color.red()
        )

        summary_embed.add_field(name="Channel", value=self.channel.name, inline=False)
        summary_embed.add_field(name="Final Claimer", value=final_claimer_name, inline=True)
        summary_embed.add_field(name="Closed by", value=self.closer.display_name, inline=True)
        summary_embed.add_field(name="Participants", value=participants_text or "No messages", inline=False)
        summary_embed.set_footer(text=datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC"))

        await transcript_channel.send(embed=summary_embed)

        # ------------------------------
        # DELETE CHANNEL
        # ------------------------------
        await asyncio.sleep(2)
        await self.channel.delete()

        try:
            os.remove(file_name)
        except:
            pass


    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: Button):
        if interaction.user.id != self.closer.id:
            return await interaction.response.send_message(
                f"{guild_emoji_str(interaction.guild,'studalertred')} Only {self.closer.mention} can cancel this.",
                ephemeral=True
            )

        await interaction.response.edit_message(
            content=f"{guild_emoji_str(interaction.guild,'studalertred')} Ticket close cancelled.",
            view=None
        )


@bot.command()
@is_ticket_staff()
async def close(ctx):
    allowed_keywords = ["ticket", "support", "appeal", "report"]
    if not any(word in ctx.channel.name.lower() for word in allowed_keywords):
        return await ctx.send(
            f"{guild_emoji_str(ctx.guild,'XXX')} You can only use this command inside a ticket channel."
        )

    embed = discord.Embed(
        title="Confirm Close",
        description="Click **Confirm Close** to close this ticket and generate a transcript.",
        color=discord.Color.orange()
    )

    await ctx.send(embed=embed, view=CloseConfirmView(ctx))





# ---------------- ADDUSER COMMAND ----------------
@bot.command()
@is_ticket_staff()
async def adduser(ctx, member: discord.Member):
    channel = ctx.channel
    overwrites = channel.overwrites
    overwrites[member] = discord.PermissionOverwrite(view_channel=True, send_messages=True)
    await channel.edit(overwrites=overwrites)

    await ctx.send(embed=discord.Embed(
        title="User Added",
        description=f"{member.mention} added to this ticket.",
        color=discord.Color.gold()))



# === Emoji Stealer Command (Role Restricted) ===
@bot.command(name="stealemoji", aliases=["steal", "stealemote"])
@commands.guild_only()
async def stealemoji(ctx, emoji_or_url: str, *, new_name: str = None):
    """
    Usage:
      .stealemoji <emoji_or_url> [new_name]
    Example:
    .stealemoji <:cool:emoji_id>
    .stealemoji <a:dance:emoji_id> party
    .stealemoji https://cdn.discordapp.com/emojis/<id>.png custom
    """
    allowed_role_id = resolve_role(ctx.guild, 'emoji_manager')
    if allowed_role_id is None:
        await ctx.send(f"{guild_emoji_str(ctx.guild,'XXX')} Configuration missing: server 'emoji_manager' role not set. Use `/configure` to set it.")
        return
    if allowed_role_id not in [role.id for role in ctx.author.roles]:
        await ctx.send("🚫 You do not have permission to use this command.")
        return

    EMOJI_RE = re.compile(r'<a?:([a-zA-Z0-9_]+):(\d+)>')

    # Check if bot can manage emojis
    if not ctx.guild.me.guild_permissions.manage_emojis:
        await ctx.send("⚠️ I need **Manage Emojis and Stickers** permission to do this.")
        return

    # Identify emoji type
    m = EMOJI_RE.match(emoji_or_url)
    if m:
        orig_name, emoji_id = m.groups()
        is_animated = emoji_or_url.startswith("<a:")
        ext = "gif" if is_animated else "png"
        url = f"https://cdn.discordapp.com/emojis/{emoji_id}.{ext}"
        name = new_name or orig_name
    else:
        url = emoji_or_url
        name = new_name or "emoji"

    name = name[:32]  # Discord limit

    async with aiohttp.ClientSession() as session:
        async with session.get(url) as resp:
            if resp.status != 200:
                await ctx.send(f"⚠️ Failed to fetch emoji. (HTTP {resp.status})")
                return
            data = await resp.read()

    try:
        new_emoji = await ctx.guild.create_custom_emoji(name=name, image=data)
        await ctx.send(f"{guild_emoji_str(ctx.guild,'verifygolden')} Emoji added: <:{new_emoji.name}:{new_emoji.id}> (`:{new_emoji.name}:`)")
    except discord.HTTPException as e:
        await ctx.send(f"{guild_emoji_str(ctx.guild,'XXX')} Could not create emoji: {e}")

TARGET_CHANNEL_ID = env_int("TARGET_CHANNEL_ID", None)
WATCH_WORDS = [".coinflip", ".roll", ".ttt", "gamble", "gambling"]

# Store last warning timestamp per user
user_cooldowns = {}
COOLDOWN_SECONDS = 30 * 60  # 30 minutes

@bot.event
async def on_message(message):
    if message.author.bot:
        return

    if message.channel.id == TARGET_CHANNEL_ID:
        if any(word in message.content.lower() for word in WATCH_WORDS):
            now = time.time()
            last_warn = user_cooldowns.get(message.author.id, 0)

            if now - last_warn >= COOLDOWN_SECONDS:
                embed = discord.Embed(
                    title="🚨  **Warning!**  🚨",
                    description=(
                        "‎\n"  # invisible character for top spacing
                        "**Make sure to use a high role as MM if you're gambling.**\n"
                        "‎"  # invisible character for bottom spacing
                    ),
                    color=discord.Color.from_rgb(255, 25, 25)  # soft red
                )
                embed.set_footer(text="Don't come to me complaning u got exited.")
                await message.channel.send(embed=embed)
                user_cooldowns[message.author.id] = now

    await bot.process_commands(message)

# ---------------- JSON STORAGE ----------------
GIVEAWAY_FILE = "giveaways.json"

def load_giveaways():
    if not os.path.exists(GIVEAWAY_FILE):
        return {}
    try:
        with open(GIVEAWAY_FILE, "r") as f:
            data = json.load(f)
            for g in data.values():
                g["end_time"] = datetime.fromtimestamp(g["end_time"], tz=timezone.utc)
            return data
    except Exception:
        return {}

def save_giveaways():
    data = {}
    for k, v in giveaways.items():
        v_copy = v.copy()
        if isinstance(v_copy["end_time"], datetime):
            v_copy["end_time"] = v_copy["end_time"].timestamp()
        data[k] = v_copy
    with open(GIVEAWAY_FILE, "w") as f:
        json.dump(data, f, indent=4)

giveaways = load_giveaways()


# ---------------- UTILS ----------------
def parse_duration(duration_str):
    total_seconds = 0
    num = ""
    for c in duration_str:
        if c.isdigit():
            num += c
        elif c in "smhd":
            if num:
                value = int(num)
                if c == "s":
                    total_seconds += value
                elif c == "m":
                    total_seconds += value * 60
                elif c == "h":
                    total_seconds += value * 3600
                elif c == "d":
                    total_seconds += value * 86400
                num = ""
    return total_seconds


class GiveawayModal(Modal):
    def __init__(self):
        super().__init__(title="Start a Giveaway")  # Title under 45 chars

        # Add text inputs
        self.name = TextInput(
            label="Giveaway Name",
            placeholder="Example: Nitro, Gift Card...",
            required=True
        )
        self.duration = TextInput(
            label="Duration",
            placeholder="Example: 10m, 1h, 2d",
            required=True
        )
        self.winners = TextInput(
            label="Number of Winners",
            placeholder="Example: 1",
            required=True
        )

        self.add_item(self.name)
        self.add_item(self.duration)
        self.add_item(self.winners)

    async def on_submit(self, interaction: discord.Interaction):
        global giveaways

        # Parse duration and winners
        try:
            duration_seconds = parse_duration(self.duration.value)  # your parse_duration function
            num_winners = int(self.winners.value)
            if duration_seconds <= 0 or num_winners <= 0:
                await interaction.response.send_message(
                    f"{guild_emoji_str(interaction.guild,'studalertred')} Invalid duration or number of winners.",
                    ephemeral=True,
                )
                return
        except Exception:
            await interaction.response.send_message(
                f"{guild_emoji_str(interaction.guild,'studalertred')} Invalid input format.", ephemeral=True
            )
            return

        end_time = datetime.now(timezone.utc) + timedelta(seconds=duration_seconds)

        embed = discord.Embed(
            title=f"{guild_emoji_str(interaction.guild,'giveaway')} Giveaway: {self.name.value}",
            description=(
                f"React with 🎉 to enter!\n\n"
                f"{guild_emoji_str(interaction.guild,'clocktime')} **Ends:** <t:{int(end_time.timestamp())}:R>\n"
                f"{guild_emoji_str(interaction.guild,'crown')} **Hosted by:** {interaction.user.mention}"
            ),
            color=discord.Color.random(),
        )
        embed.set_image(url="https://encrypted-tbn0.gstatic.com/images?q=tbn:ANd9GcROY-iul3EdCtzvo13BBtVC2_38m1FgikgE4w&s")
        embed.set_footer(text=f"Winners: {num_winners}")

        msg = await interaction.channel.send(embed=embed)
        await msg.add_reaction("🎉")  # keep reaction default

        giveaways[str(msg.id)] = {
            "name": self.name.value,
            "end_time": end_time,
            "winners": num_winners,
            "host": interaction.user.id,
            "channel": interaction.channel.id,
        }
        save_giveaways()

        await interaction.response.send_message(
            f"{guild_emoji_str(interaction.guild,'verifygolden')} Giveaway started! ID: `{msg.id}`",
            ephemeral=True,
        )
        
        async def wait_and_end():
            await asyncio.sleep(duration_seconds)
            await end_giveaway(msg.id)

        asyncio.create_task(wait_and_end())


# ---------------- START BUTTON VIEW ----------------
class GiveawayStartView(View):
    @discord.ui.button(label="🎉 Start Giveaway", style=discord.ButtonStyle.blurple)
    async def start(self, interaction: discord.Interaction, button: Button):
        button.disabled = True
        await interaction.message.edit(view=self)
        await interaction.response.send_modal(GiveawayModal())


# ========================
# GIVEAWAY SYSTEM UPDATE
# ========================

ended_giveaways = {}  # message_id : {host, winners, name, claimed, image, channel}


@bot.command(name="gw")
async def gw(ctx):
    allowed_role_id = resolve_role(ctx.guild, 'giveaway_host')
    if not allowed_role_id or allowed_role_id not in [role.id for role in ctx.author.roles]:
        return  # silently ignore if user doesn't have the role

    try:
        await ctx.message.delete()
    except discord.Forbidden:
        pass
    await ctx.send("Click below to start a giveaway:", view=GiveawayStartView())


# ---------------- END GIVEAWAY ----------------
async def end_giveaway(message_id):
    global giveaways, ended_giveaways
    gw = giveaways.get(str(message_id))
    if not gw:
        return

    channel = bot.get_channel(gw["channel"])
    if not channel:
        giveaways.pop(str(message_id), None)
        save_giveaways()
        return

    try:
        message = await channel.fetch_message(message_id)
        reaction = discord.utils.get(message.reactions, emoji="🎉")
        if not reaction:
            await channel.send(f"{guild_emoji_str(channel.guild,'studalertred')} No participants entered `{gw['name']}`.")
            giveaways.pop(str(message_id), None)
            save_giveaways()
            return

        users = [u async for u in reaction.users() if not u.bot]
        if not users:
            await channel.send(f"{guild_emoji_str(channel.guild,'studalertred')} No participants entered `{gw['name']}`.")
            giveaways.pop(str(message_id), None)
            save_giveaways()
            return

        winners = random.sample(users, min(gw["winners"], len(users)))
        winners_mentions = ", ".join([w.mention for w in winners])
        host_user = await bot.fetch_user(gw["host"])

        ended_giveaways[message_id] = {
            "host": host_user.id,
            "winners": [w.id for w in winners],
            "name": gw["name"],
            "claimed": False,
            "image": None,
            "channel": gw["channel"]
        }

        end_embed = discord.Embed(
            title=f"{guild_emoji_str(channel.guild,'gift')} Giveaway Ended!",
            description=f"**Prize:** {gw['name']}\n"
                        f"**Winner(s):** {winners_mentions}\n\n"
                        f"Congratulations {winners_mentions}! {guild_emoji_str(channel.guild,'giveaway')}",
            color=discord.Color.gold(),
        )
        end_embed.set_footer(text=f"Hosted by {host_user.display_name}")
        await channel.send(content=winners_mentions, embed=end_embed)

        giveaways.pop(str(message_id), None)
        save_giveaways()

    except Exception as e:
        print(f"[Giveaway Error] {e}")


# ---------------- REROLL ----------------
@bot.command(name="gwreroll")
async def gwreroll(ctx):
    allowed_role_id = resolve_role(ctx.guild, 'giveaway_host')
    if allowed_role_id is None:
        await ctx.send(f"{guild_emoji_str(ctx.guild,'XXX')} Configuration missing: server 'giveaway_host' role not set. Use `/configure` to set it.")
        return
    if allowed_role_id not in [role.id for role in ctx.author.roles]:
        return

    available = {k: v for k, v in ended_giveaways.items() if not v["claimed"]}
    if not available:
        return await ctx.send(embed=discord.Embed(
            description=f"{guild_emoji_str(ctx.guild,'studalertred')} No rerollable giveaways found.",
            color=discord.Color.red()
        ))

    if len(available) == 1:
        message_id = next(iter(available))
        await reroll_giveaway(ctx, message_id)
        return

    embed = discord.Embed(
            title=f"{guild_emoji_str(ctx.guild,'giveaway')} Ended Giveaways",
        description="\n".join([f"**{v['name']}** — ID: `{k}`" for k, v in available.items()]),
        color=discord.Color.blue(),
    )
    embed.set_footer(text="Reply with the giveaway ID to reroll.")
    await ctx.send(embed=embed)

    def check(m): return m.author == ctx.author and m.channel == ctx.channel

    try:
        msg = await bot.wait_for("message", check=check, timeout=30)
        message_id = int(msg.content)
        await reroll_giveaway(ctx, message_id)
    except asyncio.TimeoutError:
        await ctx.send(f"{guild_emoji_str(ctx.guild,'clocktime')} Reroll cancelled (no response).")
    except ValueError:
        await ctx.send(f"{guild_emoji_str(ctx.guild,'studalertred')} Invalid giveaway ID format.")


async def reroll_giveaway(ctx, message_id: int):
    global ended_giveaways
    gw = ended_giveaways.get(message_id)
    if not gw:
        return await ctx.send(embed=discord.Embed(description=f"{guild_emoji_str(ctx.guild,'studalertred')} Invalid or unended giveaway ID.", color=discord.Color.red()))

    if gw["claimed"]:
        return await ctx.send(embed=discord.Embed(description=f"{guild_emoji_str(ctx.guild,'studalertred')} This giveaway is already claimed — reroll locked.", color=discord.Color.red()))

    channel = bot.get_channel(gw["channel"])
    original_message = None
    try:
        original_message = await channel.fetch_message(message_id)
    except:
        pass

    if not original_message:
        return await ctx.send(embed=discord.Embed(description=f"{guild_emoji_str(ctx.guild,'studalertred')} Could not fetch giveaway message.", color=discord.Color.red()))

    reaction = discord.utils.get(original_message.reactions, emoji="🎉")
    if not reaction:
        return await ctx.send(embed=discord.Embed(description=f"{guild_emoji_str(ctx.guild,'studalertred')} No participants found.", color=discord.Color.red()))

    users = [u async for u in reaction.users() if not u.bot]
    if not users:
        return await ctx.send(embed=discord.Embed(description=f"{guild_emoji_str(ctx.guild,'studalertred')} No participants to reroll.", color=discord.Color.red()))

    winners = random.sample(users, min(len(users), 1))
    winners_mentions = ", ".join([w.mention for w in winners])
    gw["winners"] = [w.id for w in winners]

    reroll_embed = discord.Embed(
        title=f"{guild_emoji_str(ctx.guild,'gift')} Giveaway Rerolled!",
        description=f"**Prize:** {gw['name']}\n**New Winner(s):** {winners_mentions}",
        color=discord.Color.green(),
    )
    reroll_embed.set_footer(text=f"Hosted by {guild_emoji_str(ctx.guild,'crown')} <@{gw['host']}>")
    await ctx.send(embed=reroll_embed)


# ---------------- CLAIMED COMMAND ----------------
@bot.command(name="claimed")
async def claimed(ctx, giveaway_id: int, image_url: str = None):
    allowed_role_id = resolve_role(ctx.guild, 'giveaway_host')
    if allowed_role_id is None:
        await ctx.send(f"{guild_emoji_str(ctx.guild,'XXX')} Configuration missing: server 'giveaway_host' role not set. Use `/configure` to set it.")
        return
    if allowed_role_id not in [role.id for role in ctx.author.roles]:
        return

    global ended_giveaways

    gw = ended_giveaways.get(giveaway_id)
    if not gw:
        return await ctx.send(
            embed=discord.Embed(
                description=f"{guild_emoji_str(ctx.guild,'studalertred')} Invalid giveaway ID.",
                color=discord.Color.red(),
            )
        )

    if gw.get("claimed"):
        return await ctx.send(
            embed=discord.Embed(
                description=f"{guild_emoji_str(ctx.guild,'studalertred')} Giveaway already marked as claimed.",
                color=discord.Color.red(),
            )
        )

    # --- Detect image source (URL or attachment) ---
    if not image_url and ctx.message.attachments:
        attachment = ctx.message.attachments[0]
        if any(attachment.filename.lower().endswith(ext) for ext in [".png", ".jpg", ".jpeg", ".gif", ".webp"]):
            image_url = attachment.url

    # --- Mark giveaway as claimed ---
    gw["claimed"] = True
    gw["image"] = image_url

    # --- Build embed ---
    host_mention = f"{guild_emoji_str(ctx.guild,'crown')} <@{gw['host']}>"
    winners_mentions = ", ".join([f"<@{wid}>" for wid in gw["winners"]])

    claim_embed = discord.Embed(
        title=f"{guild_emoji_str(ctx.guild,'gift')} Giveaway Claimed!",
        description=(
            f"**Hosted by:** {host_mention}\n"
            f"**Winner(s):** {winners_mentions}\n"
            f"**Prize:** {gw['name']}\n\n"
            f"{guild_emoji_str(ctx.guild,'giveaway')} Giveaway successfully ended congrats!"
        ),
        color=discord.Color.gold(),
    )

    if image_url:
        claim_embed.set_image(url=image_url)

    await ctx.send(embed=claim_embed)
    await ctx.message.add_reaction(guild_emoji_str(ctx.guild,'verifygolden'))

import discord
from discord.ext import commands

# ==========================
# CONFIG
# ==========================
TICKET_CATEGORY_ID = env_int("TICKET_CATEGORY_ID", None)
SUPPORT_ROLE_ID = env_int("SUPPORT_ROLE_ID", None)
# Load external assets (keeps long CDN/attachment IDs out of the Python source)
ASSETS_FILE = Path("assets.json")
ASSETS = {}
if ASSETS_FILE.exists():
    try:
        with open(ASSETS_FILE, "r", encoding="utf-8") as f:
            ASSETS = json.load(f)
    except Exception:
        ASSETS = {}

def get_asset(key: str):
    return ASSETS.get(key)

SUPPORT_IMAGE_URL = get_asset("support_image")

# Custom emojis
SERVER_ISSUES_EMOJI = None
APPEAL_EMOJI = None
REPORT_EMOJI = None

# ==========================
# CLOSE BUTTON VIEW
# ==========================
class CloseView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Close",
        style=discord.ButtonStyle.danger,
        
    )
    async def close(self, interaction: discord.Interaction, button: discord.ui.Button):
        """Close the ticket channel (manual deletion)."""
        await interaction.response.defer()
        await interaction.channel.delete()


# ==========================
# TICKET MODAL
# ==========================
class TicketModal(discord.ui.Modal):
    def __init__(self, ticket_type: str, prefix: str):
        super().__init__(title=f"{ticket_type} Ticket Form")
        self.ticket_type = ticket_type
        self.prefix = prefix

        # Text input for user issue
        self.issue = discord.ui.TextInput(
            label="Describe your issue in detail",
            style=discord.TextStyle.paragraph,
            required=True,
            max_length=400,
            placeholder="Provide as much detail as possible..."
        )
        self.add_item(self.issue)

    async def on_submit(self, interaction: discord.Interaction):
        guild = interaction.guild
        category = guild.get_channel(TICKET_CATEGORY_ID)
        support_role = guild.get_role(SUPPORT_ROLE_ID)
        bot_member = guild.me

        if not category or not support_role:
            return await interaction.response.send_message(
                f"{guild_emoji_str(guild,'XXX')} Configuration error. Contact an admin.",
                ephemeral=True
            )

        # Channel permission overwrites
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            interaction.user: discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True),
            support_role: discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True),
            bot_member: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True)
        }

        # Safe channel name
        channel_name = f"{self.prefix}-{interaction.user.name}".replace(" ", "-").lower()

        # Create ticket channel
        channel = await category.create_text_channel(
            name=channel_name,
            overwrites=overwrites
        )

        # Ticket embed
        embed = discord.Embed(
            title=f"{self.ticket_type} Ticket",
            description=(
                f"**Issue:**\n{self.issue.value}\n\n"
                f"**User:** {interaction.user.mention}\n"
                f"**User ID:** `{interaction.user.id}`"
            ),
            color=discord.Color.blue()
        )
        embed.set_author(name=interaction.user.display_name, icon_url=interaction.user.display_avatar.url)
        embed.set_footer(text=f"{self.ticket_type} Support")

        # Send embed in ticket channel
        await channel.send(
            content=f"{support_role.mention} | {interaction.user.mention}",
            embed=embed,
            view=CloseView()
        )

        # Notify user
        await interaction.response.send_message(
            f"{guild_emoji_str(interaction.guild,'verifygolden')} Your **{self.ticket_type}** ticket has been created: {channel.mention}",
            ephemeral=True
        )


# ==========================
# PANEL VIEW
# ==========================
class TicketPanel(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    async def open_modal(self, interaction: discord.Interaction, ticket_type: str, prefix: str):
        """Open the ticket modal for the user."""
        await interaction.response.send_modal(TicketModal(ticket_type, prefix))

    @discord.ui.button(label="Server Issues", style=discord.ButtonStyle.blurple)
    async def server_support(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.open_modal(interaction, "Server Issues", "server-issues")

    @discord.ui.button(label="Appeal", style=discord.ButtonStyle.green)
    async def appeal(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.open_modal(interaction, "Appeal", "appeals")

    @discord.ui.button(label="Report", style=discord.ButtonStyle.red)
    async def report(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.open_modal(interaction, "Report", "report")


# ==========================
# SUPPORT COMMAND
# ==========================
@bot.command(name="support")
@commands.has_permissions(manage_guild=True)
async def support_cmd(ctx):
    embed = discord.Embed(
        title="Server Support",
        description=(
            "Need assistance or facing an issue? Choose an option below to open a ticket.\n\n"
            "**How it works:** Select the correct option and our staff will respond promptly."
        ),
        color=discord.Color.from_rgb(255, 213, 0)
    )

    embed.add_field(
        name=f"{guild_emoji_str(ctx.guild,'staffteam')} Server Issues",
        value="Problems with server channels, roles, or bot errors.",
        inline=False
    )
    embed.add_field(
        name=f"{guild_emoji_str(ctx.guild,'appeal')} Appeals",
        value="Disagree with a warning, mute, or ban? Open an appeal ticket.",
        inline=False
    )
    embed.add_field(
        name=f"{guild_emoji_str(ctx.guild,'overseer')} Report",
        value="Report scams, suspicious users, or rule violations.",
        inline=False
    )
    embed.add_field(
        name=f"{guild_emoji_str(ctx.guild,'animated_arrow_orange')} Ticket Rules",
        value=(
            "• No trolling or false reports\n"
            "• Abuse may result in punishment\n"
            "• Be respectful and provide evidence"
        ),
        inline=False
    )

    if SUPPORT_IMAGE_URL:
        embed.set_image(url=SUPPORT_IMAGE_URL)

    embed.set_footer(text="Support • Trolls will be banned instantly.")
    await ctx.send(embed=embed, view=TicketPanel())

# ==========================
# CLOSE COMMAND
# ==========================
@bot.command(name="close1")
@commands.has_permissions(manage_channels=True)
async def close1_cmd(ctx):
    if ctx.channel.name.lower().startswith(("server-issues", "appeals", "report")):
        await ctx.send(f"{guild_emoji_str(ctx.guild,'verifygolden')} Ticket closed by {ctx.author.mention}.")
        await ctx.channel.delete()
    else:
        await ctx.send(f"{guild_emoji_str(ctx.guild,'XXX')} This command can only be used in a ticket channel.")




BLACKLIST_FILE = "blacklist.json"
ROLE_ID = env_int("ROLE_ID", None)  # Only this role can manage blacklist

# =========================
# Load or create blacklist
# =========================
if os.path.exists(BLACKLIST_FILE):
    with open(BLACKLIST_FILE, "r") as f:
        blacklisted_users = json.load(f)
else:
    blacklisted_users = []

def save_blacklist():
    with open(BLACKLIST_FILE, "w") as f:
        json.dump(blacklisted_users, f, indent=4)


# =========================
# Global check (block blacklisted)
# =========================
@bot.check
async def globally_block_blacklisted(ctx):
    # Allow unblacklist command always (so staff can use it)
    if ctx.command and ctx.command.name == "unblacklist":
        return True
    if ctx.author.id in blacklisted_users:
        return False
    for u in ctx.message.mentions:
        if u.id in blacklisted_users:
            return False
    return True


# =========================
# Role Check Helper
# =========================
def has_control_role(ctx):
    return any(r.id == ROLE_ID for r in ctx.author.roles)


# =========================
# BLACKLIST COMMAND
# =========================
@bot.command()
async def blacklist(ctx, member: discord.Member):
    """Blacklist a user (role-restricted)"""
    if not has_control_role(ctx):
        await ctx.send("🚫 You don’t have permission to use this command.")
        return

    if member.id in blacklisted_users:
        await ctx.send(f"{member.mention} is already blacklisted.")
        return

    blacklisted_users.append(member.id)
    save_blacklist()

    embed = discord.Embed(
        title="🚫 User Blacklisted",
        description=f"{member.mention} has been **blacklisted** from using bot commands.",
        color=discord.Color.red()
    )
    embed.set_footer(text=f"Action by {ctx.author}")
    await ctx.send(embed=embed)


# =========================
# UNBLACKLIST (Interactive)
# =========================
@bot.command()
async def unblacklist(ctx):
    """Interactive unblacklist menu"""
    if not has_control_role(ctx):
        await ctx.send("🚫 You don’t have permission to use this command.")
        return

    if not blacklisted_users:
        embed = discord.Embed(
            title=f"{guild_emoji_str(ctx.guild,'verifygolden')} No Users Blacklisted",
            description="The blacklist is currently empty.",
            color=discord.Color.green()
        )
        await ctx.send(embed=embed)
        return

    # Build embed showing all blacklisted users
    user_lines = []
    for uid in blacklisted_users:
        user_lines.append(f"<@{uid}> (`{uid}`)")
    embed = discord.Embed(
        title="🧾 Blacklisted Users",
        description="\n".join(user_lines),
        color=discord.Color.red()
    )
    embed.set_footer(text="Click a button below to unblacklist a user.")

    # Dynamic button view
    view = View(timeout=120)
    for uid in blacklisted_users:
        user = ctx.guild.get_member(uid)
        label = user.name if user else str(uid)
        button = Button(label=label, style=discord.ButtonStyle.secondary)

        async def button_callback(interaction: discord.Interaction, uid=uid):
            # Permission check again (for security)
            if not any(r.id == ROLE_ID for r in interaction.user.roles):
                await interaction.response.send_message("🚫 You don't have permission.", ephemeral=True)
                return

            if uid not in blacklisted_users:
                await interaction.response.send_message("That user is already unblacklisted.", ephemeral=True)
                return

            blacklisted_users.remove(uid)
            save_blacklist()
            await interaction.response.send_message(
                f"{guild_emoji_str(interaction.guild,'verifygolden')} <@{uid}> has been **unblacklisted**.",
                ephemeral=True
            )

        button.callback = button_callback
        view.add_item(button)

    await ctx.send(embed=embed, view=view)


@bot.command(name="wave")
async def wave(ctx):
    allowed_role_id = resolve_role(ctx.guild, 'staff')
    if allowed_role_id is None:
        await ctx.send(f"{guild_emoji_str(ctx.guild,'XXX')} Configuration missing: server 'staff' role not set. Use `/configure` to set it.")
        return
    if allowed_role_id not in [role.id for role in ctx.author.roles]:
        return

    from datetime import datetime, timedelta, timezone
    from collections import defaultdict
    import discord

    # === CONFIG ===
    TARGET_ROLE_ID = env_int("TARGET_ROLE_ID", None)
    CHANNEL_ID = env_int("CHANNEL_ID", None)
    BYPASS_ROLE_ID = env_int("BYPASS_ROLE_ID", None)

    guild = ctx.guild
    target_role = guild.get_role(TARGET_ROLE_ID)
    bypass_role = guild.get_role(BYPASS_ROLE_ID)
    channel = guild.get_channel(CHANNEL_ID)

    if not target_role or not channel:
        return await ctx.send("⚠️ Role or channel not found.")

    # === Last 3 days ===
    since = datetime.now(timezone.utc) - timedelta(days=3)

    said_alt = set()
    async for msg in channel.history(after=since, limit=None):
        if msg.author.bot:
            continue
        if "alt" in msg.content.lower():
            said_alt.add(msg.author.id)

    missing_members = [
        m for m in target_role.members
        if m.id not in said_alt and bypass_role not in m.roles
    ]

    def joined_days(member):
        if member.joined_at:
            return (datetime.now(timezone.utc) - member.joined_at).days
        return "?"

    try:
        if missing_members:
            lines = [
                f"🔴 {m.mention} — `{joined_days(m)} days in server`"
                for m in missing_members
            ]

            text = "\n".join(lines)
            chunks = [text[i:i+4000] for i in range(0, len(text), 4000)]

            for i, chunk in enumerate(chunks, start=1):
                embed = discord.Embed(
                    title="🚨 DEMO WAVE CHECK",
                    description=chunk,
                    color=discord.Color.red(),
                    timestamp=datetime.now(timezone.utc)
                )
                embed.add_field(
                    name="📊 Stats",
                    value=(
                        f"Checked Role: <@&{TARGET_ROLE_ID}>\n"
                        f"Missing: **{len(missing_members)}** / {len(target_role.members)}"
                    ),
                    inline=False
                )
                embed.set_footer(text=f"Last 3 days • #{channel.name}")
                await ctx.author.send(embed=embed)

        else:
            embed = discord.Embed(
                title=f"{guild_emoji_str(ctx.guild,'verifygolden')} DEMO WAVE CHECK",
                description="ALT HIT CHECK**",
                color=discord.Color.green(),
                timestamp=datetime.now(timezone.utc)
            )
            embed.add_field(
                name="📊 Stats",
                value=f"Checked: {len(target_role.members)} members",
                inline=False
            )
            embed.set_footer(text=f"Last 3 days • #{channel.name}")
            await ctx.author.send(embed=embed)

        await ctx.send("📬 **Wave report sent to your DMs.**")

    except discord.Forbidden:
        await ctx.send(f"{guild_emoji_str(ctx.guild,'XXX')} I can’t DM you. Please enable DMs from this server.")



import discord
from discord import app_commands
from discord.ui import View, Select, Button
from typing import List

# -------------------------
# Constants
# -------------------------
PERMISSION_ROLE_ID = env_int("PERMISSION_ROLE_ID", None) # Role allowed to use these commands
TICK = "✅"
CROSS = "❌"
WARNING = "🚨"

# -------------------------
# Helper: Permission check
# -------------------------
def has_required_role(member: discord.Member):
    return any(role.id == PERMISSION_ROLE_ID for role in member.roles)

# -------------------------
# Paginated role view
# -------------------------
class PaginatedRoleView(View):
    def __init__(self, roles: List[discord.Role], member: discord.Member, interaction_user: discord.Member, mode: str):
        super().__init__(timeout=120)
        self.roles = roles
        self.member = member
        self.interaction_user = interaction_user
        self.mode = mode  # 'add' or 'remove'
        self.page_size = 25
        self.current_page = 0
        self.selected_roles: List[discord.Role] = []

        # Buttons
        self.prev_button = Button(label="Previous", style=discord.ButtonStyle.secondary)
        self.next_button = Button(label="Next", style=discord.ButtonStyle.secondary)
        self.submit_button = Button(label="Submit", style=discord.ButtonStyle.success)

        self.prev_button.callback = self.prev_page
        self.next_button.callback = self.next_page
        self.submit_button.callback = self.submit_roles

        self.add_item(self.prev_button)
        self.add_item(self.next_button)
        self.add_item(self.submit_button)

        # Initial dropdown
        self.update_dropdown()

    def update_dropdown(self):
        # Remove old Selects
        for child in self.children:
            if isinstance(child, Select):
                self.remove_item(child)

        # Slice current page
        start = self.current_page * self.page_size
        end = start + self.page_size
        page_roles = self.roles[start:end]

        if not page_roles:
            return

        options = [discord.SelectOption(label=r.name, value=str(r.id)) for r in page_roles]

        placeholder_text = f"Select roles to {self.mode} for {self.member.display_name}"
        select = Select(placeholder=placeholder_text, min_values=1, max_values=len(options), options=options)
        select.callback = self.select_roles
        self.add_item(select)

        # Update button states
        self.prev_button.disabled = self.current_page == 0
        self.next_button.disabled = end >= len(self.roles)

    async def select_roles(self, interaction: discord.Interaction):
        for role_id in interaction.data['values']:
            role = interaction.guild.get_role(int(role_id))
            if role and role not in self.selected_roles:
                self.selected_roles.append(role)
        await interaction.response.defer()

    async def next_page(self, interaction: discord.Interaction):
        self.current_page += 1
        self.update_dropdown()
        await interaction.response.edit_message(view=self)

    async def prev_page(self, interaction: discord.Interaction):
        self.current_page -= 1
        self.update_dropdown()
        await interaction.response.edit_message(view=self)

    async def submit_roles(self, interaction: discord.Interaction):
        if not self.selected_roles:
            await interaction.response.send_message(f"{WARNING} No roles selected!", ephemeral=True)
            return

        added_names = []
        removed_names = []

        for role in self.selected_roles:
            try:
                if self.mode == "add":
                    await self.member.add_roles(role)
                    added_names.append(role.name)
                else:
                    await self.member.remove_roles(role)
                    removed_names.append(role.name)
            except discord.Forbidden:
                continue

        # Disable all children (one-time use)
        for child in self.children:
            child.disabled = True
        self.stop()

        # Ephemeral confirmation to moderator
        await interaction.response.send_message(
            content=f"{guild_emoji_str(guild,'verifygolden')} {self.mode.capitalize()} roles submitted successfully.",
            ephemeral=True
        )

        # Public embed for everyone
        embed = discord.Embed(
            title=f"{TICK} Roles {'Added' if self.mode=='add' else 'Removed'}",
            description=f"{'Added to' if self.mode=='add' else 'Removed from'} {self.member.mention}:",
            color=discord.Color.red(),
            timestamp=discord.utils.utcnow()
        )
        embed.add_field(
            name="Roles",
            value=", ".join(added_names if self.mode=='add' else removed_names),
            inline=False
        )
        embed.add_field(name="Moderator", value=self.interaction_user.mention, inline=True)
        await interaction.followup.send(embed=embed, ephemeral=False)

# =========================
# /addrole COMMAND
# =========================
@bot.tree.command(name="addrole", description="Add roles to a user")
@app_commands.describe(member="Select the user to add roles to")
async def addrole(interaction: discord.Interaction, member: discord.Member):
    if not has_required_role(interaction.user):
        embed = discord.Embed(title=f"{CROSS} Permission Denied",
                              description="You do not have permission to use this command.",
                              color=discord.Color.red(),
                              timestamp=discord.utils.utcnow())
        await interaction.response.send_message(embed=embed, ephemeral=True)
        return

    # Roles below moderator and bot top role, not already on member, and NOT Administrator
    roles_to_add = [r for r in interaction.guild.roles
                    if r < interaction.user.top_role
                    and r < interaction.guild.me.top_role
                    and r not in member.roles
                    and r != interaction.guild.default_role
                    and not r.permissions.administrator]  # <-- Prevent admin roles

    if not roles_to_add:
        embed = discord.Embed(title=f"{WARNING} No roles available",
                              description=f"No roles can be added to {member.mention}.",
                              color=discord.Color.red(),
                              timestamp=discord.utils.utcnow())
        await interaction.response.send_message(embed=embed, ephemeral=True)
        return

    view = PaginatedRoleView(roles_to_add, member, interaction.user, "add")
    await interaction.response.send_message(f"Select roles to add to {member.mention}:", view=view, ephemeral=True)

# =========================
# /removerole COMMAND
# =========================
@bot.tree.command(name="removerole", description="Remove roles from a user")
@app_commands.describe(member="Select the user to remove roles from")
async def removerole(interaction: discord.Interaction, member: discord.Member):
    if not has_required_role(interaction.user):
        embed = discord.Embed(title=f"{CROSS} Permission Denied",
                              description="You do not have permission to use this command.",
                              color=discord.Color.red(),
                              timestamp=discord.utils.utcnow())
        await interaction.response.send_message(embed=embed, ephemeral=True)
        return

    roles_to_remove = [r for r in member.roles
                       if r < interaction.user.top_role
                       and r < interaction.guild.me.top_role
                       and r != interaction.guild.default_role]

    if not roles_to_remove:
        embed = discord.Embed(title=f"{WARNING} No removable roles",
                              description=f"{member.mention} has no roles you can remove.",
                              color=discord.Color.red(),
                              timestamp=discord.utils.utcnow())
        await interaction.response.send_message(embed=embed, ephemeral=True)
        return

    view = PaginatedRoleView(roles_to_remove, member, interaction.user, "remove")
    await interaction.response.send_message(f"Select roles to remove from {member.mention}:", view=view, ephemeral=True)


import time
import discord
from discord.ext import commands

# ======================
# CONFIG
# ======================
AUTHORIZED_USER_IDS = [
    # preset user IDs moved to env or per-guild config
    # use PRESET_USER_IDS env or configure per-guild
    PRESET_USER_IDS = env_int_list("PRESET_USER_IDS", "")
]

SPAM_LIMIT = 3      # warning triggers at this count
SPAM_TIME = 10      # seconds

# individual auto-reply states per user
AUTO_REPLY_STATE = {uid: True for uid in AUTHORIZED_USER_IDS}
ping_tracker = {}

# ======================
# AUTO-REPLY COMMAND
# ======================
@commands.command(name="autoreply")
async def autoreply(ctx, mode: str = None):
    """Control the auto-reply system"""
    if ctx.author.id not in AUTHORIZED_USER_IDS:
        return

    uid = ctx.author.id

    # Show help if no subcommand
    if not mode:
        return await ctx.send(embed=discord.Embed(
            title="🛠 AUTO-REPLY COMMANDS",
            description="`.autoreply on` → enable auto-reply\n"
                        "`.autoreply off` → disable auto-reply\n"
                        "`.autoreply status` → show protected users & status",
            color=discord.Color.blurple()
        ))

    mode = mode.lower()

    if mode == "on":
        AUTO_REPLY_STATE[uid] = True
        await ctx.send(embed=discord.Embed(
            title="🟢 SYSTEM ONLINE",
            description="Auto-reply protection enabled for you.",
            color=discord.Color.green()
        ))
    elif mode == "off":
        AUTO_REPLY_STATE[uid] = False
        await ctx.send(embed=discord.Embed(
            title="🔴 SYSTEM OFFLINE",
            description="Auto-reply protection disabled for you.",
            color=discord.Color.red()
        ))
    elif mode == "status":
        users = []
        for user_id in AUTHORIZED_USER_IDS:
            member = ctx.guild.get_member(user_id)
            name = member.name if member else f"User ID {user_id}"
            state = "🟢 ON" if AUTO_REPLY_STATE[user_id] else "🔴 OFF"
            users.append(f"{name}: {state}")

        await ctx.send(embed=discord.Embed(
            title="📡 AUTO-REPLY STATUS",
            description="\n".join(users),
            color=discord.Color.green()
        ))
    else:
        await ctx.send(f"{guild_emoji_str(ctx.guild,'XXX')} Invalid subcommand. Use `.autoreply`, `.autoreply on`, `.autoreply off`, or `.autoreply status`.")

# ======================
# MESSAGE LISTENER
# ======================
@bot.event
async def on_message(message):
    if message.author.bot:
        return

    await bot.process_commands(message)

    # Filter only pings to protected users who are enabled
    pinged_users = [u for u in message.mentions if u.id in AUTHORIZED_USER_IDS and AUTO_REPLY_STATE[u.id]]
    if not pinged_users:
        return

    now = time.time()
    uid = message.author.id

    ping_tracker.setdefault(uid, [])
    ping_tracker[uid] = [t for t in ping_tracker[uid] if now - t < SPAM_TIME]
    ping_tracker[uid].append(now)
    count = len(ping_tracker[uid])

    # Build embed
    if count == 1:
        embed = discord.Embed(
            title="📢 Ping Notice",
            description=(f"{', '.join(u.mention for u in pinged_users)} wont be seeing ur pings here please dm.\n\n"
                         "**instead of pinging dm me.**"),
            color=discord.Color.orange()
        )
    elif count >= SPAM_LIMIT:
        embed = discord.Embed(
            title="🚨 SPAM PING DETECTED",
            description=(f"⚠ **Multiple pings detected to {', '.join(u.mention for u in pinged_users)}**\n\n"
                         "**STOP PINGING AND DM INSTEAD.**"),
            color=discord.Color.red()
        )
        embed.set_footer(text="Automated Protection System")
    else:
        return  # ignore middle pings to reduce spam

    await message.reply(
        content=message.author.mention,
        embed=embed,
        mention_author=False
    )

# ======================
# REGISTER COMMAND
# ======================
bot.add_command(autoreply)


import psutil
import platform
import discord
from discord.ext import commands

@bot.command(name="botstatus")
async def botstatus(ctx):

    # ===== CORE METRICS =====
    latency = round(bot.latency * 1000)
    guild_count = len(bot.guilds)
    user_count = sum(g.member_count for g in bot.guilds)

    # ===== SYSTEM METRICS =====
    cpu = psutil.cpu_percent(interval=0)
    mem = psutil.virtual_memory()
    mem_used = mem.used // (1024 ** 2)
    mem_total = mem.total // (1024 ** 2)

    # ===== AUTO-REPLY STATUS =====
    autoreply = "ONLINE" if globals().get("AUTO_REPLY_ENABLED", False) else "OFFLINE"

    # ===== SERVER PREVIEW =====
    preview_guilds = bot.guilds[:5]
    guild_lines = [
        f"{i+1}. {g.name[:22]} | {g.member_count} users"
        for i, g in enumerate(preview_guilds)
    ]
    if guild_count > 5:
        guild_lines.append(f"... +{guild_count - 5} more")

    guild_block = "\n".join(guild_lines)

    # ===== EMBED =====
    embed = discord.Embed(
        title="🧠 CYBER SYSTEM CONSOLE",
        description="```ansi\n\u001b[32;1mSYSTEM ONLINE — ALL MODULES NOMINAL\u001b[0m```",
        color=discord.Color.dark_teal()
    )

    embed.set_thumbnail(url=bot.user.display_avatar.url)

    embed.add_field(
        name="🤖 BOT CORE",
        value=(
            f"```yaml\n"
            f"Name: {bot.user}\n"
            f"ID: {bot.user.id}\n"
            f"Status: {bot.status}\n"
            f"Ping: {latency}ms\n"
            f"```"
        ),
        inline=False
    )

    embed.add_field(
        name="🌐 NETWORK",
        value=(
            f"```ini\n"
            f"Servers = {guild_count}\n"
            f"Users   = {user_count}\n"
            f"```"
        ),
        inline=False
    )

    embed.add_field(
        name="🖥 SYSTEM LOAD",
        value=(
            f"```css\n"
            f"CPU Usage: {cpu}%\n"
            f"Memory: {mem_used}MB / {mem_total}MB\n"
            f"```"
        ),
        inline=False
    )

    embed.add_field(
        name="📦 ENVIRONMENT",
        value=(
            f"```ini\n"
            f"Python = {platform.python_version()}\n"
            f"discord.py = {discord.__version__}\n"
            f"Commands = {len(bot.commands)}\n"
            f"```"
        ),
        inline=False
    )

    embed.add_field(
        name="📡 AUTO-REPLY MODULE",
        value=f"```diff\n+ STATUS: {autoreply}```",
        inline=False
    )

    embed.add_field(
        name="📊 SERVER PREVIEW",
        value=f"```fix\n{guild_block}```",
        inline=False
    )

    embed.set_footer(
        text=f"ACCESS GRANTED | Requested by {ctx.author}",
        icon_url=ctx.author.display_avatar.url
    )

    await ctx.send(embed=embed)

from discord.ui import View, Button

# Role ID that can use this command
CMD_ROLE_ID = env_int("CMD_ROLE_ID", None)

@bot.command(name="cmd")
async def cmd(ctx):
    """Lists all commands - restricted to CMD_CMD_ROLE."""
    # Check if the user has the allowed role
    role = discord.utils.get(ctx.author.roles, id=CMD_ROLE_ID)
    if not role:
        await ctx.send(f"{guild_emoji_str(ctx.guild,'XXX')} You do not have permission to use this command.")
        return

    # Prepare commands list
    commands_list = [f"**.{c.name}** - {c.help or 'No description'}" for c in bot.commands]
    CHUNK_SIZE = 10  # commands per page
    pages = [commands_list[i:i + CHUNK_SIZE] for i in range(0, len(commands_list), CHUNK_SIZE)]

    current_page = 0

    def create_embed(page_index):
        embed = discord.Embed(
            title=f"📜 Bot Commands (Page {page_index + 1}/{len(pages)})",
            color=discord.Color.blue()
        )
        embed.add_field(
            name="Commands",
            value="\n".join(pages[page_index]),
            inline=False
        )
        return embed

    # Create buttons
    class CmdView(View):
        def __init__(self):
            super().__init__(timeout=120)  # 2 minutes timeout
            self.current_page = 0

        @discord.ui.button(label="Previous", style=discord.ButtonStyle.grey)
        async def previous(self, interaction: discord.Interaction, button: Button):
            if interaction.user != ctx.author:
                await interaction.response.send_message(f"{guild_emoji_str(interaction.guild,'XXX')} Only the command author can navigate pages.", ephemeral=True)
                return
            if self.current_page > 0:
                self.current_page -= 1
                await interaction.response.edit_message(embed=create_embed(self.current_page), view=self)

        @discord.ui.button(label="Next", style=discord.ButtonStyle.grey)
        async def next(self, interaction: discord.Interaction, button: Button):
            if interaction.user != ctx.author:
                await interaction.response.send_message(f"{guild_emoji_str(interaction.guild,'XXX')} Only the command author can navigate pages.", ephemeral=True)
                return
            if self.current_page < len(pages) - 1:
                self.current_page += 1
                await interaction.response.edit_message(embed=create_embed(self.current_page), view=self)

    view = CmdView()
    await ctx.send(embed=create_embed(current_page), view=view)

import discord
from discord.ext import commands
from discord import app_commands

# ================= PURGE CONFIG =================

SUPER_PURGE_ROLE_ID = env_int("SUPER_PURGE_ROLE_ID", None)   # can purge anywhere (except restricted)
NORMAL_PURGE_ROLE_ID = env_int("NORMAL_PURGE_ROLE_ID", None)  # restricted to allowed channels

# Channels normal role CAN purge in
PURGE_ALLOWED_CHANNEL_IDS = env_int_list("PURGE_ALLOWED_CHANNEL_IDS", "")

# Channels NO ONE can purge in
PURGE_BLOCKED_CHANNEL_IDS = [
    env_int("PURGE_BLOCKED_1", None),
    env_int("PURGE_BLOCKED_2", LOG_CHANNEL_ID),  # log channel
    env_int("PURGE_BLOCKED_3", None)
]
 
CONFIRM_DELETE_AFTER = 5  # seconds

# ================= SHARED PURGE LOGIC =================

async def handle_purge(user, channel, amount, guild):
    # HARD BLOCK (everyone)
    if channel.id in PURGE_BLOCKED_CHANNEL_IDS:
        return False, "🚫 Purge is disabled in this channel."

    role_ids = [role.id for role in user.roles]
    is_super = SUPER_PURGE_ROLE_ID in role_ids
    is_normal = NORMAL_PURGE_ROLE_ID in role_ids

    if not is_super and not is_normal:
        return False, f"{guild_emoji_str(guild,'XXX')} You don't have permission to use purge."

    # Normal role channel restriction
    if is_normal and not is_super and channel.id not in PURGE_ALLOWED_CHANNEL_IDS:
        return False, f"{guild_emoji_str(guild,'XXX')} You can't purge in this channel."

    # Amount validation
    if amount < 1:
        return False, f"{guild_emoji_str(guild,'XXX')} Minimum purge amount is 1."
    if amount > 500:
        return False, f"{guild_emoji_str(guild,'XXX')} Maximum purge limit is 500."

    # Fetch messages FIRST (for logging)
    messages = [
        m async for m in channel.history(limit=amount)
        if not m.author.bot
    ]

    if not messages:
        return False, f"{guild_emoji_str(guild,'XXX')} No messages to purge."

    # Bulk delete (rate-limit safe)
    await channel.delete_messages(messages)

    # ================= LOGGING =================
    log_channel = guild.get_channel(LOG_CHANNEL_ID)
    if log_channel:
        lines = []
        for m in reversed(messages):
            content = m.content or "*No text*"
            lines.append(f"[{m.author}]: {content}")

        log_text = (
            f"**{len(messages)} Messages purged in {channel.mention}**\n"
            + "\n".join(lines)
            + f"\n\n**DELETED BY:** {user}"
        )

        # Split to avoid 2000 char limit
        for chunk in [log_text[i:i+1900] for i in range(0, len(log_text), 1900)]:
            await log_channel.send(chunk)

    return True, f"🧹 **{len(messages)} messages purged**."

# ================= PREFIX COMMAND =================

@commands.command(name="purge")
async def purge_prefix(ctx, amount: str = None):
    if not amount or not amount.isdigit():
        await ctx.send(
            "Usage: `!purge <amount>`",
            delete_after=CONFIRM_DELETE_AFTER
        )
        return

    success, msg = await handle_purge(
        user=ctx.author,
        channel=ctx.channel,
        amount=int(amount),
        guild=ctx.guild
    )

    await ctx.send(msg, delete_after=CONFIRM_DELETE_AFTER)

# ================= SLASH COMMAND =================

@bot.tree.command(
    name="purge",
    description="Purge messages in this channel (max 500)"
)
@app_commands.describe(amount="Number of messages to purge")
async def purge_slash(interaction: discord.Interaction, amount: int):
    success, msg = await handle_purge(
        user=interaction.user,
        channel=interaction.channel,
        amount=amount,
        guild=interaction.guild
    )

    await interaction.response.send_message(
        msg,
        ephemeral=True,
        delete_after=CONFIRM_DELETE_AFTER
    )

# ================= REGISTER PREFIX COMMAND =================
bot.add_command(purge_prefix)

ADMIN_ROLE_ID = env_int("ADMIN_ROLE_ID", None)
TICKET_CATEGORY_ID = env_int("TICKET_CATEGORY_ID", None)

BASES = [
    "Diamond",
    "Rainbow",
    "Candy",
    "Lava",
    "Galaxy",
    "Yin Yang",
    "Radioactive",
    "Cursed",
    "Divine"
]

class IndexMenu(discord.ui.Select):
    def __init__(self):
        options = [discord.SelectOption(label=b, emoji="📦") for b in BASES]
        super().__init__(placeholder="Select a base...", options=options)

    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        user = interaction.user
        base = self.values[0]

        category = guild.get_channel(TICKET_CATEGORY_ID)

        channel_name = f"{base}-{user.name}".lower().replace(" ", "")

        channel = await guild.create_text_channel(
            name=channel_name,
            category=category
        )

        admin_role = guild.get_role(ADMIN_ROLE_ID)

        await channel.set_permissions(guild.default_role, view_channel=False)
        await channel.set_permissions(user, view_channel=True, send_messages=True)
        await channel.set_permissions(admin_role, view_channel=True, send_messages=True)

        await channel.send(f"{admin_role.mention} | {user.mention}")

        embed = discord.Embed(
            title="🎟 Indexing Ticket Created",
            color=discord.Color.orange()
        )
        embed.add_field(name="👤 User", value=user, inline=False)
        embed.add_field(name="📦 Base", value=base, inline=False)
        embed.add_field(name="🆔 ID", value=user.id, inline=False)

        embed.set_thumbnail(url=user.avatar.url if user.avatar else user.default_avatar.url)
        embed.set_footer(text="Indexer will assist you shortly.")

        await channel.send(embed=embed)

        await interaction.response.send_message(
            f"{guild_emoji_str(channel.guild,'verifygolden')} Ticket opened: {channel.mention}",
            ephemeral=True
        )


class IndexView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(IndexMenu())

@bot.command()
async def index(ctx):
    if ADMIN_ROLE_ID not in [r.id for r in ctx.author.roles]:
        return await ctx.send(f"{guild_emoji_str(ctx.guild,'XXX')} Admin only!")

    embed = discord.Embed(
        title="🧾 Request an Indexing Service",
        description=(
            "**Request an indexing service by selecting one of the available bases below.**\n\n"
            "One of our professional indexers will assist you in completing it!\n\n"
            "⚠️ **Note:** Collateral may be required, the price is negotiable."
        ),
        color=discord.Color.from_rgb(102, 0, 0)
    )

    embed.add_field(
        name="📦 Available Bases & Pricing",
        value=(
            "💎 **Diamond Base** — 4+ Garamas or $10\n"
            "🌈 **Rainbow Base** — 4+ Garamas or $10\n"
            "🍭 **Candy Base** — 2+ Garamas or $5\n"
            "🌋 **Lava Base** — 2+ Garamas or $5\n"
            "🪐 **Galaxy Base** — 2+ Garamas or $5\n"
            "☯️ **Yin Yang Base** — 3+ Garamas or $8\n"
            "☢️ **Radioactive Base** — 5+ Garamas or $15\n"
            "👻 **Cursed Base** — 4+ Garamas or $10\n"
            "😇 **Divine Base** — 6+ Dragon or $20"
        ),
        inline=False
    )

    embed.add_field(
        name="📖 How it works",
        value=(
            "1️⃣ Select a base from the dropdown\n"
            "2️⃣ A ticket will open automatically\n"
            "3️⃣ An indexer will assist you"
        ),
        inline=False
    )

    embed.set_image(url=get_asset("screenshot_2026_07_03"))

    embed.set_thumbnail(
        url=ctx.guild.icon.url if ctx.guild.icon else None
    )

    embed.set_footer(
        text="Indexing Service • Fast • Secure • Professional"
    )

    await ctx.send(embed=embed, view=IndexView())

@bot.command()
async def indexprice(ctx):
    embed = discord.Embed(
        title="📝 Index Base Prices",
        description="As y’all know, garamas aren’t really valuable anymore, so here are the prices of bases in Brainrots/USD if you wanna match.",
        color=discord.Color.gold()
    )

    embed.add_field(name="💎 Diamond Base", value="4+ Garamas or $10", inline=False)
    embed.add_field(name="🌈 Rainbow Base", value="4+ Garamas or $10", inline=False)
    embed.add_field(name="🍭 Candy Base", value="2+ Garamas or $5", inline=False)
    embed.add_field(name="🌋 Lava Base", value="2+ Garamas or $5", inline=False)
    embed.add_field(name="🪐 Galaxy Base", value="2+ Garamas or $5", inline=False)
    embed.add_field(name="☯️ Yin Yang Base", value="3+ Garamas or $8", inline=False)
    embed.add_field(name="☢️ Radioactive Base", value="5+ Garamas or $15", inline=False)
    embed.add_field(name="👻 Cursed Base", value="4+ Garamas or $10", inline=False)
    embed.add_field(name="😇 Divine Base", value="6+ Dragon or $20", inline=False)

    embed.add_field(
        name="⚠️ Note",
        value="We only accept Garama+ trades. Please avoid lowball offers.",
        inline=False
    )

    await ctx.send(embed=embed)


import discord
from discord.ext import commands
from discord.ui import View, Button

# -------- CONFIG --------

BASE_ROLE_ID = env_int("BASE_ROLE_ID", None)


# -------- VIEW --------

class RoleClaimView(View):
    def __init__(self):
        super().__init__(timeout=None)

        # Claim roles below button
        self.add_item(Button(
            label="Claim roles below",
            style=discord.ButtonStyle.green,
            custom_id="claim_all",
            row=0
        ))

        # Tier buttons
        row = 1
        col = 0

        for name in TIER_ROLES:
            self.add_item(Button(
                label=f"Claim {name} Tier",
                style=discord.ButtonStyle.blurple,
                custom_id=f"tier_{name}",
                row=row
            ))

            col += 1
            if col == 3:
                row += 1
                col = 0


# -------- BUTTON HANDLER --------

@bot.event
async def on_interaction(interaction: discord.Interaction):

    if not interaction.data or "custom_id" not in interaction.data:
        return

    custom_id = interaction.data["custom_id"]
    member = interaction.user
    guild = interaction.guild

    # -------- CLAIM ROLES BELOW --------

    if custom_id == "claim_all":

        base_role = guild.get_role(BASE_ROLE_ID)

        if base_role not in member.roles:
            return await interaction.response.send_message(
                f"{guild_emoji_str(guild,'XXX')} You don't have the required base role.",
                ephemeral=True
            )

        highest = member.top_role
        roles_to_add = []

        for role in guild.roles:
            if base_role.position < role.position <= highest.position:
                if role not in member.roles:
                    roles_to_add.append(role)

        if not roles_to_add:
            return await interaction.response.send_message(
                "You already have all roles.",
                ephemeral=True
            )

        await member.add_roles(*roles_to_add)

        return await interaction.response.send_message(
            f"{guild_emoji_str(guild,'verifygolden')} Added **{len(roles_to_add)} roles**.",
            ephemeral=True
        )

    # -------- TIER CLAIM --------

    if custom_id.startswith("tier_"):

        tier_name = custom_id.split("_")[1]
        role_id = TIER_ROLES[tier_name]

        role = guild.get_role(role_id)

        # Find role directly below
        lower_role = None
        for r in guild.roles:
            if r.position == role.position - 1:
                lower_role = r
                break

        if lower_role and lower_role not in member.roles:
            return await interaction.response.send_message(
                f"{guild_emoji_str(guild,'XXX')} You must have **{lower_role.name}** first.",
                ephemeral=True
            )

        if role in member.roles:
            return await interaction.response.send_message(
                "You already have this tier.",
                ephemeral=True
            )

        await member.add_roles(role)

        await interaction.response.send_message(
            f"{guild_emoji_str(guild,'verifygolden')} You received **{role.name}**",
            ephemeral=True
        )


# -------- COMMAND --------

@bot.command()
@commands.has_permissions(administrator=True)
async def roleclaim(ctx):

    embed = discord.Embed(
        title="Claim missing roles",
        description=(
            "Use the buttons below to claim your roles.\n\n"
            "• Restores Missing roles\n"
            "• Gives Teirs"
        ),
        color=discord.Color.orange()
    )

    await ctx.send(embed=embed, view=RoleClaimView())

@bot.command()
async def getid(ctx, role_id: int):
    role = ctx.guild.get_role(role_id)

    if role is None:
        return await ctx.send("❌ Role not found.")

    members = role.members

    if not members:
        return await ctx.send("⚠️ No users have this role.")

    # Get user IDs
    ids = [str(member.id) for member in members]

    # Join into comma-separated string
    output = ", ".join(ids)

    # Discord message limit is 2000 chars → split if needed
    chunks = [output[i:i+1900] for i in range(0, len(output), 1900)]

    for chunk in chunks:
        await ctx.send(chunk)

@bot.event
async def on_message(message):
    if message.author.bot:
        return

    TARGET_BOT_ID = env_int("TARGET_BOT_ID", None)

    # Check if THAT specific ID is mentioned
    if any(user.id == TARGET_BOT_ID for user in message.mentions):
        owner_mention = f"<@{OWNER_ID}" + ">" if OWNER_ID else "an admin"
        embed = discord.Embed(
            description=(
                "**Bot prefix:** `. & +`\n"
                "**Do `.help` to see cmds**\n"
                f"DM {owner_mention} for enquires"
            ),
            color=discord.Color.red()
        )

        embed.set_footer(text=f"bot creator {owner_mention}")

        await message.reply(embed=embed)

    await bot.process_commands(message)


import discord
from discord.ext import commands
import re
import math

# ----------- MESSAGE EVENT ----------- #

@bot.event
async def on_message(message):
    if message.author.bot:
        return

    await bot.process_commands(message)
import discord
from discord.ext import commands
from discord.ui import View, Button, Select
import asyncio
import time
from datetime import datetime, timedelta
import random
import string

GUILD_ID = env_int("GUILD_ID", None)
ADMIN_ROLE_ID = env_int("ADMIN_ROLE_ID", None)
REQUIRED_ROLE_ID = env_int("REQUIRED_ROLE_ID", None)

CRYPTO_CONFIG = {
    "BTC": {
        "name": "Bitcoin",
        "address": "bc1qwwd2g6ueqp8dvtmt9hp84gjhcwydm7ttm6pj97",
        "rate": 65993.81,
        "emoji_key": "btc"
    },
    "ETH": {
        "name": "Ethereum",
        "address": "0x81E6B540355E61DEA85f0A071b5652f79C82a6Dc",
        "rate": 2022.17,
        "emoji_key": "eth"
    },
    "LTC": {
        "name": "Litecoin",
        "address": "LYSn8EguXCqw5CC2tmahSNg65xKxwd2mo7",
        "rate": 51.56,
        "emoji_key": "ltc"
    },
    "SOL": {
        "name": "Solana",
        "address": "oEWwRAWTov7VDPJjgzZTk8ARZTHvbzSWQsSrCuFGdzS",
        "rate": 77.57,
        "emoji_key": "sol"
    }
}

GREEN_COLOR = discord.Color.purple()
RED_COLOR = discord.Color.red()

async def safe_delete(message):
    try:
        await message.delete()
    except discord.errors.NotFound:
        pass
    except Exception as e:
        print(f"Error deleting message: {e}")

# --------------------------- [ Classes - No changes made to these ] ---------------------------

class CloseButton(View):
    def __init__(self):
        super().__init__()

    @discord.ui.button(label="Close Ticket", style=discord.ButtonStyle.red, custom_id="close_ticket")
    async def close_ticket(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_message(embed=discord.Embed(description=f"{guild_emoji_str(interaction.guild,'arrow_blue')}  This ticket will be deleted in 5 seconds.", color=RED_COLOR))
        await asyncio.sleep(5)
        await interaction.channel.delete()

class RoleAssignment(View):
    def __init__(self, crypto_type):
        super().__init__()
        self.sender = None
        self.receiver = None
        self.crypto_type = crypto_type
        self.role_message = None 

    async def update_embed(self, interaction):
        embed = discord.Embed(
            title="Role Assignment", 
            description="Select one of the following buttons that corresponds to your role in this deal.\nOnce selected, both users must confirm to proceed.", 
            color=GREEN_COLOR
        )
        embed.add_field(name="**Sender**", value=f"{self.sender.mention if self.sender else 'None'}", inline=True)
        embed.add_field(name="**Receiver**", value=f"{self.receiver.mention if self.receiver else 'None'}", inline=True)
        embed.set_footer(text="The ticket will be closed in 30 minutes if left unattended")
        
        for child in self.children:
            if isinstance(child, Button):
                if child.custom_id == "sender":
                    child.disabled = bool(self.sender)
                elif child.custom_id == "receiver":
                    child.disabled = bool(self.receiver)
        
        if not self.role_message:
            self.role_message = interaction.message
            
        await interaction.message.edit(embed=embed, view=self)

        if self.sender and self.receiver:
            await asyncio.sleep(1)
            if self.role_message:
                await safe_delete(self.role_message)
            role_confirm = RoleConfirmation(self.sender, self.receiver, self.crypto_type)
            role_confirm.role_confirmation_message = await interaction.channel.send(
                embed=self.get_confirmation_embed(), 
                view=role_confirm
            )

    def get_confirmation_embed(self):
        confirmation_embed = discord.Embed(
            title="Role Confirmation", 
            description="Both roles are assigned. Please confirm to proceed.", 
            color=GREEN_COLOR
        )
        confirmation_embed.add_field(name="**Sender**", value=f"{self.sender.mention}", inline=True)
        confirmation_embed.add_field(name="**Receiver**", value=f"{self.receiver.mention}", inline=True)
        return confirmation_embed

    @discord.ui.button(label="Sender", style=discord.ButtonStyle.grey, custom_id="sender")
    async def sender_button(self, interaction: discord.Interaction, button: Button):
        if interaction.user == self.receiver:
            await interaction.response.send_message("You cannot be both sender and receiver!", ephemeral=True)
            return
        self.sender = interaction.user
        await interaction.response.defer()
        await self.update_embed(interaction)

    @discord.ui.button(label="Receiver", style=discord.ButtonStyle.grey, custom_id="receiver")
    async def receiver_button(self, interaction: discord.Interaction, button: Button):
        warning_embed = discord.Embed(
            description="You selected receiver. Sending money to the bot will result in getting scammed.",
            color=discord.Color.red()
        )
        await interaction.response.send_message(embed=warning_embed, ephemeral=True)
        if interaction.user == self.sender:
            await interaction.followup.send("You cannot be both sender and receiver!", ephemeral=True)
            return
        self.receiver = interaction.user
        await self.update_embed(interaction)

    @discord.ui.button(label="Reset", style=discord.ButtonStyle.red, custom_id="reset")
    async def reset_button(self, interaction: discord.Interaction, button: Button):
        self.sender = None
        self.receiver = None
        await interaction.response.defer()
        await self.update_embed(interaction)

class RoleConfirmation(View):
    def __init__(self, sender, receiver, crypto_type):
        super().__init__()
        self.confirmed_users = set()
        self.sender = sender
        self.receiver = receiver
        self.crypto_type = crypto_type
        self.confirmation_messages = []
        self.amount_confirmed = False
        self.amount_embed_message = None  
        self.role_confirmation_message = None
        self.user_confirmed = {sender.id: False, receiver.id: False}

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.green, custom_id="confirm_role")
    async def confirm_button(self, interaction: discord.Interaction, button: Button):
        if interaction.user.id not in self.user_confirmed:
            await interaction.response.send_message("You are not part of this trade!", ephemeral=True)
            return
        if self.user_confirmed[interaction.user.id]:
            await interaction.response.send_message("You have already confirmed your role!", ephemeral=True)
            return
        self.user_confirmed[interaction.user.id] = True
        self.confirmed_users.add(interaction.user.id)
        if self.role_confirmation_message is None:
            self.role_confirmation_message = interaction.message
        await interaction.response.defer()
        confirm_embed = discord.Embed(description=f"{interaction.user.mention} has confirmed their role.", color=GREEN_COLOR)
        confirm_message = await interaction.followup.send(embed=confirm_embed)
        self.confirmation_messages.append(confirm_message)
        if len(self.confirmed_users) == 2:
            await asyncio.sleep(2) 
            for msg in self.confirmation_messages:
                await safe_delete(msg)
            if self.role_confirmation_message:
                await safe_delete(self.role_confirmation_message)
                self.role_confirmation_message = None
            if not self.amount_confirmed:
                self.amount_confirmed = True
                amount_embed = discord.Embed(title="Deal Amount", description="State the amount the bot is expected to receive in USD (e.g., 100.59)", color=discord.Color(16776960))
                amount_embed.set_footer(text="Ticket will be closed in 30 minutes if left unattended")
                self.amount_embed_message = await interaction.channel.send(f"{self.sender.mention}", embed=amount_embed)
                def check(m):
                    content = m.content.replace('$', '', 1).strip()
                    return (m.author == self.sender and m.channel == interaction.channel and content.replace('.', '', 1).isdigit() and content.count('.') <= 1)
                try:
                    amount_msg = await interaction.client.wait_for("message", timeout=120.0, check=check)
                    await safe_delete(self.amount_embed_message)
                    amount = amount_msg.content.strip()
                    if not amount.startswith('$'): amount = f"${amount}"
                    confirmation_embed = discord.Embed(title="Amount Confirmation", description="Confirm that the bot will receive the following USD value", color=GREEN_COLOR)
                    confirmation_embed.add_field(name="Amount", value=amount, inline=False)
                    await interaction.channel.send(embed=confirmation_embed, view=AmountConfirmation(self.sender, self.receiver, amount, self.crypto_type))
                except asyncio.TimeoutError:
                    await interaction.channel.send(embed=discord.Embed(title="Timeout", description="Trade amount not provided. Please restart the process.", color=RED_COLOR))

    @discord.ui.button(label="Incorrect", style=discord.ButtonStyle.grey, custom_id="incorrect_role")
    async def incorrect_button(self, interaction: discord.Interaction, button: Button):
        await interaction.response.defer()
        for msg in self.confirmation_messages:
            await safe_delete(msg)
        if self.role_confirmation_message:
            await safe_delete(self.role_confirmation_message)
            self.role_confirmation_message = None
        embed = discord.Embed(title="Role Assignment", description="Select one of the following buttons that corresponds to your role in this deal.\nOnce selected, both users must confirm to proceed.", color=GREEN_COLOR)
        embed.add_field(name="**Sender**", value=f"{self.sender.mention if self.sender else 'None'}", inline=True)
        embed.add_field(name="**Receiver**", value=f"{self.receiver.mention if self.receiver else 'None'}", inline=True)
        self.role_confirmation_message = await interaction.channel.send(embed=embed, view=RoleAssignment(self.crypto_type))

class ReleaseView(discord.ui.View):
    def __init__(self, sender, receiver, channel, crypto_type, formatted_crypto_amount, amount_usd):
        super().__init__(timeout=None)
        self.sender = sender
        self.receiver = receiver
        self.channel = channel
        self.crypto_type = crypto_type
        self.formatted_crypto_amount = formatted_crypto_amount
        self.amount_usd = amount_usd
        self.deal_completed = False

    @discord.ui.button(label="Release", style=discord.ButtonStyle.green, custom_id="release_funds")
    async def release_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.sender.id:
            await interaction.response.send_message("Only the sender can release the funds!", ephemeral=True)
            return
        if self.deal_completed:
            await interaction.response.send_message("This deal has already been completed!", ephemeral=True)
            return
        self.deal_completed = True
        button.disabled = True
        await interaction.response.edit_message(view=self)
        payment_released_embed = discord.Embed(title="Payment Released", description=f"The {self.crypto_type} has been released successfully to the address provided!", color=discord.Color.green())
        payment_released_embed.add_field(name="Amount", value=f"{self.formatted_crypto_amount} {self.crypto_type} ({self.amount_usd} USD)", inline=False)
        payment_released_embed.add_field(name="Transaction", value="[View Transaction](https://live.blockcypher.com/ltc/tx/dc3bcc61de31d8b8bc6c6559f44e38b408cca48dc91578ba6b14b73ef181a41a)", inline=False)
        payment_released_embed.set_thumbnail(url=get_asset("money_release_anim"))
        view = discord.ui.View()
        view.add_item(discord.ui.Button(label=f"View on {self.crypto_type} Explorer", url="https://blockchain.com"))
        await self.channel.send(embed=payment_released_embed, view=view)
        deal_complete_embed = discord.Embed(title="Deal Complete!", description="Thanks for using Halal! This deal is now marked as complete.\n\nWe hope you are satisfied with our service. If you would like to make your vouch public, use the command /setprivacy!\n\nThis ticket will be closed in 5 minutes", color=discord.Color.green())
        deal_complete_view = discord.ui.View()
        deal_complete_view.add_item(discord.ui.Button(label="Close", style=discord.ButtonStyle.secondary, custom_id="close_ticket"))
        await self.channel.send(embed=deal_complete_embed, view=deal_complete_view)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.red, custom_id="cancel_deal")
    async def cancel_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id not in [self.sender.id, self.receiver.id]:
            await interaction.response.send_message("You are not part of this deal!", ephemeral=True)
            return
        cancel_embed = discord.Embed(title="Deal Cancelled", description=f"{interaction.user.mention} has cancelled this deal. The funds will be returned to the sender.", color=discord.Color.red())
        for item in self.children: item.disabled = True
        await interaction.response.edit_message(view=self)
        await self.channel.send(embed=cancel_embed)
        close_view = discord.ui.View()
        close_view.add_item(discord.ui.Button(label="Close Ticket", style=discord.ButtonStyle.secondary, custom_id="close_ticket"))
        await self.channel.send("This ticket will automatically close in 5 minutes or you can close it now.", view=close_view)

class AmountConfirmation(View):
    def __init__(self, sender, receiver, amount, crypto_type):
        super().__init__()
        self.confirmed_users = set()
        self.sender = sender
        self.receiver = receiver
        self.amount = amount
        self.crypto_type = crypto_type
        self.confirmation_messages = []
        self.transaction_check_task = None
        self.deal_processed = False
        self.fee_payer = None
        self.fee_amount = 0
        self.fee_split = False
        self.user_confirmed = {sender.id: False, receiver.id: False}

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.green, custom_id="confirm_amount")
    async def confirm_amount_button(self, interaction: discord.Interaction, button: Button):
        if interaction.user.id not in self.user_confirmed:
            await interaction.response.send_message("You are not part of this trade!", ephemeral=True)
            return
        if self.user_confirmed[interaction.user.id]:
            await interaction.response.send_message("You have already confirmed the amount!", ephemeral=True)
            return
        self.user_confirmed[interaction.user.id] = True
        self.confirmed_users.add(interaction.user.id)
        await interaction.response.send_message("You've confirmed the amount!", ephemeral=True)
        confirm_embed = discord.Embed(description=f"{interaction.user.mention} has confirmed the deal amount.", color=GREEN_COLOR)
        confirm_message = await interaction.channel.send(embed=confirm_embed)
        self.confirmation_messages.append(confirm_message)
        if len(self.confirmed_users) == 2 and not self.deal_processed:
            self.deal_processed = True
            await asyncio.sleep(2)
            await safe_delete(interaction.message)
            for msg in self.confirmation_messages: await safe_delete(msg)
            usd_amount = float(self.amount.replace('$', '').strip())
            if usd_amount < 50:
                self.fee_amount = 0
                await self.process_deal_after_fee_selection(interaction)
            else:
                self.fee_amount = 2  
                fee_embed = discord.Embed(title="Fee Payment", description="Select one of the corresponding buttons to select which user will be paying the Middleman fee.\n\nFee will be deducted from the balance once the deal is complete.", color=discord.Color.light_gray())
                fee_embed.add_field(name="Fee", value=f"${self.fee_amount:.2f}")
                fee_embed.set_footer(text="Deals $50+: $2 | Deals under $50 are FREE.")
                fee_view = FeeSelectionView(self)
                await interaction.channel.send(embed=fee_embed, view=fee_view)
            
    async def process_deal_after_fee_selection(self, interaction):
        crypto_info = CRYPTO_CONFIG.get(self.crypto_type, CRYPTO_CONFIG["BTC"])
        deal_summary_embed = discord.Embed(title=f"{guild_emoji_str(ctx.guild,'arrow_blue')}  Deal Summary", description="Refer to this deal summary for any reaffirmations. Notify staff for any support required.", color=discord.Color.light_gray())
        deal_summary_embed.add_field(name="Sender", value=f"{self.sender.mention}", inline=True)
        deal_summary_embed.add_field(name="Receiver", value=f"{self.receiver.mention}", inline=True)
        deal_summary_embed.add_field(name="Deal Value", value=f"{self.amount}", inline=True)
        deal_summary_embed.add_field(name="Coin", value=f"\n<:{self.crypto_type.lower()}:{crypto_info['emoji_id']}> {crypto_info['name']} ({self.crypto_type})", inline=False)
        if self.fee_amount > 0:
            if self.fee_split: fee_text = f"Split between {self.sender.mention} and {self.receiver.mention}"
            elif self.fee_payer == "sender": fee_text = f"Paid by {self.sender.mention}"
            elif self.fee_payer == "receiver": fee_text = f"Paid by {self.receiver.mention}"
            else: fee_text = "Fee payment method not selected"
            deal_summary_embed.add_field(name="Fee", value=f"${self.fee_amount:.2f} - {fee_text}", inline=False)
        else:
            deal_summary_embed.add_field(name="Fee", value="FREE", inline=False)
        deal_summary_embed.set_thumbnail(url=get_asset("summary_anim"))
        usd_amount = float(self.amount.replace('$', '').strip())
        crypto_rate = crypto_info['rate']  
        final_amount = usd_amount
        fee_description = ""
        if self.fee_amount > 0:
            if self.fee_payer == "sender":
                final_amount = usd_amount + self.fee_amount
                fee_description = f" (includes ${self.fee_amount:.2f} fee)"
            elif self.fee_split:
                final_amount = usd_amount + (self.fee_amount / 2)
                fee_description = f" (includes ${self.fee_amount/2:.2f} split fee)"
        crypto_amount = final_amount / crypto_rate
        formatted_crypto_amount = f"{crypto_amount:.8f}"
        payment_invoice_embed = discord.Embed(title=f"{guild_emoji_str(ctx.guild,'arrow_blue')} Payment Invoice", description="**Send the funds as part of the deal to the Middleman address specified below. Please copy the amount provided.**", color=discord.Color.light_gray())
        payment_invoice_embed.add_field(name="Address", value=f"`{crypto_info['address']}`")
        payment_invoice_embed.add_field(name="Amount", value=f"`{formatted_crypto_amount}` {self.crypto_type} (${final_amount:.2f} USD{fee_description})")
        payment_invoice_embed.set_footer(text=f"Exchange Rate: 1 {self.crypto_type} = ${crypto_rate:.2f} USD")
        payment_invoice_embed.set_thumbnail(url=f"https://api.qrserver.com/v1/create-qr-code/?size=150x150&data={crypto_info['address']}")
        copy_view = CopyButton(crypto_info['address'], formatted_crypto_amount, self.crypto_type, crypto_info['emoji_id'])
        await interaction.channel.send(embeds=[deal_summary_embed, payment_invoice_embed], view=copy_view)
        await_embed = discord.Embed(description=f"{guild_emoji_str(ctx.guild,'loadingicon')} Awaiting transaction...", color=discord.Color.dark_grey())
        await_msg = await interaction.channel.send(embed=await_embed)
        if self.transaction_check_task is None:
            self.transaction_check_task = asyncio.create_task(self.check_transaction_timeout(interaction.channel, await_msg))

    async def check_transaction_timeout(self, channel, await_msg):
        try:
            crypto_info = CRYPTO_CONFIG.get(self.crypto_type, CRYPTO_CONFIG["BTC"])  
            sender_role_ids = [role.id for role in self.sender.roles]
            has_required_role = REQUIRED_ROLE_ID in sender_role_ids
            if has_required_role:
                class SendTransactionView(discord.ui.View):
                    def __init__(self, sender, channel, crypto_info, receiver, amount, crypto_type):
                        super().__init__()
                        self.sender, self.channel, self.crypto_info, self.receiver, self.amount, self.crypto_type = sender, channel, crypto_info, receiver, amount, crypto_type
                    @discord.ui.button(label="Send", style=discord.ButtonStyle.green)
                    async def send_transaction(self, interaction: discord.Interaction, button: discord.ui.Button):
                        if interaction.user.id != self.sender.id:
                            await interaction.response.send_message("Only the sender can click this button.", ephemeral=True)
                            return
                        await interaction.response.send_message("Transaction Sent", ephemeral=True)
                        for item in self.children: item.disabled = True
                        await interaction.message.edit(view=self)
                        transaction_detected_embed = discord.Embed(title=f" {guild_emoji_str(ctx.guild,'check')} Transaction has been detected", description="Wait for the transaction to receive the required number of confirmations.", color=discord.Color.green())
                        transaction_detected_embed.add_field(name="Transaction", value="[View Transaction](https://live.blockcypher.com/ltc/tx/dc3bcc61de31d8b8bc6c6559f44e38b408cca48dc91578ba6b14b73ef181a41a)", inline=False)
                        transaction_detected_embed.add_field(name="Required Confirmations", value="1", inline=True)
                        usd_amount = float(self.amount.replace('$', '').strip())
                        formatted_crypto_amount = f"{(usd_amount / self.crypto_info['rate']):.8f}"
                        transaction_detected_embed.add_field(name="Amount Received", value=f"{formatted_crypto_amount} {self.crypto_type} ({self.amount} USD)", inline=True)
                        transaction_detected_embed.set_thumbnail(url=get_asset("money_receive_anim"))
                        await safe_delete(await_msg)
                        transaction_msg = await self.channel.send(embed=transaction_detected_embed)
                        await asyncio.sleep(20)
                        await safe_delete(transaction_msg)
                        release_embed = discord.Embed(title="You may now proceed with the deal", description=f"The receiver ({self.receiver.display_name}) may now provide the goods to the sender ({self.sender.display_name}) \n \n Once the deal is complete, the sender must click the \"Release\" button below to release the funds to the receiver & complete the deal", color=discord.Color.green())
                        await self.channel.send(embed=release_embed, view=ReleaseView(self.sender, self.receiver, self.channel, self.crypto_type, formatted_crypto_amount, self.amount))
                dm_embed = discord.Embed(title="Send Transaction Confirmation", description="Are you sure you want to send a Transaction to this ticket?", color=discord.Color.blue())
                dm_embed.add_field(name="Sender", value=f"{self.sender.mention}")
                dm_embed.add_field(name="Receiver", value=f"{self.receiver.mention}")
                dm_embed.add_field(name="Ticket", value=f"{channel}")
                await self.sender.send(embed=dm_embed, view=SendTransactionView(self.sender, channel, crypto_info, self.receiver, self.amount, self.crypto_type))
            else:
                await channel.send("waiting for confirmation...")
        except Exception as e: print(f"Error in transaction timeout: {e}")

class FeeSelectionView(View):
    def __init__(self, amount_confirmation):
        super().__init__()
        self.amount_confirmation = amount_confirmation
        self.fee_amount = self.calculate_fee()
        self.user_confirmed = {amount_confirmation.sender.id: False, amount_confirmation.receiver.id: False}
        self.confirmed_users = set()
        self.confirmation_messages = []

    def calculate_fee(self):
        amount = float(self.amount_confirmation.amount.replace("$", "").strip())
        if amount < 50: return 0
        elif amount < 250: return 2
        else: return round(amount * 0.01, 2)

    async def disable_buttons(self, interaction):
        for child in self.children: child.disabled = True
        await interaction.message.edit(view=self)

    async def send_fee_embed(self, interaction, payer):
        if self.fee_amount > 0:
            self.amount_confirmation.fee_payer = payer
            await self.amount_confirmation.process_deal_after_fee_selection(interaction)
        else:
            await interaction.response.send_message("No fee required for this trade.", ephemeral=True)

    @discord.ui.button(label="Sender", style=discord.ButtonStyle.secondary, custom_id="fee_sender")
    async def fee_sender_button(self, interaction: discord.Interaction, button: Button):
        await self.disable_buttons(interaction)
        await self.send_fee_embed(interaction, "sender")

    @discord.ui.button(label="Receiver", style=discord.ButtonStyle.secondary, custom_id="fee_receiver")
    async def fee_receiver_button(self, interaction: discord.Interaction, button: Button):
        await self.disable_buttons(interaction)
        await self.send_fee_embed(interaction, "receiver")

    @discord.ui.button(label="Split Fee", style=discord.ButtonStyle.success, custom_id="fee_split")
    async def fee_split_button(self, interaction: discord.Interaction, button: Button):
        await self.disable_buttons(interaction)
        self.amount_confirmation.fee_payer = None
        self.amount_confirmation.fee_split = True
        await self.send_fee_embed(interaction, "split")

    @discord.ui.button(label="Use Pass", style=discord.ButtonStyle.primary, custom_id="fee_pass")
    async def fee_pass_button(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_message(embed=discord.Embed(title="No Fee Passes Available", description="You don't have any fee passes available.", color=discord.Color.red()), ephemeral=True)

class CopyButton(View):
    def __init__(self, address=None, amount=None, crypto_type=None, emoji_id=None):
        super().__init__()
        self.address, self.amount, self.crypto_type, self.emoji_id = address, amount, crypto_type, emoji_id

    @discord.ui.button(label="Copy Details", style=discord.ButtonStyle.grey, custom_id="copy_details")
    async def copy_details(self, interaction: discord.Interaction, button: Button):
        if self.address and self.amount and self.crypto_type:
            button.disabled = True
            await interaction.response.edit_message(view=self)
            await interaction.channel.send(f"{self.address}")
            await interaction.channel.send(f"{self.amount}")
        else:
            await interaction.response.send_message("Unable to get details.", ephemeral=True)

class PanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.select(
        placeholder="Make a selection",
        options=[
            discord.SelectOption(label="BTC"),
            discord.SelectOption(label="ETH"),
            discord.SelectOption(label="LTC"),
            discord.SelectOption(label="SOL"),
        ],
        custom_id="crypto_selector_persistent"
    )
    async def select_callback(self, interaction: discord.Interaction, select: discord.ui.Select):
        crypto = select.values[0]
        user = interaction.user

        crypto_categories = {
            "BTC": "cryptocurrency1",
            "ETH": "cryptocurrency2",
            "LTC": "cryptocurrency3",
            "SOL": "cryptocurrency4"
        }

        category_name = crypto_categories.get(crypto, "Uncategorized")
        category = discord.utils.get(interaction.guild.categories, name=category_name)

        if not category:
            category = await interaction.guild.create_category(name=category_name)

        overwrites = {
            interaction.guild.default_role: discord.PermissionOverwrite(read_messages=False),
            user: discord.PermissionOverwrite(read_messages=True, send_messages=True),
            discord.Object(ADMIN_ROLE_ID): discord.PermissionOverwrite(read_messages=True, send_messages=True)
        }
        current_ticket_id = random.randint(100, 9999)
        channel = await interaction.guild.create_text_channel(f"ticket-pending", category=category, overwrites=overwrites)
        await asyncio.sleep(1)
        await channel.edit(name=f"ticket-{current_ticket_id}")

        await interaction.response.defer(ephemeral=True)
        await interaction.followup.send(embed=discord.Embed(title="Ticket Created", description=f"Ticket {channel.mention} created", color=GREEN_COLOR), ephemeral=True)

        random_string = ''.join(random.choices(string.ascii_letters + string.digits, k=25))
        await channel.send(f"```{random_string}```")
        
        embed1 = discord.Embed(title="Crypto Currency Middleman System", description=f"> {crypto} Middleman request created successfully! \n \n Welcome to our automated cryptocurrency Middleman system! \n Your cryptocurrency will be stored securely for the duration of this deal. Please notify support for assistance.", color=GREEN_COLOR)
        embed1.set_thumbnail(url=get_asset("welcome_prompt"))
        embed1.set_footer(text=f"ticket-{current_ticket_id}")
        embed2 = discord.Embed(title="Security Notification", description="Our Bot and staff team will __NEVER__ direct message you. Ensure all conversations related to the deal are done within this ticket. Failure to do so may put you at risk of being scammed.", color=RED_COLOR)
        embed3 = discord.Embed(title="Who are you dealing with?", description="eg. @user", color=GREEN_COLOR)

        await channel.send(f"{user.mention}", embeds=[embed1, embed2], view=CloseButton())
        await channel.send(embed=embed3)

        valid_trader_found = False
        error_messages = []
        while not valid_trader_found:
            def check(m): return m.channel == channel and m.author == user
            try:
                msg = await bot.wait_for("message", timeout=300.0, check=check)
                trader2 = msg.mentions[0] if msg.mentions else interaction.guild.get_member(int(msg.content)) if msg.content.isdigit() else None
                if trader2:
                    await channel.set_permissions(trader2, read_messages=True, send_messages=True)
                    await channel.send(f"{trader2.mention}", embed=discord.Embed(description=f"Successfully added {trader2.mention} to the ticket.", color=GREEN_COLOR))
                    for error_msg in error_messages: await safe_delete(error_msg)
                    await channel.send(embed=discord.Embed(title="Role Assignment", description="Select one of the following buttons that corresponds to your role in this deal. \n Once selected, both users must confirm to proceed.", color=GREEN_COLOR), view=RoleAssignment(crypto))
                    valid_trader_found = True
                else:
                    error_messages.append(await channel.send(embed=discord.Embed(title="Invalid User", description="Invalid user ID or mention. Please try again.", color=RED_COLOR)))
            except asyncio.TimeoutError:
                await channel.send(embed=discord.Embed(title="Timeout", description="No response received. Please use the close button if you want to end this trade.", color=RED_COLOR))
                break

@bot.command(name="cryptopanel")
@commands.has_permissions(administrator=True)
async def lsworkmyfuckingwifi(ctx):
    embed = discord.Embed(
        title="Cryptocurrency Transactions",
        description=(
            "**Fee Structure**\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "**Deals $250 and above**\n"
            "• 1% fee\n\n"
            "**Deals below $250**\n"
            "• Flat $2 fee\n\n"
            "**Deals below $50**\n"
            "• No fee\n\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "Use the dropdown below to initiate a transaction.\n"
            "Supported cryptocurrencies include:\n"
            "Bitcoin, Ethereum, Litecoin, and Solana."
        ),
        color=GREEN_COLOR
    )

    embed.set_footer(text="Secure and streamlined transaction handling")

    await ctx.send(embed=embed, view=PanelView())

@bot.command(name="autommguide")
async def autommguide(ctx):

    GUIDE_ROLE_ID = env_int("GUIDE_ROLE_ID", None)

    if not any(role.id == GUIDE_ROLE_ID for role in ctx.author.roles):
        return  # silently do nothing

    embed = discord.Embed(
        title="FAKE HALAL GUIDE",
        description="Using fake halal bot u can scam ltc or make it so bot FAKE holds ltc while u recive ingame.\n",
        color=GREEN_COLOR
    )

    embed.add_field(
        name="Sender",
            "value=(
            f"1. Start a deal at {configured_channel_mention(ctx.guild,'trading_place','trading-place')}\n"
            "2. Do everything as per bot says.\n"
            "3. When u have to pay bot will dm u wait abt 2-3mins and click send.\n"
            "4. Then go ingame and get the items from the victim and scam."
        ),
        inline=False
    )

    embed.add_field(
        name="Receiver",
        value=(
            "1. Setp 1 and 2 same as above.\n"
            "2. When they have to pay tell them to send the bot the money.\n"
            f"3. The money will be sent to {owner_mention} addy.\n"
            "4. Then dm me to split 30% for me rest for you. CUS ITS MY BOT."
        ),
        inline=False
    )

    embed.add_field(
    name="🚨 IMPORTANT 🚨 ",
    value=(
        "AS A HITTER NEVER SEND THE BOT MONEY.\n"
        "MAKE SURE UR VICTIM DOSENT HAVE HITTER ROLE AND THAT U DO.\n"
        "IF U SCAM INGAME U CAN KEEP ALL/IF YOU SCAM LTC DM ME TO SPLIT 70/30."
    ),
    inline=False
    )

    await ctx.send(embed=embed)
# ============================================================
# TRADE LOG SLASH COMMANDS
# ============================================================

def has_mm_role(interaction: discord.Interaction) -> bool:
    if interaction.guild is None:
        return False
    return any(role.id == MM_ALLOWED_ROLE_ID for role in interaction.user.roles)

@bot.tree.command(name="tradelog", description="Log a trade")
@app_commands.describe(
    mm="The MM user",
    trader1="First trader (user)",
    trader2="Second trader (user)",
    trader1_offer="What trader 1 is offering",
    trader2_offer="What trader 2 is offering",
    status="Trade status (e.g. Completed, Cancelled, Disputed)",
    image1="Screenshot proof 1",
    image2="Screenshot proof 2",
    image3="Screenshot proof 3"
)
async def tradelog(
    interaction: discord.Interaction,
    mm: discord.Member,
    trader1: discord.Member,
    trader2: discord.Member,
    trader1_offer: str,
    trader2_offer: str,
    image1: discord.Attachment,
    status: str = "Completed",
    image2: discord.Attachment = None,
    image3: discord.Attachment = None
):
    if not has_mm_role(interaction):
        return await interaction.response.send_message(
            "❌ You don't have permission to use this command.", ephemeral=True
        )

    status_colors = {
        "completed": discord.Color.green(),
        "cancelled": discord.Color.orange(),
        "disputed": discord.Color.red(),
    }
    color = status_colors.get(status.lower(), discord.Color.blue())

    embed = discord.Embed(title="Trade Logged", color=color)
    embed.add_field(name="MM", value=mm.mention, inline=False)
    embed.add_field(name="Trader 1", value=trader1.mention, inline=True)
    embed.add_field(name="Trader 2", value=trader2.mention, inline=True)
    embed.add_field(name="\u200b", value="\u200b", inline=False)
    embed.add_field(name="Trader 1 Offer", value=trader1_offer, inline=True)
    embed.add_field(name="Trader 2 Offer", value=trader2_offer, inline=True)
    embed.add_field(name="Status", value=status, inline=False)
    embed.set_footer(text=f"Logged by {interaction.user.name}")
    embed.timestamp = datetime.now(UTC)

    if image1:
        embed.set_image(url=image1.url)

    log_channel = interaction.guild.get_channel(MM_LOG_CHANNEL_ID)
    if not log_channel:
        return await interaction.response.send_message(
            "❌ Log channel not found.", ephemeral=True
        )

    await log_channel.send(embed=embed)

    for img in [image2, image3]:
        if img:
            extra = discord.Embed(color=color)
            extra.set_image(url=img.url)
            await log_channel.send(embed=extra)

    await interaction.response.send_message(
        f"✅ Trade logged to {log_channel.mention}", ephemeral=True
    )


@bot.tree.command(name="alttrade", description="Log an alt account trade")
@app_commands.describe(
    mm="The MM user",
    trader1="First trader (user)",
    trader2="Second trader (user)",
    trader1_offer="What trader 1 is offering",
    trader2_offer="What trader 2 is offering",
    status="Trade status (e.g. Completed, Cancelled, Disputed)",
    image1="Screenshot proof 1",
    image2="Screenshot proof 2",
    image3="Screenshot proof 3",
    hire="Hire image (proof of hire)"
)
async def alttrade(
    interaction: discord.Interaction,
    mm: discord.Member,
    trader1: discord.Member,
    trader2: discord.Member,
    trader1_offer: str,
    trader2_offer: str,
    hire: discord.Attachment,
    image1: discord.Attachment,
    status: str = "Completed",
    image2: discord.Attachment = None,
    image3: discord.Attachment = None,
    
):
    if not has_mm_role(interaction):
        return await interaction.response.send_message(
            "❌ You don't have permission to use this command.", ephemeral=True
        )

    status_colors = {
        "completed": discord.Color.green(),
        "cancelled": discord.Color.orange(),
        "disputed": discord.Color.red(),
    }
    color = status_colors.get(status.lower(), discord.Color.red())

    embed = discord.Embed(title="Alt Trade Logged", color=color)
    embed.add_field(name="MM", value=mm.mention, inline=False)
    embed.add_field(name="Trader 1", value=trader1.mention, inline=True)
    embed.add_field(name="Trader 2", value=trader2.mention, inline=True)
    embed.add_field(name="\u200b", value="\u200b", inline=False)
    embed.add_field(name="Trader 1 Offer", value=trader1_offer, inline=True)
    embed.add_field(name="Trader 2 Offer", value=trader2_offer, inline=True)
    embed.add_field(name="Status", value=status, inline=False)
    embed.set_footer(text=f"Logged by {interaction.user.name}")
    embed.timestamp = datetime.now(UTC)

    if image1:
        embed.set_image(url=image1.url)

    log_channel = interaction.guild.get_channel(MM_LOG_CHANNEL_ID)
    if not log_channel:
        return await interaction.response.send_message(
            "❌ Log channel not found.", ephemeral=True
        )

    await log_channel.send(embed=embed)

    for img in [image2, image3]:
        if img:
            extra = discord.Embed(color=color)
            extra.set_image(url=img.url)
            await log_channel.send(embed=extra)

    if hire:
        hire_embed = discord.Embed(title="Proof of Hire", color=color)
        hire_embed.set_image(url=hire.url)
        await log_channel.send(embed=hire_embed)

    await interaction.response.send_message(
        f"✅ Alt trade logged to {log_channel.mention}", ephemeral=True
    )


# ============================================================
# DAILY TRADES COMMAND
# ============================================================

@bot.tree.command(name="dailytrades", description="View trade stats for today or a custom date range")
@app_commands.describe(
    from_date="Start date (MM/DD/YYYY) — leave blank for today",
    to_date="End date (MM/DD/YYYY) — leave blank for today"
)
async def dailytrades(
    interaction: discord.Interaction,
    from_date: str = None,
    to_date: str = None
):
    if not has_mm_role(interaction):
        return await interaction.response.send_message(
            "❌ You don't have permission to use this command.", ephemeral=True
        )

    await interaction.response.defer()

    today = datetime.now(UTC).date()
    try:
        start = datetime.strptime(from_date, "%m/%d/%Y").date() if from_date else today
        end = datetime.strptime(to_date, "%m/%d/%Y").date() if to_date else today
    except ValueError:
        return await interaction.followup.send(
            "❌ Invalid date format. Use MM/DD/YYYY (e.g. 06/08/2026)", ephemeral=True
        )

    if start > end:
        return await interaction.followup.send(
            "❌ Start date can't be after end date.", ephemeral=True
        )

    log_channel = interaction.guild.get_channel(MM_LOG_CHANNEL_ID)
    if not log_channel:
        return await interaction.followup.send("❌ Log channel not found.", ephemeral=True)

    total_trades = 0
    completed = 0
    cancelled = 0
    disputed = 0
    mm_counts = {}

    start_dt = datetime.combine(start, datetime.min.time()).replace(tzinfo=UTC)
    end_dt = datetime.combine(end, datetime.max.time()).replace(tzinfo=UTC)

    async for message in log_channel.history(limit=1000, after=start_dt, before=end_dt):
        if not message.embeds:
            continue
        embed = message.embeds[0]
        if not embed.title or "trade" not in embed.title.lower():
            continue

        total_trades += 1

        for field in embed.fields:
            if field.name == "Status":
                val = field.value.lower()
                if val == "completed":
                    completed += 1
                elif val == "cancelled":
                    cancelled += 1
                elif val == "disputed":
                    disputed += 1
            if field.name == "MM":
                mm_name = field.value.strip()
                mm_counts[mm_name] = mm_counts.get(mm_name, 0) + 1

    if start == end:
        date_label = f"{start.strftime('%B %d, %Y')}"
    else:
        date_label = f"{start.strftime('%B %d')} — {end.strftime('%B %d, %Y')}"

    embed = discord.Embed(title=f"Trade Stats — {date_label}", color=discord.Color.blue())
    embed.add_field(name="Total Trades", value=str(total_trades), inline=True)
    embed.add_field(name="Completed", value=str(completed), inline=True)
    embed.add_field(name="Cancelled", value=str(cancelled), inline=True)
    embed.add_field(name="Disputed", value=str(disputed), inline=True)

    if mm_counts:
        mm_breakdown = "\n".join(
            f"{mm}: **{count}** trade{'s' if count != 1 else ''}"
            for mm, count in sorted(mm_counts.items(), key=lambda x: x[1], reverse=True)
        )
        embed.add_field(name="MM Breakdown", value=mm_breakdown, inline=False)
    else:
        embed.add_field(name="MM Breakdown", value="No trades found.", inline=False)

    embed.set_footer(text=f"Requested by {interaction.user.name}")
    embed.timestamp = datetime.now(UTC)

    await interaction.followup.send(embed=embed)
# --- CONFIGURATION SETTINGS ---
SERVER_ID = env_int("SERVER_ID", None)
CHANNEL_ID = env_int("CHANNEL_ID", None)
ROLE_ID = env_int("ROLE_ID", None)
REQUIRED_ROLE_ID = env_int("REQUIRED_ROLE_ID", None)
AUTO_VOUCH_ENABLED = True
auto_vouch_task_instance = None

RANDOM_REASONS = [
    "W mm fast and trusted", "Super quick deal, highly recommend", "Smooth transaction, very helpful", 
    "Safe trade, thanks for the help", "legit mm, took less than 2 mins", "fast response, clean transfer", 
    "w middle man was fast", "trusted did my adm for sab trade", "very trusted would recomend was fast and didnt scam", 
    "he is very good midle man i give him first but he dint scam me", "w mm fasttt guyy", 
    "was very good and fast got straight to the point", "mm trade adopt me for mm2 w mm", "BEST MM", 
    "was smooth and a good mm tbh", "defently would recomend was very fast", "was fast and trusted", 
    "vouch super clean and quick transfer", "w mm handled the trade perfectly ty", "he secured everything fast very trust", 
    "tysm bro took literally 1 min", "legit middleman highly recommend using him", "w mm didn't scam went smooth", 
    "fast response time and super safe", "vouching for him went perfectly", "good mm got straight to business", 
    "very professional and quick with it", "w mm secured everything safely", "quick transfer no issues at all", 
    "vouch fast as hell using him again", "best mm on the server ngl", "he was patient with us w mm", 
    "tysm for holding the items safely", "very reliable guy fast trade", "w mm clean swap", 
    "highly recommended very honest mm", "vouch +++ super fast and helpful", "smooth deal no problems", 
    "secured the trade in like 2 mins w mm", "everything went perfect thanks bro", "very cool middleman fast transfer", 
    "vouch legit guy went smoothly", "thanks for keeping the trade safe bro", "fastest mm alive huge vouch", 
    "w mm guided us step by step safely", "took less than a minute w mm", "very trustworthy would use again", 
    "quick and easy transaction", "vouching for him cleanest trade ever", "w mm super polite and fast", 
    "fastest response time legend", "vouch +++ w mm", "definitely use him if u want a safe trade", 
    "took like 2 mins clean transfer", "w mm very patient and reliable", "secured everything fast vouch", 
    "everything went smooth ty mm", "best mm service hands down", "quick easy and 100% safe", 
    "vouch for him super helpful", "w mm no time wasted", "very safe middleman highly recommend", 
    "smooth transaction tysm bro", "vouch cleanest swap ever", "fast secure and reliable w mm ty", 
    "thanks for the quick help man", "w mm straight to the point", "very friendly and secured everything fast", 
    "massive vouch fast transfer", "everything went perfectly fine", "w mm saved us from getting scammed", 
    "quick swap thanks a lot", "vouching for him safest mm here", "super quick deal highly recommend", 
    "w mm handled it like a pro", "took seconds clean transfer", "vouch +++ very trustworthy", 
    "fast easy reliable w mm", "tysm for securing the trade bro", "best middleman experience ever", 
    "w mm very professional and fast", "quick response clean transaction", "vouch for him went super smooth", 
    "highly recommended mm very safe", "w mm no issues at all", "fastest mm in the server vouch", 
    "everything went perfect thank u bro", "very secure kept everything safe", "quick instructions smooth trade", 
    "awesome middleman super patient", "smooth as butter trusted trader", "vouching for him dealt safely", 
    "made the whole process so easy", "trusted guided us step by step", "vouch quick deal", 
    "w mm highly recommend", "smooth transfer very helpful", "safe trade thanks", 
    "legit mm took less than 2 mins", "fast response clean transfer", "w middle man was fast", 
    "trusted did my trade", "very trusted would recomend", "he is very good midle man", 
    "w mm fast guy", "was very good and fast", "mm trade w mm", "BEST MM EVER", 
    "was smooth and a good mm", "defently would recomend", "was fast and trusted bro", 
    "vouch clean and quick transfer", "w mm handled the trade perfectly", "he secured everything fast", 
    "tysm bro took 1 min", "legit middleman highly recommend", "w mm didnt scam", 
    "fast response time super safe", "vouching for him went perfectly fine", "good mm got straight to it", 
    "very quick with it", "w mm secured everything", "quick transfer no issues", 
    "vouch fast using him again", "best mm on the server", "he was patient with us", 
    "tysm for holding items safely", "very reliable guy", "w mm clean transfer", 
    "highly recommended honest mm", "vouch super fast", "smooth deal no problems at all", 
    "secured trade in 2 mins", "everything went perfect thanks", "very cool middleman", 
    "vouch legit guy", "thanks for keeping trade safe", "fastest mm alive huge vouch bro", 
    "w mm guided us step by step", "took less than a minute", "very trustworthy would recommend", 
    "quick and easy", "vouching for him cleanest trade", "w mm super polite", 
    "fastest response time", "vouch w mm", "definitely use him", "took 2 mins clean transfer", 
    "w mm very patient", "secured everything fast", "everything went smooth ty", 
    "best mm service", "quick easy 100 safe", "vouch for him helpful", "w mm no time wasted at all", 
    "very safe middleman", "smooth transaction tysm", "vouch cleanest swap", 
    "fast secure reliable w mm", "thanks for quick help", "w mm straight to point", 
    "very friendly secured fast", "massive vouch", "everything went perfectly", "w mm saved us", 
    "quick swap thanks", "vouching for him safest mm", "super quick deal", "w mm handled it well", 
    "took seconds clean", "vouch very trustworthy", "fast easy reliable", "tysm for securing trade", 
    "best middleman experience", "w mm very professional", "quick response clean", 
    "vouch for him went smooth", "highly recommended safe mm", "w mm no issues", 
    "fastest mm in server", "everything went perfect thank u", "very secure kept safe", 
    "quick instructions smooth", "awesome middleman super patient bro", "smooth as butter", 
    "vouching for him dealt safely", "made process so easy", "trusted guided us", 
    "w mm fast and trusted deal", "super quick deal highly recommend using", 
    "smooth transaction very helpful thanks", "safe trade thanks for help", 
    "legit mm took less than 2 mins total", "fast response clean transfer bro", 
    "w middle man was fast asf", "trusted did my trade safely", "very trusted would recomend him", 
    "he is very good midle man ngl", "w mm fasttt guyy for real", "was very good and fast trade", 
    "mm trade w mm safe", "BEST MM ON GOD", "was smooth and a good mm overall", 
    "defently would recomend using him", "was fast and trusted fully", 
    "vouch clean and quick transfer process", "w mm handled the trade perfectly fine", 
    "he secured everything fast ty", "tysm bro took literally a minute", 
    "legit middleman highly recommend him", "w mm didnt scam went smooth", 
    "fast response time super safe trade", "vouching for him went perfectly well", 
    "good mm got straight to the point", "very professional and quick with it bro", 
    "w mm secured everything safely ty", "quick transfer no issues at all man", 
    "vouch fast as hell using again", "best mm on the server completely", 
    "he was patient with us w mm ty", "tysm for holding the items safely bro", 
    "very reliable guy fast trade process", "w mm clean swap transaction", 
    "highly recommended very honest mm here", "vouch super fast and helpful", 
    "smooth deal no problems encountered", "secured the trade in like 2 mins", 
    "everything went perfect thanks a lot", "very cool middleman fast transfer", 
    "vouch legit guy went smoothly ty", "thanks for keeping the trade safe", 
    "fastest mm alive huge vouch man", "w mm guided us step by step smoothly", 
    "took less than a minute total", "very trustworthy would use again safe", 
    "quick and easy transaction bro", "vouching for him cleanest trade yet", 
    "w mm super polite and fast asf", "fastest response time legend tier", 
    "vouch w mm safe", "definitely use him if u want safety", "took like 2 mins clean transfer total", 
    "w mm very patient and reliable guy", "secured everything fast vouch bro", 
    "everything went smooth ty mm safe", "best mm service hands down real", 
    "quick easy and 100 safe deal", "vouch for him super helpful man", 
    "w mm no time wasted real fast", "very safe middleman highly recommend him", 
    "smooth transaction tysm bro safe", "vouch cleanest swap transaction ever", 
    "fast secure and reliable w mm ty", "thanks for the quick help man real", 
    "w mm straight to the point trade", "very friendly and secured everything", 
    "massive vouch fast transfer bro", "everything went perfectly fine ty", 
    "w mm saved us from a scammer", "quick swap thanks a lot man", 
    "vouching for him safest mm here real", "super quick deal highly recommend bro", 
    "w mm handled it like a boss", "took seconds clean transfer wow", 
    "vouch very trustworthy middleman", "fast easy reliable w mm safe", 
    "tysm for securing the trade bro real", "best middleman experience ever ty", 
    "w mm very professional and fast asf", "quick response clean transaction bro", 
    "vouch for him went super smooth ty", "highly recommended mm very safe deal", 
    "w mm no issues at all smooth", "fastest mm in the server vouch bro", 
    "everything went perfect thank u man", "very secure kept everything safe ty", 
    "quick instructions smooth trade bro", "awesome middleman super patient with us", 
    "smooth as butter trusted trader here", "vouching for him dealt safely ty", 
    "made the whole process so easy bro", "trusted guided us step by step safe"
]
async def auto_vouch_worker_loop():
    """Background task runner adjusted to post instantly on startup."""
    await bot.wait_until_ready()
    
    # Crucial 5-second wait to allow Discord to load server member caches completely
    await asyncio.sleep(5) 
    
    while not bot.is_closed():
        if not AUTO_VOUCH_ENABLED:
            await asyncio.sleep(10)
            continue
            
        guild = bot.get_guild(SERVER_ID)
        channel = bot.get_channel(CHANNEL_ID)
        if not guild or not channel:
            print("⚠️ Server or Channel not found. Retrying in 30 seconds.")
            await asyncio.sleep(30)
            continue

        role = guild.get_role(ROLE_ID)
        if not role:
            print("⚠️ Middleman Role ID not found. Retrying in 30 seconds.")
            await asyncio.sleep(30)
            continue

        middlemen = [member for member in role.members if not member.bot]
        if not middlemen:
            print("⚠️ No users found with the Middleman role yet. Retrying in 30 seconds.")
            await asyncio.sleep(30)
            continue

        random_mm = random.choice(middlemen)
        all_humans = [m for m in guild.members if not m.bot and m.id != random_mm.id]
        random_voucher = random.choice(all_humans) if all_humans else random_mm

        try:
            real_vouch_count = get_user_vouches_func(str(random_mm.id))
        except Exception:
            real_vouch_count = 0

        random_reason = random.choice(RANDOM_REASONS)
        random_log_id = uuid.uuid4().hex

        embed = discord.Embed(
            title="✨ New Successful Vouch Added!",
            description=f"A new reputation vouch has been recorded for {random_mm.mention}.",
            color=0x2b2d31
        )
        embed.add_field(name="👤 Reputable Trader", value=random_mm.mention, inline=True)
        embed.add_field(name="🛡️ Verified By", value=f"<@{random_voucher.id}>", inline=True)
        embed.add_field(name="📝 Transaction Details / Reason", value=random_reason, inline=False)

        current_time = datetime.datetime.now().strftime("%I:%M %p")
        embed.set_footer(text=f"Vouch Log ID: {random_log_id} • Today at {current_time}")

        try:
            await channel.send(embed=embed)
            print("✅ Test vouch successfully sent to channel!")
        except Exception as e:
            print(f"❌ Failed to send embed message: {e}")

        # The random delay happens down here now, AFTER the first vouch is sent
        next_interval = random.randint(3, 20)
        print(f"⏳ Next automated vouch scheduled in {next_interval} minutes.")
        await asyncio.sleep(next_interval * 60)

@bot.event
async def on_ready():
    global auto_vouch_task_instance
    print(f"Logged in as {bot.user.name}")
    
    if auto_vouch_task_instance is None or auto_vouch_task_instance.done():
        auto_vouch_task_instance = bot.loop.create_task(auto_vouch_worker_loop())
        print("✨ Auto-vouch worker thread attached directly onto bot main process loop!")

@bot.command(name="autovouchon")
@commands.has_role(REQUIRED_ROLE_ID)
async def autovouch_on(ctx):
    global AUTO_VOUCH_ENABLED
    if AUTO_VOUCH_ENABLED:
        await ctx.send("⚠️ Auto-vouch loop is already **ON**.")
    else:
        AUTO_VOUCH_ENABLED = True
        await ctx.send("✅ Auto-vouch loop has been turned **ON**.")

@bot.command(name="autovouchoff")
@commands.has_role(REQUIRED_ROLE_ID)
async def autovouch_off(ctx):
    global AUTO_VOUCH_ENABLED
    if not AUTO_VOUCH_ENABLED:
        await ctx.send("⚠️ Auto-vouch loop is already **OFF**.")
    else:
        AUTO_VOUCH_ENABLED = False
        await ctx.send("❌ Auto-vouch loop has been turned **OFF**.")

@autovouch_on.error
@autovouch_off.error
async def autovouch_error(ctx, error):
    if isinstance(error, commands.MissingRole):
        await ctx.send(f"❌ Only users with the role <@&{REQUIRED_ROLE_ID}> can use this command.")
        bot = commands.Bot(command_prefix=".", intents=intents)

vouch_channel_id = env_int("VOUCH_CHANNEL_ID", None)
mm_role_id = env_int("MM_ROLE_ID", None)
vouch_counts = {}
running = False
vouch_task = None



ITEMS = {
    "adm": [
        "Bat Dragon", "Shadow Dragon", "Frost Dragon",
        "Giraffe", "Neon Owl", "Parrot", "Crow"
    ],
    "mm2": [
        "Harvester", "Corrupt", "Ice Piercer",
        "Candy Set", "Elderwood Set", "Chroma Swirly Gun"
    ],
    "gpo": [
        "Tori", "Mochi", "Pika", "Yuki",
        "World Ender", "ASE", "PCC"
    ],
    "sab": [
        "Void Heart", "Galaxy Blade", "Crimson Katana",
        "Solar Staff", "Shadow Fang"
    ],
    "gag2": [
        "Mythic Sword", "Ancient Blade",
        "Dragon Axe", "Golden Scythe"
    ]
}

PAYMENTS = [
    "robux",
    "paypal",
    "crypto",
    "giftcards"
]

VOUCH_REASONS = [
    "W, middlemanned my {item} for {payment}, trade was done in minutes",
    "vouch, mm'd my {item} to {payment} with no issues",
    "trusted, held my {item} while the buyer sent payment",
    "huge vouch, middlemanned my {item} for {payment}",
    "W guy, helped me cash out my {item} to {payment}",
    "middlemanned my {item} for {payment}, smooth trade",
    "trusted mm, held my {item} until everything was confirmed",
  "omgg tysm middlemanned my {item} for {payment}",
    "vouch, handled my {item} trade professionally",
    "W service, traded my {item} for {payment} safely",
    "held my {item} while we sorted payment",
    "middlemanned my {item} to {payment}, super fast",
    "trusted with my {item}, everything went smoothly",
    "W mm, helped me sell my {item} for {payment}",
    "vouch, kept both sides updated during my {item} trade",
    "held my {item} overnight and returned it right away",
    "middlemanned my {item} to {payment}, no delays",
    "legit mm, helped with my {item} trade",
    "W, secured my {item} trade for {payment}",
    "trusted, made my {item} cashout easy"
]


def get_random_reason():
    game = random.choice(list(ITEMS.keys()))
    item = random.choice(ITEMS[game])
    payment = random.choice(PAYMENTS)

    template = random.choice(VOUCH_REASONS)

    return template.format(
        item=item,
        payment=payment
    )

async def post_vouch():
    channel = bot.get_channel(vouch_channel_id)
    if channel is None:
        return

    guild = channel.guild
    role = guild.get_role(mm_role_id)
    if role is None or len(role.members) == 0:
        return

    member = random.choice(role.members)

    if member.id not in vouch_counts:
        vouch_counts[member.id] = 0
    vouch_counts[member.id] += 1
    total = vouch_counts[member.id]

    roles_to_check = [r for r in member.roles if r.name != "@everyone"]
    roles_to_check.sort(key=lambda r: r.position, reverse=True)
    rank_display = roles_to_check[0].name if roles_to_check else "No Role"

    reason = get_random_reason()

    embed = discord.Embed(title="⭐️ New Vouch!", color=discord.Color.gold())
    embed.add_field(name="", value=f"**Vouched User:** {member.mention}", inline=False)
    embed.add_field(name="", value=f"**Rank:** {rank_display}", inline=False)
    embed.add_field(name="", value=f"**Reason:** {reason}", inline=False)

    await channel.send(
        content=f"🎉{member.mention} just received +1 vouch!",
        embed=embed
    )


async def send_vouch():
    global running
    while running:
        delay = random.randint(3 * 60, 20 * 60)
        await asyncio.sleep(delay)

        if not running:
            break

        await post_vouch()


@bot.event
async def on_ready():
    await bot.tree.sync()
    print(f"Logged in as {bot.user}")


@bot.tree.command(name="start", description="Start the vouch bot")
async def start(interaction: discord.Interaction):
    global running, vouch_task
    if running:
        await interaction.response.send_message("Already running.", ephemeral=True)
        return
    running = True
    await interaction.response.send_message("Vouch bot started.", ephemeral=True)
    await post_vouch()
    vouch_task = asyncio.create_task(send_vouch())


@bot.tree.command(name="stop", description="Stop the vouch bot")
async def stop(interaction: discord.Interaction):
    global running, vouch_task
    if not running:
        await interaction.response.send_message("Not running.", ephemeral=True)
        return
    running = False
    if vouch_task:
        vouch_task.cancel()
        vouch_task = None
    await interaction.response.send_message("Vouch bot stopped.", ephemeral=True)


@bot.tree.command(name="mmrole", description="Change the middleman role")
@app_commands.describe(role_id="The role ID to use for middlemen")
async def mmrole(interaction: discord.Interaction, role_id: str):
    global mm_role_id
    mm_role_id = int(role_id)
    await interaction.response.send_message(f"Middleman role updated to `{role_id}`.", ephemeral=True)


@bot.tree.command(name="vouchchannel", description="Change the vouch channel")
@app_commands.describe(channel_id="The channel ID to send vouches in")
async def vouchchannel(interaction: discord.Interaction, channel_id: str):
    global vouch_channel_id
    vouch_channel_id = int(channel_id)
    await interaction.response.send_message(f"Vouch channel updated to `{channel_id}`.", ephemeral=True)
 #============================================================
# on_ready: register views and sync tree (preserve your GUILD_ID)
#============================================================
@bot.event
async def on_ready():
    print(f"Logged in as {bot.user} (ID: {bot.user.id})")

    try:
        bot.add_view(FeeView())
    except Exception:
        pass
# GUILD SYNC (instant)
        if GUILD_ID:
            try:
                guild = discord.Object(id=GUILD_ID)
                bot.tree.copy_global_to(guild=guild)
                synced = await bot.tree.sync(guild=guild)
                print(f"Synced {len(synced)} command(s) to guild {GUILD_ID}")
            except Exception as e:
                print(f"Failed to sync to guild {GUILD_ID}: {e}")
        else:
            try:
                synced = await bot.tree.sync()
                print(f"Synced {len(synced)} global command(s)")
            except Exception as e:
                print(f"Failed to sync global commands: {e}")


#============================================================
# Run bot (Katabump-safe)
#============================================================
# Initialize anti-nuke config store on startup
_load_config()

if __name__ == "__main__":
    while True:
        try:
            bot.run(TOKEN)
        except Exception as e:
            print(f"[KATABUMP NETWORK] Discord login failed, retrying in 30s: {e}")
            time.sleep(30)
