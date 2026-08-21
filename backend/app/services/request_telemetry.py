"""Per-request measurement record (spec §15).

One record per request, created by the caller and threaded explicitly through
the pipeline entry points. Not a ContextVar: `asyncio.create_task` copies the
context, so a detached task would inherit stale request state, and the
measurement harness never enters the HTTP route — the one caller whose numbers
§15 collects would see nothing.

The record holds primitives only; recommendation_service builds the per-track
rows from its CandidateTracks. That keeps this module out of the pipeline's
import graph, which the planner (itself an importer) would otherwise close into
a cycle. `llm.roles` is the one exception and is not part of that graph: it
resolves settings into a provider+model pair and nothing else.

One emitted row (`payload`), the format a batch aggregator parses:

    request_id        str
    outcome           "ok" | "error" | "cancelled" | "no_profile" | "skipped"
    degraded          bool, orthogonal to outcome — see RequestRecord.degraded
    error             "Type: message" when outcome is "error", else null
    total             float, seconds
    timings           {stage: seconds}
    substages         {stage: {name: {total, max, calls}}}   see SubTiming
    llm               {role: {attempts, backoff_seconds, fallback,
                              served_provider, served_model}}   see LLMStage
    models            {role: {provider, model}}             CONFIGURED per role
    funnel            {key: int}                             §15 count axis
    planner_action    "recommend" | "ask_followup" | "update_profile" | "chitchat"
    conflict_override "artist_conflict" | "genre_conflict" | null   §6.1
    planner_flags     [flag name]
    arms              {switch: bool}                         §15d, see RequestRecord.arms
    delivered_sources {provider: count}                      DELIVERED, not verified
    novelty_overlap   {overlapping, delivered} | null
    tracks            [DeliveredTrack]                       recommend turns only

Keys are only ever added, never renamed or repurposed: rows from different
campaign days are aggregated together.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import asdict, dataclass, field
from time import perf_counter
from uuid import uuid4

from app.llm.roles import fallback_assignment, role_assignment
from app.logging_config import TELEMETRY_LOGGER

logger = logging.getLogger(__name__)
_telemetry = logging.getLogger(TELEMETRY_LOGGER)

# §15's comparator arms and the campaign switch. Named here because the record
# is the only thing the sites they act on share: the proposer prompt, the hint
# fan-out and every write on the request path are otherwise unrelated code.
#
# §15 arm 2, "ablated proposer prompt": there is no anti-popularity RULE to
# delete — §7 makes the wording itself the choice, fixing the proposal rule as
# "released, canonical, catalog-findable" (NEVER "recognizable"). So the arm is
# a substitution of that one line (llm/prompts/proposer_prompt.py).
PROPOSER_NAIVE_WORDING = "proposer_naive_wording"
# §15 arm 3: the external related-artist hints (§5.1, OWNER-1) are not gathered,
# so the deviation is measured rather than assumed.
HINTS_OFF = "hints_off"
# Not a comparator arm: a run must not mutate the state it measures. Every write
# on the request path is suppressed, reads are untouched — see `persisting`.
NO_PERSIST = "no_persist"


def requested(*names: str) -> dict[str, bool]:
    """The `arms` field for a request that asks for `names`; see
    RequestRecord.arms for what the False in it means."""
    return dict.fromkeys(names, False)


@dataclass(frozen=True)
class DeliveredTrack:
    """One delivered pick. Captured at `_finish_v2`, the only frame where
    provenance, roles, score_band, rank_score and the genre vector still
    coexist — the response and persistence shapes one frame later drop all
    five."""
    artist: str
    title: str
    artist_key: str
    source: str
    alt_sources: list[str]
    provenance: dict[str, str]
    roles: list[str]
    score_band: str | None
    rank_score: float
    genres: list[str]
    country: str | None
    release_year: int | None
    has_preview: bool
    validation_backfill: bool
    # The responder's own text for this pick. Carried here so the offline
    # justification review (evidence given vs text produced) is a read over the
    # emitted rows rather than a second collection pass.
    justification: str


@dataclass
class SubTiming:
    """One sub-stage's elapsed seconds, aggregated over a batch.

    `total` is what the parent stage spent on it across the whole request;
    `max` is the slowest single call, which is the number a per-call timeout
    would have to clear. One row per call is deliberately not kept — a batch of
    30 proposals times 4 providers would bury the record in samples nothing
    reads back.
    """
    total: float = 0.0
    max: float = 0.0
    calls: int = 0

    def add(self, seconds: float) -> None:
        self.total += seconds
        self.max = max(self.max, seconds)
        self.calls += 1


@dataclass
class LLMStage:
    """One LLM stage's retry accounting (planner / proposer / responder).

    Without it a stage timing silently contains its own 429 backoff and, on the
    OWNER-13 path, a whole second provider attempt — so the p95 a budget is set
    from bakes in the retry that budget is supposed to contain. `attempts`
    counts every provider call the stage made, the fallback provider's included;
    `fallback` is what tells them apart.

    `served_provider`/`served_model` name the pair that authored the answer the
    pipeline ACCEPTED from this role — stamped at the acceptance point, and
    overwritten by a later accepted answer when the role runs twice in one turn
    (the responder does, when §13 repair drops every pick), so the last one is
    what shipped. An acceptance later discarded whole withdraws its own stamp
    (`discard_served`). Both null means nothing this role wrote reached the
    listener: the turn degraded deterministically, whatever `fallback` says
    about the attempt.
    """
    attempts: int = 0
    backoff_seconds: float = 0.0
    fallback: bool = False
    served_provider: str | None = None
    served_model: str | None = None


@dataclass(frozen=True)
class RoleModel:
    """The provider+model a role is CONFIGURED as. Who actually answered is
    `llm[role].served_*` — only ever set for roles that ran, while this section
    names every role's assignment, arm-identifying the whole row."""
    provider: str
    model: str


