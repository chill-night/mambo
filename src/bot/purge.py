import asyncio
import datetime as dt
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field

import discord
from discord import app_commands
from discord.ext import commands

logger = logging.getLogger("discord_logger")

# Discord refuses to bulk-delete messages that are older than 14 days. Deleting
# them one-by-one bypasses that restriction, but the per-channel DELETE bucket
# is only a handful of requests per few seconds, so deletes are spaced out.
DEFAULT_DELETE_DELAY = 1.0
PROGRESS_UPDATE_EVERY = 25
MAX_ERRORS_SHOWN = 10

MESSAGE_LINK_RE = re.compile(
    r"https?://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/channels/"
    r"(?P<guild_id>\d+)/(?P<channel_id>\d+)/(?P<message_id>\d+)"
)

ProgressCallback = Callable[["PurgeResult"], Awaitable[None]]


@dataclass(frozen=True)
class MessageLink:
    """A parsed Discord message link."""

    guild_id: int
    channel_id: int
    message_id: int


@dataclass
class PurgeResult:
    """Cumulative outcome of a purge run."""

    deleted: int = 0
    missing: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def processed(self) -> int:
        return self.deleted + self.missing + self.failed


def parse_datetime(value: str) -> dt.datetime:
    """Parse an ISO 8601 timestamp into a timezone-aware UTC datetime.

    Naive inputs are interpreted as UTC so behaviour does not depend on the
    host machine's timezone.
    """
    if value is None:
        raise ValueError("A timestamp is required.")

    text = value.strip()
    if not text:
        raise ValueError("A timestamp cannot be empty.")

    # ``datetime.fromisoformat`` did not accept a trailing ``Z`` before Python
    # 3.11, and the Docker image still runs 3.10.
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"

    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(
            f"Invalid timestamp '{value}'. Use ISO 8601, e.g. 2024-01-31T23:59:00."
        ) from exc

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)

    return parsed.astimezone(dt.timezone.utc)


def parse_message_link(value: str) -> MessageLink | None:
    """Parse a single Discord message link, returning ``None`` when invalid."""
    match = MESSAGE_LINK_RE.fullmatch((value or "").strip())
    if not match:
        return None
    return MessageLink(
        guild_id=int(match.group("guild_id")),
        channel_id=int(match.group("channel_id")),
        message_id=int(match.group("message_id")),
    )


def extract_message_links(text: str) -> list[MessageLink]:
    """Extract every valid Discord message link found in ``text``."""
    return [
        MessageLink(
            guild_id=int(match.group("guild_id")),
            channel_id=int(match.group("channel_id")),
            message_id=int(match.group("message_id")),
        )
        for match in MESSAGE_LINK_RE.finditer(text or "")
    ]


def dedupe_message_links(links: Sequence[MessageLink]) -> list[MessageLink]:
    """Remove duplicate links while preserving their original order."""
    seen: set[tuple[int, int, int]] = set()
    unique: list[MessageLink] = []

    for link in links:
        key = (link.guild_id, link.channel_id, link.message_id)
        if key in seen:
            continue
        seen.add(key)
        unique.append(link)

    return unique


async def delete_messages_sequential(
    messages: AsyncIterator[discord.Message] | Iterable[discord.Message],
    *,
    delay: float = DEFAULT_DELETE_DELAY,
    on_progress: ProgressCallback | None = None,
    progress_every: int = PROGRESS_UPDATE_EVERY,
) -> PurgeResult:
    """Delete messages one at a time, sleeping ``delay`` seconds between deletes.

    Deleting individually works for messages of any age, including those older
    than Discord's 14-day bulk-delete limit. Deletion errors are counted rather
    than raised so a single bad message cannot abort the whole run.
    """
    result = PurgeResult()

    async def _delete(message: discord.Message) -> None:
        # Only pause between deletes; the first delete must not wait.
        if delay > 0 and result.processed > 0:
            await asyncio.sleep(delay)

        try:
            await message.delete()
            result.deleted += 1
        except discord.NotFound:
            result.missing += 1
        except discord.Forbidden:
            result.failed += 1
            result.errors.append(f"Missing permission to delete message {message.id}.")
        except discord.HTTPException as exc:
            result.failed += 1
            result.errors.append(f"HTTP {exc.status} deleting message {message.id}.")

        if on_progress and result.processed % progress_every == 0:
            await on_progress(result)

    if hasattr(messages, "__aiter__"):
        async for message in messages:  # type: ignore[union-attr]
            await _delete(message)
    else:
        for message in messages:  # type: ignore[union-attr]
            await _delete(message)

    if on_progress:
        await on_progress(result)

    return result


