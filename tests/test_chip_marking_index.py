"""The marking index (#616): the same answer as scoring every chip, from fewer."""

from __future__ import annotations

import random

import pytest

from benchhud.chips.dir_source import DirChipSource
from benchhud.chips.marking import MarkingIndex, match_markings
from benchhud.chips.model import Chip, Marking

# Small alphabets so random codes and queries overlap a lot: prefixes both
# ways, case differences, whitespace runs (NBSP too), letters that fold to two
# ("ß", "ﬁ", "İ"), the sigmas, and a lone combining accent.
_LETTERS = "aAbBsSß= 1fFiIﬁİ\u0131\u03a3\u03c3\u03c2\u0301\u00a0"


def _random_chips(rng: random.Random, count: int) -> list[Chip]:
    chips = []
    for i in range(count):
        # A few part numbers repeat, and one is blank, as a messy source might.
        mpn = "" if i == 7 else f"P{rng.randrange(count * 3 // 4)}"
        codes = [
            "".join(rng.choice(_LETTERS) for _ in range(rng.randrange(0, 5)))
            for _ in range(rng.randrange(0, 4))
        ]
        chips.append(Chip(mpn=mpn, manufacturer="X", markings=tuple(Marking(c) for c in codes)))
    return chips


@pytest.mark.parametrize("seed", range(20))
def test_the_index_answers_exactly_as_scoring_every_chip(seed):
    rng = random.Random(seed)
    chips = _random_chips(rng, 60)
    index = MarkingIndex.build(chips)
    queries = ["", " ", "ß", "SS", "  a  b ", "s"] + [
        "".join(rng.choice(_LETTERS) for _ in range(rng.randrange(1, 6))) for _ in range(40)
    ]
    for typed in queries:
        assert index.match(typed) == match_markings(chips, typed), repr(typed)


def test_only_chips_that_could_match_are_candidates():
    chips = [
        Chip(mpn="A", manufacturer="X", markings=(Marking("X1="),)),
        Chip(mpn="B", manufacturer="X", markings=(Marking("X1"),)),
        Chip(mpn="C", manufacturer="X", markings=(Marking("Y2"),)),
        Chip(mpn="D", manufacturer="X", markings=(Marking("x1=6a"),)),
    ]
    index = MarkingIndex.build(chips)
    assert [c.mpn for c in index.candidates("X1=")] == ["A", "B", "D"]
    assert [c.mpn for c in index.candidates("x")] == ["A", "B", "D"]
    assert index.candidates("Z") == []
    assert index.candidates("") == []


def test_the_first_chip_of_a_part_number_is_the_one_indexed():
    """As in match_markings: a later copy can't answer for the part number,
    even when only the later copy carries the code."""
    first = Chip(mpn="A", manufacturer="X", markings=(Marking("Q"),))
    later = Chip(mpn="A", manufacturer="Y", markings=(Marking("R"),))
    index = MarkingIndex.build([first, later])
    assert index.match("R") == match_markings([first, later], "R") == []
    assert [m.chip for m in index.match("Q")] == [first]


def test_the_directory_source_looks_markings_up_through_its_index(tmp_path, monkeypatch):
    chips = tmp_path / "chips"
    chips.mkdir()
    entry = 'schema = 1\nmpn = "EX1"\nmanufacturer = "X"\n[[markings]]\ncode = "X1="\n'
    (chips / "a.toml").write_text(entry, encoding="utf-8")
    source = DirChipSource(root=tmp_path)
    seen = []
    real = MarkingIndex.match

    def spy(self, typed):
        seen.append(typed)
        return real(self, typed)

    monkeypatch.setattr(MarkingIndex, "match", spy)
    assert [m.chip.mpn for m in source.by_marking("X1=6A")] == ["EX1"]
    assert seen == ["X1=6A"]