def _resolved_models() -> dict[str, RoleModel]:
    """Provider+model per role as llm/roles.py resolves them (the same path
    /health reports). Captured per request: without it no timing row is
    attributable to the model that produced it, and comparing models is the
    point of collecting them."""
    return {
        role: RoleModel(provider, model)
        for role, (provider, model) in role_assignment().items()
    }


@dataclass(frozen=True)
class NoveltyOverlap:
    """§5.8's numerator and denominator. The `novelty_overlap_warning` funnel
    key collapses them to a 0/1 flag; §15's novelty metric needs the raw pair."""
    overlapping: int
    delivered: int


@dataclass
class RequestRecord:
    request_id: str = field(default_factory=lambda: uuid4().hex[:12])
    started: float = field(default_factory=perf_counter)
    # How the turn ended, set by `failed` for everything but a clean one. "ok"
    # means the request completed — what it produced is `planner_action`'s to
    # say. Anything else means the row is not a completed turn and an aggregator
    # must drop it before averaging: a request that died mid-pipeline still
    # emits, and its timings, funnel and per-track rows are all partial (the
    # tracks are captured before the persist commit, so a failed commit leaves
    # rows for tracks nobody was ever shown). "skipped" is the measurement
    # harness's mark for a planner action it deliberately does not execute —
    # the row is real up to the planner and missing every stage after it.
    outcome: str = "ok"
    # Whether the turn reached the listener through a failure path: a stage
    # degraded to a deterministic fallback (the §3.1 planner templates, the
    # OWNER-7 responder/chitchat/profile templates) or §12 answered
    # empty-handed. ORTHOGONAL to `outcome`, which describes how the REQUEST
    # ended — the outage-apology turn is "ok" AND degraded, and an aggregator
    # that counts it as a served turn averages its near-zero timings into the
    # p95.
    #
    # A plain flag because the cause is already named on the row, and a second
    # copy could only disagree with it: `proposer_failed`, `responder_fallback`,
    # `validation_dropped_all` and `ranked`/`delivered` in the funnel;
    # `planner_action` for the planner and route templates, with the presence of
    # a `responder` timing separating a failed chitchat reply from the planner
    # outage that never called one.
    degraded: bool = False
    error: str | None = None
    timings: dict[str, float] = field(default_factory=dict)
    # Sub-timings, namespaced under the top-level stage that owns them, so an
    # aggregator can tell what the verification stage cost from what spotify
    # cost inside it.
    substages: dict[str, dict[str, SubTiming]] = field(default_factory=dict)
    llm: dict[str, LLMStage] = field(default_factory=dict)
    models: dict[str, RoleModel] = field(default_factory=_resolved_models)
    # The §15 funnel's home. Its contract is unchanged — int counters only,
    # passed around as a plain dict by the §12 cause helpers.
    funnel: dict[str, int] = field(default_factory=dict)
    # Every planner action produces a row, so the aggregator needs to slice by
    # it: the contradictory-intent cohort is answered by a clarifying question
    # and never reaches the recommend path at all.
    planner_action: str | None = None
    # §6.1's conflict reason, set when the constraint builder overrode a
    # `recommend` plan with a clarifying question. `planner_action` then carries
    # the authoritative outcome ("ask_followup"), and this is what tells that
    # override apart from an ask_followup the planner itself emitted.
    conflict_override: str | None = None
    planner_flags: list[str] = field(default_factory=list)
    # §15d switches: the comparator arms and the no-persist campaign switch.
    # Per-request rather than per-process: `get_settings` is lru_cached, so a
    # settings-level switch cannot be flipped between two runs inside one
    # harness process, and every emitted row self-describes what produced it.
    #
    # Three states, and the difference between the last two is the whole point:
    # a key is ABSENT when the arm was not asked for, False when it was asked
    # for and the site it switches never ran (a more_by turn skips the proposer
    # entirely, a request with no resolved seed gathers no hints either way),
    # True when it applied. An aggregator groups rows by arm, so a row claiming
    # an ablation that a full-pipeline row would have matched exactly silently
    # poisons the comparison — hence `apply_arm`, called AT the site.
    arms: dict[str, bool] = field(default_factory=dict)
    tracks: list[DeliveredTrack] = field(default_factory=list)
    novelty_overlap: NoveltyOverlap | None = None

    @property
    def total(self) -> float:
        return perf_counter() - self.started

    @property
    def delivered_sources(self) -> dict[str, int]:
        """Provider distribution of the DELIVERED tracks. Not the response's
        `source_counts`, which is the post-verification population."""
        return dict(Counter(track.source for track in self.tracks))

    @contextmanager
    def stage(self, name: str) -> Iterator[None]:
        """Record `name`'s elapsed seconds. Timing only — it never cancels and
        never raises on overrun; §14 adds the deadline to this same wrapper.

        Accumulates rather than overwrites: a stage can run twice in one turn
        (the responder answers again in no-candidates mode when §13 repair
        drops every pick), and what a budget is spent against is the sum.
        """
        start = perf_counter()
        try:
            yield
        finally:
            self.timings[name] = self.timings.get(name, 0.0) + perf_counter() - start

    @contextmanager
    def substage(self, stage: str, name: str) -> Iterator[None]:
        """Record one call's elapsed seconds under `stage`. Same timing-only
        contract as `stage`; the aggregation is `SubTiming`'s."""
        start = perf_counter()
        try:
            yield
        finally:
            section = self.substages.setdefault(stage, {})
            section.setdefault(name, SubTiming()).add(perf_counter() - start)

    def apply_arm(self, name: str) -> bool:
        """Whether `name` is switched on here, marking it as having applied.

        Called at the site the arm changes and past whatever makes that site
        reachable, so what the row reports is what the request actually ran
        rather than what it was asked for (see `arms`).
        """
        if name not in self.arms:
            return False
        self.arms[name] = True
        return True

    def llm_stage(self, role: str) -> LLMStage:
        """The role's retry accounting, created on first use. Mutated in place
        by the retry loop, which has too many exits to report at each one."""
        return self.llm.setdefault(role, LLMStage())

    def served(self, role: str, *, by_fallback: bool = False) -> None:
        """Attribute `role`'s accepted answer to the provider+model that wrote
        it, onto `llm[role]`. Without the stamp a row names the primary as the
        author of an answer the secondary wrote, which silently misattributes
        samples in the model comparison they are collected for.

        Called where the answer is ACCEPTED as usable, never where it merely
        parses: a payload the pipeline goes on to reject (either responder mode
        on a blank §13 message) must credit no one.

        The fallback pair is resolved here rather than handed in: the failover
        sites hold a provider object, not the pair behind it. A role whose
        fallback pair is not configured leaves the stage unstamped — this runs
        inside the failover's own machinery and must not be able to decide
        whether the failover works.
        """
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
        """Withdraw `role`'s credit: the answer it named was accepted and then
        thrown away whole (§13 repair dropping every pick), so nothing it wrote
        reached the listener. A later accepted answer re-stamps; none leaves the
        pair null, which is what a deterministically-degraded turn must read as.
        """
        stage = self.llm_stage(role)
        stage.served_provider = None
        stage.served_model = None

    def failed(self, exc: BaseException) -> None:
        """How the turn ended when it did not end cleanly.

        `BaseException`, because `asyncio.CancelledError` is not an `Exception`:
        a handler that misses it leaves the default "ok" on a request nobody was
        served. Cancellation is its own outcome and carries no `error` — nothing
        failed, the request went away — and an aggregator counts the two apart.
        """
        if isinstance(exc, asyncio.CancelledError):
            self.outcome = "cancelled"
            return
        self.outcome = "error"
        self.error = f"{type(exc).__name__}: {exc}"

    def payload(self) -> dict:
        """The batch harness's row for this request."""
        return {
            "request_id": self.request_id,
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
            "novelty_overlap": (
                asdict(self.novelty_overlap) if self.novelty_overlap else None
            ),
            "tracks": [asdict(track) for track in self.tracks],
        }

    def emit(self) -> None:
        """One JSON line per request. Data, not a log message: the line carries
        no timestamp, level or prefix (see logging_config.TELEMETRY_LOGGER).

        Called by whoever created the record, once, covering every exit from
        the route — including the actions that never reach the pipeline.

        The one guarded call on the request path, and guarded for a reason
        rather than out of caution: every caller emits from a `finally`, so an
        unserialisable payload or a broken handler would replace the request's
        result or mask the exception on its way out. Measurement must not be
        able to change what it measures — a lost row is the cheaper failure.
        """
        try:
            _telemetry.info("%s", json.dumps(self.payload(), ensure_ascii=False))
        except Exception:
            logger.exception("telemetry row lost for request %s", self.request_id)


