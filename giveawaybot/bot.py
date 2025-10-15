# bot.py
# Multi-use Discord bot — giveaways, confessions, moderation, automations.
# Requires: pip install -U discord.py python-dotenv

import os
import json
import time
import random
import asyncio
from datetime import datetime, timezone
from dotenv import load_dotenv
from typing import Optional, Dict, Any

import discord
from discord.ext import commands
from discord.ui import Button, View, Modal, TextInput

# ---------------- CONFIG ----------------
load_dotenv()
TOKEN = os.getenv("DISCORD_BOT_TOKEN")  # put your token in .env as DISCORD_BOT_TOKEN=your_token

DEFAULT_PREFIX = "."
GIVEAWAY_FILE = "giveaways.json"
CONFESSIONS_FILE = "confessions.json"
CONFIG_FILE = "config.json"
REACTION_ROLES_FILE = "reaction_roles.json"
SNIPES_FILE = "snipes.json"

# Owner / allowed (add IDs)
OWNER_USER_IDS = [1369324192331464746, 1417725402511708210]

# admin confession log channel (optional)
CONFESSION_LOG_CHANNEL_ID = 1425608238656782357

# aesthetics
CONFETTI = "<:Confetti:1416983888579924018>"

# ---------- JSON helpers ----------
def load_json_or(path: str, default: Any):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return default
    else:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(default, f, indent=2)
        return default

def save_json(path: str, obj: Any):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(obj, f, indent=2, ensure_ascii=False)
    except Exception as e:
        print("Failed to save", path, e)

# ---------- Load or create data ----------
giveaways: Dict[str, Dict[str, Any]] = load_json_or(GIVEAWAY_FILE, {})
confessions: Dict[str, Any] = load_json_or(CONFESSIONS_FILE, {"guilds": {}, "sent": {}})
config: Dict[str, Any] = load_json_or(CONFIG_FILE, {
    "prefix": DEFAULT_PREFIX,
    "auto_replies": {},
    "autoreply_cooldowns": {},
    "autoping": {},
    "images_only": {},
    "reaction_roles": {},
    "mod_roles": {},
    "invite_log_channel": {},
    "mod_log_channel": {},
    "autokick": {}   # per-guild: {enabled, min_age_hours, banned_words: []}
})
reaction_roles = load_json_or(REACTION_ROLES_FILE, config.get("reaction_roles", {}))
snipes = load_json_or(SNIPES_FILE, {})

# ensure initial saves
save_json(GIVEAWAY_FILE, giveaways)
save_json(CONFESSIONS_FILE, confessions)
save_json(CONFIG_FILE, config)
save_json(REACTION_ROLES_FILE, reaction_roles)
save_json(SNIPES_FILE, snipes)

# ---------- Bot setup ----------
intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.reactions = True
intents.guilds = True

bot = commands.Bot(command_prefix=lambda b, m: config.get("prefix", DEFAULT_PREFIX), intents=intents)

# in-memory cooldowns for autoreply and confession panel clicks
autoreply_user_cooldowns = {}
_panel_click_timestamps = {}
PANEL_CLICK_COOLDOWN = 10  # seconds

# invite cache to detect which invite was used
invite_cache: Dict[str, Dict[str, int]] = {}

def is_owner(user: discord.User) -> bool:
    return user.id in OWNER_USER_IDS

def allowed_manage(ctx: commands.Context) -> bool:
    if ctx.author.guild_permissions.administrator or is_owner(ctx.author):
        return True
    mod_roles = config.get("mod_roles", {}).get(str(ctx.guild.id), [])
    # mod_roles stored as list of role ids
    return any(r.id in mod_roles for r in getattr(ctx.author, "roles", []))

# ---------- Utility parsers ----------
def parse_duration(s: str) -> Optional[int]:
    s = s.strip().lower()
    if s.isdigit():
        return int(s)
    if len(s) < 2:
        return None
    num, unit = s[:-1], s[-1]
    try:
        n = int(num)
    except ValueError:
        return None
    units = {"s": 1, "m":60, "h":3600, "d":86400}
    return n * units.get(unit, 0) if unit in units else None

def timestamp_relative_ts(ts: int) -> str:
    return f"<t:{int(ts)}:R> (<t:{int(ts)}:F>)"

def nice_embed(title: str, desc: str, color: Optional[int]=None) -> discord.Embed:
    e = discord.Embed(title=title, description=desc, color=color if color else 0x2f3136)
    e.timestamp = datetime.now(timezone.utc)
    return e

# ---------- Snipe ----------
@bot.event
async def on_message_delete(message: discord.Message):
    if message.author.bot:
        return
    snipes[str(message.channel.id)] = {
        "author": f"{message.author} ({message.author.id})",
        "content": message.content,
        "attachments": [a.url for a in message.attachments],
        "timestamp": int(time.time())
    }
    save_json(SNIPES_FILE, snipes)

@bot.command(name="snipe")
async def cmd_snipe(ctx: commands.Context):
    data = snipes.get(str(ctx.channel.id))
    if not data:
        return await ctx.send("Nothing to snipe.")
    e = discord.Embed(title="Snipe", description=data.get("content") or "(no content)")
    e.add_field(name="Author", value=data.get("author", "unknown"), inline=False)
    if data.get("attachments"):
        e.add_field(name="Attachments", value="\n".join(data["attachments"]), inline=False)
    ts = datetime.utcfromtimestamp(data.get("timestamp", time.time()))
    e.set_footer(text=f"Sniped at {ts.isoformat()} UTC")
    await ctx.send(embed=e)

# ---------- Purge ----------
@bot.command(name="purge")
@commands.has_permissions(manage_messages=True)
async def cmd_purge(ctx: commands.Context, amount: int):
    if amount < 1 or amount > 1000:
        return await ctx.reply("Amount must be between 1 and 1000.")
    deleted = await ctx.channel.purge(limit=amount)
    await ctx.send(f"🗑️ Deleted {len(deleted)} messages.", delete_after=5)

