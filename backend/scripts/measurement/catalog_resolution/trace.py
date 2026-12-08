"""Per-proposal fate through one production turn, observed by wrapping pipeline
seams in place; app code is never edited."""
from __future__ import annotations

import logging
from collections import Counter
from contextvars import ContextVar
from dataclasses import dataclass, field

from app.api import recommendations as route
from app.catalog import enrichment_v2
from app.catalog.search.candidate import bounded_source_id
from app.llm.roles import get_fallback_llm_for_role, get_llm_for_role
from app.services import catalog_verifier, gates, planner, proposer, recommendation_service

_current: ContextVar["Trace"] = ContextVar("trace")
_ENRICHMENT_FAILURES = ("enrichment %s timed out", "enrichment %s was unavailable")


@dataclass
class Trace:
    plan: dict | None = None
    proposer_prompt: str | None = None
    proposer_calls: list[dict] = field(default_factory=list)
    batch: dict | None = None
    # (artist, title) -> catalog outcome and the winning row
    search: dict[tuple[str, str], dict] = field(default_factory=dict)
    # id(candidate) -> proposal key, for the winners the verifier kept
    winner_of: dict[int, tuple[str, str]] = field(default_factory=dict)
    verified_ids: dict[str, tuple[str, str]] = field(default_factory=dict)
    seen_dropped: set[str] = field(default_factory=set)
    gate_reason: dict[str, str] = field(default_factory=dict)
    # provider -> failure warnings logged during the turn
    provider_failures: Counter[str] = field(default_factory=Counter)


def current() -> Trace:
    return _current.get()


def _failed_provider(record: logging.LogRecord) -> str | None:
    """The provider a warning reports as failed, read from its format string and arguments."""
    if record.levelno != logging.WARNING:
        return None
    message = str(record.msg)
    if record.name == catalog_verifier.__name__:
        return record.args[0] if message.startswith("catalog provider %s failed") else None
    if record.name == enrichment_v2.__name__:
        return record.args[0] if message.startswith(_ENRICHMENT_FAILURES) else None
    # Lookup clients log their own failures; search adapters only repeat the verifier's.
    package, _, module = record.name.rpartition(".")
    return module.removesuffix("_lookup") if package == "app.catalog" else None


class _ProviderFailureCounter(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        trace = _current.get(None)
        provider = _failed_provider(record)
        # Warnings outside a measured turn belong to no row.
        if trace is not None and provider is not None:
            trace.provider_failures[provider] += 1


def start() -> Trace:
    trace = Trace()
    _current.set(trace)
    return trace


def _wrap_create(llm, label: str) -> None:
    completions = llm._client.chat.completions
    if getattr(completions, "_traced", False):
        return
    original = completions.create

    async def create(**request):
        call = {"served": label, "finish_reason": None, "usage": None, "error": None}
        current().proposer_calls.append(call)
        try:
            response = await original(**request)
        except Exception as exc:
            call["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
            raise
        choice = response.choices[0]
        call["finish_reason"] = choice.finish_reason
        call["content"] = choice.message.content
        if response.usage:
            call["usage"] = response.usage.model_dump()
        return response

    completions.create = create
    completions._traced = True


def install() -> None:
    _wrap_create(get_llm_for_role("proposer"), "primary")
    fallback = get_fallback_llm_for_role("proposer")
    if fallback is not None:
        _wrap_create(fallback, "fallback")

    plan = planner.plan

    async def traced_plan(*args, **kwargs):
        decision = await plan(*args, **kwargs)
        flags = decision.flags
        current().plan = {
            "action": decision.action,
            "genres_wanted": list(flags.genres_wanted.values),
            "countries": list(flags.countries.values),
            "similar_to_artists": list(flags.similar_to_artists),
            "wants_novelty": flags.wants_novelty,
        }
        return decision

    planner.plan = traced_plan

    build_prompt = proposer.build_proposer_prompt

    def traced_prompt(*args, **kwargs):
        text = build_prompt(*args, **kwargs)
        current().proposer_prompt = text
        return text

    proposer.build_proposer_prompt = traced_prompt

    propose = recommendation_service.propose_tracks

    async def traced_propose(*args, **kwargs):
        batch = await propose(*args, **kwargs)
        current().batch = {
            "raw_count": batch.raw_count,
            "blocklisted": batch.blocklisted,
            "malformed": batch.malformed,
            "tracks": [[t.artist, t.title] for t in batch.tracks],
        }
        return batch

    recommendation_service.propose_tracks = traced_propose

    search = catalog_verifier._search_proposal

    async def traced_search(proposal, *args, **kwargs):
        result = await search(proposal, *args, **kwargs)
        key = (proposal.artist, proposal.title)
        entry = {"outcome": result.outcome, "top_rows": [list(r) for r in result.top_rows[:6]]}
        if result.matches:
            best = min(result.matches, key=catalog_verifier._ambiguity_order_key)
            current().winner_of[id(best.candidate)] = key
            entry["tier"] = catalog_verifier._TIER_NAMES[best.tier]
            entry["has_url"] = catalog_verifier._has_usable_url(best.candidate)
            entry["has_id"] = bounded_source_id(best.candidate.source_id) is not None
        current().search[key] = entry
        return result

    catalog_verifier._search_proposal = traced_search

    verify = recommendation_service.verify_proposals

    async def traced_verify(*args, **kwargs):
        batch = await verify(*args, **kwargs)
        trace = current()
        for candidate in batch.candidates:
            trace.verified_ids[candidate.id] = trace.winner_of.get(id(candidate))
        return batch

    recommendation_service.verify_proposals = traced_verify

    filter_blocked = recommendation_service._filter_blocked

    def traced_filter(candidates, blocklist):
        kept, dropped = filter_blocked(candidates, blocklist)
        kept_ids = {c.id for c in kept}
        current().seen_dropped |= {c.id for c in candidates if c.id not in kept_ids}
        return kept, dropped

    recommendation_service._filter_blocked = traced_filter

    drop_reason = gates._drop_reason

    def traced_drop(candidate, *args, **kwargs):
        reason = drop_reason(candidate, *args, **kwargs)
        if reason is not None:
            current().gate_reason[candidate.id] = reason
        return reason

    gates._drop_reason = traced_drop
    logging.getLogger("app").addHandler(_ProviderFailureCounter())
    # The route binds planner as a module, so the patch above already reaches it.
    if route.planner is not planner:
        raise RuntimeError("the route no longer binds the planner module; the plan trace would miss it")
