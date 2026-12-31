"""UTC hourly scheduler for weekly, monthly and year-end posts.

Daily spotlights are retired. At the year boundary, publish personal reviews,
complete selected-contest standings, and the podium before other alerts.
Year-end sends checkpoint after each successful card and retry on failure.
"""

import io
import logging
from datetime import datetime, time, timedelta, timezone
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

import cogs.leaderboard as leaderboard
from cogs.year_end import send_sequence
import lib.config_store as config_store
from lib import contest_rollover
import lib.leaderboard_card as leaderboard_card
import lib.tadoku_client as tadoku
from lib.permissions import is_admin

_log = logging.getLogger(__name__)

# When the scheduler wakes to check whether a period has rolled over: every hour,
# **on** the hour, in UTC (discord.py reads naive times as UTC -- which is also
# tadoku.app's own clock, so these are the same boundaries the site's days roll
# over on). Anchoring to the wall clock rather than an interval is what makes a
# wrap-up land at 00:00 sharp instead of at whatever minute past the hour the bot
# happened to start on. The remaining 23 ticks cost nothing (last_period makes
# them no-ops) and are what lets a wrap-up still go out if the bot was down at
# midnight.
CHECK_TIMES = [time(hour=hour) for hour in range(24)]


def _period_key(kind: str, now: datetime) -> list[int]:
    """Identify the calendar period ``now`` falls in for the given alert kind.

    Daily uses the calendar date (advances at midnight); weekly uses the ISO
    year+week (advances every Monday); monthly uses year+month (advances on the
    1st); yearly uses the year alone (advances on Jan 1). Returned as a plain list
    so it round-trips through JSON and compares by value against the stored
    ``last_period``.
    """
    if kind == "daily":
        return [now.year, now.month, now.day]
    if kind == "weekly":
        iso = now.isocalendar()
        return [iso[0], iso[1]]
    if kind == "yearly":
        return [now.year]
    return [now.year, now.month]


def _window_for(kind: str, now: datetime) -> tuple[datetime, datetime, str, str]:
    """Use the last complete UTC week or month, even on a late retry."""
    now = now.astimezone(timezone.utc)
    if kind == "weekly":
        monday = now.date() - timedelta(days=now.weekday())
        until = datetime.combine(monday, time.min, tzinfo=timezone.utc)
        cutoff = until - timedelta(weeks=1)
        sunday = until - timedelta(days=1)
        label = f"{cutoff:%d %b %Y} – {sunday:%d %b %Y}"
        return cutoff, until, label, "the week"
    # Monthly: the month before the one ``now`` sits in.
    prev_year, prev_month = (now.year - 1, 12) if now.month == 1 else (now.year, now.month - 1)
    cutoff = datetime(prev_year, prev_month, 1, tzinfo=timezone.utc)
    until = datetime(now.year, now.month, 1, tzinfo=timezone.utc)
    label = cutoff.strftime("%B %Y")
    return cutoff, until, label, label


def _previous_day_start(now: datetime) -> datetime:
    """UTC midnight at the start of the day before ``now`` -- the day that just
    ended when the daily alert fires just after midnight."""
    now = now.astimezone(timezone.utc)
    return datetime(now.year, now.month, now.day, tzinfo=timezone.utc) - timedelta(days=1)


