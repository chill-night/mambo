import datetime as dt
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest

from src.bot.purge import (
    ConfirmPurgeView,
    MessageLink,
    PurgeCommands,
    PurgeResult,
    _channel_permission_error,
    _progress_text,
    _summary_text,
    collect_messages_from_links,
    dedupe_message_links,
    delete_messages_sequential,
    extract_message_links,
    parse_datetime,
    parse_message_link,
)


# --------------------------------------------------------------------------- #
# Timestamp parsing
# --------------------------------------------------------------------------- #
class TestParseDatetime:
    def test_naive_is_treated_as_utc(self):
        parsed = parse_datetime("2024-01-31 23:59:00")
        assert parsed.tzinfo is dt.timezone.utc
        assert parsed == dt.datetime(2024, 1, 31, 23, 59, tzinfo=dt.timezone.utc)

    def test_trailing_z_is_supported(self):
        parsed = parse_datetime("2024-01-31T23:59:00Z")
        assert parsed == dt.datetime(2024, 1, 31, 23, 59, tzinfo=dt.timezone.utc)

    def test_offsets_are_normalized_to_utc(self):
        parsed = parse_datetime("2024-01-31T10:00:00+02:00")
        assert parsed == dt.datetime(2024, 1, 31, 8, 0, tzinfo=dt.timezone.utc)

    @pytest.mark.parametrize("value", ["", "   ", "not-a-date", "2024-13-01T00:00:00"])
    def test_invalid_values_raise(self, value):
        with pytest.raises(ValueError):
            parse_datetime(value)


# --------------------------------------------------------------------------- #
# Link parsing
# --------------------------------------------------------------------------- #
class TestParseMessageLink:
    def test_canonical_link(self):
        link = parse_message_link("https://discord.com/channels/111/222/333")
        assert link == MessageLink(guild_id=111, channel_id=222, message_id=333)

    def test_canary_and_ptb_links(self):
        assert parse_message_link(
            "https://canary.discord.com/channels/1/2/3"
        ) == MessageLink(1, 2, 3)
        assert parse_message_link(
            "https://ptb.discordapp.com/channels/4/5/6"
        ) == MessageLink(4, 5, 6)

    def test_invalid_link(self):
        assert parse_message_link("https://discord.com/channels/1/2") is None
        assert parse_message_link("hello") is None
        assert parse_message_link("") is None


class TestExtractMessageLinks:
    def test_extracts_multiple_links(self):
        text = (
            "https://discord.com/channels/1/2/3 and "
            "https://discord.com/channels/4/5/6"
        )
        assert extract_message_links(text) == [
            MessageLink(1, 2, 3),
            MessageLink(4, 5, 6),
        ]

    def test_ignores_non_links(self):
        assert extract_message_links("no links here") == []


# --------------------------------------------------------------------------- #
# Sequential deletion
# --------------------------------------------------------------------------- #
class FakeMessage:
    def __init__(self, message_id, error=None, channel=None):
        self.id = message_id
        self.error = error
        self.channel = channel
        self.deleted = 0

    async def delete(self):
        if self.error is not None:
            raise self.error
        self.deleted += 1


@pytest.mark.asyncio
async def test_delete_messages_sequential_deletes_every_message():
    messages = [FakeMessage(1), FakeMessage(2), FakeMessage(3)]

    result = await delete_messages_sequential(messages, delay=0)

    assert result.deleted == 3
    assert result.missing == 0
    assert result.failed == 0
    assert all(message.deleted == 1 for message in messages)


@pytest.mark.asyncio
async def test_delete_messages_sequential_accepts_async_iterator():
    messages = [FakeMessage(1), FakeMessage(2)]

    async def _gen():
        for message in messages:
            yield message

    result = await delete_messages_sequential(_gen(), delay=0)

    assert result.deleted == 2


@pytest.mark.asyncio
async def test_delete_messages_sequential_counts_errors_and_continues():
    http_error = discord.HTTPException(MagicMock(status=500), "boom")
    messages = [
        FakeMessage(1),
        FakeMessage(2, error=discord.NotFound(MagicMock(status=404), "gone")),
        FakeMessage(3, error=discord.Forbidden(MagicMock(status=403), "nope")),
        FakeMessage(4, error=http_error),
    ]

    result = await delete_messages_sequential(messages, delay=0)

    assert result.deleted == 1
    assert result.missing == 1
    assert result.failed == 2
    assert len(result.errors) == 2


