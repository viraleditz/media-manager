"""Compare captured metadata that is independent of the replacement audio."""

import json
from .store import command


def probe(path):
    return json.loads(
        command(
            "ffprobe",
            "-v",
            "error",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            path,
        )
    )


def capture_fields(item):
    return {
        k.lower(): v
        for k, v in item.get("tags", {}).items()
        if k.lower()
        in (
            "creation_time",
            "timecode",
            "reel_name",
            "com.apple.quicktime.creationdate",
            "com.apple.quicktime.reel",
        )
    }


def shot_metadata(record):
    video = next(
        s
        for s in record["streams"]
        if s.get("codec_type") == "video"
        and not s.get("disposition", {}).get("attached_pic")
    )
    extra = [
        {
            "type": s.get("codec_type"),
            "codec": s.get("codec_name"),
            "tag": s.get("codec_tag_string"),
            "handler": s.get("tags", {}).get("handler_name"),
            "capture": capture_fields(s),
        }
        for s in record["streams"]
        if s is not video and s.get("codec_type") != "audio"
    ]
    return {
        "container_capture": capture_fields(record.get("format", {})),
        "video_capture": capture_fields(video),
        "video_side_data": video.get("side_data_list", []),
        "auxiliary_tracks": extra,
    }


def verify_shot(source, encoded):
    original = shot_metadata(source)
    output = shot_metadata(encoded)
    lost = []
    for category, value in original.items():
        if isinstance(value, dict):
            lost.extend(
                f"{category}.{key}"
                for key, content in value.items()
                if output[category].get(key) != content
            )
        elif value != output[category]:
            lost.append(category)
    if lost:
        raise ValueError(
            "Capture metadata changed: "
            + ", ".join(lost)
            + ". Hold this derivative. Preserve the original tracks and verify the replacement audio."
        )
    return original