# ---------- Purge specific user's messages ----------
@bot.command(name="purgeuser")
@commands.has_permissions(manage_messages=True)
async def cmd_purgeuser(ctx: commands.Context, target: str, amount: int = 100, channel: Optional[discord.TextChannel] = None):
    """
    Delete up to `amount` messages from a specific user.
    target: mention, id, or username#discriminator or username
    channel: optional, defaults to current channel
    """
    ch = channel or ctx.channel
    member: Optional[discord.Member] = None
    if ctx.message.mentions:
        member = ctx.message.mentions[0]
    else:
        try:
            uid = int(target)
            member = ctx.guild.get_member(uid)
        except Exception:
            pass
    if not member:
        if "#" in target:
            name, discr = target.split("#", 1)
            for m in ctx.guild.members:
                if m.name == name and m.discriminator == discr:
                    member = m
                    break
        else:
            for m in ctx.guild.members:
                if m.name.lower() == target.lower() or (m.display_name and m.display_name.lower() == target.lower()):
                    member = m
                    break
    if not member:
        return await ctx.reply("Could not find that user in this server. Use mention, id, or username#discriminator.")

    if amount < 1 or amount > 5000:
        return await ctx.reply("Amount must be between 1 and 5000.")

    deleted_count = 0
    async for msg in ch.history(limit=None, oldest_first=False):
        if deleted_count >= amount:
            break
        if msg.author.id == member.id:
            try:
                await msg.delete()
                deleted_count += 1
            except Exception:
                pass

    # log to mod log if configured
    modlog = config.get("mod_log_channel", {}).get(str(ctx.guild.id))
    if modlog:
        try:
            log_ch = bot.get_channel(modlog)
            if log_ch:
                embed = nice_embed("PurgeUser Action",
                                   f"Moderator: {ctx.author} (`{ctx.author.id}`)\nTarget: {member} (`{member.id}`)\nChannel: {ch.mention}\nDeleted: {deleted_count} messages")
                await log_ch.send(embed=embed)
        except Exception:
            pass

    await ctx.reply(f"🗑️ Deleted {deleted_count} messages from {member.mention} in {ch.mention}.")

# ---------- Reaction roles ----------
@bot.group(name="reactionrole", invoke_without_command=True)
async def reactionrole(ctx):
    await ctx.send("Usage: reactionrole add <message_id> <emoji> <@role> | remove <message_id> <emoji> | list")

@reactionrole.command(name="add")
@commands.has_permissions(manage_roles=True)
async def reactionrole_add(ctx, message_id: int, emoji: str, role: discord.Role):
    gid = str(ctx.guild.id)
    config.setdefault("reaction_roles", {})
    config["reaction_roles"].setdefault(gid, {})
    config["reaction_roles"][gid].setdefault(str(message_id), {})
    config["reaction_roles"][gid][str(message_id)][emoji] = role.id
    save_json(CONFIG_FILE, config)
    await ctx.reply(f"Added mapping {emoji} -> {role.name} on message {message_id}")

@reactionrole.command(name="remove")
@commands.has_permissions(manage_roles=True)
async def reactionrole_remove(ctx, message_id: int, emoji: str):
    gid = str(ctx.guild.id)
    mapping = config.get("reaction_roles", {}).get(gid, {}).get(str(message_id), {})
    if emoji in mapping:
        mapping.pop(emoji, None)
        save_json(CONFIG_FILE, config)
        await ctx.reply("Removed mapping.")
    else:
        await ctx.reply("Mapping not found.")

@reactionrole.command(name="list")
async def reactionrole_list(ctx):
    gid = str(ctx.guild.id)
    mappings = config.get("reaction_roles", {}).get(gid, {})
    if not mappings:
        return await ctx.reply("No reaction role mappings set.")
    lines = []
    for mid, mapping in mappings.items():
        for em, rid in mapping.items():
            role = ctx.guild.get_role(rid)
            lines.append(f"Message {mid}: {em} => {role.name if role else rid}")
    await ctx.reply("\n".join(lines[:50]) or "None")

@bot.event
async def on_raw_reaction_add(payload: discord.RawReactionActionEvent):
    if payload.user_id == bot.user.id:
        return
    gid = str(payload.guild_id)
    mapping = config.get("reaction_roles", {}).get(gid, {}).get(str(payload.message_id), {})
    emoji_key = str(payload.emoji)
    role_id = mapping.get(emoji_key) or mapping.get(getattr(payload.emoji, "name", None))
    if role_id:
        guild = bot.get_guild(payload.guild_id)
        if not guild:
            return
        member = payload.member or guild.get_member(payload.user_id)
        role = guild.get_role(role_id)
        if member and role:
            try:
                await member.add_roles(role, reason="Reaction role assign")
            except Exception:
                pass

@bot.event
async def on_raw_reaction_remove(payload: discord.RawReactionActionEvent):
    gid = str(payload.guild_id)
    mapping = config.get("reaction_roles", {}).get(gid, {}).get(str(payload.message_id), {})
    emoji_key = str(payload.emoji)
    role_id = mapping.get(emoji_key) or mapping.get(getattr(payload.emoji, "name", None))
    if role_id:
        guild = bot.get_guild(payload.guild_id)
        role = guild.get_role(role_id) if guild else None
        member = guild.get_member(payload.user_id) if guild else None
        if role and member:
            try:
                await member.remove_roles(role, reason="Reaction role remove")
            except Exception:
                pass

# ---------- Prefix ----------
@bot.command(name="prefix")
@commands.has_permissions(administrator=True)
async def cmd_prefix(ctx: commands.Context, new_prefix: str):
    if not new_prefix:
        return await ctx.reply("Provide a prefix.")
    config["prefix"] = new_prefix
    save_json(CONFIG_FILE, config)
    await ctx.reply(f"Prefix set to `{new_prefix}`.")

# ---------- Auto-reply ----------
@bot.group(name="autoreply", invoke_without_command=True)
async def autoreply_group(ctx: commands.Context):
    await ctx.send("Usage: .autoreply add <word> <response> | remove <word> | list | cooldown <seconds>")

@autoreply_group.command(name="add")
@commands.has_permissions(manage_messages=True)
async def autoreply_add(ctx: commands.Context, word: str, *, response: str):
    gid = str(ctx.guild.id)
    config.setdefault("auto_replies", {})
    config["auto_replies"].setdefault(gid, {})
    config["auto_replies"][gid][word.lower()] = response
    save_json(CONFIG_FILE, config)
    await ctx.reply(f"Added autoreply for `{word}`.")

@autoreply_group.command(name="remove")
@commands.has_permissions(manage_messages=True)
async def autoreply_remove(ctx: commands.Context, word: str):
    gid = str(ctx.guild.id)
    mapping = config.get("auto_replies", {}).get(gid, {})
    if word.lower() in mapping:
        mapping.pop(word.lower(), None)
        save_json(CONFIG_FILE, config)
        await ctx.reply("Removed.")
    else:
        await ctx.reply("Not found.")