@pytest.mark.asyncio
async def test_delete_messages_sequential_reports_progress():
    messages = [FakeMessage(index) for index in range(5)]
    snapshots = []

    async def _progress(current):
        snapshots.append(current.processed)

    result = await delete_messages_sequential(
        messages, delay=0, on_progress=_progress, progress_every=2
    )

    assert result.deleted == 5
    # progress fires on every 2nd delete and once more at the end
    assert snapshots == [2, 4, 5]


@pytest.mark.asyncio
async def test_delete_messages_sequential_skips_delay_before_first_delete():
    messages = [FakeMessage(1), FakeMessage(2), FakeMessage(3)]

    with patch("src.bot.purge.asyncio.sleep", new=AsyncMock()) as mock_sleep:
        await delete_messages_sequential(messages, delay=1.0)

    # N messages means N-1 gaps, not N waits.
    assert mock_sleep.await_count == 2
    assert mock_sleep.await_args_list[0].args == (1.0,)


# --------------------------------------------------------------------------- #
# Link resolution
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_collect_messages_from_links_resolves_and_dedupes():
    guild = MagicMock(id=999)

    message = MagicMock(id=333)
    channel = MagicMock()
    channel.fetch_message = AsyncMock(return_value=message)
    guild.get_channel.return_value = channel

    links = [
        MessageLink(999, 222, 333),
        MessageLink(999, 222, 333),  # duplicate
    ]

    messages, result = await collect_messages_from_links(guild, links)

    assert messages == [message]
    assert result.deleted == 0
    assert result.missing == 0
    assert result.failed == 0
    assert result.errors == []
    channel.fetch_message.assert_awaited_once_with(333)


@pytest.mark.asyncio
async def test_collect_messages_from_links_rejects_other_guild():
    guild = MagicMock(id=1)

    messages, result = await collect_messages_from_links(
        guild, [MessageLink(2, 3, 4)]
    )

    assert messages == []
    assert result.failed == 1
    assert "not in this server" in result.errors[0]


@pytest.mark.asyncio
async def test_collect_messages_from_links_handles_missing_message():
    guild = MagicMock(id=1)
    channel = MagicMock()
    channel.fetch_message = AsyncMock(
        side_effect=discord.NotFound(MagicMock(status=404), "gone")
    )
    guild.get_channel.return_value = channel

    messages, result = await collect_messages_from_links(
        guild, [MessageLink(1, 2, 3)]
    )

    assert messages == []
    assert result.missing == 1
    assert "was not found" in result.errors[0]


def test_dedupe_message_links_preserves_order():
    links = [
        MessageLink(1, 2, 3),
        MessageLink(1, 2, 4),
        MessageLink(1, 2, 3),
    ]

    assert dedupe_message_links(links) == [
        MessageLink(1, 2, 3),
        MessageLink(1, 2, 4),
    ]


# --------------------------------------------------------------------------- #
# Formatting / permission helpers
# --------------------------------------------------------------------------- #
def test_channel_permission_error_reports_missing_manage_messages():
    guild = MagicMock()
    guild.me = MagicMock()
    channel = MagicMock()
    channel.mention = "#chat"
    channel.permissions_for.return_value = SimpleNamespace(
        manage_messages=False, read_message_history=True
    )

    assert "Manage Messages" in _channel_permission_error(guild, channel)


def test_channel_permission_error_none_when_allowed():
    guild = MagicMock()
    guild.me = MagicMock()
    channel = MagicMock()
    channel.permissions_for.return_value = SimpleNamespace(
        manage_messages=True, read_message_history=True
    )

    assert _channel_permission_error(guild, channel) is None


def test_summary_text_lists_errors_and_truncates():
    result = PurgeResult(deleted=2, missing=1, failed=12)
    result.errors = [f"error-{index}" for index in range(12)]

    summary = _summary_text(result, ["link-error"])

    assert "Deleted: 2" in summary
    assert "Already gone: 1" in summary
    assert "Failed: 12" in summary
    assert "link-error" in summary
    assert "more" in summary


def test_progress_text_contains_counts():
    text = _progress_text(PurgeResult(deleted=3, missing=1, failed=2))
    assert "6 processed" in text
    assert "3 deleted" in text


# --------------------------------------------------------------------------- #
# Command wiring
# --------------------------------------------------------------------------- #
def _make_interaction(*, guild=None, channel=None):
    interaction = MagicMock()
    interaction.guild = guild
    interaction.channel = channel
    interaction.user = MagicMock()
    interaction.user.id = 1
    interaction.response.send_message = AsyncMock()
    interaction.edit_original_response = AsyncMock()
    return interaction


