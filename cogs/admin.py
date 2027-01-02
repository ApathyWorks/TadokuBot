"""Admin cog: commands for configuring per-server behaviour.

Slash commands:
  * ``/set_contest`` -- pin this server's ``/leaderboard`` to a specific
    contest (Manage Server permission required), with name autocomplete.
  * ``/current_contest`` -- report which contest is currently pinned.
  * ``/shame`` -- toggle (Manage Server) whether ``/weeklyleaderboard`` appends
    its call-out of members who have contest points but logged nothing this week.

Per-server settings are persisted via ``lib.config_store``; everything else is
looked up live from tadoku.app.
"""

from typing import Optional
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands

import lib.config_store as config_store
import lib.tadoku_client as tadoku
from lib.permissions import is_admin


class Admin(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def _contest_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        """Autocomplete callback for the ``contest`` argument of ``/set_contest``.

        Fetches the contest list from tadoku.app and offers those whose title
        contains what the admin has typed so far. Each choice shows a
        human-readable label but carries the contest *id* as its value, so the
        command receives an unambiguous id rather than a name to re-resolve.
        """
        try:
            contests = await tadoku.list_contests(self.bot.session, page_size=50)
        except tadoku.TadokuAPIError:
            # Autocomplete must never error out the UI; on failure just offer
            # nothing and let the admin type again in a moment.
            return []

        # Case-insensitive substring match against the contest title.
        current = current.lower()
        matches = [c for c in contests if current in c.get("title", "").lower()]

        return [
            app_commands.Choice(
                # Label: "Title (start – end)", truncated to Discord's 100-char
                # limit for choice names.
                name=f"{c['title']} ({c['contest_start']} – {c['contest_end']})"[:100],
                # Value: the contest id the command actually needs.
                value=c["id"],
            )
            # Discord allows at most 25 autocomplete choices.
            for c in matches[:25]
        ]

    @app_commands.command(
        name="set_contest",
        description="Set the current Tadoku contest or schedule one for a future year.",
    )
    @app_commands.describe(
        contest="Start typing a contest name to search.",
        year="Year to use this contest. A future year schedules it without changing the current contest.",
    )
    @app_commands.autocomplete(contest=_contest_autocomplete)
    # Only meaningful in a server (the pin is per-guild), never in DMs.
    @app_commands.guild_only()
    # Manage Server, or a role named in ADMIN_ROLES, may repin.
    @is_admin()
    async def set_contest(
        self, interaction: discord.Interaction, contest: str,
        year: app_commands.Range[int, 2000, 9998] | None = None,
    ):
        """Pin this server's leaderboard to the chosen contest id.

        ``contest`` is a contest id (supplied by the autocomplete above). We
        re-fetch the contest to (a) validate the id still exists and (b) get its
        canonical title to store and echo back.
        """
        # Defer ephemerally: the lookup is a network call, and the confirmation
        # only needs to be seen by the admin who ran it.
        await interaction.response.defer(ephemeral=True)
        try:
            contest_detail = await tadoku.get_contest(self.bot.session, contest)
        except tadoku.TadokuAPIError:
            # A 404 here means a stale/invalid id (e.g. typed by hand rather than
            # picked from autocomplete). Don't store anything.
            await interaction.followup.send(
                "❌ Couldn't find that contest on tadoku.app. Try picking one from the autocomplete list."
            )
            return

        current_year = datetime.now(timezone.utc).year
        target_year = current_year if year is None else year
        if target_year < current_year:
            await interaction.followup.send("Choose the current year or a future year; past years cannot be reassigned.")
            return
        active_year = config_store.get_contest_year(interaction.guild_id)
        if active_year is None and config_store.get_guild_contest(interaction.guild_id):
            period = config_store.get_guild_alert(interaction.guild_id, "yearly")["last_period"]
            active_year = config_store.initialize_contest_year(
                interaction.guild_id, min(current_year, period[0]) if period else current_year,
            )
        if target_year == current_year and active_year is not None and active_year < current_year:
            await interaction.followup.send(
                "The previous year's rollover is still pending. Let it finish before replacing the active contest."
            )
            return
        if target_year > current_year:
            # Establish the outgoing year now, including for existing legacy pins.
            # An unpinned server needs a stable outgoing contest across midnight.
            if config_store.get_guild_contest(interaction.guild_id) is None:
                try:
                    outgoing = await tadoku.get_latest_official_contest(self.bot.session)
                except tadoku.TadokuAPIError:
                    await interaction.followup.send("Couldn't resolve the current contest; please try again.")
                    return
                config_store.set_guild_contest(interaction.guild_id, outgoing["id"], outgoing["title"])
            config_store.initialize_contest_year(interaction.guild_id, current_year)
            config_store.schedule_guild_contest(
                interaction.guild_id, target_year, contest_detail["id"], contest_detail["title"],
            )
            await interaction.followup.send(
                f"✅ Scheduled **{contest_detail['title']}** for **{target_year}**. "
                "The current contest stays active until the UTC year rollover and its recap finish."
            )
            return

        # Persist the pin, storing the canonical title for later display.
        config_store.set_guild_contest(interaction.guild_id, contest_detail["id"], contest_detail["title"])
        config_store.initialize_contest_year(interaction.guild_id, current_year)
        await interaction.followup.send(
            f"✅ This server's `/leaderboard` now shows **{contest_detail['title']}**."
        )

    @app_commands.command(name="set_second_contest", description="Follow a second contest for output, creative work and study.")
    @app_commands.describe(contest="Start typing a contest name to search.")
    @app_commands.autocomplete(contest=_contest_autocomplete)
    @app_commands.guild_only()
    @is_admin()
    async def set_second_contest(self, interaction: discord.Interaction, contest: str):
        await interaction.response.defer(ephemeral=True)
        gid = interaction.guild_id
        try:
            board = await tadoku.get_contest(self.bot.session, contest)
            pin = config_store.get_guild_contest(gid)
            primary = pin["contest_id"] if pin else (await tadoku.get_latest_official_contest(self.bot.session))["id"]
        except tadoku.TadokuAPIError:
            await interaction.followup.send("Couldn't verify the contests on Tadoku. Please try again.")
            return
        if board["id"] == primary:
            await interaction.followup.send("Choose a different contest from the main board.")
            return
        config_store.set_second_contest(gid, board["id"], board["title"])
        await interaction.followup.send(
            f"Second contest set to **{board['title']}**. New logs will appear in red "
            "in the shared log channel when the feed is enabled with `/log on`."
        )

    @app_commands.command(
        name="current_contest",
        description="Show which tadoku.app contest this server's /leaderboard is currently set to.",
    )
    @app_commands.guild_only()
    async def current_contest(self, interaction: discord.Interaction):
        """Report the server's pinned contest, or the fallback behaviour if none.

        Read-only and available to everyone; the reply is ephemeral to avoid
        cluttering the channel.
        """
        configured = config_store.get_guild_contest(interaction.guild_id)
        scheduled = config_store.get_scheduled_contests(interaction.guild_id)
        schedule_text = "".join(
            f"\nScheduled for {year}: **{entry['contest_title']}**."
            for year, entry in sorted(scheduled.items())
        )
        second = config_store.get_second_contest(interaction.guild_id)
        if second:
            schedule_text += f"\nSecond contest: **{second['title']}**."
        if configured:
            # A contest is pinned -- name it (title comes straight from the store,
            # no API call needed).
            await interaction.response.send_message(
                f"This server's `/leaderboard` is set to **{configured['contest_title']}**. "
                f"Use `/set_contest` to change it.{schedule_text}",
                ephemeral=True,
            )
        else:
            # Nothing pinned -- explain the latest-official fallback.
            await interaction.response.send_message(
                "No contest configured for this server yet — `/leaderboard` falls back to the "
                "latest official tadoku.app contest. Use `/set_contest` to pick a specific one." + schedule_text,
                ephemeral=True,
            )

    @app_commands.command(
        name="shame",
        description="Toggle /weeklyleaderboard's call-out of members who logged nothing this week.",
    )
    @app_commands.describe(
        enabled="On adds the shame list to /weeklyleaderboard; off hides it. Omit to see the current setting.",
    )
    @app_commands.guild_only()
    # Server-wide behaviour change, so gate it like /set_contest.
    @is_admin()
    async def shame(self, interaction: discord.Interaction, enabled: Optional[bool] = None):
        """Turn this server's ``/weeklyleaderboard`` shame list on or off.

        With no ``enabled`` argument this just reports the current setting; pass
        ``True``/``False`` to change it. The setting defaults to on. Purely local
        state, so no defer/network call -- reply immediately and ephemerally.
        """
        if enabled is None:
            # No argument: report the current state without changing anything.
            current = config_store.get_guild_shame(interaction.guild_id)
            state = "on" if current else "off"
            await interaction.response.send_message(
                f"The `/weeklyleaderboard` shame list is currently **{state}** for this server. "
                "Use `/shame enabled:True` or `/shame enabled:False` to change it.",
                ephemeral=True,
            )
            return

        config_store.set_guild_shame(interaction.guild_id, enabled)
        state = "on" if enabled else "off"
        await interaction.response.send_message(
            f"✅ The `/weeklyleaderboard` shame list is now **{state}** for this server.",
            ephemeral=True,
        )


async def setup(bot: commands.Bot) -> None:
    """discord.py extension entry point; called by ``load_extension``."""
    await bot.add_cog(Admin(bot))
