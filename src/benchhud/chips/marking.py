"""Marking match — from what's printed on a chip to the chips it could be.

A stored ``code`` is the part of the top mark that never changes (``X1=``).
What the operator types is the whole mark (``X1=6A``), or the start of one
while still typing (``X1``). So a match runs both ways: the typed text can
start with the code, or the code can start with the typed text.

Markings are many-to-many — the same three characters turn up on different
chips in different packages — so the answer is always a ranked list of
candidates, each carrying its chip (package, functions) to tell them apart.
Never one silent answer.

The rules, in the order they decide a rank:

1. **A code found whole in the typed text beats a half-typed one.** ``X1=6A``
   against ``X1=`` is a full match; ``X1`` against ``X1=`` is partial.
2. **Among full matches, the longer code wins** — it accounts for more of the
   mark. Typed text that *is* the code is the longest there can be, so an
   exact match is always first.
3. **Among partial matches, the code with the least left to type wins.**
4. **Case breaks a tie.** ``x1=`` finds ``X1=``, and ranks just below a code
   of the same length that matches as typed. Case on a top mark means
   something, so it counts when it's given — but it never outweighs length,
   so a mark typed all in lower case still ranks by how much of it each code
   accounts for.

Whitespace around either side is dropped, and a run of whitespace inside
counts as one space. An empty query, or an empty code, matches nothing: a
marking lookup with nothing typed is not "show me everything".

A marking's ``examples`` are not matched. Every example starts with its code,
so it can't find a chip the code doesn't, and the rest of a mark is a date or
lot code that says nothing about which chip it is.

Pure functions, no Qt, no I/O.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum

from benchhud.chips.model import Chip, Marking

# Lengths count up to this many characters; a real code is 16 at most. It
# keeps every half-typed score under ``_FULL``, so no amount of length lifts a
# half-typed match above a full one.
_CAP = 1000
_FULL = 4 * _CAP


class MatchKind(Enum):
    """How the typed text met the code — for the caller to label a candidate."""

    #: The typed text is the code.
    EXACT = "exact"
    #: The typed text starts with the code: a whole mark, code then date code.
    WHOLE_MARK = "whole-mark"
    #: The code starts with the typed text: still typing.
    PARTIAL = "partial"


@dataclass(frozen=True)
class MarkingMatch:
    """One candidate for a typed marking.

    ``chip`` carries the package and functions that tell candidates apart;
    ``marking`` is the one that matched. ``score`` is comparable between
    matches for the same typed text, whichever source they came from, and
    ``sort_key`` puts any list of them in ranked order.
    """

    chip: Chip
    marking: Marking
    kind: MatchKind
    exact_case: bool
    score: int

    @property
    def sort_key(self) -> tuple[int, str, str, str]:
        """Best first; ties by code, then part number, so the order is fixed."""
        code = normalise_mark(self.marking.code)
        return (-self.score, code.casefold(), code, self.chip.key)


def normalise_mark(text: str | None) -> str:
    """Trim the ends and squeeze inner whitespace runs to one space."""
    return " ".join((text or "").split())


def _grade(code: str | None, typed: str | None) -> tuple[int, MatchKind, bool] | None:
    """``(score, kind, exact_case)`` for one code against the typed text."""
    c, t = normalise_mark(code), normalise_mark(typed)
    if not c or not t:
        return None
    # As typed first, then folded. Lengths are taken after folding, which can
    # change them ("ß" folds to "ss"). Only ever a prefix match, one way or the
    # other, on _folded text: MarkingIndex.candidates relies on both.
    for exact_case, a, b in ((True, c, t), (False, _folded(code), _folded(typed))):
        if b.startswith(a):  # typed "X1=6A", code "X1="
            kind = MatchKind.EXACT if len(a) == len(b) else MatchKind.WHOLE_MARK
            return _FULL + 2 * min(len(a), _CAP) + exact_case, kind, exact_case
        if a.startswith(b):  # typed "X1", code "X1=" — still typing
            left_to_type = min(len(a) - len(b), _CAP)
            return 1 + 2 * (_CAP - left_to_type) + exact_case, MatchKind.PARTIAL, exact_case
    return None


def marking_score(code: str | None, typed: str | None) -> int:
    """How well ``typed`` matches ``code``: 0 is no match, higher is better."""
    grade = _grade(code, typed)
    return grade[0] if grade else 0


def match_markings(chips: Iterable[Chip], typed: str | None) -> list[MarkingMatch]:
    """Every chip ``typed`` could be, best first.

    A chip appears once, under its best-matching marking — two codes on one
    chip are still one candidate. If a part number is in ``chips`` twice, the
    first one is the chip, the same as a lookup by part number; a chip with no
    part number has no identity and is skipped. Ties keep a fixed order (code,
    then part number) so the same query always gives the same list.
    """
    seen: set[str] = set()
    found: list[MarkingMatch] = []
    for chip in chips:
        if not chip.key or chip.key in seen:
            continue
        seen.add(chip.key)
        best: MarkingMatch | None = None
        for marking in chip.markings:
            grade = _grade(marking.code, typed)
            if grade is None:
                continue
            score, kind, exact_case = grade
            if best is None or score > best.score:
                best = MarkingMatch(chip, marking, kind, exact_case, score)
        if best is not None:
            found.append(best)
    return sorted(found, key=lambda m: m.sort_key)


@dataclass(frozen=True)
class MarkingIndex:
    """A source's chips, indexed by folded marking code, for a fast lookup (#616).

    A typed mark can only match a code that starts with it or that it starts
    with — folded, that's still true, since folding goes character by
    character. So the index keeps every folded code sorted: the codes that
    start with the typed text are one run of that list, and the codes it starts
    with are its prefixes, looked up one by one. Only those chips are scored,
    by :func:`match_markings` itself, so the answer is the same list in the
    same order as scoring every chip.

    ``chips`` is taken in order and, like :func:`match_markings`, keeps only
    the first chip for each part number and none without one.
    """

    chips: tuple[Chip, ...] = ()
    #: Every folded code, sorted.
    codes: tuple[str, ...] = ()
    #: Positions in ``chips`` that carry each folded code.
    holders: Mapping[str, tuple[int, ...]] = field(default_factory=dict)

    @classmethod
    def build(cls, chips: Iterable[Chip]) -> MarkingIndex:
        kept: list[Chip] = []
        seen: set[str] = set()
        holders: dict[str, list[int]] = {}
        for chip in chips:
            # The same rule as match_markings, so the index stands on its own,
            # whoever hands it chips; a directory source has already applied it.
            if not chip.key or chip.key in seen:
                continue
            seen.add(chip.key)
            at = len(kept)
            kept.append(chip)
            for marking in chip.markings:
                code = _folded(marking.code)
                if code:
                    held = holders.setdefault(code, [])
                    if not held or held[-1] != at:
                        held.append(at)
        return cls(
            chips=tuple(kept),
            codes=tuple(sorted(holders)),
            holders={code: tuple(at) for code, at in holders.items()},
        )

    def candidates(self, typed: str | None) -> list[Chip]:
        """The chips with a code ``typed`` could match, in the order given."""
        wanted = _folded(typed)
        if not wanted:
            return []
        found: set[int] = set()
        # Codes the typed text starts with: a whole mark, code then date code.
        # The whole text itself is the first code of the run below.
        for end in range(1, len(wanted)):
            found.update(self.holders.get(wanted[:end], ()))
        # Codes that start with the typed text: still typing. One sorted run.
        codes = self.codes
        for at in range(bisect_left(codes, wanted), len(codes)):
            if not codes[at].startswith(wanted):
                break
            found.update(self.holders[codes[at]])
        return [self.chips[at] for at in sorted(found)]

    def match(self, typed: str | None) -> list[MarkingMatch]:
        """What :func:`match_markings` gives for these chips, scoring only candidates."""
        return match_markings(self.candidates(typed), typed)


def _folded(text: str | None) -> str:
    return normalise_mark(text).casefold()