@autoreply_group.command(name="list")
async def autoreply_list(ctx: commands.Context):
    gid = str(ctx.guild.id)
    mapping = config.get("auto_replies", {}).get(gid, {})
    if not mapping:
        return await ctx.reply("No autoreplies set.")
    lines = [f"{k} => {v}" for k, v in mapping.items()]
    await ctx.reply("\n".join(lines[:50]))

@autoreply_group.command(name="cooldown")
@commands.has_permissions(manage_messages=True)
async def autoreply_cooldown(ctx: commands.Context, seconds: int):
    gid = str(ctx.guild.id)
    config.setdefault("autoreply_cooldowns", {})
    config["autoreply_cooldowns"][gid] = max(0, seconds)
    save_json(CONFIG_FILE, config)
    await ctx.reply(f"Set autoreply cooldown to {seconds}s.")

# ---------- Auto-ping ----------
@bot.group(name="autoping", invoke_without_command=True)
async def autoping_group(ctx: commands.Context):
    await ctx.send("Usage: .autoping enable|disable|set <#channel> <delete_after_seconds>")

@autoping_group.command(name="enable")
@commands.has_permissions(administrator=True)
async def autoping_enable(ctx: commands.Context):
    gid = str(ctx.guild.id)
    config.setdefault("autoping", {})
    config["autoping"].setdefault(gid, {"enabled": True, "channel_id": None, "delete_after": 10})
    config["autoping"][gid]["enabled"] = True
    save_json(CONFIG_FILE, config)
    await ctx.reply("Autoping enabled. Use `.autoping set #channel <seconds>` to configure where and how long before deletion.")

@autoping_group.command(name="disable")
@commands.has_permissions(administrator=True)
async def autoping_disable(ctx: commands.Context):
    gid = str(ctx.guild.id)
    config.setdefault("autoping", {})
    config["autoping"].setdefault(gid, {"enabled": False, "channel_id": None, "delete_after": 10})
    config["autoping"][gid]["enabled"] = False
    save_json(CONFIG_FILE, config)
    await ctx.reply("Autoping disabled.")

@autoping_group.command(name="set")
@commands.has_permissions(administrator=True)
async def autoping_set(ctx: commands.Context, channel: discord.TextChannel, delete_after: int = 10):
    gid = str(ctx.guild.id)
    config.setdefault("autoping", {})
    config["autoping"][gid] = {"enabled": True, "channel_id": channel.id, "delete_after": max(1, delete_after)}
    save_json(CONFIG_FILE, config)
    await ctx.reply(f"Autoping configured: {channel.mention}, delete after {delete_after}s.")

@bot.event
async def on_member_join(member: discord.Member):
    guild = member.guild
    gid = str(guild.id)

    # ---------- AutoKick ----------
    ak_conf = config.get("autokick", {}).get(gid, {"enabled": False, "min_age_hours": 0, "banned_words": []})
    kicked = False
    kick_reason = None
    account_age_hours = None
    if ak_conf.get("enabled"):
        created_at = member.created_at.replace(tzinfo=timezone.utc)
        account_age_hours = (datetime.now(timezone.utc) - created_at).total_seconds() / 3600.0
        min_age = ak_conf.get("min_age_hours", 0)
        if min_age and account_age_hours < float(min_age):
            try:
                await member.kick(reason=f"AutoKick: account too new ({account_age_hours:.1f}h < {min_age}h)")
                kicked = True
                kick_reason = f"Account too new ({account_age_hours:.1f}h < {min_age}h)"
            except Exception:
                kicked = False

        if not kicked:
            name_lower = (member.name + " " + (member.display_name or "")).lower()
            for bad in ak_conf.get("banned_words", []):
                if bad and bad.lower() in name_lower:
                    try:
                        await member.kick(reason=f"AutoKick: banned word in name: {bad}")
                        kicked = True
                        kick_reason = f"Contains banned word: {bad}"
                    except Exception:
                        kicked = False
                    break

    if kicked:
        modlog = config.get("mod_log_channel", {}).get(gid)
        if modlog:
            try:
                ch = bot.get_channel(modlog)
                if ch:
                    embed = nice_embed("AutoKick Executed",
                                       f"User: {member} (`{member.id}`)\nReason: {kick_reason}\nAccount Age (hrs): {account_age_hours:.2f}" if account_age_hours is not None else f"User: {member} (`{member.id}`)\nReason: {kick_reason}")
                    await ch.send(embed=embed)
            except Exception:
                pass
        return  # do not proceed with invite logging for kicked users

    # ---------- Invite logging ----------
    try:
        before = invite_cache.get(gid, {})
        after_invites = await guild.invites()
        after = {inv.code: inv.uses for inv in after_invites}
        used_inv = None
        inviter_id = None
        for code, uses in after.items():
            if code not in before:
                continue
            if uses > before.get(code, 0):
                used_inv = code
                break
        if used_inv:
            for inv in after_invites:
                if inv.code == used_inv:
                    inviter_id = inv.inviter.id if inv.inviter else None
                    break
        invite_cache[gid] = after

        inv_log_chid = config.get("invite_log_channel", {}).get(gid)
        if inv_log_chid:
            ch = bot.get_channel(inv_log_chid)
            if ch:
                who = f"{member} (`{member.id}`)"
                if used_inv:
                    txt = f"Member joined: {who}\nInvite used: {used_inv}\nInviter: <@{inviter_id}>" if inviter_id else f"Member joined: {who}\nInvite used: {used_inv}\nInviter: Unknown"
                else:
                    txt = f"Member joined: {who}\nInvite used: Unknown"
                embed = nice_embed("Invite Log", txt)
                await ch.send(embed=embed)
    except Exception:
        pass

# ---------- Images-only ----------
@bot.group(name="imagesonly", invoke_without_command=True)
async def imagesonly_group(ctx: commands.Context):
    await ctx.send("Usage: .imagesonly add <#channel> | remove <#channel> | list")

@imagesonly_group.command(name="add")
@commands.has_permissions(manage_messages=True)
async def imagesonly_add(ctx: commands.Context, channel: discord.TextChannel):
    gid = str(ctx.guild.id)
    config.setdefault("images_only", {})
    config["images_only"].setdefault(gid, [])
    if channel.id in config["images_only"][gid]:
        return await ctx.reply("Channel is already images-only.")
    config["images_only"][gid].append(channel.id)
    save_json(CONFIG_FILE, config)
    await ctx.reply(f"{channel.mention} is now images-only. Text-only messages will be deleted.")

