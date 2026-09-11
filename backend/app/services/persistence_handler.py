from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from typing import Any, Mapping

from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.text_normalize import loose_key
from app.models.enrichment_cache import (
    CACHE_PAYLOAD_VERSION,
    CACHE_PROVENANCE_SOURCES,
    EnrichmentCache,
)
from app.models.persistence_job import PersistenceJob
from app.services.memory_service import MemoryService
from app.services.persistence_outbox import MalformedPayloadError
from app.services.request_telemetry import validate_durable_telemetry_payload

_V2_KINDS = frozenset(
    {"assistant_response", "assistant_recommendation_response", "user_message_only"}
)
_CACHE_RECORD_FIELDS = frozenset(
    {"genres", "tags", "country", "release_year", "instruments", "bpm"}
)
_CACHE_PROVENANCE_FIELDS = frozenset(
    {"genres", "tags", "country", "release_year", "instruments"}
)
_RECOMMENDATION_FIELDS = frozenset(
    {
        "source",
        "source_id",
        "title",
        "artist",
        "album",
        "cover_url",
        "preview_url",
        "external_url",
        "explanation",
        "genres",
    }
)


def _clone_json(value: Any, name: str) -> Any:
    try:
        return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError) as exc:
        raise MalformedPayloadError(f"persistence field {name} is not valid JSON") from exc


def _string(value: Any, name: str, *, allow_empty: bool = True) -> str:
    if not isinstance(value, str) or (not allow_empty and not value):
        raise MalformedPayloadError(f"persistence field {name} must be a string")
    return value


def _message(value: Any, name: str) -> dict[str, str]:
    if not isinstance(value, Mapping) or set(value) != {"content"}:
        raise MalformedPayloadError(f"persistence field {name} has an invalid shape")
    return {"content": _string(value["content"], f"{name}.content")}


