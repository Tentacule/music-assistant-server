"""Helpers for the music videos of the fork."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from music_assistant_models.enums import MediaType, VideoType

if TYPE_CHECKING:
    from music_assistant_models.queue_item import QueueItem
    from music_assistant_models.streamdetails import StreamDetails

# input option: leave out every video stream of the source, so ffmpeg reads the audio only
FFMPEG_AUDIO_ONLY_INPUT_ARG = "-vn"


def drop_video_streams(queue_item: QueueItem, streamdetails: StreamDetails) -> None:
    """
    Make every ffmpeg run on the stream of a music video read only its audio.

    The players get the audio of a music video like a track, and the clients show the picture
    themselves. Without this, ffmpeg would decode the video, or try to encode it as cover art
    for an output format that takes one.

    :param queue_item: The queue item the stream details belong to.
    :param streamdetails: The stream details to adjust in place.
    """
    if MediaType.MUSIC_VIDEO not in (queue_item.media_type, streamdetails.media_type):
        return
    extra_input_args = list(streamdetails.extra_input_args or [])
    if FFMPEG_AUDIO_ONLY_INPUT_ARG not in extra_input_args:
        streamdetails.extra_input_args = [*extra_input_args, FFMPEG_AUDIO_ONLY_INPUT_ARG]


# the words that name a video type, in English and French, as in a folder name, an NFO
# tag or genre, or the type of a music service; compared lower case, without separators
_VIDEO_TYPE_WORDS: Final[dict[VideoType, frozenset[str]]] = {
    VideoType.MUSIC_VIDEO: frozenset(
        {"clip", "clips", "musicvideo", "musicvideos", "videoclip", "videoclips"}
    ),
    VideoType.CONCERT: frozenset({"concert", "concerts", "live", "lives", "liveconcert"}),
    VideoType.DOCUMENTARY: frozenset(
        {"documentary", "documentaries", "documentaire", "documentaires", "docu", "doc", "docs"}
    ),
    VideoType.INTERVIEW: frozenset(
        {
            "interview",
            "interviews",
            "coulisses",
            "behindthescenes",
            "makingof",
            "bonus",
            "featurette",
        }
    ),
}


def video_type_from_text(text: str | None) -> VideoType | None:
    """
    Return the video type a word names (a folder, an NFO tag or genre, a service type).

    :param text: The text, e.g. "Concerts", "Behind The Scenes" or "Music Video".
    :return: The video type, or None when the text names none.
    """
    if not text:
        return None
    word = "".join(char for char in text.lower() if char.isalnum())
    for video_type, words in _VIDEO_TYPE_WORDS.items():
        if word in words:
            return video_type
    return None
