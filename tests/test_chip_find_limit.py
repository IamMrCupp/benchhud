"""Find chip over several sources: only what's shown gets merged (#556).

Find chip lists the best :data:`~benchhud.shell.chip_dialog.MAX_SHOWN` and
says how many there were. These tests hold the list and the count to what
merging every candidate gives, and count the merges.

Pure Python, no Qt, no files. Every chip here is made up — "Example Semi"
doesn't exist and neither do its parts or their markings.
"""

from __future__ import annotations

import random
from dataclasses import replace

import pytest

from benchhud.chips import composite
from benchhud.chips.composite import CompositeChipSource
from benchhud.chips.find import find_chips
from benchhud.chips.marking import MarkingMatch, match_markings
from benchhud.chips.model import Chip, Document, Marking
from benchhud.chips.source import ChipSource, InMemoryChipSource

# A small alphabet, so part numbers share starts and codes share prefixes.
_PART = "EX12AB"
_CODE = "Xx1= A"


def _text(rng: random.Random, alphabet: str, low: int, high: int) -> str:
    return "".join(rng.choice(alphabet) for _ in range(rng.randint(low, high)))


def _library(rng: random.Random, sources: int) -> list[list[Chip]]:
    """Chips for each source: some part numbers held by more than one, told
    differently — another case, other marks, another package."""
    pool = sorted({"EX" + _text(rng, _PART, 1, 4) for _ in range(rng.randint(1, 40))})
    lists: list[list[Chip]] = []
    for _ in range(sources):
        chips = []
        for mpn in pool:
            if rng.random() < 0.5:
                continue
            written = mpn.lower() if rng.random() < 0.2 else mpn
            markings = tuple(
                Marking(_text(rng, _CODE, 1, 4), (f"ex{rng.randint(0, 9)}",))
                for _ in range(rng.randint(0, 3))
            )
            documents = (
                (Document("datasheet", f"{mpn}.pdf", sha256=(f"{rng.randint(0, 3):064x}",)),)
                if rng.random() < 0.3
                else ()
            )
            chips.append(
                Chip(
                    mpn=written,
                    manufacturer="Example Semi",
                    package=rng.choice([None, "SOT-23-5", "QFN-20", "qfn-20"]),
                    markings=markings,
                    documents=documents,
                )
            )
        rng.shuffle(chips)
        lists.append(chips)
    return lists


def _typed(rng: random.Random, lists: list[list[Chip]]) -> list[str]:
    chips = [chip for chips in lists for chip in chips]
    texts = [_text(rng, _CODE + _PART, 1, 6) for _ in range(4)]
    for chip in rng.sample(chips, min(3, len(chips))):
        texts.append(chip.mpn[: rng.randint(1, len(chip.mpn))])
        if chip.markings:
            code = rng.choice(chip.markings).code
            texts.append(code + _text(rng, "0123", 0, 2))
    return [*texts, "X", "x", "EX", "EX1", "1"]


def _composite(lists: list[list[Chip]]) -> CompositeChipSource:
    names = ("local", "community", "third")
    return CompositeChipSource(
        [InMemoryChipSource(chips, name) for name, chips in zip(names, lists, strict=False)]
    )


def _merged_in_one(source: CompositeChipSource, lists: list[list[Chip]]) -> InMemoryChipSource:
    """Every chip the sources hold, merged, as one source: what the composite
    has to agree with."""
    keys = dict.fromkeys(chip.key for chips in lists for chip in chips if chip.key)
    return InMemoryChipSource([chip for key in keys if (chip := source.get(key)) is not None])


def _corpus(seed: int, libraries: int):
    rng = random.Random(seed)
    for _ in range(libraries):
        lists = _library(rng, rng.randint(2, 3))
        yield lists, _typed(rng, lists)


# --- what merging every candidate gives ----------------------------------


