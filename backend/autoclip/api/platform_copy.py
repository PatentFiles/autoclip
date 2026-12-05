"""Build an editable, deterministic publishing preview from the clip and its credited artists."""

import re
import unicodedata

from fastapi import HTTPException


def plain(value: str) -> str:
    # Preserve international artist names, accents and ordinary punctuation. Strip emoji
    # sequences, invisible markers, Markdown emphasis and decorative model output.
    value = unicodedata.normalize("NFC", value).replace("**", "").replace("__", "")
    value = re.sub(r"[\d#*]\ufe0f?\u20e3", "", value)
    return " ".join(
        "".join(
            c
            for c in value
            if unicodedata.category(c) not in {"So", "Sk", "Cf", "Cs", "Cc", "Co"}
            and c not in "<>\ufe0e\ufe0f\u20e3"
            and c not in "★☆◆◇■□●○•→"
        ).split()
    )


def unique(values):
    seen = set()
    result = []
    for value in values:
        if value and value.casefold() not in seen:
            seen.add(value.casefold())
            result.append(value)
    return result


def compose(platform, title, description, tags, hashtags, artists):
    platform = {"instagram-standalone": "instagram", "twitter": "x"}.get(platform, platform)
    title = plain(title.replace("\n", " "))[:100].strip()
    body = plain(description.replace("\n", " ")) or title
    if not title:
        raise HTTPException(422, "Enter a plain-text title for every clip")
    if platform in {"drive", "dropbox"}:
        return {"title": title, "description": "", "tags": []}
    credits = []
    for artist in artists:
        handle = artist["handles"].get(platform)
        prefix = "u/" if platform == "reddit" else "@"
        credits.append(f"{prefix}{handle}" if handle else plain(artist["name"]))
    credit = "With " + ", ".join(unique(credits)) if credits else ""
    hashwords = re.findall(r"#?([\w]+)", " ".join([hashtags, *(a["hashtags"] for a in artists)]))
    suffix = " ".join("#" + word for word in unique(hashwords))
    if platform == "reddit":
        suffix = ""  # Communities use post flair. Show explicit credits instead.
    # A conservative standard-account budget. Weighted languages on X cost two
    # units per code point outside its single-weight ranges.
    cap = {
        "x": 280,
        "threads": 500,
        "bluesky": 300,
        "instagram": 2200,
        "tiktok": 2000,
        "youtube": 5000,
    }.get(platform, 5000)

    def units(text):
        if platform == "youtube":
            return len(text.encode("utf-8"))
        if platform != "x":
            return len(text.encode("utf-16-le")) // 2
        total = sum(
            1
            if ord(c) <= 0x10FF
            or 0x2000 <= ord(c) <= 0x200D
            or 0x2010 <= ord(c) <= 0x201F
            or 0x2032 <= ord(c) <= 0x2037
            else 2
            for c in text
        )
        for link in re.findall(r"https?://[^\s]+", text):
            total += max(0, 23 - len(link))
        return total

    footer = "\n\n".join(v for v in (credit, suffix) if v)
    remaining = cap - units(footer) - (2 if footer else 0)
    if remaining < 1:
        raise HTTPException(422, f"Shorten the artist credits or hashtags for {platform}")
    while units(body) > remaining:
        body = body[: max(0, len(body) - max(1, (units(body) - remaining) // 2))].rstrip()
    description = "\n\n".join(v for v in (body, footer) if v)
    youtube_tags = []
    for tag in unique(plain(str(t)) for t in tags):
        if not 1 < len(tag) <= 100:
            continue
        candidate = [*youtube_tags, tag]
        if sum(len(t) + (2 if " " in t else 0) for t in candidate) + len(candidate) - 1 <= 500:
            youtube_tags = candidate
    return {
        "title": title,
        "description": description,
        "tags": youtube_tags if platform == "youtube" else [],
    }
