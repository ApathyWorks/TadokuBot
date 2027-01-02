# TadokuBot

A Discord bot that shows [tadoku.app](https://tadoku.app) contest leaderboards. Read-only: all
live scoring data comes from tadoku.app’s API. The bot does not modify Tadoku data
and keeps only a yearly snapshot of positive-score contest participants, alongside its settings.

## Commands

Run `/tadokubot` in Discord for this same list in-app. When the bot (re)starts, it also posts a
one-time "I'm online — run `/tadokubot`" pointer to each server's log-feed channel (or, failing
that, its alerts channel) — if neither is set, it stays quiet.

### General commands

Anyone can use these.

| Command | Description |
| --- | --- |
| `/tadokubot` | Lists all of the bot's commands (this table). |
| `/leaderboard [page] [language] [activity]` | Shows this server's configured contest leaderboard. Falls back to the latest official tadoku.app contest if nothing is configured. |
| `/card [username:<name>]` | Posts a **stats card** to the channel for everyone to see: the person's avatar, their place and score in this server's current contest, and their contest totals (characters, pages, comic pages, listening hours). With no `username` it shows your own card (you must have `/claim`ed a username first); `username` (their Tadoku display name) shows someone else's. The person must be on the current leaderboard (otherwise the bot says they aren't participating). |
| `/weeklycard [username:<name>]` | Like `/card`, but the place, score and totals cover only the **last 7 days** (a rolling window ending now). Says so when the person logged nothing in that window. |
| `/monthlycard [month] [username:<name>]` | Like `/card`, but scoped to a **calendar month of the current year** (defaults to the current month; pass `month`, e.g. `month:June`). Says so when the person logged nothing that month. |
| `/weeklyleaderboard` | Ranks everyone by points logged in the **last 7 days** of this server's current contest. Tallied from the contest's individual logs (the API's own leaderboard is cumulative), so it's a rolling window ending now. When the shame setting is on (default), it also appends a call-out of everyone who has points in the contest but logged nothing in the last 7 days. |
| `/monthlyleaderboard [month] [year]` | Like `/weeklyleaderboard`, but ranks points logged in a **calendar month**. With no arguments it shows the current month to date; pass `month` and/or `year` (e.g. `month:June year:2026`) to see a specific past month. Each defaults to the current one. Uses the same shame setting and call-out. |
| `/current_contest` | Shows which contest this server is currently configured to display. |
| `/claim username:<name>` | Links your Discord account to your tadoku.app username (the person must be on the current contest's leaderboard). One claim per member, and each username can be claimed only once. See [Discord ↔ Tadoku matching](#discord--tadoku-matching). |
| `/unclaim` | Removes the username you claimed, freeing it for anyone else. |
| `/unclaimedlist` | Lists the current contest's participants that nobody has claimed yet. |

### Admin commands (Manage Server)

These require the **Manage Server** permission — or membership in a role named in the optional
`ADMIN_ROLES` env var (see [Setup](#setup)). They're visible to everyone in the slash menu but
reject unauthorized users with an ephemeral message.

| Command | Description |
| --- | --- |
| `/set_second_contest contest:<search>` | Follow a separate output, creative and study contest in the live log channel. |
| `/set_contest contest:<search> [year]` | Picks the current contest, or schedules a future year’s contest without changing the active one. Includes contest-name autocomplete. |
| `/shame [enabled]` | Turns the shame call-out on `/weeklyleaderboard` and `/monthlyleaderboard` on or off for this server (default **on**). Run without `enabled` to see the current setting. |
| `/alerts on [channel]` / `/alerts off` / `/alerts status` | One switch for all automatic leaderboard posts. See [Scheduled alerts](#scheduled-alerts). |
| `/log on [channel]` / `/log off` / `/log status` | Live feed of new contest logs to a channel. See [Live log feed](#live-log-feed). |
| `/eoytest [year]` | Posts year reviews for participants with nonzero year points, full standings, and the top-three podium in this channel. Defaults to the current UTC year; does not advance automatic alert markers. |
| `/claimfor discordname:<member> tadokuname:<name>` | Links a selected Discord member to a Tadoku username on their behalf. Uses the same current-contest and uniqueness checks as `/claim`; existing claims are never overwritten. |
| `/autoclaim` | Bulk-links every current-contest participant to the Discord member of the same name. See [Discord ↔ Tadoku matching](#discord--tadoku-matching). |

## Scheduled alerts

`/alerts on channel:#somewhere` enables weekly, monthly, and year-end posts.
The daily top-logger spotlight is disabled, including for existing configurations.
All boundaries use **UTC**. The scheduler checks on the hour.

| Alert | When | Content |
| --- | --- | --- |
| Weekly | Monday 00:00 | Previous complete Monday–Sunday leaderboard with Logger of the Week. |
| Monthly | The 1st, 00:00 | The previous calendar month's leaderboard. |
| Year-end | January 1, 00:00 | Year-in-review cards, complete final standings, then the top-three podium. |

The automatic Monday leaderboard includes **Logger of the Week**, based on total
qualifying contest points during the previous Monday–Sunday (UTC). The winner's
avatar and points appear in their ranked row, followed by their three highest-scoring
titles. Equal totals share first place; tied winners share the heading without a
title breakdown. Backlog/deleted logs and confirmed departed linked members are
excluded. Weeks without a positive score produce no card. A delayed post within the
week uses the same completed week. `/weeklyleaderboard` and `/weeklycard` keep their
rolling seven-day windows and do not show the weekly award.

Automatic year-end reviews and their pings go to the log channel configured with
`/log on channel:#channel`; final standings and the podium go to the alerts channel.
The saved log channel is used even if live log polling is currently disabled.
If no log channel is configured or a channel cannot be reached, the year-end sequence
stays pending for a later hourly retry rather than sending reviews to the alerts channel.

The year-end sequence runs before other due alerts, in this order:

1. A personal review for each participant with nonzero points that year:
   characters, pages, comic pages, listening hours, year points, highest-scoring log
   (description and contest points), longest streak of consecutive UTC logging dates,
   most-logged title and its unit totals, and favorite media category plus counts.
2. **All participants** in the selected contest's cumulative leaderboard, including
   unlinked and departed members, split into preview-sized cards of six. Scores come directly
   from that contest's leaderboard; no other contest's points are added.
3. A large first-to-third podium with gold, silver, and bronze trim, Discord avatars,
   names, and points logged during the year that just ended in the selected contest.
   Equal scores are ordered by display name (then user ID). If fewer than three people
   logged, only those people appear; with no qualifying logs the podium is omitted.

Reviews and podium scores use only non-deleted logs from the selected contest created
in the relevant UTC calendar year. Backlog logs count for year-end statistics. They
never use cross-contest user history. Listening combines minute logs and time-tracked
sessions without double counting. Most-logged titles and media are chosen by **log
count**, not points. Titles use the existing title cleaner to group volume/episode
suffixes and case variants; tied titles use alphabetical order. Different units stay
separate. Media counts recognize anime, manga/comic, ln/novel, vn, game, and youtube;
a log with multiple matching tags counts in each category, and tied favorites are shown.
Unknown media tags are omitted from this breakdown. Avatars use `/claim` links, with a
placeholder when a link or avatar is unavailable.

`/eoytest [year]` (admin only) posts this entire sequence, including pings, to the
channel where it is run, regardless of the configured log and alerts channels.
With no year, it previews the current UTC year; use `/eoytest year:2026` after New Year
to review 2026. It does not change scheduled alert markers. Before each review, the bot pings the
linked Discord member if a live membership lookup confirms they are still in the server.
This also applies to automatic reviews. Unlinked users, departed members, and failed
membership lookups get a card without a ping. Successful pings are checkpointed separately
so retrying a failed card upload does not repeat the ping. It requires Send Messages
and Attach Files and may post many cards.

The automatic year-end sequence records each successful card and the selected contest
so a failure resumes on a later hourly tick, including after a restart. A crash between
Discord accepting a message and saving its checkpoint can still duplicate that card.
Card data is fetched again on retry; the participant archive described below is saved
once. Scan limits raise an error instead of publishing partial totals.

Weekly/monthly rankings exclude `backlog` tags (case-insensitive) and confirmed departed
linked members, and retain the optional inactivity callout. `/alerts off` disables
scheduled posts; `/alerts status` reports the channel. A newly enabled alert starts at
its next period boundary. Empty results produce no card. Tadoku failures retry on a
later tick; weekly/monthly Discord send failures retain the existing skip behavior.

## Annual participant archives and contest scheduling

Use `/set_contest contest:<next board> year:2027` during 2026 to schedule the next
contest. It saves a separate future assignment; the active 2026 contest, claims,
channels, and other settings remain intact. Omitting `year` or passing the current
UTC year changes the active contest immediately. Past years cannot be reassigned.
Running the command again for the same future year replaces only that assignment.
`/current_contest` shows the active contest and the scheduled years.

On the first hourly check after the UTC New Year boundary, the bot:

1. Reads **all** pages of the outgoing selected contest's cumulative leaderboard.
2. Archives everyone with a score **strictly greater than zero**, including unlinked
   users and departed members. Each entry contains their Tadoku user ID, display name,
   and contest score. Backlog points count. These are the selected contest's cumulative
   points, not cross-contest totals or the calendar-year review's log tally.
3. Finishes enabled year-end, weekly, and monthly recaps using the outgoing contest.
4. Activates the contest scheduled for the new year, if any. With no scheduled
   replacement, the same contest remains selected and tracking advances to the new year.

Archives live per server in `data/config.json` under
`yearly_participants["2026"].participants`, then `"2027"`, and so on. The enclosing
record stores the contest ID/title and capture time. A successful archive, including
an empty list, is never overwritten by a retry. Archiving and scheduled activation
also run when alerts are off. `/eoytest` neither archives users nor switches contests.

API failures leave the archive and activation pending. Missing channels or failed
recaps keep the outgoing contest active until a later successful hourly check;
completed cards and pings retain their existing retry checkpoints. A pending rollover
also prevents `/set_contest` from manually replacing the active contest before it is
archived and its recaps finish. Setting future assignments is still allowed.

Deploy before rollover to establish the outgoing year. Existing pins inherit their
last yearly-alert year when available; otherwise their first hourly check establishes
the current UTC year. After downtime, the archive records the outgoing board's live
scores when recovered; it cannot reconstruct an exact historical midnight snapshot.
If multiple scheduled years passed while offline, the latest due assignment activates;
unobserved intermediate years are not given invented archives. On a server with no
pinned contest, scheduling a future year first pins the current official contest so
that its outgoing board remains identifiable at midnight.

## Live log feed

`/log on channel:#somewhere` turns on a live feed of the server's current contest: every **1
minute** the bot reads the contest's event feed on tadoku.app and posts each newly submitted log —
who logged it, what they logged (activity, amount or tracked duration, title, language), and the
points — to the channel as an embed **card**, one per log, colour-coded by activity. Listening
totals combine legacy minute-unit logs with Tadoku's newer time-tracked listening sessions.

The channel stays in sync with tadoku.app. When a posted log is edited (title, amount, tags, or its
contest score), its card is edited in place — re-rendered with the log's and the logger's current
numbers — and the links beneath it follow. When a log is withdrawn from the contest or deleted, its
card and links are deleted. If someone deletes a card by hand, the bot stops following that log
instead of reposting it.

If the logger has linked their Discord account with [`/claim`](#discord--tadoku-matching), the log
instead posts as a rendered **profile card image** (dark-themed): their Discord avatar, their
**immersion stats since the start of 2026** (characters, pages, listening hours), and the log they
just made. Those totals are summed live from tadoku.app's per-user log history (from 2026 onward,
across every contest), so they reflect the member's real numbers — no local tally is kept. Unlinked
loggers get the plain embed card.

Admins can use `/set_second_contest` to follow a second board alongside the main
contest. Pick its name from autocomplete or enter its Tadoku ID. Check both
boards with `/current_contest`. The second board stays selected until replaced.
Both feeds use the same `/log on` channel and pause together with `/log off`.
The first poll starts from the latest event, with no backlog of old posts.
Only the main board drives rankings, year-end archives, and participation badges.

Second-board cards are red, including for unclaimed loggers. Their session points
and standings come from Tadoku. Time totals include only this contest’s logs.
Each session counts once, using the first matching category in this order.

- **Anki / SRS** includes `anki` and `srs`.
- **Creative** includes `creative`, `drawing`, and `mosha`.
- **Output** includes `tutoring`, `italki`, `pitch`, `writing`, `trpg`, and Speaking or Writing activities.
- **Study** covers remaining sessions, including `kanken` and `kuzushiji`.

Additional tags stay visible. Characters, sentences and pages appear separately
as writing totals without converting them to minutes or applying local weights.

The log card uses a midnight palette and an automatic UTC calendar-year accent,
a large two-line material title, prominent points earned, a framed full cover, and a
four-column strip of totals. Its data and scoring are unchanged. Missing covers use
the full title width; missing avatars show the logger’s initial. Stats-only commands
keep their compact layout.

Earned participation badges appear beneath the totals in ascending year order,
starting at 2026. Previous years come from this guild's saved positive-score
year-end rosters, matched by Tadoku user ID. The current year's badge appears
when the user's live score in that year's selected contest is greater than zero.
It is withheld while the outgoing year's rollover is pending or the live score
cannot be verified. Missing years are omitted, and long histories wrap onto extra
rows. Both the card accent and year badges share a repeating ten-color cycle:
2026 purple, 2027 green, then blue, amber, rose, cyan, peach, lime, orchid, and
periwinkle. The card accent advances each January 1 UTC for all activity types;
each earned badge keeps its year's color. The outer border also uses the annual
accent, and the upper-right pill displays the rendering date in UTC (the reset
timezone).

Weekly, monthly, and year-end ranking images share this midnight style, annual
accent border, and rounded rows with gold/silver/bronze trim for top-three ranks.
Closed-period recaps use the color for the year their reporting window ended in;
year-end standings, podiums, and personal reviews use the year being celebrated.
Ranking calculations, ties, weekly awards, notes, and channel routing are unchanged.
For chat previews, ranking images show at most six entries each (three on the
first weekly-award page to leave room for top titles). All ranked entries remain
included, and existing year-end checkpoints retain their original page boundaries.
Cards use larger, brighter secondary text and inset borders on a solid dark margin
so Discord's thumbnail resizing does not clip their outlines. Log titles omit URLs
from the image; the original links are still posted below the card.

The card is drawn with Pillow, including the material title (often Japanese) — the Docker image
installs `fonts-dejavu-core` and `fonts-noto-cjk` so both Latin and CJK render (a built-in font is
the fallback). The bot needs **Embed Links** permission for the plain embed cards and **Attach
Files** for the rendered profile-card images (in addition to View Channel / Send Messages).

Game-tagged logs look for covers in **IGDB → Steam → VNDB** order. IGDB covers
PC and console games and checks Japanese alternative/localized names when the
main title search misses. To enable it, register a **Confidential** application
in the [Twitch Developer Console](https://dev.twitch.tv/console/apps), use
`http://localhost` as its redirect URL, and set `IGDB_CLIENT_ID` and
`IGDB_CLIENT_SECRET` in `.env`. The bot obtains and renews its app token automatically;
no browser login is needed. Missing credentials or failed lookups fall through
to Steam, then VNDB. The `vn` tag (including `vn` + `game`) remains VNDB-only.

Add the `nsfw` tag to any log to replace its profile-card cover with
`images/anime-disgust.png`, overriding other media tags and cached covers.
Any HTTP(S) links in a log's description are posted beneath its card as clickable
links, regardless of tags (including logs with no tags). The `youtube` tag is no
longer required. For `nsfw` logs, these links remain clickable but their previews
are disabled, so Discord doesn't display thumbnails or playable previews.
The same replacement is automatic for IGDB erotic-themed games, VNDB-flagged covers, AniList adult titles
(anime, manga, books/light novels), MyAnimeList `gray`/`black` NSFW ratings, and
Google Books `MATURE` titles. This uses provider metadata, not image analysis;
missing ratings may leave a cover unfiltered, so use the explicit tag when needed.
If the replacement file is unavailable, the cover is omitted.

Right after the logs, the feed posts a **"moved up" card** whenever one of those logs pushes someone
up the contest's **top 20** — overtaking a rival (naming who they passed) or breaking into the top 20
from below — with their avatar and new rank. It compares the live top 20 against the previous poll's
positions, so the first check after enabling (or after `/set_contest` changes the contest) only sets a
baseline and posts nothing. At most a few cards fire per poll so a big reshuffle can't flood the feed.

Only logs submitted *after* the feed starts are posted (no backlog dump), including an existing log
that is submitted to the contest later. The bot remembers its place in the event feed and which
message belongs to which log, so after a restart it picks up exactly where it stopped, edits and
deletions made while it was offline included. A burst posts at most 20 logs per poll; the rest follow
on the next polls instead of being dropped. `/log off` stops it; turning it back on skips whatever
happened while it was off, but cards already posted keep following their logs. Switching contests
(`/set_contest`, or a new official round) starts the new contest from now and leaves the old
contest's cards as they are. `/log status` shows the channel. Defaults to the channel you run
`/log on` in, and the bot must be able to post there.

Tadoku or Discord failures leave the affected event pending for the next poll.
If posting a card succeeds but its links fail, the saved card is reused on retry.
After upgrading from the old feed, the first poll starts at the latest event;
older cards have no stored message IDs and cannot be updated. Initial activation
also seeds on the first poll, so submissions before that poll may be skipped.
Events that Tadoku makes visible late behind the saved cursor are not recovered
by this forward-only feed.

## Discord ↔ Tadoku matching

Leaderboards automatically omit linked participants who have left this Discord
server. This applies to `/leaderboard`, weekly/monthly rankings, daily spotlights,
and inactivity callouts. The final year-end standings include every current-board participant; personal reviews skip zero-point years. Membership is checked live when a
new leaderboard is generated; rejoining restores the participant on the next
post without reclaiming their name. Existing messages are not edited.
Their claim and Tadoku scores are preserved. Unlinked participants stay visible,
and temporary Discord lookup failures do not count as departures. No additional
privileged Discord intent is required.

The bot can remember which Discord member is which tadoku.app participant, per server. The mapping
is two-way unique: **each member claims at most one username, and each username is claimed by at most
one member** (matching is case- and whitespace-insensitive, like the leaderboard).

- **`/autoclaim`** (admin) does the bulk work: for every participant in the current contest it looks
  up a Discord member of the same name (username, nickname, or global name) and links them. It only
  pairs an *unambiguous* match — a name that matches zero or multiple members is skipped rather than
  guessed — and never overwrites an existing claim. The member lookup uses Discord's name search, so
  no privileged intents are required.
- **`/claim username`** is the manual fallback for anyone `/autoclaim` couldn't match (e.g. their
  Discord name differs from their Tadoku name). It refuses a username that isn't on the leaderboard,
  one already claimed by someone else, or a second claim by a member who already has one.
- **`/claimfor discordname:<member> tadokuname:<name>`** lets an admin select a server member in Discord’s member picker and claim their Tadoku name for them. For example: `/claimfor discordname:@Nick tadokuname:Ruby`. Replies are private to the admin. The member must unclaim first if they already have a link.
- **`/unclaim`** frees your username; **`/unclaimedlist`** shows who's still unmatched.

## Setup

1. Install dependencies:
   ```
   pip install -r requirements.txt
   ```
2. Create a Discord bot application in the [Discord Developer Portal](https://discord.com/developers/applications), copy its token, and under OAuth2 > URL Generator enable the `bot` and `applications.commands` scopes to generate an invite link. No privileged intents are needed.
3. Copy `.env.example` to `.env` and paste in the token:
   ```
   DISCORD_TOKEN=your_token_here
   ```
   Optionally, let extra roles run the admin commands (in addition to Manage Server) by naming them
   (comma-separated, case-insensitive) — changing this needs a restart:
   ```
   ADMIN_ROLES=Moderator,Officers
   ```
   Optionally, log in with Tadoku's native identity API. Set both credentials below,
   preferably for a dedicated bot account, or leave both blank for anonymous public reads.
   The bot signs in on first use and stores its `tadoku_session` cookie privately for reuse
   across restarts. Sessions last up to 30 days; expired sessions renew automatically.
   An API `401` refreshes the session and retries once; `403` does not trigger a login.
   ```
   TADOKU_EMAIL=bot@example.com
   TADOKU_PASSWORD=your_password
   ```
4. Run it:
   ```
   python main.py
   ```

Slash commands sync globally on startup — it can take a short while for Discord to propagate
new/changed commands to clients.

When upgrading from Kratos, keep the same Tadoku email/password and remove
`KRATOS_PUBLIC_URL` (it is ignored with a warning). Existing server settings and
claims need no migration. Old Kratos cookies cannot be reused.

Rejected credentials or login configuration errors pause sign-in until you correct
the settings and restart. Throttling pauses sign-in for at least 15 minutes, including
across restarts; transient failures back off from 30 seconds to 15 minutes. The bot
does not sign out on shutdown. Session persistence failures are logged, and the bot
continues using its in-memory session.

After deploying, verify a successful session lookup and an authenticated read, then
restart and confirm the stored session is reused without another sign-in. The first
authenticated use validates a restored session through `/api/internal/identity/session`.
No credentials or session cookies should be copied into diagnostic output.

## Local state

`data/config.json` stores a per-server mapping of settings: which
contest `/leaderboard` should display, whether the shame call-out is on, each server's alert
settings (enabled, target channel, and the last period posted for each of the weekly/monthly/yearly
alerts), the log-feed settings, the Discord-member ↔ Tadoku-username claims, future contest assignments,
and yearly participant archives. Contest data
(contest details, scores, rankings) is fetched live from
`https://tadoku.app/api/internal/immersion/`.

When authentication is enabled, `data/tadoku-session.json` also stores the cookie,
account email, expiry, and retry deadline (never the password). It is written atomically
with owner-only permissions, excluded from Git and Docker build context, and preserved
by the existing Docker data volume. Treat this file as a credential. Missing, invalid,
expired, or different-account sessions are replaced on the next successful login.

## Running tests

```
pip install -r requirements-dev.txt
pytest
```

The suite (`tests/`) covers `lib/tadoku_client.py` against a real local `aiohttp` test server
(no network calls, no mocking-library version drift), `lib/config_store.py`'s persistence logic,
and every cog's command/autocomplete logic by invoking their callbacks directly with a fake
`discord.Interaction` — no live Discord connection needed. The wrap-up scheduler is driven
directly with a fixed "now" (no reliance on the wall clock or a live loop). New features should
come with tests covering their behavior in the same style.