def _recommendations(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise MalformedPayloadError("persistence field recommendations must be a list")
    normalized: list[dict[str, Any]] = []
    for index, raw in enumerate(value):
        if not isinstance(raw, Mapping) or not set(raw) <= _RECOMMENDATION_FIELDS:
            raise MalformedPayloadError(f"recommendation {index} has an invalid shape")
        for field in ("source", "title", "artist", "external_url", "explanation"):
            _string(raw.get(field), f"recommendations[{index}].{field}")
        genres = raw.get("genres")
        if not isinstance(genres, list) or any(not isinstance(item, str) for item in genres):
            raise MalformedPayloadError(
                f"recommendations[{index}].genres must be a string list"
            )
        for field in ("source_id", "album", "cover_url", "preview_url"):
            if field in raw and raw[field] is not None:
                _string(raw[field], f"recommendations[{index}].{field}")
        normalized.append(dict(raw))
    return normalized


def _cache_payload(value: Any, index: int) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise MalformedPayloadError(f"enrichment_cache[{index}].payload must be an object")
    allowed = {"version", "record", "provenance", "artist_id"}
    if set(value) - allowed or value.get("version") != CACHE_PAYLOAD_VERSION:
        raise MalformedPayloadError(
            f"enrichment_cache[{index}].payload has an invalid version"
        )
    record = value.get("record")
    if not isinstance(record, Mapping) or set(record) != _CACHE_RECORD_FIELDS:
        raise MalformedPayloadError(
            f"enrichment_cache[{index}].record has an invalid shape"
        )
    for name in ("genres", "tags", "instruments"):
        raw = record[name]
        if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
            raise MalformedPayloadError(
                f"enrichment_cache[{index}].record.{name} is invalid"
            )
    if record["country"] is not None and not isinstance(record["country"], str):
        raise MalformedPayloadError(f"enrichment_cache[{index}].record.country is invalid")
    year = record["release_year"]
    if year is not None and (isinstance(year, bool) or not isinstance(year, int)):
        raise MalformedPayloadError(
            f"enrichment_cache[{index}].record.release_year is invalid"
        )
    bpm = record["bpm"]
    if bpm is not None and (
        isinstance(bpm, bool)
        or not isinstance(bpm, (int, float))
        or not math.isfinite(bpm)
        or bpm < 0
    ):
        raise MalformedPayloadError(f"enrichment_cache[{index}].record.bpm is invalid")
    provenance = value.get("provenance")
    if not isinstance(provenance, Mapping) or not set(provenance) <= _CACHE_PROVENANCE_FIELDS:
        raise MalformedPayloadError(f"enrichment_cache[{index}].provenance is invalid")
    for field, source in provenance.items():
        if not isinstance(source, str) or source not in CACHE_PROVENANCE_SOURCES:
            raise MalformedPayloadError(
                f"enrichment_cache[{index}].provenance.{field} is invalid"
            )
    if "artist_id" in value and value["artist_id"] is not None:
        _string(value["artist_id"], f"enrichment_cache[{index}].artist_id", allow_empty=False)
    return dict(value)


def _cache_entries(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise MalformedPayloadError("persistence field enrichment_cache must be a list")
    normalized: list[dict[str, Any]] = []
    keys: set[tuple[str, str]] = set()
    for index, raw in enumerate(value):
        if not isinstance(raw, Mapping) or set(raw) != {"artist_key", "title_key", "payload"}:
            raise MalformedPayloadError(f"enrichment_cache[{index}] has an invalid shape")
        artist_key = _string(raw["artist_key"], f"enrichment_cache[{index}].artist_key", allow_empty=False)
        title_key = _string(raw["title_key"], f"enrichment_cache[{index}].title_key", allow_empty=False)
        key = (artist_key, title_key)
        if key in keys:
            raise MalformedPayloadError(f"enrichment_cache contains duplicate key {key!r}")
        keys.add(key)
        normalized.append(
            {
                "artist_key": artist_key,
                "title_key": title_key,
                "payload": _cache_payload(raw["payload"], index),
            }
        )
    return normalized


def _v2_payload(job: PersistenceJob) -> dict[str, Any]:
    payload = job.payload
    if not isinstance(payload, Mapping):
        raise MalformedPayloadError("persistence payload must be an object")
    required = {
        "schema_version",
        "kind",
        "request_id",
        "session_id",
        "emission_id",
        "recommendations",
        "enrichment_cache",
        "response_delivery",
        "evidence",
        "telemetry",
    }
    optional = {"user_message", "assistant_message"}
    if set(payload) - required - optional or not required <= set(payload):
        raise MalformedPayloadError("persistence payload v2 has invalid fields")
    if type(payload["schema_version"]) is not int or payload["schema_version"] != 2:
        raise MalformedPayloadError("persistence payload schema version is not v2")
    kind = _string(payload["kind"], "kind", allow_empty=False)
    if kind not in _V2_KINDS:
        raise MalformedPayloadError("persistence payload kind is invalid")
    if payload["request_id"] != job.request_id or payload["session_id"] != job.session_id:
        raise MalformedPayloadError("persistence payload identity does not match the job")
    _string(payload["emission_id"], "emission_id", allow_empty=False)

    user_message = _message(payload["user_message"], "user_message") if "user_message" in payload else None
    assistant = (
        _message(payload["assistant_message"], "assistant_message")
        if "assistant_message" in payload
        else None
    )
    if kind == "user_message_only":
        if user_message is None or assistant is not None:
            raise MalformedPayloadError("user_message_only payload is incomplete")
        if payload["recommendations"]:
            raise MalformedPayloadError("user_message_only payload has recommendations")
    elif assistant is None:
        raise MalformedPayloadError("assistant response payload has no assistant message")
    if kind == "assistant_recommendation_response" and assistant is None:
        raise MalformedPayloadError("assistant recommendation payload has no assistant message")

    recommendations = _recommendations(payload["recommendations"])
    if kind == "assistant_response" and recommendations:
        raise MalformedPayloadError("assistant response payload has recommendations")
    cache = _cache_entries(payload["enrichment_cache"])
    for name in ("response_delivery", "evidence", "telemetry"):
        if not isinstance(payload[name], Mapping):
            raise MalformedPayloadError(f"persistence field {name} must be an object")
    telemetry = payload["telemetry"]
    validate_durable_telemetry_payload(telemetry, job.request_id)
    if telemetry.get("emission_id") not in (None, payload["emission_id"]):
        raise MalformedPayloadError(
            "persistence telemetry emission_id does not match the job"
        )
    _clone_json(payload, "payload")
    return {
        "user_message": user_message,
        "assistant_message": assistant,
        "recommendations": recommendations,
        "enrichment_cache": cache,
    }


def _validated_payload(job: PersistenceJob) -> dict[str, Any]:
    if job.payload_schema_version == 2:
        return _v2_payload(job)
    raise MalformedPayloadError(
        f"unsupported persistence payload schema {job.payload_schema_version}"
    )


async def _upsert_cache(db: AsyncSession, entries: list[Mapping[str, Any]]) -> None:
    for entry in entries:
        artist_key = entry["artist_key"]
        title_key = entry["title_key"]
        statement = sqlite_insert(EnrichmentCache).values(
            artist_key=artist_key,
            title_key=title_key,
            artist_alias_key=loose_key(artist_key),
            title_alias_key=loose_key(title_key),
            payload=entry["payload"],
            updated_at=datetime.now(timezone.utc),
        )
        await db.execute(
            statement.on_conflict_do_update(
                index_elements=[EnrichmentCache.artist_key, EnrichmentCache.title_key],
                set_={
                    "payload": statement.excluded.payload,
                    "artist_alias_key": statement.excluded.artist_alias_key,
                    "title_alias_key": statement.excluded.title_alias_key,
                    "updated_at": statement.excluded.updated_at,
                },
            )
        )


async def persist_response_job(db: AsyncSession, job: PersistenceJob) -> None:
    """Validate and apply a response job without committing it."""
    values = _validated_payload(job)
    memory = MemoryService(db)
    if values["user_message"] is not None:
        await memory.save_user_message(job.session_id, values["user_message"]["content"])
    if values["assistant_message"] is not None:
        await memory.save_assistant_message(
            job.session_id,
            values["assistant_message"]["content"],
            values["recommendations"],
        )
    await _upsert_cache(db, values["enrichment_cache"])
    await db.flush()
