"""scripts/review_medication_mappings.py: pattern readings, redaction and mapping comments (MC-2, MI-4)."""

import importlib.util

import pytest
import yaml

from tests.conftest import REPO

_spec = importlib.util.spec_from_file_location(
    "review_medication_mappings", REPO / "scripts" / "review_medication_mappings.py"
)
review = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(review)


def _patterns():
    mc = yaml.safe_load(
        (REPO / "mappings/medication_admin_continuous.yaml").read_text()
    )
    mi = yaml.safe_load(
        (REPO / "mappings/medication_admin_intermittent.yaml").read_text()
    )
    fluids = mc["fluids"]
    yield from (p for ps in mc["exclude"].values() for p in ps)
    yield from (p for spec in mc["medications"].values() for p in spec["patterns"])
    yield from (p for ps in fluids["components"].values() for p in ps)
    yield from fluids["dextrose_strength"]
    yield from (p for ps in fluids["exclude"].values() for p in ps)
    yield from (p for ps in mi["drug_patterns"].values() for p in ps)
    yield from mi["excluded_drug_patterns"]


def test_every_pattern_has_a_reading():
    # a pattern the reader cannot spell out needs an entry in READINGS
    for p in _patterns():
        assert review.reading(p)


@pytest.mark.parametrize(
    ("pattern", "expected"),
    [
        ("vasopres", 'contains "vasopres"'),
        (r"\bepi\b", 'the word "epi"'),
        (r"\bepinep", 'a word beginning "epinep"'),
        (r"tpa\b", 'a word ending "tpa"'),
        ("nor[ -]?epi", 'contains "nor epi", "nor-epi" or "norepi"'),
        (r"\b1/[24]\b", 'the word "1/2" or "1/4"'),
        (r"\. ?45\b", 'a word ending ". 45" or ".45"'),
    ],
)
def test_reading(pattern, expected):
    assert review.reading(pattern) == expected


def test_a_pattern_without_a_reading_is_reported():
    with pytest.raises(ValueError, match="READINGS"):
        review.reading(r"\d{2}")


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("D5W (ml/hr)", "D5W (ml/hr)"),
        ("NS per Dr X (ml/hr)", "NS per [withheld]"),
        ("INSULIN (PER scale)", "INSULIN (PER [withheld]"),
        ("pertussis vaccine", "pertussis vaccine"),  # no standalone "per"
    ],
)
def test_text_after_per_is_withheld(name, shown):
    assert review.redact(name) == shown


def test_mapping_comments(tmp_path):
    path = tmp_path / "mapping.yaml"
    path.write_text(
        "# the exclusions\n"
        "exclude:\n"
        "  # boluses\n"
        "  bolus:\n"
        '    - "bolus" # the word\n'
        "    - '\\bload\\b'\n"
        "exceptions:\n"
        "  # a group of names\n"
        '  "fent epi": null\n'
        '  "a # b": null # not a comment inside quotes\n'
    )
    items, sections = review.mapping_comments(path)
    assert sections["exclude"] == "the exclusions"
    assert sections["exclude.bolus"] == "boluses"
    assert items[("exclude.bolus", "bolus")] == ("", "the word")
    assert ("exclude.bolus", r"\bload\b") not in items
    assert items[("exceptions", "fent epi")] == ("a group of names", "")
    assert items[("exceptions", "a # b")] == ("", "not a comment inside quotes")


def test_notes():
    # the first item also gets the section's comment, unless a comment above it starts a group
    comments = ({("s", "a"): ("", "own"), ("s", "b"): ("group", "")}, {"s": "section"})
    assert review._notes(comments, "s", ["a", "b"]) == ["section own", "group"]
    assert review._notes(comments, "s", ["b", "a"]) == ["group", "own"]