def _make_cog():
    bot = MagicMock()
    return PurgeCommands(bot)


def _allowed_channel(channel_id=2):
    channel = MagicMock()
    channel.id = channel_id
    channel.mention = "#chat"
    channel.permissions_for.return_value = SimpleNamespace(
        manage_messages=True, read_message_history=True
    )
    return channel


class _ConfirmedView(ConfirmPurgeView):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.confirmed = True

    async def wait(self):
        return None


@pytest.mark.asyncio
async def test_purge_range_rejects_inverted_range():
    cog = _make_cog()
    guild = MagicMock(id=1)
    channel = MagicMock()
    interaction = _make_interaction(guild=guild, channel=channel)

    await cog.purge_range.callback(
        cog,
        interaction,
        "2024-02-01T00:00:00",
        "2024-01-01T00:00:00",
        0.0,
    )

    interaction.response.send_message.assert_awaited_once()
    assert "end time" in interaction.response.send_message.await_args.args[0].lower()


@pytest.mark.asyncio
async def test_purge_range_rejects_invalid_timestamp():
    cog = _make_cog()
    interaction = _make_interaction(guild=MagicMock(id=1), channel=MagicMock())

    await cog.purge_range.callback(
        cog, interaction, "bad-date", "2024-01-02T00:00:00", 0.0
    )

    interaction.response.send_message.assert_awaited_once()
    assert "Invalid timestamp" in interaction.response.send_message.await_args.args[0]


@pytest.mark.asyncio
async def test_purge_range_deletes_history_and_reports_summary():
    cog = _make_cog()
    messages = [FakeMessage(1), FakeMessage(2)]

    channel = MagicMock()
    channel.mention = "#chat"
    channel.permissions_for.return_value = SimpleNamespace(
        manage_messages=True, read_message_history=True
    )

    async def _history(**kwargs):
        assert kwargs["limit"] is None
        assert kwargs["oldest_first"] is True
        for message in messages:
            yield message

    channel.history = _history

    guild = MagicMock(id=1)
    guild.me = MagicMock()
    interaction = _make_interaction(guild=guild, channel=channel)

    with patch("src.bot.purge.ConfirmPurgeView", _ConfirmedView):
        await cog.purge_range.callback(
            cog,
            interaction,
            "2024-01-01T00:00:00",
            "2024-02-01T00:00:00",
            0.0,
        )

    assert all(message.deleted == 1 for message in messages)
    final_content = interaction.edit_original_response.await_args.kwargs["content"]
    assert "Deleted: 2" in final_content


@pytest.mark.asyncio
async def test_purge_links_rejects_when_no_valid_links():
    cog = _make_cog()
    interaction = _make_interaction(guild=MagicMock(id=1), channel=MagicMock())

    await cog.purge_links.callback(cog, interaction, "not a link", 0.0)

    interaction.response.send_message.assert_awaited_once()
    assert "No valid" in interaction.response.send_message.await_args.args[0]


@pytest.mark.asyncio
async def test_purge_links_deletes_collected_messages():
    cog = _make_cog()
    channel = _allowed_channel(2)
    messages = [FakeMessage(1, channel=channel), FakeMessage(2, channel=channel)]
    guild = MagicMock(id=1)
    guild.me = MagicMock()
    interaction = _make_interaction(guild=guild, channel=MagicMock())

    link_text = (
        "https://discord.com/channels/1/2/3 "
        "https://discord.com/channels/1/2/4"
    )

    with patch("src.bot.purge.ConfirmPurgeView", _ConfirmedView), patch(
        "src.bot.purge.collect_messages_from_links",
        new=AsyncMock(return_value=(messages, PurgeResult())),
    ):
        await cog.purge_links.callback(cog, interaction, link_text, 0.0)

    assert all(message.deleted == 1 for message in messages)
    final_content = interaction.edit_original_response.await_args.kwargs["content"]
    assert "Deleted: 2" in final_content


@pytest.mark.asyncio
async def test_purge_links_rejects_when_bot_lacks_permissions():
    cog = _make_cog()
    guild = MagicMock(id=1)
    guild.me = MagicMock()

    channel = MagicMock()
    channel.id = 2
    channel.mention = "#forbidden"
    channel.permissions_for.return_value = SimpleNamespace(
        manage_messages=False, read_message_history=True
    )

    messages = [FakeMessage(1, channel=channel)]
    interaction = _make_interaction(guild=guild, channel=MagicMock())

    with patch(
        "src.bot.purge.collect_messages_from_links",
        new=AsyncMock(return_value=(messages, PurgeResult())),
    ):
        await cog.purge_links.callback(
            cog, interaction, "https://discord.com/channels/1/2/3", 0.0
        )

    interaction.response.send_message.assert_awaited_once()
    assert "Cannot purge" in interaction.response.send_message.await_args.args[0]


