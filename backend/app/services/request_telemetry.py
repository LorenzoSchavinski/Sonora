"""Per-request measurement record, threaded explicitly rather than via a ContextVar
that `asyncio.create_task` would copy into detached tasks. One emitted JSON row
per request; payload keys are only added, never renamed, so rows aggregate.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter, deque
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import asdict, dataclass, field
from time import monotonic
from typing import Any, Mapping
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.llm.fallback_telemetry import drain_counts, reset_fallback_counts
from app.llm.roles import fallback_assignment, role_assignment
from app.logging_config import TELEMETRY_LOGGER

logger = logging.getLogger(__name__)
_telemetry = logging.getLogger(TELEMETRY_LOGGER)

TELEMETRY_SCHEMA_VERSION = 3
PERSISTENCE_PAYLOAD_VERSION = 2
_TELEMETRY_PAYLOAD_FIELDS = frozenset(
    {
        "schema_version",
        "request_id",
        "emission_id",
        "outcome",
        "degraded",
        "error",
        "total",
        "timings",
        "substages",
        "llm",
        "models",
        "funnel",
        "planner_action",
        "conflict_override",
        "planner_flags",
        "arms",
        "delivered_sources",
        "profile_genre_overlap",
        "candidate_pool",
        "tracks",
        "enrichment_cache",
        "response_delivery",
        "database_persistence",
        "persistence_job_id",
        "persistence_state",
        "telemetry_state",
    }
)
# Emission dedup: request path and outbox worker both emit the same request_id,
# so it outlives any one RequestRecord, bounded by eviction of the oldest.
_EMITTED_IDS_MAX = 10_000
_emitted_request_ids: set[str] = set()
_emitted_request_id_order: deque[str] = deque()


def _remember_emitted(request_id: str) -> None:
    _emitted_request_ids.add(request_id)
    _emitted_request_id_order.append(request_id)
    while len(_emitted_request_id_order) > _EMITTED_IDS_MAX:
        _emitted_request_ids.discard(_emitted_request_id_order.popleft())


# Comparator arms and the no-persist switch, named here because the record is
# the only thing their sites share.
# Reduces the proposer prompt to request, profile, restrictions and contract.
PROPOSER_MINIMAL = "proposer_minimal"
# External related-artist hints are not gathered.
HINTS_OFF = "hints_off"
# The naive baseline: the proposer's own picks from request and profile alone,
# delivered as verified, with gates counted but never applied.
RAW_LLM = "raw_llm"
# Not a comparator arm: suppresses every write on the request path so a run does
# not mutate the state it measures. Reads are untouched — see `persisting`.
NO_PERSIST = "no_persist"


def requested(*names: str) -> dict[str, bool]:
    """The `arms` field for a request asking for `names`; see RequestRecord.arms
    for what the False means."""
    return dict.fromkeys(names, False)


@dataclass(frozen=True)
class DeliveredTrack:
    """One delivered pick, captured at `_deliver_v2` — the only frame where
    provenance, roles, score_band, rank_score and genres still coexist."""
    artist: str
    title: str
    artist_key: str
    source: str
    provenance: dict[str, str]
    roles: list[str]
    score_band: str | None
    rank_score: float
    genres: list[str]
    country: str | None
    release_year: int | None
    has_preview: bool
    validation_backfill: bool
    # The responder's own text for this pick.
    justification: str
    # Popularity and novelty evidence, so both metrics replay from the row alone.
    # `artist_in_known_history` spans the whole persisted history, not the profile.
    spotify_popularity: int | None
    profile_genre_overlap: bool
    artist_in_profile: bool
    artist_in_known_history: bool
    artist_id: str | None = None


@dataclass(frozen=True)
class PoolTrack:
    """One candidate the ranker ranked, delivered or not — the pool the MostPop
    baseline ranks. `nb_fan` is only inline when a runtime path already held it.
    """
    artist: str
    title: str
    artist_key: str
    source: str
    rank_score: float
    score_band: str | None
    spotify_popularity: int | None
    nb_fan: int | None
    delivered: bool
    artist_id: str | None = None


@dataclass
class SubTiming:
    """One sub-stage's elapsed seconds, aggregated over a batch; `max` is the
    slowest single call, the number a per-call timeout would have to clear."""
    total: float = 0.0
    max: float = 0.0
    calls: int = 0

    def add(self, seconds: float) -> None:
        self.total += seconds
        self.max = max(self.max, seconds)
        self.calls += 1


@dataclass
class LLMStage:
    """One LLM stage's retry accounting (planner / proposer / responder), so a
    stage timing is readable apart from its backoff and fallback attempts."""
    attempts: int = 0
    backoff_seconds: float = 0.0
    fallback: bool = False
    served_provider: str | None = None
    served_model: str | None = None


@dataclass(frozen=True)
class RoleModel:
    """The provider+model a role is CONFIGURED as; who actually answered is
    `llm[role].served_*`."""
    provider: str
    model: str


def _resolved_models() -> dict[str, RoleModel]:
    """Provider+model per role as llm/roles.py resolves them, captured per
    request so every timing is attributable to the model that produced it."""
    return {
        role: RoleModel(provider, model)
        for role, (provider, model) in role_assignment().items()
    }


def _emit_payload_once(payload: Mapping[str, Any], *, strict: bool) -> bool:
    """Write one row unless this process already wrote this request_id.
    A suppressed repeat counts as success except under ``strict``."""
    request_id = payload.get("request_id")
    if not isinstance(request_id, str):
        return False
    if request_id in _emitted_request_ids:
        if strict:
            logger.error(
                "strict telemetry emission suppressed: request %s already emitted "
                "in this process", request_id,
            )
            return False
        return True
    try:
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        _telemetry.info("%s", encoded)
    except Exception:
        if strict:
            raise
        logger.exception("telemetry row lost for request %s", request_id)
        return False
    _remember_emitted(request_id)
    return True


def validate_durable_telemetry_payload(payload: object, request_id: str) -> None:
    """Validate the current telemetry snapshot carried by a durable job."""
    from app.services.persistence_outbox import MalformedPayloadError

    if not isinstance(payload, Mapping):
        raise MalformedPayloadError("persistence telemetry must be an object")
    if set(payload) != _TELEMETRY_PAYLOAD_FIELDS:
        raise MalformedPayloadError("persistence telemetry has invalid fields")
    if payload["schema_version"] != TELEMETRY_SCHEMA_VERSION:
        raise MalformedPayloadError("persistence telemetry schema version is invalid")
    if payload["request_id"] != request_id:
        raise MalformedPayloadError(
            "persistence telemetry request_id does not match the job"
        )


@dataclass(frozen=True)
class ProfileGenreOverlap:
    """The novelty metric's numerator and denominator; the
    `novelty_overlap_warning` funnel key collapses them to a 0/1 flag."""
    overlapping: int
    delivered: int


@dataclass
class RequestRecord:
    request_id: str = field(default_factory=lambda: uuid4().hex)
    emission_id: str = field(default_factory=lambda: uuid4().hex)
    schema_version: int = TELEMETRY_SCHEMA_VERSION
    started: float | None = None
    clock: Callable[[], float] = field(default=monotonic, repr=False, compare=False)
    # Told each stage's name on entry, so a live view can follow the turn.
    on_stage: Callable[[str], None] | None = field(
        default=None, repr=False, compare=False
    )
    # How the turn ended, set by `failed` for everything but a clean one.
    # Anything but "ok" carries partial timings; aggregators must drop the row.
    outcome: str = "ok"
    # Whether the turn reached the listener through a failure path. Orthogonal to
    # `outcome` — a turn nothing matched is "ok" AND degraded.
    degraded: bool = False
    error: str | None = None
    timings: dict[str, float] = field(default_factory=dict)
    # Namespaced under the top-level stage that owns them.
    substages: dict[str, dict[str, SubTiming]] = field(default_factory=dict)
    llm: dict[str, LLMStage] = field(default_factory=dict)
    models: dict[str, RoleModel] = field(default_factory=_resolved_models)
    # Int counters only, passed as a plain dict by the shortage-cause helpers.
    funnel: dict[str, int] = field(default_factory=dict)
    planner_action: str | None = None
    # Set when the constraint builder overrode a `recommend` plan with a
    # question, telling it apart from one the planner itself emitted.
    conflict_override: str | None = None
    planner_flags: list[str] = field(default_factory=list)
    # Three states: absent when the arm was not asked for, False when it was and
    # the site it switches never ran, True when it applied — see `apply_arm`.
    arms: dict[str, bool] = field(default_factory=dict)
    tracks: list[DeliveredTrack] = field(default_factory=list)
    candidate_pool: list[PoolTrack] = field(default_factory=list)
    # The v2 response path opts into outbox deferral; direct enrichment callers
    # keep the immediate cache write.
    defer_enrichment_cache: bool = False
    enrichment_cache: list[dict[str, Any]] = field(default_factory=list)
    profile_genre_overlap: ProfileGenreOverlap | None = None
    response_delivery: dict[str, Any] = field(
        default_factory=lambda: {
            "status": "not_delivered",
            "delivered_tracks": [],
            "delivered_count": 0,
        }
    )
    database_persistence: dict[str, Any] = field(
        default_factory=lambda: {
            "mode": "persist",
            "status": "not_started",
            "error": None,
        }
    )
    persistence_job_id: int | None = None
    persistence_state: str = "not_started"
    telemetry_state: str = "pending"
    _frozen_payload: dict[str, Any] | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _finalized: bool = field(default=False, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        """Start a fresh task-local telemetry scope for every request record."""
        if self.started is None:
            self.started = self.clock()
        if NO_PERSIST in self.arms:
            self.arms[NO_PERSIST] = True
        reset_fallback_counts()

    @property
    def total(self) -> float:
        return self.clock() - self.started

    def drain_llm_counts(self) -> dict[str, int]:
        """Fold and clear fallback and truncation counts exactly once."""
        counts = drain_counts()
        self.funnel.update(counts)
        return counts

    @property
    def delivered_sources(self) -> dict[str, int]:
        """Provider distribution of the DELIVERED tracks, unlike the response's
        `source_counts` over the post-verification population."""
        return dict(Counter(track.source for track in self.tracks))

    @contextmanager
    def stage(self, name: str) -> Iterator[None]:
        """Record `name`'s elapsed seconds; timing only, never cancels.
        Accumulates, since a stage can run twice in one turn."""
        if self.on_stage is not None:
            self.on_stage(name)
        start = self.clock()
        try:
            yield
        finally:
            self.timings[name] = self.timings.get(name, 0.0) + self.clock() - start

    @contextmanager
    def substage(self, stage: str, name: str) -> Iterator[None]:
        """Record one call's elapsed seconds under `stage`, aggregated by
        `SubTiming`."""
        start = self.clock()
        try:
            yield
        finally:
            section = self.substages.setdefault(stage, {})
            section.setdefault(name, SubTiming()).add(self.clock() - start)

    def apply_arm(self, name: str) -> bool:
        """Whether `name` is switched on here, marking it as having applied.
        Call at the site the arm changes, past whatever makes it reachable."""
        if name not in self.arms:
            return False
        self.arms[name] = True
        return True

    def llm_stage(self, role: str) -> LLMStage:
        """The role's retry accounting, created on first use and mutated in
        place."""
        return self.llm.setdefault(role, LLMStage())

    def served(self, role: str, *, by_fallback: bool = False) -> None:
        """Attribute `role`'s accepted answer to the provider+model that wrote it.
        Call where the answer is ACCEPTED as usable, not where it merely parses."""
        if by_fallback:
            assignment = fallback_assignment(role)
            if assignment is None:
                return
            provider, model = assignment
        else:
            configured = self.models[role]
            provider, model = configured.provider, configured.model
        stage = self.llm_stage(role)
        stage.served_provider = provider
        stage.served_model = model

    def discard_served(self, role: str) -> None:
        """Withdraw `role`'s credit: its accepted answer was thrown away whole,
        so a null pair reads as nothing it wrote reaching the listener."""
        stage = self.llm_stage(role)
        stage.served_provider = None
        stage.served_model = None

    def failed(self, exc: BaseException) -> None:
        """How the turn ended when it did not end cleanly. `BaseException`
        because `asyncio.CancelledError` is not an `Exception`."""
        if isinstance(exc, asyncio.CancelledError):
            self.outcome = "cancelled"
            return
        self.outcome = "error"
        self.error = f"{type(exc).__name__}: {exc}"

    def set_response_delivery(
        self, delivered_tracks: list[Mapping[str, Any]]
    ) -> None:
        self.response_delivery = {
            "status": "delivered",
            "delivered_tracks": [dict(track) for track in delivered_tracks],
            "delivered_count": len(delivered_tracks),
        }

    def fail_persistence_enqueue(self, *, cancelled: bool = False) -> None:
        """Record a durable enqueue failure without exposing its cause. Emits
        immediately, so the route's later ``failed(exc)`` never reaches the row."""
        self.database_persistence = {
            "mode": "persist",
            "status": "enqueue_failed",
            "error": "durable persistence enqueue failed",
        }
        self.persistence_state = "enqueue_failed"
        if cancelled:
            self.outcome = "cancelled"
            self.error = None
        else:
            self.outcome = "error"
            self.error = "durable persistence enqueue failed"
        self.telemetry_state = "pending"
        self._update_frozen_lifecycle()
        self._finalized = True
        self.emit()

    def collect_enrichment_cache(
        self, artist_key: str, title_key: str, payload: Mapping[str, Any]
    ) -> None:
        entry = {
            "artist_key": artist_key,
            "title_key": title_key,
            "payload": dict(payload),
        }
        self.enrichment_cache = [
            cached
            for cached in self.enrichment_cache
            if (cached.get("artist_key"), cached.get("title_key"))
            != (artist_key, title_key)
        ]
        self.enrichment_cache.append(entry)

    def _payload_dict(self) -> dict[str, Any]:
        def track_payload(track: DeliveredTrack | PoolTrack) -> dict[str, Any]:
            payload = asdict(track)
            if payload["artist_id"] is None:
                del payload["artist_id"]
            return payload

        return {
            "schema_version": self.schema_version,
            "request_id": self.request_id,
            "emission_id": self.emission_id,
            "outcome": self.outcome,
            "degraded": self.degraded,
            "error": self.error,
            "total": round(self.total, 4),
            "timings": {name: round(s, 4) for name, s in self.timings.items()},
            "substages": {
                stage: {
                    name: {
                        "total": round(timing.total, 4),
                        "max": round(timing.max, 4),
                        "calls": timing.calls,
                    }
                    for name, timing in section.items()
                }
                for stage, section in self.substages.items()
            },
            "llm": {
                role: {
                    "attempts": stage.attempts,
                    "backoff_seconds": round(stage.backoff_seconds, 4),
                    "fallback": stage.fallback,
                    "served_provider": stage.served_provider,
                    "served_model": stage.served_model,
                }
                for role, stage in self.llm.items()
            },
            "models": {role: asdict(model) for role, model in self.models.items()},
            "funnel": self.funnel,
            "planner_action": self.planner_action,
            "conflict_override": self.conflict_override,
            "planner_flags": self.planner_flags,
            "arms": self.arms,
            "delivered_sources": self.delivered_sources,
            "profile_genre_overlap": (
                asdict(self.profile_genre_overlap) if self.profile_genre_overlap else None
            ),
            "candidate_pool": [track_payload(track) for track in self.candidate_pool],
            "tracks": [track_payload(track) for track in self.tracks],
            "enrichment_cache": self.enrichment_cache,
            "response_delivery": self.response_delivery,
            "database_persistence": self.database_persistence,
            "persistence_job_id": self.persistence_job_id,
            "persistence_state": self.persistence_state,
            "telemetry_state": self.telemetry_state,
        }

    def freeze(self) -> dict[str, Any]:
        """Freeze the finalized response evidence and timings once."""
        if self._frozen_payload is None:
            self._frozen_payload = json.loads(
                json.dumps(self._payload_dict(), ensure_ascii=False, allow_nan=False)
            )
        return self._frozen_payload

    def _update_frozen_lifecycle(self) -> None:
        if self._frozen_payload is None:
            return
        self._frozen_payload.update(
            {
                "outcome": self.outcome,
                "degraded": self.degraded,
                "error": self.error,
                "response_delivery": json.loads(
                    json.dumps(self.response_delivery, ensure_ascii=False, allow_nan=False)
                ),
                "database_persistence": json.loads(
                    json.dumps(self.database_persistence, ensure_ascii=False, allow_nan=False)
                ),
                "persistence_job_id": self.persistence_job_id,
                "persistence_state": self.persistence_state,
                "telemetry_state": self.telemetry_state,
            }
        )

    async def finalize(
        self,
        *,
        profile_id: int | None = None,
        db: AsyncSession | None = None,
        persistence_payload: Mapping[str, Any] | None = None,
        outbox=None,
    ):
        """Finalize response evidence and enqueue its durable persistence job.
        Only the enqueue: the worker emits the authoritative row afterwards."""
        from app.services.persistence_outbox import (
            PersistenceEnqueueError,
            get_bound_outbox,
            get_configured_outbox,
        )

        if self._finalized:
            return None

        if NO_PERSIST in self.arms:
            self.arms[NO_PERSIST] = True
            self.database_persistence = {
                "mode": "no_persist",
                "status": "skipped",
                "error": None,
            }
            self.persistence_state = "skipped"
            self.telemetry_state = "pending"
            self.freeze()
            self._update_frozen_lifecycle()
            self._finalized = True
            self.emit(strict=True)
            return None

        if profile_id is None or persistence_payload is None:
            raise ValueError("persist finalization needs a profile and payload")

        self.database_persistence = {
            "mode": "persist",
            "status": "pending",
            "error": None,
        }
        self.persistence_state = "pending"
        frozen = self.freeze()
        durable_payload = {
            **dict(persistence_payload),
            "schema_version": PERSISTENCE_PAYLOAD_VERSION,
            "request_id": self.request_id,
            "emission_id": self.emission_id,
            "profile_id": profile_id,
            "enrichment_cache": frozen["enrichment_cache"] or list(
                persistence_payload.get("enrichment_cache", [])
            ),
            "response_delivery": frozen["response_delivery"],
            "evidence": {
                "tracks": frozen["tracks"],
                "candidate_pool": frozen["candidate_pool"],
            },
            "telemetry": frozen,
        }
        try:
            if db is None:
                raise PersistenceEnqueueError("durable persistence enqueue needs a session")
            if outbox is None:
                outbox = get_bound_outbox(db) or get_configured_outbox()
            # The outbox must already be running: lifespan starts it before any
            # request (app/main.py), and tests start it in the `db` fixture.
            result = await outbox.enqueue_and_commit(
                db,
                self.request_id,
                profile_id,
                durable_payload,
                payload_schema_version=PERSISTENCE_PAYLOAD_VERSION,
            )
        except BaseException as enqueue_error:
            # BaseException, not Exception: emit() short-circuits on a "pending"
            # persistence_state, so a cancelled request would emit no row at all.
            if db is not None:
                try:
                    await db.rollback()
                except Exception as rollback_error:
                    logger.warning(
                        "persistence enqueue rollback failed: %s",
                        type(rollback_error).__name__,
                    )
            cancelled = isinstance(enqueue_error, asyncio.CancelledError)
            # Ambiguous commit: a cancellation or driver timeout can fire after
            # the INSERT committed, so read back before declaring failure.
            persisted = None
            if outbox is not None:
                try:
                    persisted = await outbox.get_job(self.request_id)
                except Exception as readback_error:
                    logger.warning(
                        "persistence enqueue readback failed for %s: %s",
                        self.request_id, type(readback_error).__name__,
                    )
            if persisted is not None:
                logger.warning(
                    "persistence enqueue raised after persisting request %s (%s); "
                    "treating as enqueued", self.request_id, type(enqueue_error).__name__,
                )
                self.persistence_job_id = persisted.id
                self._update_frozen_lifecycle()
                self._finalized = True
                outbox.notify()
                if cancelled:
                    raise
                return persisted
            self.fail_persistence_enqueue(cancelled=cancelled)
            if (
                cancelled
                or isinstance(enqueue_error, PersistenceEnqueueError)
                or not isinstance(enqueue_error, Exception)
            ):
                raise
            raise PersistenceEnqueueError(
                "durable persistence enqueue failed"
            ) from enqueue_error

        self.persistence_job_id = result.id
        self._update_frozen_lifecycle()
        self._finalized = True
        outbox.notify()
        return result.job

    def payload(self) -> dict:
        """The batch harness's row for this request."""
        return self._frozen_payload or self._payload_dict()

    def emit(self, *, strict: bool = False) -> bool:
        """One JSON line per request; data, not a log message. Guarded because
        callers emit from a `finally`, unless `strict` asks it to raise."""
        try:
            if self.persistence_state == "pending":
                return False
            self.telemetry_state = "emitted"
            self._update_frozen_lifecycle()
            emitted = _emit_payload_once(self.payload(), strict=strict)
            if not emitted:
                self.telemetry_state = "failed"
                self._update_frozen_lifecycle()
            return emitted
        except Exception:
            self.telemetry_state = "failed"
            self._update_frozen_lifecycle()
            if strict:
                raise
            logger.exception("telemetry row lost for request %s", self.request_id)
            return False
        finally:
            reset_fallback_counts()