@pytest.mark.parametrize("seed", range(4))
def test_a_composite_finds_what_its_merged_chips_find_in_one_source(seed: int) -> None:
    for lists, texts in _corpus(seed, 60):
        source = _composite(lists)
        oracle = _merged_in_one(source, lists)
        for text in texts:
            assert find_chips(source, text) == find_chips(oracle, text), (lists, text)


# Sources that don't keep every promise. Each test below holds today's
# answer for one of them, through find_chips.


class _RaisesOnMarks(InMemoryChipSource):
    """Answers by part number, falls over on a mark."""

    def by_marking(self, text: str) -> list[MarkingMatch]:
        raise RuntimeError("by_marking fell over")


class _OwnMatcher(InMemoryChipSource):
    """Offers every chip it holds for any mark, under its first marking, with
    a score of its own."""

    def __init__(self, chips: list[Chip], name: str, score: int) -> None:
        super().__init__(chips, name)
        self.score = score

    def by_marking(self, text: str) -> list[MarkingMatch]:
        return [
            replace(match_markings([chip], chip.markings[0].code)[0], score=self.score)
            for chip in self.chips
            if chip.markings
        ]


class _OffersOnly(InMemoryChipSource):
    """Offers chips but can't find any of them by part number."""

    def get(self, mpn: str) -> Chip | None:
        return None


def _chip(mpn: str, *codes: str, **fields) -> Chip:
    fields.setdefault("manufacturer", "Example Semi")
    return Chip(mpn=mpn, markings=tuple(Marking(code) for code in codes), **fields)


def _mangled(chip: Chip) -> Chip:
    return replace(chip, functions=None)  # type: ignore[arg-type]


def _awkward_sources() -> dict[str, list[ChipSource]]:
    """Sources a merge has to be careful with, each beside a well-behaved one.

    The well-behaved one has EX00QFN to EX11QFN marked ``X1``, ``X1=`` and
    ``X1==`` in turn. Each awkward one moves a chip typing ``X1=`` would find.
    """
    good = InMemoryChipSource(
        [_chip(f"EX{n:02d}QFN", "X1" + "=" * (n % 3), package="QFN-20") for n in range(12)],
        "community",
    )
    return {
        # Falls over on a mark, but holds EX05QFN marked X1=: that still counts.
        "raises on marks": [_RaisesOnMarks([_chip("EX05QFN", "X1=")], "local"), good],
        # Offers EX04QFN under ZZ at 7; the merged chip's X1= is what ranks it.
        "own matcher, low": [_OwnMatcher([_chip("EX04QFN", "ZZ")], "local", 7), good],
        # Offers EX99QFN, which nobody else has, at a score above any mark.
        "own matcher, high": [_OwnMatcher([_chip("EX99QFN", "ZZ")], "local", 999_999), good],
        # Offers EX06QFN marked X1= but can't find it by number.
        "offers only": [_OffersOnly([_chip("EX06QFN", "X1=")], "local"), good],
        # X1= on EX02QFN, on a chip that can't be merged: it doesn't count.
        "mangled": [InMemoryChipSource([_mangled(_chip("EX02QFN", "X1="))], "local"), good],
        # A chip only the mangled source has isn't a candidate at all.
        "mangled, alone": [
            InMemoryChipSource([_mangled(_chip("EX55QFN", "X1="))], "local"),
            good,
        ],
    }


def _answer(source: ChipSource, text: str) -> list[tuple[str, str | None]]:
    return [(c.chip.mpn, c.match and c.match.marking.code) for c in find_chips(source, text)]


def _ranked(exact: str, whole: str, partial: str) -> list[tuple[str, str]]:
    """Chips by number, in the three groups typing ``X1=`` makes: the code
    typed in full, then ``X1`` found whole, then ``X1==`` half typed."""
    return [
        (f"EX{n}QFN", code)
        for numbers, code in ((exact, "X1="), (whole, "X1"), (partial, "X1=="))
        for n in numbers.split()
    ]


