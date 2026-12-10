"""Original instrumental beds bundled into the site and media worker.

Tracks were procedurally generated in scripts/generate_builtin_music.py.
Only Pro, Business, and Enterprise subscriptions include the shared library.
"""

from pathlib import Path

BEDS = {
    "builtin-warm-pulse": {
        "slug": "warm-pulse",
        "name": "Warm Pulse",
        "mood": "Bright / modern",
        "bpm": 92,
    },
    "builtin-night-drive": {
        "slug": "night-drive",
        "name": "Night Drive",
        "mood": "Moody / urban",
        "bpm": 82,
    },
    "builtin-quiet-focus": {
        "slug": "quiet-focus",
        "name": "Quiet Focus",
        "mood": "Minimal / documentary",
        "bpm": 68,
    },
}
PRO_TIERS = {"pro", "business", "enterprise_launch", "enterprise_agency", "enterprise_network"}


def included(tier):
    return tier in PRO_TIERS


def listings(tier):
    if not included(tier):
        return []
    return [
        {
            "id": key,
            "kind": "music",
            "name": bed["name"],
            "shared": True,
            "builtin": True,
            "mood": bed["mood"],
            "bpm": bed["bpm"],
            "preview_url": "/music/" + bed["slug"] + ".mp3",
        }
        for key, bed in BEDS.items()
    ]


def worker_file(identifier):
    if identifier not in BEDS:
        raise ValueError("Unknown built-in music selection.")
    # Docker worker copies the exact same files to /opt/autoclip/music.
    filename = BEDS[identifier]["slug"] + ".mp3"
    target = Path(__file__).resolve().parent / "music" / filename
    if not target.is_file():
        target = Path(__file__).resolve().parent.parent / "frontend" / "public" / "music" / filename
    if not target.is_file():
        raise ValueError("The selected included music has not been bundled into this worker.")
    return target