@imagesonly_group.command(name="remove")
@commands.has_permissions(manage_messages=True)
async def imagesonly_remove(ctx: commands.Context, channel: discord.TextChannel):
    gid = str(ctx.guild.id)
    if channel.id in config.get("images_only", {}).get(gid, []):
        config["images_only"][gid].remove(channel.id)
        save_json(CONFIG_FILE, config)
        await ctx.reply(f"Removed images-only from {channel.mention}.")
    else:
        await ctx.reply("Channel not configured.")

@imagesonly_group.command(name="list")
async def imagesonly_list(ctx: commands.Context):
    gid = str(ctx.guild.id)
    channel_ids = config.get("images_only", {}).get(gid, [])
    if not channel_ids:
        return await ctx.reply("No images-only channels configured.")
    mentions = [f"<#{cid}>" for cid in channel_ids]
    await ctx.reply("Images-only channels:\n" + "\n".join(mentions))

# ---------- on_message (autoreply + images-only enforcement) ----------
@bot.event
async def on_message(message: discord.Message):
    # allow commands to run
    await bot.process_commands(message)

    if message.author.bot:
        return

    # Auto-reply
    if message.guild:
        gid = str(message.guild.id)
        mapping = config.get("auto_replies", {}).get(gid, {})
        cooldown = config.get("autoreply_cooldowns", {}).get(gid, 0)
        if mapping:
            lower = message.content.lower()
            for word, response in mapping.items():
                if word in lower:
                    user_cd = autoreply_user_cooldowns.setdefault(gid, {})
                    last = user_cd.get(str(message.author.id), 0)
                    now = time.time()
                    if now - last < cooldown:
                        break
                    try:
                        await message.author.send(response)
                    except Exception:
                        try:
                            await message.channel.send(f"{message.author.mention} {response}")
                        except Exception:
                            pass
                    user_cd[str(message.author.id)] = now
                    break

    # Images-only enforcement
    if message.guild:
        gid = str(message.guild.id)
        images_only_channels = config.get("images_only", {}).get(gid, [])
        if message.channel.id in images_only_channels:
            has_image = False
            if message.attachments:
                for att in message.attachments:
                    if att.content_type and att.content_type.startswith("image"):
                        has_image = True
                        break
                    if any(att.filename.lower().endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".gif", ".webp")):
                        has_image = True
                        break
            if message.embeds:
                for e in message.embeds:
                    if getattr(e, "image", None) or getattr(e, "thumbnail", None):
                        has_image = True
                        break
            if not has_image:
                try:
                    await message.delete()
                except Exception:
                    pass
                try:
                    await message.author.send(f"Your message in {message.guild.name}#{message.channel.name} was deleted because this channel is images-only.")
                except Exception:
                    pass

# ---------- Say command ----------
@bot.command(name="say")
@commands.check(lambda ctx: ctx.author.guild_permissions.administrator or is_owner(ctx.author) or allowed_manage(ctx))
async def cmd_say(ctx: commands.Context, channel: discord.TextChannel, *, text: str):
    try:
        await channel.send(text)
        await ctx.reply("Sent.")
    except Exception as e:
        await ctx.reply(f"Failed to send: {e}")

# ---------- GIVEAWAY SYSTEM (button + rigging + persistence + auto-resume) ----------
class EnterButton(Button):
    def __init__(self, message_id: int):
        super().__init__(label="Enter", style=discord.ButtonStyle.primary)
        self.message_id = message_id

    async def callback(self, interaction: discord.Interaction):
        gw = giveaways.get(str(self.message_id))
        if not gw:
            return await interaction.response.send_message("❌ Giveaway not found.", ephemeral=True)
        if str(interaction.user.id) in gw.get("participants", []):
            return await interaction.response.send_message("⚠️ You are already entered!", ephemeral=True)
        gw.setdefault("participants", []).append(str(interaction.user.id))
        save_json(GIVEAWAY_FILE, giveaways)
        # update embed entries if possible
        try:
            channel = bot.get_channel(gw["channel_id"])
            msg = await channel.fetch_message(gw["message_id"])
            entries = len(gw.get("participants", []))
            desc = (
                f"Prize: **{gw['prize']}**\n"
                f"Entries: **{entries}**\n"
                f"Ends in: {timestamp_relative_ts(gw['end_time'])}\n"
                f"Hosted: <@{gw['host_id']}>"
            )
            new_e = discord.Embed(title=gw['prize'], description=desc)
            new_e.set_footer(text="Boost for extra entries")
            await msg.edit(embed=new_e)
        except Exception:
            pass
        await interaction.response.send_message("✅ You have entered the giveaway!", ephemeral=True)

class GiveawayView(View):
    def __init__(self, message_id: int):
        super().__init__(timeout=None)
        self.add_item(EnterButton(message_id))

async def finish_giveaway(msg_id_str: str):
    gw = giveaways.get(str(msg_id_str))
    if not gw:
        return
    if gw.get("status") != "active":
        return
    channel = bot.get_channel(gw["channel_id"])
    prize = gw.get("prize")
    winners = gw.get("winners", 1)
    participants = gw.get("participants", []) or []
    rigged = gw.get("rigged_user")
    try:
        if rigged:
            try:
                user = await bot.fetch_user(int(rigged))
                if channel:
                    await channel.send(f"{CONFETTI} Congratulations {user.mention}! You won **{prize}**!")
            except Exception:
                if channel:
                    await channel.send(f"{CONFETTI} Giveaway ended for **{prize}**, but failed to DM rigged winner.")
        elif not participants:
            if channel:
                await channel.send(f"⚠️ Giveaway for **{prize}** ended, but no one entered.")
        else:
            chosen = random.sample(participants, min(winners, len(participants)))
            mentions = ", ".join(f"<@{pid}>" for pid in chosen)
            if channel:
                await channel.send(f"{CONFETTI} Congratulations {mentions}! You won **{prize}**!")
    except Exception:
        pass
    gw["status"] = "ended"
    save_json(GIVEAWAY_FILE, giveaways)

async def schedule_giveaway(msg_id_str: str):
    try:
        gw = giveaways.get(str(msg_id_str))
        if not gw:
            return
        end_time = int(gw.get("end_time", 0))
        now = int(time.time())
        delay = end_time - now
        if delay > 0:
            await asyncio.sleep(delay)
        await finish_giveaway(msg_id_str)
    except asyncio.CancelledError:
        return
    except Exception:
        try:
            await finish_giveaway(msg_id_str)
        except Exception:
            pass