#: What each awkward case gives today, merging every candidate.
GOLDEN: dict[str, list[tuple[str, str | None]]] = {
    "raises on marks": _ranked("01 04 05 07 10", "00 03 06 09", "02 08 11"),
    "own matcher, low": _ranked("01 04 07 10", "00 03 06 09", "02 05 08 11"),
    "own matcher, high": [("EX99QFN", "ZZ"), *_ranked("01 04 07 10", "00 03 06 09", "02 05 08 11")],
    "offers only": _ranked("01 04 06 07 10", "00 03 09", "02 05 08 11"),
    "mangled": _ranked("01 04 07 10", "00 03 06 09", "02 05 08 11"),
    "mangled, alone": _ranked("01 04 07 10", "00 03 06 09", "02 05 08 11"),
}


@pytest.mark.parametrize("case", list(_awkward_sources()))
def test_awkward_sources_give_the_answer_they_give_today(case: str) -> None:
    assert _answer(CompositeChipSource(_awkward_sources()[case]), "X1=") == GOLDEN[case]


# --- with a limit: only the shown are worked out --------------------------


def _limits(size: int) -> list[int]:
    return sorted({0, 1, 2, 3, 5, max(size - 1, 0), size, size + 1})


def _holds_to_the_full_answer(source: ChipSource, text: str, *, exact_count: bool = True) -> None:
    full = find_chips(source, text)
    assert full.total == len(full)
    for limit in _limits(len(full)):
        shown = find_chips(source, text, limit=limit)
        assert shown == full[:limit], (text, limit)
        # "Keep typing" says so exactly when there are more than are shown.
        assert (shown.total > limit) == (len(full) > limit), (text, limit)
        if exact_count:
            assert shown.total == len(full), (text, limit)
        else:
            assert shown.total >= len(full), (text, limit)


@pytest.mark.parametrize("seed", range(4))
def test_with_a_limit_the_top_and_the_count_are_what_merging_everything_gives(seed: int) -> None:
    for lists, texts in _corpus(seed, 40):
        source = _composite(lists)
        oracle = _merged_in_one(source, lists)
        for text in texts:
            _holds_to_the_full_answer(source, text)
            _holds_to_the_full_answer(oracle, text)  # one plain source, the same way


@pytest.mark.parametrize("case", list(_awkward_sources()))
@pytest.mark.parametrize("text", ["X1=", "X1", "X", "EX0", "EX05QFN", "ZZ"])
def test_with_a_limit_awkward_sources_give_the_full_answer_too(case: str, text: str) -> None:
    source = CompositeChipSource(_awkward_sources()[case])
    # EX55QFN, which only the mangled source has, is counted until it's
    # reached and can't be merged.
    _holds_to_the_full_answer(source, text, exact_count=case != "mangled, alone")


def _merging_everything(source: CompositeChipSource, text: str) -> list[MarkingMatch]:
    """``CompositeChipSource.by_marking`` as it was before #556: every
    candidate merged, then ranked. What the walk has to agree with."""
    best: dict[str, MarkingMatch] = {}
    offered: dict[str, dict[int, Chip]] = {}
    for place, member in enumerate(source.sources):
        try:
            matches = [match for match in member.by_marking(text) if composite._sound(match)]
        except Exception:
            continue
        for match in matches:
            key = match.chip.key
            offered.setdefault(key, {}).setdefault(place, match.chip)
            if key not in best or match.score > best[key].score:
                best[key] = match
    chips = {
        key: merged.chip
        for key, match in best.items()
        if (merged := source._merge(match.chip.mpn, offered[key])) is not None
    }
    ranked = {match.chip.key: match for match in match_markings(chips.values(), text)}
    for key, chip in chips.items():
        if key not in ranked:
            ranked[key] = replace(best[key], chip=chip)
    return sorted(ranked.values(), key=lambda match: match.sort_key)