async def collect_messages_from_links(
    guild: discord.Guild,
    links: Sequence[MessageLink],
) -> tuple[list[discord.Message], PurgeResult]:
    """Resolve message links into messages, folding failures into a result.

    Resolution failures are counted in the returned :class:`PurgeResult` so the
    final summary reports them alongside deletion outcomes instead of showing
    zero misses/failures.
    """
    messages: list[discord.Message] = []
    result = PurgeResult()
    seen: set[int] = set()

    for link in links:
        if link.guild_id != guild.id:
            result.failed += 1
            result.errors.append(f"Message {link.message_id} is not in this server.")
            continue

        if link.message_id in seen:
            continue
        seen.add(link.message_id)

        channel = guild.get_channel(link.channel_id)
        if channel is None:
            try:
                channel = await guild.fetch_channel(link.channel_id)
            except discord.HTTPException:
                result.failed += 1
                result.errors.append(f"Channel {link.channel_id} could not be found.")
                continue

        if not hasattr(channel, "fetch_message"):
            result.failed += 1
            result.errors.append(
                f"Channel {link.channel_id} does not support message lookup."
            )
            continue

        try:
            message = await channel.fetch_message(link.message_id)
        except discord.NotFound:
            result.missing += 1
            result.errors.append(
                f"Message {link.message_id} was not found (already deleted?)."
            )
            continue
        except discord.Forbidden:
            result.failed += 1
            result.errors.append(
                f"Missing permission to read message {link.message_id}."
            )
            continue
        except discord.HTTPException as exc:
            result.failed += 1
            result.errors.append(
                f"HTTP {exc.status} fetching message {link.message_id}."
            )
            continue

        messages.append(message)

    return messages, result


def _channel_permission_error(guild: discord.Guild, channel) -> str | None:
    """Return a message describing a missing permission, or ``None`` if fine."""
    me = guild.me
    if me is None:
        return "Could not resolve my server permissions."

    permissions = channel.permissions_for(me)
    mention = getattr(channel, "mention", str(channel))
    if not permissions.manage_messages:
        return f"I need the 'Manage Messages' permission in {mention}."
    if not permissions.read_message_history:
        return f"I need the 'Read Message History' permission in {mention}."
    return None