def substage(
    record: RequestRecord | None, stage: str, name: str
) -> AbstractContextManager[None]:
    """`RequestRecord.substage`, tolerant of a caller that keeps no record.

    Every stage owning sub-timings is reachable without one (tests call them
    directly), and a null context here is what keeps `if record is not None`
    out of the fan-out loops."""
    return record.substage(stage, name) if record is not None else nullcontext()


def llm_stage(record: RequestRecord | None, role: str) -> LLMStage:
    """`RequestRecord.llm_stage`, same tolerance: a detached accounting object
    when there is no record, so the retry loops never branch on it."""
    return record.llm_stage(role) if record is not None else LLMStage()


def served(record: RequestRecord | None, role: str, *, by_fallback: bool = False) -> None:
    """`RequestRecord.served`, same tolerance: every acceptance site is
    reachable without a record."""
    if record is not None:
        record.served(role, by_fallback=by_fallback)


def apply_arm(record: RequestRecord | None, name: str) -> bool:
    """`RequestRecord.apply_arm`, same tolerance: no record is no arm, which is
    what keeps production and every direct caller on the default path."""
    return record is not None and record.apply_arm(name)


def persisting(record: RequestRecord | None) -> bool:
    """Whether this request may write, i.e. NO_PERSIST is not switched on.

    Guards every write on the request path: a measurement run must not mutate
    the state it measures, or repeated runs read a growing blocklist and
    "variance across repetitions" becomes state drift. Reads are untouched — a
    campaign run still needs the real profile and the real blocklist as input.
    """
    return not apply_arm(record, NO_PERSIST)
