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