@bot.command(name="giveaway")
@commands.check(lambda ctx: ctx.author.id in OWNER_USER_IDS or ctx.author.guild_permissions.administrator)
async def cmd_giveaway(ctx: commands.Context, channel: discord.TextChannel, duration: str, winners: int, *, prize_and_optional: str):
    """
    Start a giveaway:
    .giveaway #channel 30s 1 Prize text @otherhost @riggedUser
    Mentions optional: first mention -> other_host, second mention -> rigged_user
    """
    prize_text = prize_and_optional
    mention_ids = [m.id for m in ctx.message.mentions]
    other_host = None
    rigged_user = None
    if mention_ids:
        if len(mention_ids) >= 1:
            other_host = mention_ids[0]
        if len(mention_ids) >= 2:
            rigged_user = mention_ids[1]
        for m in ctx.message.mentions:
            prize_text = prize_text.replace(m.mention, "").strip()

    seconds = parse_duration(duration)
    if not seconds:
        return await ctx.reply("❌ Invalid duration. Use formats like 30s, 5m, 2h, 1d.")

    end_time = int(time.time()) + seconds
    host_id = other_host if other_host else ctx.author.id

    desc = (
        f"Prize: **{prize_text}**\n"
        f"Entries: **0**\n"
        f"Ends in: {timestamp_relative_ts(end_time)}\n"
        f"Hosted: <@{host_id}>"
    )
    embed = discord.Embed(title=prize_text, description=desc)
    embed.set_footer(text="Boost for extra entries")

    msg = await channel.send(embed=embed, view=GiveawayView(0))
    giveaways[str(msg.id)] = {
        "prize": prize_text,
        "host_id": host_id,
        "channel_id": channel.id,
        "message_id": msg.id,
        "end_time": end_time,
        "participants": [],
        "status": "active",
        "winners": max(1, int(winners)),
        "rigged_user": str(rigged_user) if rigged_user else None
    }
    save_json(GIVEAWAY_FILE, giveaways)
    try:
        await msg.edit(view=GiveawayView(msg.id))
    except Exception:
        pass
    asyncio.create_task(schedule_giveaway(str(msg.id)))
    await ctx.reply(f"✅ Giveaway started in {channel.mention} (id: `{msg.id}`) for **{prize_text}**.")

@bot.command(name="gend")
@commands.check(lambda ctx: ctx.author.id in OWNER_USER_IDS or ctx.author.guild_permissions.administrator)
async def cmd_gend(ctx: commands.Context, message_id: int):
    gw = giveaways.get(str(message_id))
    if not gw or gw.get("status") != "active":
        return await ctx.reply("No active giveaway found with that ID.")
    await finish_giveaway(str(message_id))
    await ctx.reply("✅ Giveaway ended.")

@bot.command(name="reroll")
@commands.check(lambda ctx: ctx.author.id in OWNER_USER_IDS or ctx.author.guild_permissions.administrator)
async def cmd_reroll(ctx: commands.Context, message_id: int, winner: discord.Member = None):
    gw = giveaways.get(str(message_id))
    if not gw or gw.get("status") != "ended":
        return await ctx.reply("❌ No ended giveaway found with that ID.")
    participants = gw.get("participants", [])
    if not participants and not winner:
        return await ctx.reply("⚠️ No participants to reroll and no winner specified.")
    if winner:
        await ctx.send(f"{CONFETTI} Reroll winner: Congratulations {winner.mention}! You won **{gw['prize']}**!")
    else:
        winner_id = random.choice(participants)
        u = await bot.fetch_user(int(winner_id))
        await ctx.send(f"{CONFETTI} Reroll winner: Congratulations {u.mention}! You won **{gw['prize']}**!")
    await ctx.reply("✅ Rerolled.")

@bot.command(name="my_giveaways")
async def cmd_my_giveaways(ctx: commands.Context):
    active, pending, decided = [], [], []
    for msg_id, data in giveaways.items():
        if data.get("host_id") != ctx.author.id:
            continue
        channel = bot.get_channel(data.get("channel_id"))
        entry = f"{channel.mention if channel else '#deleted'} — **{data.get('prize')}** (id: `{msg_id}`)"
        if data.get("status") == "active":
            active.append(entry)
        elif data.get("status") == "pending":
            pending.append(entry)
        elif data.get("status") == "ended":
            decided.append(entry)
    desc = ""
    if active:
        desc += "**🟢 Active Giveaways:**\n" + "\n".join(active) + "\n\n"
    if pending:
        desc += "**🟡 Ended, Awaiting Winner:**\n" + "\n".join(pending) + "\n\n"
    if decided:
        desc += "**✅ Decided Giveaways:**\n" + "\n".join(decided) + "\n\n"
    if not desc:
        desc = "📭 You have no giveaways right now."
    embed = discord.Embed(title="🎉 Your Giveaways", description=desc)
    await ctx.reply(embed=embed)

@bot.command(name="resume_giveaways")
@commands.check(lambda ctx: ctx.author.id in OWNER_USER_IDS or ctx.author.guild_permissions.administrator)
async def cmd_resume_giveaways(ctx: commands.Context):
    count = 0
    for mid, gw in giveaways.items():
        if gw.get("status") == "active":
            if int(gw.get("end_time", 0)) > int(time.time()):
                asyncio.create_task(schedule_giveaway(mid))
                count += 1
            else:
                asyncio.create_task(finish_giveaway(mid))
                count += 1
    await ctx.reply(f"🔁 Scheduled/resumed {count} giveaways.")

