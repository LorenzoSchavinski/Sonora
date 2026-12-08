import json

from sqlalchemy import Select, select

from app.models.feedback import Feedback
from app.models.recommendation import Recommendation


def rows_with_verdict(profile_id: int) -> Select:
    """Recommendation rows paired with this profile's verdict. One verdict per
    (recommendation, profile), so the join cannot fan out."""
    return select(Recommendation, Feedback.sentiment).outerjoin(
        Feedback,
        (Feedback.recommendation_id == Recommendation.id)
        & (Feedback.profile_id == profile_id),
    )


def track_item(recommendation: Recommendation, verdict: str | None) -> dict:
    """A stored row in the recommend response's item shape. The enrichment fields
    no row keeps (styles, tags, instruments, country, bpm) are absent."""
    return {
        "id": f"{recommendation.source}:{recommendation.source_id}",
        "title": recommendation.title,
        "artist": recommendation.artist,
        "album": recommendation.album,
        "cover_url": recommendation.cover_url,
        "preview_url": recommendation.preview_url,
        "external_url": recommendation.external_url,
        "source": recommendation.source,
        "source_id": recommendation.source_id,
        "genres": json.loads(recommendation.genres),
        "reason": recommendation.explanation,
        "verdict": verdict,
    }