class Alerts(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        """Start the background scheduler when the cog is added to the bot.

        Done here (not in ``__init__``) so simply constructing the cog -- as the
        tests do -- doesn't spin up a live loop; only a real ``add_cog`` does.
        """
        self.check_alerts.start()

    async def cog_unload(self) -> None:
        """Stop the scheduler when the cog is unloaded/bot shuts down."""
        self.check_alerts.cancel()

    # -- scheduler ----------------------------------------------------------

    @tasks.loop(time=CHECK_TIMES)
    async def check_alerts(self) -> None:
        """On-the-hour tick: post any wrap-ups whose period has rolled over."""
        await self._run_due_alerts(datetime.now(timezone.utc))

    @check_alerts.before_loop
    async def _before_check_alerts(self) -> None:
        # Don't touch channels until the gateway connection is up.
        await self.bot.wait_until_ready()

    async def _run_due_alerts(self, now: datetime) -> None:
        """Post every enabled wrap-up that hasn't yet fired for its current period.

        Pulled out of the loop body so tests can drive it directly with a fixed
        ``now``. Each guild/kind is independent; one failing never blocks the
        others.
        """
        now = now.astimezone(timezone.utc)
        guild_ids = set(config_store.guilds_with_alerts()) | set(config_store.guilds_with_contest_pins())
        for guild_id in sorted(guild_ids):
            try:
                rollover_pending = await contest_rollover.prepare(self.bot, guild_id, now)
            except Exception:
                _log.exception("Contest archive failed for guild %s; retaining outgoing contest", guild_id)
                continue
            complete = True
            for kind in ("yearly", "weekly", "monthly"):
                try:
                    await self._maybe_post(guild_id, kind, now)
                    settings = config_store.get_guild_alert(guild_id, kind)
                    if settings["enabled"] and settings["last_period"] != _period_key(kind, now):
                        complete = False
                except Exception:  # one bad guild mustn't stop the rest
                    complete = False
                    _log.exception("Wrap-up (%s) failed for guild %s", kind, guild_id)
            if rollover_pending and complete:
                try:
                    config_store.activate_scheduled_contest(guild_id, now.year)
                except Exception:
                    _log.exception("Contest activation failed for guild %s; will retry", guild_id)

    async def _maybe_post(self, guild_id: int, kind: str, now: datetime) -> None:
        """Post the ``kind`` wrap-up for one guild if it's due, then mark it done.

        "Due" means the alert is enabled and the current calendar period differs
        from the last one posted. On a tadoku.app failure we leave ``last_period``
        untouched so the next tick retries; otherwise (posted, or nothing to
        post) we advance it so the wrap-up fires exactly once per period.
        """
        if kind == "daily":
            return  # Daily spotlight retired, including previously enabled configurations.
        settings = config_store.get_guild_alert(guild_id, kind)
        if not settings["enabled"]:
            return

        period = _period_key(kind, now)
        if settings["last_period"] is None:
            # Never posted: start from the next boundary rather than recapping a
            # period nobody was told to expect (see the module docstring).
            config_store.set_guild_alert(guild_id, kind, last_period=period)
            return
        if settings["last_period"] == period:
            return  # already handled this day/week/month/year

        if kind == "yearly":
            channel = self.bot.get_channel(settings["channel_id"])
            if channel is None:
                channel = await self.bot.fetch_channel(settings["channel_id"])
            log_channel_id = config_store.get_guild_logfeed(guild_id)["channel_id"]
            if log_channel_id is None:
                _log.warning("Year-end for guild %s: configure a log channel before posting reviews", guild_id)
                return
            review_channel = self.bot.get_channel(log_channel_id)
            if review_channel is None:
                review_channel = await self.bot.fetch_channel(log_channel_id)
            await send_sequence(
                self.bot, guild_id, channel, now.year - 1,
                checkpoint=True, review_channel=review_channel,
            )
            config_store.set_guild_alert(guild_id, kind, last_period=period)
            return

        render = leaderboard_card.render
        filename = "leaderboard.png"
        try:
            cutoff, until, title_suffix, window_phrase = _window_for(kind, now)
            _contest, card = await leaderboard.build_period_leaderboard_card(
                self.bot,
                guild_id,
                cutoff=cutoff,
                until=until,
                title_suffix=title_suffix,
                window_phrase=window_phrase,
                exclude_backlog=True,  # weekly and monthly recaps
                logger_of_week=kind == "weekly",
            )
        except tadoku.TadokuAPIError:
            # Transient (or contest gone): don't advance last_period, so we retry.
            _log.warning(
                "Wrap-up (%s) for guild %s: tadoku.app lookup failed; will retry", kind, guild_id
            )
            return

        if card is not None:
            for page in leaderboard_card.preview_pages(card):
                png = await render(page)
                await self._post(guild_id, settings["channel_id"], png, filename=filename)
        # Advance the marker whether we posted or there was simply nothing to
        # post, so an empty period doesn't get re-checked every hour.
        config_store.set_guild_alert(guild_id, kind, last_period=period)

    async def _post(
        self, guild_id: int, channel_id: Optional[int], png: bytes, filename: str = "leaderboard.png"
    ) -> None:
        """Send the rendered card ``png`` (as ``filename``) to the configured
        channel, tolerating a missing channel.

        A channel that's been deleted or that the bot can no longer see/post to
        is logged and skipped rather than raised -- the wrap-up for that period
        is simply lost (the caller has already advanced ``last_period``).
        """
        if channel_id is None:
            return
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except discord.HTTPException:
                _log.warning("Wrap-up for guild %s: channel %s not found", guild_id, channel_id)
                return
        try:
            await channel.send(file=discord.File(io.BytesIO(png), filename=filename))
        except discord.HTTPException:
            _log.warning(
                "Wrap-up for guild %s: couldn't post to channel %s", guild_id, channel_id
            )

    # -- admin commands -----------------------------------------------------

    def _set_all_alerts(self, guild_id: int, enabled: bool, channel_id: Optional[int] = None) -> None:
        """Apply the same on/off (+ channel) to every alert kind for a guild.

        On enable, each kind's ``last_period`` is seeded to the current period so
        the first post lands at that kind's *next* boundary (midnight / Monday /
        the 1st / Jan 1) rather than immediately.
        """
        config_store.set_guild_alert(guild_id, "daily", enabled=False)
        now = datetime.now(timezone.utc)
        for kind in ("yearly", "weekly", "monthly"):
            if enabled:
                config_store.set_guild_alert(
                    guild_id,
                    kind,
                    enabled=True,
                    channel_id=channel_id,
                    last_period=_period_key(kind, now),
                )
            else:
                config_store.set_guild_alert(guild_id, kind, enabled=False)

    # Guild-only group. Access (Manage Server or an ADMIN_ROLES role) is enforced
    # at runtime by is_admin() on each subcommand -- not default_permissions,
    # which is static and can't express "OR a named role".
    alerts_group = app_commands.Group(
        name="alerts",
        description="Automatic weekly / monthly / year-end leaderboard posts.",
        guild_only=True,
    )

    @alerts_group.command(name="on", description="Turn on all leaderboard alerts, posting to a channel.")
    @app_commands.describe(channel="Channel to post the alerts in (defaults to this channel).")
    @is_admin()
    async def alerts_on(
        self, interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None
    ):
        """Enable the weekly, monthly and year-end alerts in one channel."""
        target = channel or interaction.channel
        # Refuse a channel the bot can't post in, so the admin finds out now
        # rather than from silence at the next boundary.
        if not target.permissions_for(interaction.guild.me).send_messages:
            await interaction.response.send_message(
                f"❌ I don't have permission to send messages in {target.mention}.",
                ephemeral=True,
            )
            return
        self._set_all_alerts(interaction.guild_id, enabled=True, channel_id=target.id)
        await interaction.response.send_message(
            f"✅ Alerts are **on** in {target.mention}: "
            "Logger of the Week and standings (Mondays), the monthly wrap-up (the 1st), and the year-end recap "
            "(Jan 1), all at 00:00 UTC — tadoku.app's own day boundary.",
            ephemeral=True,
        )

    @alerts_group.command(name="off", description="Turn off all leaderboard alerts for this server.")
    @is_admin()
    async def alerts_off(self, interaction: discord.Interaction):
        """Disable every alert (the contest pin and shame setting are untouched)."""
        self._set_all_alerts(interaction.guild_id, enabled=False)
        await interaction.response.send_message("✅ Alerts are now **off**.", ephemeral=True)

    @alerts_group.command(name="status", description="Show whether alerts are on, and where.")
    @is_admin()
    async def alerts_status(self, interaction: discord.Interaction):
        """Report whether alerts are enabled and which channel they post to."""
        # All kinds share one switch/channel, so the weekly setting is representative.
        settings = config_store.get_guild_alert(interaction.guild_id, "weekly")
        if settings["enabled"] and settings["channel_id"]:
            await interaction.response.send_message(
                f"Alerts are **on**, posting to <#{settings['channel_id']}> "
                "(Logger of the Week, weekly standings, monthly and year-end).",
                ephemeral=True,
            )
        else:
            await interaction.response.send_message(
                "Alerts are **off**. Use `/alerts on` to enable them.", ephemeral=True
            )


async def setup(bot: commands.Bot) -> None:
    """discord.py extension entry point; called by ``load_extension``."""
    await bot.add_cog(Alerts(bot))