def _awkward(rng: random.Random, lists: list[list[Chip]]) -> tuple[list[ChipSource], bool]:
    """The library's sources, some made awkward. Also whether a chip in them
    is mangled, which is what lets the count run ahead of the merge."""
    names = ("local", "community", "third")
    sources: list[ChipSource] = []
    mangled = False
    for name, chips in zip(names, lists, strict=False):
        if rng.random() < 0.3:
            chips = [_mangled(chip) if rng.random() < 0.3 else chip for chip in chips]
            mangled = mangled or any(chip.functions is None for chip in chips)
        kind = rng.choice([InMemoryChipSource, InMemoryChipSource, _RaisesOnMarks, _OffersOnly])
        if rng.random() < 0.15:
            sources.append(_OwnMatcher(chips, name, rng.choice([7, 2_500, 999_999])))
        else:
            sources.append(kind(chips, name))
    return sources, mangled


@pytest.mark.parametrize("seed", range(4))
def test_the_walk_gives_what_merging_everything_gives_whatever_the_sources(
    seed: int, caplog
) -> None:
    caplog.set_level(100)  # the mangled chips are meant to be logged; not here
    rng = random.Random(1000 + seed)
    for lists, texts in _corpus(seed, 50):
        sources, mangled = _awkward(rng, lists)
        source = CompositeChipSource(sources)
        for text in texts:
            assert source.by_marking(text) == _merging_everything(source, text), (lists, text)
            _holds_to_the_full_answer(source, text, exact_count=not mangled)


def _counting_merges(monkeypatch) -> list[int]:
    merges = [0]
    real = composite.merge_chips

    def counted(found):
        merges[0] += 1
        return real(found)

    monkeypatch.setattr(composite, "merge_chips", counted)
    return merges


class _CountingGets(InMemoryChipSource):
    """Counts the lookups by part number it's asked for."""

    def __init__(self, chips: list[Chip], name: str, gets: list[int]) -> None:
        super().__init__(chips, name)
        self.gets = gets

    def get(self, mpn: str) -> Chip | None:
        self.gets[0] += 1
        return super().get(mpn)


@pytest.mark.parametrize("text", ["X", "EXC"])
def test_only_the_shown_are_merged(text: str, monkeypatch) -> None:
    # 2,000 chips, each in both sources, all found by the mark X and the
    # start EXC. Each merged chip costs three merges: one test per source and
    # the merge itself.
    chips = [_chip(f"EXC{n:04}", "X" + "=" * (n % 7)) for n in range(2_000)]
    gets = [0]
    source = CompositeChipSource(
        [_CountingGets(chips, "local", gets), _CountingGets(chips, "community", gets)]
    )
    merges = _counting_merges(monkeypatch)
    found = find_chips(source, text, limit=200)
    assert len(found) == 200
    assert found.total == 2_000
    # The 200 shown, the one that says there are more, and the one after it
    # the walk has already looked at.
    assert merges[0] == 3 * 202
    # Two sources asked for the text as a part number. For a mark, each is
    # asked once for every candidate, to place it; the merge reuses that.
    assert gets[0] == 2 + (2 * 2_000 if text == "X" else 2 * 202)
    merges[0] = 0
    assert len(find_chips(source, text)) == 2_000
    assert merges[0] == 3 * 2_000


def test_a_ranked_answer_merges_once_and_reads_the_same_twice(monkeypatch) -> None:
    chips = [_chip(f"EX{n:02}QFN", "X1" + "=" * (n % 3)) for n in range(12)]
    source = CompositeChipSource([InMemoryChipSource(chips, "local")])
    ranked = source.ranked_by_marking("X1=")
    merges = _counting_merges(monkeypatch)
    first = list(ranked)
    once = merges[0]
    assert list(ranked) == first == source.by_marking("X1=")[: len(first)]
    assert merges[0] > once  # by_marking is a fresh lookup; the second read wasn't
    merges[0] = 0
    assert ranked.get("ex01qfn") == first[0]
    assert ranked.get("nothing") is None
    assert merges[0] == 0
    assert sorted(ranked.keys()) == sorted(chip.key for chip in chips)