@pytest.mark.asyncio
async def test_purge_links_folds_resolution_failures_into_summary():
    cog = _make_cog()
    guild = MagicMock(id=1)
    guild.me = MagicMock()
    channel = _allowed_channel(2)
    messages = [FakeMessage(1, channel=channel)]

    resolution = PurgeResult(missing=1, failed=2)
    resolution.errors = ["missing message", "bad channel"]
    interaction = _make_interaction(guild=guild, channel=MagicMock())

    with patch("src.bot.purge.ConfirmPurgeView", _ConfirmedView), patch(
        "src.bot.purge.collect_messages_from_links",
        new=AsyncMock(return_value=(messages, resolution)),
    ):
        await cog.purge_links.callback(
            cog, interaction, "https://discord.com/channels/1/2/3", 0.0
        )

    final_content = interaction.edit_original_response.await_args.kwargs["content"]
    assert "Deleted: 1" in final_content
    assert "Already gone: 1" in final_content
    assert "Failed: 2" in final_content


@pytest.mark.asyncio
async def test_purge_links_reports_resolution_errors_when_nothing_resolved():
    cog = _make_cog()
    guild = MagicMock(id=1)
    guild.me = MagicMock()
    interaction = _make_interaction(guild=guild, channel=MagicMock())

    resolution = PurgeResult(missing=1, failed=1)
    resolution.errors = ["missing message", "bad channel"]

    with patch(
        "src.bot.purge.collect_messages_from_links",
        new=AsyncMock(return_value=([], resolution)),
    ):
        await cog.purge_links.callback(
            cog, interaction, "https://discord.com/channels/1/2/3", 0.0
        )

    interaction.response.send_message.assert_awaited_once()
    sent = interaction.response.send_message.await_args.args[0]
    assert "Failed: 1" in sent
    assert "missing message" in sent


@pytest.mark.asyncio
async def test_purge_range_rejects_when_channel_already_reserved():
    cog = _make_cog()
    channel = _allowed_channel(2)
    channel.history = MagicMock()
    guild = MagicMock(id=1)
    guild.me = MagicMock()
    interaction = _make_interaction(guild=guild, channel=channel)

    # Simulate a run already in progress for this channel.
    cog._reserve_channels({channel.id})

    with patch("src.bot.purge.ConfirmPurgeView", _ConfirmedView):
        await cog.purge_range.callback(
            cog,
            interaction,
            "2024-01-01T00:00:00",
            "2024-02-01T00:00:00",
            0.0,
        )

    assert "already running" in (
        interaction.edit_original_response.await_args.kwargs["content"]
    )
    channel.history.assert_not_called()


@pytest.mark.asyncio
async def test_deliver_summary_falls_back_to_channel_message():
    cog = _make_cog()
    channel = MagicMock()
    channel.send = AsyncMock()
    interaction = _make_interaction(guild=MagicMock(id=1), channel=channel)
    interaction.edit_original_response = AsyncMock(
        side_effect=discord.HTTPException(MagicMock(status=404), "expired")
    )

    await cog._deliver_summary(interaction, "summary text")

    channel.send.assert_awaited_once()
    assert channel.send.await_args.args[0] == "summary text"


@pytest.mark.asyncio
async def test_purge_cancelled_deletes_nothing():
    cog = _make_cog()
    guild = MagicMock(id=1)
    guild.me = MagicMock()
    channel = _allowed_channel(2)
    messages = [FakeMessage(1, channel=channel)]
    interaction = _make_interaction(guild=guild, channel=MagicMock())

    class _CancelledView(ConfirmPurgeView):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.confirmed = False

        async def wait(self):
            return None

    with patch("src.bot.purge.ConfirmPurgeView", _CancelledView), patch(
        "src.bot.purge.collect_messages_from_links",
        new=AsyncMock(return_value=(messages, PurgeResult())),
    ):
        await cog.purge_links.callback(
            cog,
            interaction,
            "https://discord.com/channels/1/2/3",
            0.0,
        )

    assert messages[0].deleted == 0
    interaction.edit_original_response.assert_not_awaited()
