"""Tests for the enqueue default of the music videos (fork)."""

from __future__ import annotations

from music_assistant_models.enums import MediaType

from music_assistant.constants import PLAYLIST_MEDIA_TYPES
from music_assistant.controllers.player_queues.config import _enqueue_default_entries


def test_every_playlist_media_type_has_an_enqueue_default() -> None:
    """A play request of any playlist media type finds its default_enqueue_option entry."""
    keys = {entry.key for entry in _enqueue_default_entries()}

    for media_type in PLAYLIST_MEDIA_TYPES:
        if media_type in (MediaType.RADIO, MediaType.AUDIO_SOURCE):
            continue  # both share the live_sources default
        assert f"default_enqueue_option_{media_type.value}" in keys, media_type
