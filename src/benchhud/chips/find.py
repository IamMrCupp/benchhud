"""Find a chip from what was typed — tried as a mark and as a part number.

At the bench the operator types what's in front of them without saying which
it is: the mark printed on a small part (``X1=6A``), or the part number
printed whole on a bigger one (``EX1234QFN``) — often only the start of it,
because it's long and the candidates are wanted before it's all typed. So the
text is looked up as a mark, as a whole part number and as the start of one,
and the answers come back as one list:

1. **The chip whose part number it is, first.** A part number is a chip's
   identity, so typing one in full is the strongest thing there is to go on.
2. **Then the marks, in the order the source ranked them**
   (:mod:`benchhud.chips.marking`), **with the starts of part numbers merged
   in by how near they are.**

Near is how many characters stand between what was typed and the candidate:

- for the start of a part number, how much is left to type;
- for a mark, how far the code's length is from the text's — what's left to
  type of a code still being typed, or what was typed past a code found
  whole (``X1=6A`` is two past ``X1=``). A code that *is* the text is 0.

A start goes ahead of the next mark when it's nearer; on a tie the mark goes
first. The marks never change order among themselves — a code found whole
still beats one still being typed, as the marking rules say — so a start can
only go *between* them. One thing follows from that: a short code found whole
holds back the marks after it. Typing ``AB12`` in a library with a chip coded
``A`` (three typed past it) lists ``AB12Q`` and ``AB12QF`` ahead of ``A``, and
so ahead of a code ``AB12X`` behind it, though that's one from done. Only
part numbers nearer than the shortest code found whole can pass it, which at
the bench is a few rows. The other way round — ``A`` ahead of ``AB12Q`` — is
the bug this order exists to avoid.

Why: a short code turns up whole at the start of nearly anything, so
``TPS62130`` lists ``TPS62130RGT`` (one left to type) ahead of chips coded
``T`` or ``TP``, which are seven and six characters short of what was typed.
And a mark one key from done (``EXC`` typed, code ``EXCQ``) isn't buried under
every part number that starts ``EXC``: those all have more left to type.

A chip found more than one way is one candidate, carrying every fact, at the
best place any of them earns it.

A mark is found from its first character on. The start of a part number is
looked up from :data:`MIN_PART_NUMBER_START` characters as typed: before that
it would list every part a maker has. A part number typed in full is found at
any length.

It's still a list, never one answer: a full part number can also be the start
of the mark on some other chip, and both are shown.

**Only what's shown.** Find chip lists the best 200. Given a ``limit``,
:func:`find_chips` works out that many — the same candidates, in the same
order, with the same facts as working out every one — and counts the rest
without building them. From a :class:`~benchhud.chips.composite.CompositeChipSource`
that's the difference that matters: it merges a candidate only when it's
reached (:class:`~benchhud.chips.composite.Ranked`).

No Qt, no I/O of its own. It doesn't catch what a source raises — a source
isn't meant to raise, and the caller that keeps this off the GUI thread is the
one that knows what to say when it does.

**Where a value came from.** When the source puts several sources together
(:class:`~benchhud.chips.composite.CompositeChipSource` over two or more),
:func:`with_provenance` hangs each candidate's
:class:`~benchhud.chips.composite.MergedChip` on it: which source supplied
each value, and where they disagree. With one source there's nothing to tell
apart, and a candidate carries none.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace

from benchhud.chips.composite import MergedChip, Ranked
from benchhud.chips.marking import MarkingMatch, normalise_mark
from benchhud.chips.model import Chip, mpn_key
from benchhud.chips.source import ChipSource

log = logging.getLogger(__name__)

#: The fewest characters (ends trimmed, counted as typed, before case is
#: folded) the start of a part number is looked up from. One or two would
#: list every part from a maker; a mark is still found from the first.
MIN_PART_NUMBER_START = 3


@dataclass(frozen=True)
class Candidate:
    """One chip the typed text could be, and what made it one.

    ``by_part_number`` says the text is this chip's part number, and
    ``by_part_number_start`` that it's the start of it (never both: the whole
    of it says more). ``match`` is the marking that matched, when one did. At
    least one of the three holds.

    ``merged`` is where each of the chip's values came from, when it was put
    together from several sources — see :func:`with_provenance`.
    """

    chip: Chip
    by_part_number: bool = False
    match: MarkingMatch | None = None
    merged: MergedChip | None = None
    by_part_number_start: bool = False


class FoundChips(list[Candidate]):
    """:func:`find_chips`' answer: the candidates, and how many there were.

    ``total`` counts every candidate, listed here or not.
    """

    def __init__(self, candidates: Iterable[Candidate] = (), total: int | None = None) -> None:
        super().__init__(candidates)
        self.total = len(self) if total is None else total


def short_of_part_number_start(text: str | None) -> bool:
    """Whether ``text`` is too short to be looked up as the start of a part number."""
    return len(normalise_mark(text)) < MIN_PART_NUMBER_START


def _length(text: str) -> int:
    return len(normalise_mark(text).casefold())


class _Listed[T]:
    """A source's answers as it gave them, read like a
    :class:`~benchhud.chips.composite.Ranked`: in order, by key, and the keys."""

    def __init__(self, items: list[T], key_of: Callable[[T], str]) -> None:
        self._items = items
        self._first: dict[str, T] = {}
        for item in items:
            self._first.setdefault(key_of(item), item)

    def __iter__(self) -> Iterator[T]:
        return iter(self._items)

    def get(self, key: str) -> T | None:
        return self._first.get(key)

    def keys(self) -> Iterable[str]:
        return self._first.keys()


def _marks(source: ChipSource, typed: str) -> Ranked[MarkingMatch] | _Listed[MarkingMatch]:
    # A source with ranked_by_marking (a composite) promises what the plain
    # path checks for: every match has a part number, in ranked order.
    ranked = getattr(source, "ranked_by_marking", None)
    if callable(ranked):
        return ranked(typed)
    matches = [match for match in source.by_marking(typed) or () if match.chip.key]
    return _Listed(matches, lambda match: match.chip.key)


def _starts(source: ChipSource, typed: str, wanted: str) -> Ranked[Chip] | _Listed[Chip]:
    # A source with ranked_by_mpn_prefix (a composite) promises what the
    # plain path sees to: every chip starts with the text, nearest first.
    ranked = getattr(source, "ranked_by_mpn_prefix", None)
    if callable(ranked):
        return ranked(typed)
    starts = [chip for chip in source.by_mpn_prefix(typed) or () if chip.key.startswith(wanted)]
    starts.sort(key=lambda chip: len(chip.key))  # nearest first; ties as the source gave them
    return _Listed(starts, lambda chip: chip.key)


_END = object()


def find_chips(source: ChipSource, text: str | None, limit: int | None = None) -> FoundChips:
    """Every chip ``text`` could be, best first.

    See the module docstring for the order. Whitespace is treated the way a
    mark's is (ends trimmed, inner runs as one space). Nothing typed finds
    nothing.

    ``limit`` is how many to work out, from the top; ``total`` on the answer
    still counts them all. Without one, every candidate is worked out.
    """
    typed = normalise_mark(text)
    if not typed:
        return FoundChips()
    if limit is not None:
        limit = max(limit, 0)
    wanted = mpn_key(typed)
    typed_length = _length(typed)
    whole = source.get(typed)
    if whole is not None and whole.key != wanted:
        whole = None  # not the part number asked for: a source's mistake, not an answer
    marks = _marks(source, typed)
    starts: Ranked[Chip] | _Listed[Chip] = _Listed([], lambda chip: chip.key)
    if not short_of_part_number_start(typed):
        starts = _starts(source, typed, wanted)
    if whole is None:
        # A source whose lookup by part number missed it, but whose search by
        # the start found it: it's still the part number that was typed.
        whole = starts.get(wanted)

    def mark_distance(match: MarkingMatch) -> int:
        return abs(_length(match.marking.code) - typed_length)

    # One candidate per chip, where it first appears.
    found: dict[str, Candidate] = {}
    if whole is not None:
        found[whole.key] = Candidate(whole, by_part_number=True)
    # The marks in their own order, the starts merged in by distance — until
    # there's one more than the limit, which says whether there are more.
    enough = None if limit is None else limit + 1
    mark_iter, start_iter = iter(marks), iter(starts)
    mark, start = next(mark_iter, _END), next(start_iter, _END)
    while mark is not _END or start is not _END:
        if enough is not None and len(found) >= enough:
            break
        take_mark = start is _END or (
            mark is not _END and mark_distance(mark) <= len(start.key) - len(wanted)
        )
        if take_mark:
            chip, match = mark.chip, mark
            mark = next(mark_iter, _END)
        else:
            chip, match = start, None
            start = next(start_iter, _END)
        if chip.key not in found:
            found[chip.key] = (
                Candidate(chip, match=match)
                if match is not None
                else Candidate(chip, by_part_number_start=True)
            )
    # Past the limit, the rest are counted without being worked out.
    total = len(found.keys() | set(marks.keys()) | set(starts.keys()))

    # Each carries every fact: a chip first listed by the start of its part
    # number may have a mark too, further down, and the other way round.
    shown = list(found.values())
    if limit is not None:
        shown = shown[:limit]
    for index, candidate in enumerate(shown):
        key = candidate.chip.key
        if candidate.match is None and (match := marks.get(key)) is not None:
            candidate = replace(candidate, match=match)  # its first mark is its best
        if not (candidate.by_part_number or candidate.by_part_number_start) and (
            starts.get(key) is not None
        ):
            candidate = replace(candidate, by_part_number_start=True)
        shown[index] = candidate
    return FoundChips(shown, total)


def tells_sources_apart(source: object) -> bool:
    """Whether ``source`` merges two or more sources and can say which said what."""
    sources = getattr(source, "sources", None)
    return callable(getattr(source, "merged", None)) and (
        isinstance(sources, tuple | list) and len(sources) > 1
    )


def with_provenance(
    source: object, candidates: Iterable[Candidate], limit: int | None = None
) -> list[Candidate]:
    """``candidates`` with each one's :class:`MergedChip` attached, where there is one.

    Only for a source that tells its sources apart; any other gives the
    candidates back as they were. ``limit`` is how many from the top to do it
    for — the ones that will be shown. A candidate whose provenance can't be
    had, or no longer describes the chip in hand, simply goes without: it's
    extra, and the chip is still the chip.
    """
    found = list(candidates)
    if not tells_sources_apart(source):
        return found
    for index, candidate in enumerate(found):
        if limit is not None and index >= limit:
            break
        try:
            merged = source.merged(candidate.chip.mpn)  # type: ignore[attr-defined]
        except Exception:
            log.exception("chips: no provenance for %r", candidate.chip.mpn)
            continue
        if isinstance(merged, MergedChip) and merged.chip == candidate.chip:
            found[index] = replace(candidate, merged=merged)
    return found
