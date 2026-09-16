"""What a chat proposal changes: display_text lines and taste-list moves, as the
LLM answers it, the proposal stores it, and the user and the proposer read it."""
from collections.abc import Sequence
from dataclasses import dataclass

# The taste_features lists a proposal may move terms in and out of.
TASTE_LISTS = ("genres", "artists_core", "instruments", "avoid")

# How each list's moves read as a statement: "- avoid: pagode" lifts a rejection,
# which a prompt reading "-" as a dislike would take for the opposite.
_MOVE_SENTENCES = {
    "genres": ("now likes genre: {}", "no longer likes genre: {}"),
    "artists_core": ("now a core artist: {}", "no longer a core artist: {}"),
    "instruments": ("now likes instrument: {}", "no longer likes instrument: {}"),
    "avoid": ("now avoids: {}", "no longer avoids: {}"),
}


@dataclass(frozen=True)
class FeatureMoves:
    add: tuple[str, ...] = ()
    remove: tuple[str, ...] = ()

    def as_json(self) -> dict[str, list[str]]:
        return {"add": list(self.add), "remove": list(self.remove)}


@dataclass(frozen=True)
class ProfileDiff:
    added: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    genres: FeatureMoves = FeatureMoves()
    artists_core: FeatureMoves = FeatureMoves()
    instruments: FeatureMoves = FeatureMoves()
    avoid: FeatureMoves = FeatureMoves()

    @classmethod
    def from_json(cls, stored: dict) -> "ProfileDiff":
        features = stored.get("features", {})
        return cls(
            added=tuple(stored.get("added", ())),
            removed=tuple(stored.get("removed", ())),
            **{
                name: FeatureMoves(
                    add=tuple(features.get(name, {}).get("add", ())),
                    remove=tuple(features.get(name, {}).get("remove", ())),
                )
                for name in TASTE_LISTS
            },
        )

    def moves(self, name: str) -> FeatureMoves:
        return getattr(self, name)

    def as_json(self) -> dict:
        return {
            "added": list(self.added),
            "removed": list(self.removed),
            "features": {name: self.moves(name).as_json() for name in TASTE_LISTS},
        }

    def _summary_lines(self) -> list[str]:
        return [f"+ {line}" for line in self.added] + [f"- {line}" for line in self.removed]

    def lines(self) -> list[str]:
        """The change as the card and the proposal summaries render it: "+ / -" lines."""
        lines = self._summary_lines()
        for name in TASTE_LISTS:
            moves = self.moves(name)
            lines += [f"+ {name}: {term}" for term in moves.add]
            lines += [f"- {name}: {term}" for term in moves.remove]
        return lines

    def sentences(self) -> list[str]:
        """The change as a prompt reads it: summary lines keep "+ / -", list moves
        are spelled out."""
        lines = self._summary_lines()
        for name in TASTE_LISTS:
            added, removed = _MOVE_SENTENCES[name]
            moves = self.moves(name)
            lines += [added.format(term) for term in moves.add]
            lines += [removed.format(term) for term in moves.remove]
        return lines


def apply_moves(current: Sequence[str], moves: FeatureMoves) -> list[str]:
    """The list after the moves: removals matched case-insensitively, additions
    appended in order, nothing repeated."""
    dropped = {term.casefold() for term in moves.remove}
    kept = [term for term in current if term.casefold() not in dropped]
    held = {term.casefold() for term in kept}
    for term in moves.add:
        if term.casefold() not in held:
            held.add(term.casefold())
            kept.append(term)
    return kept


def moves_between(before: Sequence[str], after: Sequence[str]) -> FeatureMoves:
    """The moves that turn one list into another, matched case-insensitively."""
    old = {term.casefold() for term in before}
    new = {term.casefold() for term in after}
    return FeatureMoves(
        add=tuple(term for term in after if term.casefold() not in old),
        remove=tuple(term for term in before if term.casefold() not in new),
    )