def substage(
    record: RequestRecord | None, stage: str, name: str
) -> AbstractContextManager[None]:
    """`RequestRecord.substage`, tolerant of a caller that keeps no record, so
    the fan-out loops stay free of `if record is not None`."""
    return record.substage(stage, name) if record is not None else nullcontext()


async def emit_persistence_job(job) -> None:
    """Emit the immutable telemetry snapshot carried by a durable job. Raises
    when the process-local dedup suppressed the row, so it stays owed."""
    from app.services.persistence_outbox import (
        MalformedPayloadError,
        PermanentTelemetryError,
    )

    raw = job.payload.get("telemetry") if isinstance(job.payload, Mapping) else None
    if not isinstance(raw, Mapping):
        raise MalformedPayloadError("persistence job has no telemetry snapshot")
    validate_durable_telemetry_payload(raw, job.request_id)
    payload = json.loads(json.dumps(raw, ensure_ascii=False, allow_nan=False))
    persistence_succeeded = job.state == "succeeded"
    persistence_status = "committed" if persistence_succeeded else "failed"
    payload.update(
        {
            "persistence_job_id": job.id,
            "persistence_state": job.state,
            "telemetry_state": "emitted",
            "database_persistence": {
                "mode": "persist",
                "status": persistence_status,
                "error": None if persistence_succeeded else "durable persistence failed",
            },
        }
    )
    if not _emit_payload_once(payload, strict=True):
        raise PermanentTelemetryError(
            f"telemetry row for request {job.request_id!r} was already emitted "
            "in this process"
        )


def llm_stage(record: RequestRecord | None, role: str) -> LLMStage:
    """`RequestRecord.llm_stage`, same tolerance: a detached accounting object
    when there is no record, whose task-local counters reset here."""
    if record is None:
        reset_fallback_counts()
        return LLMStage()
    return record.llm_stage(role)


def served(record: RequestRecord | None, role: str, *, by_fallback: bool = False) -> None:
    """`RequestRecord.served`, same tolerance: every acceptance site is
    reachable without a record."""
    if record is not None:
        record.served(role, by_fallback=by_fallback)


def apply_arm(record: RequestRecord | None, name: str) -> bool:
    """`RequestRecord.apply_arm`, same tolerance: no record is no arm, so every
    direct caller stays on the default path."""
    return record is not None and record.apply_arm(name)


def persisting(record: RequestRecord | None) -> bool:
    """Whether this request may write, i.e. NO_PERSIST is not switched on.
    Guards every write on the request path; reads are untouched."""
    return not apply_arm(record, NO_PERSIST)