# ---------- Confessions ----------
class ConfessionModal(Modal, title="💌 Submit a Confession"):
    anonymous = TextInput(label="Stay anonymous? (yes/no) — default: yes", style=discord.TextStyle.short, required=False, max_length=5, placeholder="yes")
    confession_text = TextInput(label="Your confession", style=discord.TextStyle.paragraph, required=True, max_length=1500, placeholder="Write your confession here...")

    def __init__(self, guild_id: int):
        super().__init__()
        self.guild_id = str(guild_id)

    async def on_submit(self, interaction: discord.Interaction):
        user_id_str = str(interaction.user.id)
        guild_id_str = self.guild_id

        confessions.setdefault("sent", {})
        confessions["sent"].setdefault(guild_id_str, {})
        confessions.setdefault("guilds", {})
        confessions["guilds"].setdefault(guild_id_str, {"channel_id": None, "panel_message_id": None})

        if user_id_str in confessions["sent"][guild_id_str]:
            await interaction.response.send_message("⚠️ You have already submitted a confession. Use the 'Delete My Confession' button to remove it first.", ephemeral=True)
            return

        anon_raw = (self.anonymous.value or "").strip().lower()
        is_anonymous = True if anon_raw == "" or anon_raw in ("yes", "y", "true", "1") else False

        confession_content = self.confession_text.value.strip()
        embed = discord.Embed(title="💭 Confession", description=confession_content)
        if is_anonymous:
            embed.set_author(name="Anonymous", icon_url="https://cdn.discordapp.com/embed/avatars/0.png")
            footer_text = "Submitted by: Anonymous"
        else:
            embed.set_author(name=f"{interaction.user.name}#{interaction.user.discriminator}", icon_url=interaction.user.display_avatar.url)
            footer_text = f"Submitted by: {interaction.user.name}#{interaction.user.discriminator}"
        embed.set_footer(text=footer_text)
        embed.timestamp = discord.utils.utcnow()

        guild_data = confessions["guilds"].get(guild_id_str, {})
        channel_id = guild_data.get("channel_id")
        if not channel_id:
            await interaction.response.send_message("❌ Confession channel is not configured for this server. Contact an admin.", ephemeral=True)
            return
        confession_channel = bot.get_channel(channel_id)
        if not confession_channel:
            await interaction.response.send_message("❌ The configured confession channel could not be found (maybe permissions or it was deleted). Contact an admin.", ephemeral=True)
            return

        try:
            sent_msg = await confession_channel.send(embed=embed)
        except Exception:
            await interaction.response.send_message("❌ Failed to post confession (bot missing send permissions?).", ephemeral=True)
            return

        confessions.setdefault("sent", {})
        confessions["sent"].setdefault(guild_id_str, {})
        confessions["sent"][guild_id_str][user_id_str] = {
            "message_id": sent_msg.id,
            "anonymous": bool(is_anonymous),
            "timestamp": int(time.time())
        }
        save_json(CONFESSIONS_FILE, confessions)

        # admin log (best-effort)
        try:
            log_channel = bot.get_channel(CONFESSION_LOG_CHANNEL_ID)
            if log_channel:
                log_embed = discord.Embed(title="📝 Confession Log", color=0x2f3136, timestamp=discord.utils.utcnow())
                log_embed.add_field(name="User", value=f"{interaction.user} (`{interaction.user.id}`)", inline=False)
                log_embed.add_field(name="Anonymous", value=str(is_anonymous), inline=True)
                log_embed.add_field(name="Confession", value=(confession_content[:1000] + ("..." if len(confession_content) > 1000 else "")), inline=False)
                await log_channel.send(embed=log_embed)
        except Exception:
            pass

        # refresh panel to keep at bottom
        try:
            await refresh_confession_panel(int(guild_id_str))
        except Exception:
            pass

        await interaction.response.send_message("✅ Your confession has been submitted.", ephemeral=True)

class ConfessButton(Button):
    def __init__(self):
        super().__init__(label="💌 Confess", style=discord.ButtonStyle.secondary)

    async def callback(self, interaction: discord.Interaction):
        uid_str = str(interaction.user.id)
        now = time.time()
        last = _panel_click_timestamps.get(uid_str, 0)
        if now - last < PANEL_CLICK_COOLDOWN:
            await interaction.response.send_message(f"⚠️ Please wait {int(PANEL_CLICK_COOLDOWN - (now-last))}s before opening the confess form again.", ephemeral=True)
            return
        _panel_click_timestamps[uid_str] = now
        modal = ConfessionModal(interaction.guild.id)
        await interaction.response.send_modal(modal)

class DeleteMyConfessionButton(Button):
    def __init__(self):
        super().__init__(label="❌ Delete My Confession", style=discord.ButtonStyle.danger)

    async def callback(self, interaction: discord.Interaction):
        guild_id_str = str(interaction.guild.id)
        user_id_str = str(interaction.user.id)
        guild_map = confessions.get("sent", {}).get(guild_id_str, {})

        if user_id_str not in guild_map:
            await interaction.response.send_message("⚠️ You don't have a confession to delete.", ephemeral=True)
            return

        rec = guild_map[user_id_str]
        guild_data = confessions.get("guilds", {}).get(guild_id_str, {})
        chan_id = guild_data.get("channel_id")
        if chan_id:
            ch = bot.get_channel(chan_id)
            if ch:
                try:
                    msg = await ch.fetch_message(rec["message_id"])
                    await msg.delete()
                except Exception:
                    pass

        confessions["sent"].setdefault(guild_id_str, {})
        confessions["sent"][guild_id_str].pop(user_id_str, None)
        save_json(CONFESSIONS_FILE, confessions)

        try:
            await refresh_confession_panel(interaction.guild.id)
        except Exception:
            pass

        await interaction.response.send_message("✅ Your confession has been deleted and you can submit again.", ephemeral=True)

        # admin log for deletion
        try:
            log_channel = bot.get_channel(CONFESSION_LOG_CHANNEL_ID)
            if log_channel:
                del_embed = discord.Embed(title="🗑️ Confession Deleted", color=0x2f3136, timestamp=discord.utils.utcnow())
                del_embed.add_field(name="User", value=f"{interaction.user} (`{interaction.user.id}`)", inline=False)
                del_embed.add_field(name="Guild", value=f"{interaction.guild} (`{interaction.guild.id}`)", inline=False)
                await log_channel.send(embed=del_embed)
        except Exception:
            pass