def _format_utc(value: dt.datetime) -> str:
    return value.astimezone(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _progress_text(result: PurgeResult) -> str:
    return (
        f"Deleting... {result.processed} processed "
        f"({result.deleted} deleted, {result.failed} failed, "
        f"{result.missing} already gone)."
    )


def _summary_text(result: PurgeResult, extra_errors: Sequence[str] = ()) -> str:
    lines = [
        "Purge complete.",
        f"Deleted: {result.deleted}",
        f"Already gone: {result.missing}",
        f"Failed: {result.failed}",
    ]

    all_errors = list(extra_errors) + result.errors
    if all_errors:
        shown = all_errors[:MAX_ERRORS_SHOWN]
        details = "\n".join(f"- {error}" for error in shown)
        if len(all_errors) > MAX_ERRORS_SHOWN:
            details += f"\n- ...and {len(all_errors) - MAX_ERRORS_SHOWN} more"
        lines.append(f"Issues:\n{details}")

    return "\n".join(lines)


class ConfirmPurgeView(discord.ui.View):
    """Two-button confirmation prompt for a destructive purge."""

    def __init__(self, *, timeout: float = 60.0):
        super().__init__(timeout=timeout)
        self.confirmed: bool | None = None

    async def _finalize(self, interaction: discord.Interaction, content: str) -> None:
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(content=content, view=self)
        self.stop()

    @discord.ui.button(label="Delete messages", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.confirmed = True
        await self._finalize(interaction, "Deleting messages...")

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.confirmed = False
        await self._finalize(interaction, "Purge cancelled.")


class PurgeCommands(commands.Cog):
    """Slowly delete old messages that Discord's bulk delete rejects."""

    def __init__(self, bot):
        self.bot = bot
        # Channels currently being purged. Reserving a channel prevents two
        # concurrent runs from issuing deletes at the same time and blowing the
        # per-channel rate-limit budget.
        self._active_channels: set[int] = set()

    def _reserve_channels(self, channel_ids: Iterable[int]) -> int | None:
        """Reserve channels for a run, returning the first conflicting id."""
        wanted = set(channel_ids)
        conflict = wanted & self._active_channels
        if conflict:
            return min(conflict)
        self._active_channels.update(wanted)
        return None

    def _release_channels(self, channel_ids: Iterable[int]) -> None:
        self._active_channels.difference_update(channel_ids)

    purge = app_commands.Group(
        name="purge",
        description="Delete messages one-by-one to bypass the 14-day bulk delete limit",
        guild_only=True,
        default_permissions=discord.Permissions(manage_messages=True),
    )

    async def _confirm(
        self, interaction: discord.Interaction, prompt: str
    ) -> bool:
        """Send a confirmation prompt and return ``True`` when confirmed."""
        view = ConfirmPurgeView()
        await interaction.response.send_message(
            prompt,
            view=view,
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        await view.wait()

        if view.confirmed is True:
            await interaction.edit_original_response(
                content="Deleting messages...", allowed_mentions=discord.AllowedMentions.none()
            )
            return True

        if view.confirmed is None:
            await interaction.edit_original_response(
                content="Purge timed out. No messages were deleted.",
                view=None,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        return False

    async def _report_progress(
        self, interaction: discord.Interaction, result: PurgeResult
    ) -> None:
        try:
            await interaction.edit_original_response(
                content=_progress_text(result),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            logger.debug("Progress update failed for purge run", exc_info=True)

    async def _deliver_summary(
        self, interaction: discord.Interaction, content: str
    ) -> None:
        """Edit the interaction response, falling back to a channel message.

        Unbounded ranges can outlive the interaction webhook (about 15 minutes),
        after which editing the original response fails. A normal channel
        message guarantees the final summary is still delivered.
        """
        try:
            await interaction.edit_original_response(
                content=content,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        except discord.HTTPException:
            logger.debug(
                "Final summary edit failed; falling back to a channel message",
                exc_info=True,
            )

        channel = interaction.channel
        if channel is None:
            logger.error("Could not deliver purge summary: no channel available")
            return

        try:
            await channel.send(
                content,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except (discord.HTTPException, AttributeError, TypeError):
            logger.error("Could not deliver purge summary message", exc_info=True)

    @purge.command(
        name="range",
        description="Delete messages between two timestamps one-by-one",
    )
    @app_commands.describe(
        start="Start of range (ISO 8601, e.g. 2024-01-01T00:00:00). Naive values are UTC.",
        end="End of range, exclusive (ISO 8601). Naive values are UTC.",
        delay="Seconds to wait between each delete (default 1).",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_messages=True)
    async def purge_range(
        self,
        interaction: discord.Interaction,
        start: str,
        end: str,
        delay: app_commands.Range[float, 0.0, 10.0] = DEFAULT_DELETE_DELAY,
    ):
        guild = interaction.guild
        channel = interaction.channel

        if guild is None or channel is None:
            await interaction.response.send_message(
                "This command can only be used in a server channel.", ephemeral=True
            )
            return

        try:
            start_dt = parse_datetime(start)
            end_dt = parse_datetime(end)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return

        if end_dt <= start_dt:
            await interaction.response.send_message(
                "The end time must be after the start time.", ephemeral=True
            )
            return

        if not hasattr(channel, "history"):
            await interaction.response.send_message(
                "This channel does not support message history.", ephemeral=True
            )
            return

        permission_error = _channel_permission_error(guild, channel)
        if permission_error:
            await interaction.response.send_message(permission_error, ephemeral=True)
            return

        prompt = (
            f"Delete messages in {channel.mention} from "
            f"{_format_utc(start_dt)} UTC to {_format_utc(end_dt)} UTC?\n"
            f"Messages will be deleted one-by-one with a {delay:g}s delay. "
            "This cannot be undone."
        )
        if not await self._confirm(interaction, prompt):
            return

        channel_ids = {channel.id}
        conflict = self._reserve_channels(channel_ids)
        if conflict is not None:
            await interaction.edit_original_response(
                content=(
                    "A purge is already running in this channel. "
                    "Please wait for it to finish and try again."
                ),
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return

        try:
            history = channel.history(
                limit=None,
                after=start_dt,
                before=end_dt,
                oldest_first=True,
            )

            result = await delete_messages_sequential(
                history,
                delay=delay,
                on_progress=lambda current: self._report_progress(interaction, current),
            )
        finally:
            self._release_channels(channel_ids)

        logger.info(
            f"Purge range in guild {guild.id} channel {channel.id}: "
            f"deleted={result.deleted} missing={result.missing} failed={result.failed}"
        )

        await self._deliver_summary(interaction, _summary_text(result))

    @purge.command(
        name="links",
        description="Delete specific messages by their links one-by-one",
    )
    @app_commands.describe(
        links="One or more Discord message links, separated by spaces or newlines.",
        delay="Seconds to wait between each delete (default 1).",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_messages=True)
    async def purge_links(
        self,
        interaction: discord.Interaction,
        links: str,
        delay: app_commands.Range[float, 0.0, 10.0] = DEFAULT_DELETE_DELAY,
    ):
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "This command can only be used in a server.", ephemeral=True
            )
            return

        parsed_links = dedupe_message_links(extract_message_links(links))
        if not parsed_links:
            await interaction.response.send_message(
                "No valid Discord message links found. Paste links like "
                "https://discord.com/channels/<server>/<channel>/<message>.",
                ephemeral=True,
            )
            return

        # Resolve messages (read-only) before asking for confirmation so
        # permissions can be validated on every target channel up front.
        messages, resolution = await collect_messages_from_links(guild, parsed_links)

        target_channels = {}
        for message in messages:
            target_channels[message.channel.id] = message.channel

        permission_problems = []
        for target_channel in target_channels.values():
            problem = _channel_permission_error(guild, target_channel)
            if problem:
                permission_problems.append(problem)

        if permission_problems:
            issues = "\n".join(
                f"- {problem}" for problem in dict.fromkeys(permission_problems)
            )
            await interaction.response.send_message(
                "Cannot purge linked messages:\n" + issues, ephemeral=True
            )
            return

        if not messages:
            # Nothing could be resolved; report why without prompting.
            await interaction.response.send_message(
                _summary_text(resolution), ephemeral=True
            )
            return

        prompt = (
            f"Delete {len(messages)} linked message(s) one-by-one with a "
            f"{delay:g}s delay? This cannot be undone."
        )
        if not await self._confirm(interaction, prompt):
            return

        channel_ids = set(target_channels)
        conflict = self._reserve_channels(channel_ids)
        if conflict is not None:
            await interaction.edit_original_response(
                content=(
                    "A purge is already running in one of the target channels. "
                    "Please wait for it to finish and try again."
                ),
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return

        try:
            result = await delete_messages_sequential(
                messages,
                delay=delay,
                on_progress=lambda current: self._report_progress(interaction, current),
            )
        finally:
            self._release_channels(channel_ids)

        # Fold link-resolution failures into the deletion result so the summary
        # reflects every message that could not be processed.
        result.missing += resolution.missing
        result.failed += resolution.failed
        result.errors = resolution.errors + result.errors

        logger.info(
            f"Purge by links in guild {guild.id}: "
            f"deleted={result.deleted} missing={result.missing} failed={result.failed}"
        )

        await self._deliver_summary(interaction, _summary_text(result))


async def setup(bot):
    """Load the cog"""
    await bot.add_cog(PurgeCommands(bot))
