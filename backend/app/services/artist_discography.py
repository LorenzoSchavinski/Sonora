from __future__ import annotations

import hashlib
import random

from app.catalog.mb_lookup import list_artist_recordings
from app.services.constraints.model import ResolvedArtist
from app.services.proposer import ProposedTrack


async def more_by_artist_proposals(
    focus: ResolvedArtist, session_id: str, limit: int = 30
) -> list[ProposedTrack]:
    if not focus.resolved or focus.artist_id is None or limit <= 0:
        return []

    rows = await list_artist_recordings(focus.artist_id)
    proposals: list[ProposedTrack] = []
    for row in sorted(rows, key=lambda item: item["recording_id"]):
        artist = row.get("artist_name") or focus.name
        title = row["title"]
        proposals.append(ProposedTrack(artist=artist, title=title))

    identity = focus.mbid or str(focus.artist_id)
    seed_material = f"{session_id}:{identity}".encode("utf-8")
    seed = int.from_bytes(hashlib.sha256(seed_material).digest(), "big")
    return random.Random(seed).sample(proposals, min(limit, 30, len(proposals)))