class ConfessionPanelView(View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(ConfessButton())
        self.add_item(DeleteMyConfessionButton())

async def create_confession_panel(guild: discord.Guild):
    if guild is None:
        return None
    guild_id_str = str(guild.id)
    guild_data = confessions.setdefault("guilds", {}).setdefault(guild_id_str, {"channel_id": None, "panel_message_id": None})
    chan_id = guild_data.get("channel_id")
    if not chan_id:
        return None
    ch = bot.get_channel(chan_id)
    if not ch:
        return None
    total = len(confessions.get("sent", {}).get(guild_id_str, {}))
    embed = discord.Embed(
        title="💌 Confessions",
        description=(
            "Share your thoughts, stories, or secrets — anonymously by default.\n\n"
            "Click **Confess** to open the submission form.\n"
            "If you want to reveal your name, choose 'no' when asked.\n\n"
            f"🧾 **Total Confessions:** {total}"
        ),
    )
    embed.set_footer(text="Confession System • Anonymous by default")
    embed.timestamp = discord.utils.utcnow()
    msg = await ch.send(embed=embed, view=ConfessionPanelView())
    return msg

async def refresh_confession_panel(guild_id: int):
    guild_id_str = str(guild_id)
    guild_data = confessions.setdefault("guilds", {}).setdefault(guild_id_str, {"channel_id": None, "panel_message_id": None})
    old_msg_id = guild_data.get("panel_message_id")
    chan_id = guild_data.get("channel_id")
    if not chan_id:
        return
    ch = bot.get_channel(chan_id)
    if not ch:
        return
    if old_msg_id:
        try:
            old = await ch.fetch_message(old_msg_id)
            if old and old.author == bot.user:
                await old.delete()
        except Exception:
            pass
    guild = bot.get_guild(guild_id)
    if not guild:
        return
    new_msg = await create_confession_panel(guild)
    if new_msg:
        confessions.setdefault("guilds", {})
        confessions["guilds"].setdefault(guild_id_str, {})["panel_message_id"] = new_msg.id
        confessions["guilds"][guild_id_str]["channel_id"] = ch.id
        save_json(CONFESSIONS_FILE, confessions)

@bot.command(name="confessionset")
@commands.has_permissions(administrator=True)
async def cmd_confessionset(ctx: commands.Context, channel: discord.TextChannel):
    guild_id_str = str(ctx.guild.id)
    confessions.setdefault("guilds", {})
    confessions["guilds"].setdefault(guild_id_str, {})["channel_id"] = channel.id
    save_json(CONFESSIONS_FILE, confessions)
    await refresh_confession_panel(ctx.guild.id)
    await ctx.reply(f"✅ Confession channel set to {channel.mention} and panel posted.")

@bot.command(name="confessionpanel")
@commands.has_permissions(administrator=True)
async def cmd_confessionpanel(ctx: commands.Context):
    guild_id_str = str(ctx.guild.id)
    guild_data = confessions.get("guilds", {}).get(guild_id_str, {})
    if not guild_data or not guild_data.get("channel_id"):
        await ctx.reply("❌ Confession channel is not configured. Use `.confessionset #channel` first.")
        return
    await refresh_confession_panel(ctx.guild.id)
    await ctx.reply("✅ Confession panel refreshed.")

@bot.command(name="confessionreset")
@commands.has_permissions(administrator=True)
async def cmd_confessionreset(ctx: commands.Context, member: discord.Member):
    guild_id_str = str(ctx.guild.id)
    user_id_str = str(member.id)
    if guild_id_str in confessions.get("sent", {}) and user_id_str in confessions["sent"][guild_id_str]:
        rec = confessions["sent"][guild_id_str].pop(user_id_str, None)
        save_json(CONFESSIONS_FILE, confessions)
        if rec:
            try:
                ch = bot.get_channel(confessions.get("guilds", {}).get(guild_id_str, {}).get("channel_id"))
                if ch:
                    msg = await ch.fetch_message(rec["message_id"])
                    await msg.delete()
            except Exception:
                pass
        await ctx.reply(f"✅ Reset confession for {member.mention}. They can now submit again.")
    else:
        await ctx.reply("⚠️ That user has no recorded confession.")

@bot.command(name="confessionstatus")
@commands.has_permissions(administrator=True)
async def cmd_confessionstatus(ctx: commands.Context):
    guild_id_str = str(ctx.guild.id)
    guild_data = confessions.get("guilds", {}).get(guild_id_str, {})
    chan_id = guild_data.get("channel_id") if guild_data else None
    total = 0
    guild_map = confessions.get("sent", {}).get(guild_id_str, {})
    if guild_map:
        total = len(guild_map)
    await ctx.reply(f"📌 Confession channel: {('<#%s>' % chan_id) if chan_id else 'Not set'}\n🧾 Total confessions (this guild): {total}")

# ---------- Setup: invite log, modlog, autokick ----------
@bot.group(name="setup", invoke_without_command=True)
async def setup_group(ctx: commands.Context):
    await ctx.send("Usage: .setup invitelog #channel | .setup modlog #channel | .setup autokick ...")

@setup_group.command(name="invitelog")
@commands.has_permissions(administrator=True)
async def setup_invitelog(ctx: commands.Context, channel: discord.TextChannel):
    gid = str(ctx.guild.id)
    config.setdefault("invite_log_channel", {})[gid] = channel.id
    save_json(CONFIG_FILE, config)
    try:
        invite_cache[gid] = {inv.code: inv.uses for inv in await ctx.guild.invites()}
    except Exception:
        invite_cache[gid] = {}
    await ctx.reply(f"✅ Invite log channel set to {channel.mention}.")

@setup_group.command(name="modlog")
@commands.has_permissions(administrator=True)
async def setup_modlog(ctx: commands.Context, channel: discord.TextChannel):
    gid = str(ctx.guild.id)
    config.setdefault("mod_log_channel", {})[gid] = channel.id
    save_json(CONFIG_FILE, config)
    await ctx.reply(f"✅ Mod log channel set to {channel.mention}.")

# autokick control
@setup_group.group(name="autokick", invoke_without_command=True)
@commands.has_permissions(administrator=True)
async def setup_autokick(ctx: commands.Context):
    await ctx.send("Usage: .setup autokick toggle|setword|removeword|minage|status")

@setup_autokick.command(name="toggle")
@commands.has_permissions(administrator=True)
async def autokick_toggle(ctx: commands.Context, on: Optional[bool] = None):
    gid = str(ctx.guild.id)
    cfg = config.setdefault("autokick", {}).setdefault(gid, {"enabled": False, "min_age_hours": 0, "banned_words": []})
    if on is None:
        cfg["enabled"] = not cfg.get("enabled", False)
    else:
        cfg["enabled"] = bool(on)
    save_json(CONFIG_FILE, config)
    await ctx.reply(f"Autokick enabled: {cfg['enabled']}")

@setup_autokick.command(name="setword")
@commands.has_permissions(administrator=True)
async def autokick_setword(ctx: commands.Context, *, word: str):
    gid = str(ctx.guild.id)
    cfg = config.setdefault("autokick", {}).setdefault(gid, {"enabled": False, "min_age_hours": 0, "banned_words": []})
    if word.lower() not in [w.lower() for w in cfg["banned_words"]]:
        cfg["banned_words"].append(word)
        save_json(CONFIG_FILE, config)
    await ctx.reply(f"Added autokick word: `{word}`")

@setup_autokick.command(name="removeword")
@commands.has_permissions(administrator=True)
async def autokick_removeword(ctx: commands.Context, *, word: str):
    gid = str(ctx.guild.id)
    cfg = config.setdefault("autokick", {}).setdefault(gid, {"enabled": False, "min_age_hours": 0, "banned_words": []})
    cfg["banned_words"] = [w for w in cfg["banned_words"] if w.lower() != word.lower()]
    save_json(CONFIG_FILE, config)
    await ctx.reply(f"Removed autokick word: `{word}`")

@setup_autokick.command(name="minage")
@commands.has_permissions(administrator=True)
async def autokick_minage(ctx: commands.Context, hours: int):
    gid = str(ctx.guild.id)
    cfg = config.setdefault("autokick", {}).setdefault(gid, {"enabled": False, "min_age_hours": 0, "banned_words": []})
    cfg["min_age_hours"] = max(0, int(hours))
    save_json(CONFIG_FILE, config)
    await ctx.reply(f"Set autokick minimum account age to {cfg['min_age_hours']} hours.")

@setup_autokick.command(name="status")
@commands.has_permissions(administrator=True)
async def autokick_status(ctx: commands.Context):
    gid = str(ctx.guild.id)
    cfg = config.setdefault("autokick", {}).setdefault(gid, {"enabled": False, "min_age_hours": 0, "banned_words": []})
    await ctx.reply(f"Autokick: enabled={cfg['enabled']}, min_age_hours={cfg['min_age_hours']}, banned_words={cfg['banned_words']}")

# ---------- Commands list ----------
@bot.command(name="cmds")
async def cmd_cmds(ctx: commands.Context):
    prefix = config.get("prefix", DEFAULT_PREFIX)
    lines = [
        f"**Commands (prefix `{prefix}`)**",
        f"`{prefix}giveaway #channel <duration> <winners> <prize> [@otherhost] [@rigged]` — start giveaway (owner/admin)",
        f"`{prefix}gend <message_id>` — end giveaway early (admin)",
        f"`{prefix}resume_giveaways` — resume scheduled giveaways (owner/admin)",
        f"`{prefix}reroll <message_id> [@winner]` — reroll giveaway (owner/admin)",
        f"`{prefix}my_giveaways` — list your giveaways",
        f"`{prefix}confessionset #channel` — set confession channel (admin)",
        f"`{prefix}confessionpanel` — refresh confession panel (admin)",
        f"`{prefix}confessionreset @user` — reset user's confession (admin)",
        f"`{prefix}confessionstatus` — show confession counts (admin)",
        f"`{prefix}autoreply add/remove/list/cooldown` — autoreply config",
        f"`{prefix}autoping enable/disable/set` — autoping config",
        f"`{prefix}imagesonly add/remove/list` — images-only channels",
        f"`{prefix}reactionrole add/remove/list` — reaction role config",
        f"`{prefix}prefix <new>` — set command prefix (admin)",
        f"`{prefix}snipe` — show last deleted message",
        f"`{prefix}purge <n>` — bulk delete (manage_messages)",
        f"`{prefix}purgeuser <user> [amount] [#channel]` — delete a user's recent messages (manage_messages)",
        f"`{prefix}say #channel <message>` — have bot send a message (admins/mods)",
        f"`{prefix}setup invitelog #channel` — set invite logging channel (admin)",
        f"`{prefix}setup modlog #channel` — set moderation log channel (admin)",
        f"`{prefix}setup autokick ...` — autokick controls (admin)"
    ]
    await ctx.send("\n".join(lines))


@bot.event
async def on_member_join(member: discord.Member):
    guild_id = str(member.guild.id)

    # Fetch the autokick configuration for this guild
    auto_kick_conf = config.get("autokick", {}).get(guild_id, {})
    modlog_channel_id = config.get("mod_log_channel", {}).get(guild_id)

    # Prepare the data dict
    data = {
        "enabled": auto_kick_conf.get("enabled", False),
        "age_seconds": auto_kick_conf.get("min_age_hours", 0) * 3600,
        "word_list": auto_kick_conf.get("banned_words", [])
    }

    # Wait a bit to ensure display name is up-to-date
    await asyncio.sleep(2)

    # Re-fetch member info to ensure latest data
    try:
        member = await member.guild.fetch_member(member.id)
    except:
        pass

    # --- Account Age Check ---
    if data.get("age_seconds", 0) > 0:
        account_age = (datetime.utcnow().replace(tzinfo=timezone.utc) - member.created_at.replace(tzinfo=timezone.utc)).total_seconds()
        if account_age < data["age_seconds"]:
            try:
                await member.kick(reason="Auto-kick: Account too new")
                if modlog_channel_id:
                    ch = bot.get_channel(modlog_channel_id)
                    if ch:
                        embed = discord.Embed(title="🍼 Auto-Kick: Account Too New", color=0xffcc00, timestamp=discord.utils.utcnow())
                        embed.add_field(name="User", value=f"{member} (`{member.id}`)", inline=False)
                        embed.add_field(name="Account Age (hrs)", value=f"{account_age/3600:.2f}", inline=False)
                        embed.add_field(name="Reason", value="Account age below threshold", inline=False)
                        await ch.send(embed=embed)
            except:
                pass
            return

    # --- Username / Display Name Check ---
    if data.get("word_list"):
        username_lower = member.name.lower()
        display_lower = member.display_name.lower()
        for word in data["word_list"]:
            if word and (word in username_lower or word in display_lower):
                try:
                    await member.kick(reason=f"Auto-kick: Name contains banned word '{word}'")
                    if modlog_channel_id:
                        ch = bot.get_channel(modlog_channel_id)
                        if ch:
                            embed = discord.Embed(title="🚫 Auto-Kick: Banned Word Detected", color=0xff0000, timestamp=discord.utils.utcnow())
                            embed.add_field(name="User", value=f"{member} (`{member.id}`)", inline=False)
                            embed.add_field(name="Banned Word", value=word, inline=False)
                            embed.add_field(name="User Name", value=member.name, inline=False)
                            embed.add_field(name="Display Name", value=member.display_name, inline=False)
                            await ch.send(embed=embed)
                except:
                    pass
                break
# ---------- Run ----------
if __name__ == "__main__":
    if not TOKEN:
        print("❌ No DISCORD_BOT_TOKEN set in .env (DISCORD_BOT_TOKEN=your_token_here)")
        raise SystemExit(1)
    save_json(GIVEAWAY_FILE, giveaways)
    save_json(CONFESSIONS_FILE, confessions)
    save_json(CONFIG_FILE, config)
    save_json(REACTION_ROLES_FILE, reaction_roles)
    save_json(SNIPES_FILE, snipes)
    bot.run(TOKEN)