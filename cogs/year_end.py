"""One shared year-end sequence for the scheduler and the admin preview."""
import io
from collections import defaultdict
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands

from cogs import leaderboard
from lib import config_store, tadoku_client as tadoku, leaderboard_card, year_end_card
from lib.permissions import is_admin
from lib.year_review import summarize


async def collect(bot, guild_id, year, contest_id=None):
    contest = (await tadoku.get_contest(bot.session, contest_id) if contest_id
               else await leaderboard._resolve_contest(bot, guild_id))
    entries = []
    seen = set()
    for page in range(leaderboard.MAX_LOOKUP_PAGES):
        data = await tadoku.get_contest_leaderboard(bot.session, contest["id"], page=page, page_size=100)
        batch = data.get("entries", [])
        for entry in batch:
            if entry["user_id"] not in seen:
                entries.append(entry)
                seen.add(entry["user_id"])
        if len(batch) < 100 or (page + 1) * 100 >= data.get("total_size", float("inf")):
            break
    else:
        raise tadoku.TadokuAPIError("Year-end leaderboard exceeds scan limit")
    logs = defaultdict(list)
    start = datetime(year, 1, 1, tzinfo=timezone.utc)
    end = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
    # Explicitly fail on the safety cap rather than publishing partial totals.
    for page in range(leaderboard.MAX_LOG_PAGES):
        batch = await tadoku.list_contest_logs(bot.session, contest["id"], page=page, page_size=100)
        done = len(batch) < 100
        for log in batch:
            created = leaderboard._parse_timestamp(log["created_at"])
            if created < start:
                done = True
            if start <= created < end and not log.get("deleted"):
                logs[log["user_id"]].append(log)
        if done:
            break
    else:
        raise tadoku.TadokuAPIError("Year-end logs exceed scan limit")
    rows = [dict(leaderboard._card_entry(e), user_id=e["user_id"]) for e in entries]
    await leaderboard._attach_avatars(bot, guild_id, rows)
    reviews = {row["user_id"]: summarize(logs[row["user_id"]], leaderboard._parse_timestamp) for row in rows}
    return contest, rows, reviews


async def send_sequence(bot, guild_id, channel, year, *, checkpoint=False, review_channel=None):
    """Send reviews to their channel, then standings/podium to the main channel.

    Without a separate review channel (the admin preview), everything stays here.
    """
    review_channel = channel if review_channel is None else review_channel
    settings = config_store.get_guild_alert(guild_id, "yearly")
    progress = settings.get("year_end_progress") or {}
    if not checkpoint or progress.get("year") != year:
        progress = {"year": year, "sent": []}
    contest, rows, reviews = await collect(bot, guild_id, year, progress.get("contest_id"))
    if not rows:
        return 0
    progress["contest_id"] = contest["id"]
    # An in-flight recap keeps its original page boundaries across an upgrade.
    page_size = progress.setdefault(
        "standings_page_size", 20 if any(key.startswith("standings-") for key in progress["sent"])
        else leaderboard_card.PREVIEW_ROWS,
    )
    if checkpoint:
        config_store.set_guild_alert(guild_id, "yearly", year_end_progress=progress)
    podium = sorted((r for r in rows if reviews[r["user_id"]]["count"]),
                    key=lambda r: (-reviews[r["user_id"]]["points"], r["name"].casefold(), r["user_id"]))[:3]
    jobs = []
    review_names = {}
    for row in rows:
        if reviews[row["user_id"]]["points"] == 0:
            continue
        key = f"review-{row['user_id']}"
        review_names[key] = row["name"]
        jobs.append((key, year_end_card.render_review,
                     (contest["title"], year, row, reviews[row["user_id"]])))
    for offset in range(0, len(rows), page_size):
        card = leaderboard_card.LeaderboardCard(
            title=contest["title"], subtitle="Final Standings",
            entries=rows[offset:offset + page_size], accent="gold", theme_year=year,
            footer=f"{offset + 1}–{min(offset + page_size, len(rows))} of {len(rows)} participants · selected contest totals")
        jobs.append((f"standings-{offset // page_size + 1}", leaderboard_card.render, (card,)))
    if podium:
        jobs.append(("podium", year_end_card.render_podium, (contest["title"], year, podium, reviews)))

    def mark_sent(key):
        progress["sent"].append(key)
        if checkpoint:
            config_store.set_guild_alert(guild_id, "yearly", year_end_progress=progress)

    sent = 0
    for key, render, args in jobs:
        if key in progress["sent"]:
            continue
        target = review_channel if key in review_names else channel
        png = await render(*args)
        ping_key = f"ping-{key}"
        if key in review_names and ping_key not in progress["sent"]:
            member = await _review_member(bot, guild_id, review_names[key])
            if member is not None:
                await target.send(
                    f"<@{member.id}>",
                    allowed_mentions=discord.AllowedMentions(
                        everyone=False, roles=False, users=[member], replied_user=False
                    ),
                )
                # Save independently so a failed card upload won't ping twice on retry.
                mark_sent(ping_key)
        await target.send(file=discord.File(io.BytesIO(png), filename=f"{key}.png"))
        sent += 1
        mark_sent(key)
    return sent


async def _review_member(bot, guild_id, name):
    """Resolve a claimed user and confirm live membership before pinging them."""
    claims = config_store.get_guild_claims(guild_id)
    uid = next((int(uid) for uid, claimed in claims.items()
                if leaderboard._normalize_name(claimed) == leaderboard._normalize_name(name)), None)
    if uid is None:
        return None
    guild = bot.get_guild(guild_id)
    if guild is None:
        return None
    try:
        return await guild.fetch_member(uid)
    except discord.HTTPException:
        # Unknown or departed members still get a card, without a ping.
        return None


class YearEnd(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.running = set()

    @app_commands.command(name="eoytest", description="Post year reviews, full standings, then the top-three podium here.")
    @app_commands.describe(year="Year to review (defaults to the current UTC year).")
    @app_commands.guild_only()
    @is_admin()
    async def eoytest(self, interaction, year: app_commands.Range[int, 2000, 9998] | None = None):
        if interaction.guild_id in self.running:
            await interaction.response.send_message("A year-end preview is already running here.", ephemeral=True)
            return
        perms = interaction.channel.permissions_for(interaction.guild.me)
        if not (perms.send_messages and perms.attach_files):
            await interaction.response.send_message("I need Send Messages and Attach Files in this channel.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        self.running.add(interaction.guild_id)
        try:
            count = await send_sequence(self.bot, interaction.guild_id, interaction.channel,
                                        year or datetime.now(timezone.utc).year)
            await interaction.followup.send(f"Year-end preview complete: {count} cards posted. Automatic alerts are unchanged.", ephemeral=True)
        finally:
            self.running.remove(interaction.guild_id)


async def setup(bot):
    await bot.add_cog(YearEnd(bot))
