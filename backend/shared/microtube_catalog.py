import json
import os
from functools import lru_cache
from hashlib import md5
from heapq import nsmallest
from html import escape
from math import isfinite
from pathlib import Path
from secrets import token_hex
from tempfile import mkstemp
from urllib.parse import quote

from microtube_storage import VIDEO_STORAGE_DIR


CATALOG = VIDEO_STORAGE_DIR / ".catalog.json"


def publish_catalog(cursor):
    cursor.execute(
        "SELECT hash, metadata->>'title', metadata->'duration_seconds', metadata->>'thumbnail_version' "
        "FROM videos WHERE hash ~ '^[A-Za-z0-9_-]{8}$'"
    )
    cards = {id: (title, duration, revision) for id, title, duration, revision in cursor}
    descriptor, name = mkstemp(dir=CATALOG.parent, prefix=".catalog-")
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w") as file:
            json.dump(cards, file, separators=(",", ":"))
        temporary.replace(CATALOG)
    finally:
        temporary.unlink(missing_ok=True)
    return len(cards)


@lru_cache(maxsize=1)
def read_cards(_stamp):
    cards = json.loads(CATALOG.read_bytes())
    return cards if isinstance(cards, dict) else None


def public_catalog():
    try:
        return read_cards(CATALOG.stat().st_mtime_ns)
    except (OSError, ValueError):
        return None


def render_card(id, title, duration, revision, first):
    version = "&amp;v=" + quote(revision, safe="") if revision else ""
    loading = 'fetchpriority="high"' if first else 'loading="lazy" decoding="async"'
    if type(duration) in (int, float) and isfinite(duration) and duration > 0:
        total = int(duration)
        hours, remainder = divmod(total, 3600)
        minutes, seconds = divmod(remainder, 60)
        label = f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"
        stamp = f'<time class="duration" datetime="PT{total}S">{label}</time>'
    else:
        stamp = '<span class="duration" aria-label="Duration unavailable">--:--</span>'
    return (f'<a class="video-card" href="/?video={id}"><div class="thumbnail">'
            f'<img src="/api/video/thumbnail?id={id}{version}" alt="" {loading}>'
            f'<span hidden>Preview unavailable</span>{stamp}</div>'
            f'<h3>{escape(title or "Video on MicroTube")}</h3></a>')


def render_guest_home(catalog):
    seed = token_hex(8)
    # Match the database's guest order so scrolling can resume with this cursor.
    ids = nsmallest(24, catalog, key=lambda id: (md5((seed + id).encode(), usedforsecurity=False).hexdigest(), id))
    cards = "".join(render_card(id, *catalog[id], first=index == 0) for index, id in enumerate(ids))
    next_page = {"after": ids[-1], "seed": seed} if len(catalog) > len(ids) else None
    status = "" if ids else "No videos yet"
    hidden = " hidden" if ids and next_page is None else ""
    return ('<nav class="category-bar" aria-label="Feed"><a href="/" aria-current="page">Home</a></nav>'
            f'<div class="video-grid" data-next="{escape(json.dumps(next_page))}">{cards}</div>'
            f'<p class="catalog-status" role="status"{hidden}>{status}</p>')