def test_a_candidate_that_will_not_merge_drops_out_of_the_count_once_reached(caplog) -> None:
    caplog.set_level(100)
    good = [_chip(f"EX{n:02}QFN", "X1=") for n in range(5)]
    bad = _mangled(_chip("EX00ZZZ", "X1="))  # sorts first among the exact
    source = CompositeChipSource([InMemoryChipSource([bad, *good], "local")])
    ranked = source.ranked_by_marking("X1=")
    assert len(ranked.keys()) == 6  # not reached yet: counted
    assert [match.chip.mpn for match in ranked][:1] == ["EX00QFN"]
    assert len(ranked.keys()) == 5
    assert find_chips(source, "X1=", limit=2).total == 5


def test_a_limit_below_nothing_lists_nothing_and_still_counts() -> None:
    chips = [_chip(f"EX{n:02}QFN", "X1=") for n in range(5)]
    for source in (InMemoryChipSource(chips), _composite([chips])):
        found = find_chips(source, "X1=", limit=-3)
        assert found == []
        assert found.total == 5


def test_a_mark_that_folds_shorter_is_placed_by_its_folded_form() -> None:
    # Typed in capitals, both codes are matched folded, two left to type:
    # "xß" folds to "xss", which sorts ahead of "xst", though "ß" doesn't.
    chips = [_chip("EX2QFN", "xst"), _chip("EX1QFN", "xß")]
    source = _composite([chips])
    assert [m.chip.mpn for m in source.by_marking("X")] == ["EX1QFN", "EX2QFN"]
    assert [c.chip.mpn for c in find_chips(source, "X", limit=1)] == ["EX1QFN"]


def test_marks_too_mangled_to_place_by_still_leave_the_chip_a_candidate(caplog) -> None:
    caplog.set_level(100)
    # The local copy's marks aren't marks: it can't be merged, and can't say
    # where it would go. The community copy can, and is all the merge takes.
    junk = replace(_chip("EX03QFN"), markings=("X1=", "X2"))  # type: ignore[arg-type]
    good = [_chip(f"EX{n:02}QFN", "X1" + "=" * (n % 3)) for n in range(6)]
    source = CompositeChipSource(
        [InMemoryChipSource([junk], "local"), InMemoryChipSource(good, "community")]
    )
    full = find_chips(source, "X1=")
    assert [c.chip.mpn for c in full] == [
        "EX01QFN", "EX04QFN", "EX00QFN", "EX03QFN", "EX02QFN", "EX05QFN"
    ]  # fmt: skip
    for limit in range(7):
        assert find_chips(source, "X1=", limit=limit) == full[:limit]


def test_a_part_number_found_only_whole_is_counted() -> None:
    # Two characters: too short to look up as a start, and no mark matches.
    source = _composite([[_chip("EX", "ZZ")]])
    found = find_chips(source, "EX", limit=0)
    assert found == []
    assert found.total == 1


class _SaysItTwice(InMemoryChipSource):
    """Offers its chip by the start of its part number, and twice for a
    mark, under two codes."""

    def by_marking(self, text: str) -> list[MarkingMatch]:
        chip = self.chips[0]
        alone = [replace(chip, markings=(marking,)) for marking in chip.markings]
        return [match for one in alone for match in match_markings([one], text)]


def test_a_chip_offered_twice_after_its_start_keeps_the_first_mark() -> None:
    # EX12Q is one from done, so its start comes first; then the source
    # offers it under EX and under E, in that order.
    source = _SaysItTwice([_chip("EX12Q", "EX", "E")])
    for limit in (None, 1):
        (candidate,) = find_chips(source, "EX12", limit=limit)
        assert candidate.by_part_number_start
        assert candidate.match.marking.code == "EX"
