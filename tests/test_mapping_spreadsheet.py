"""scripts/mapping_spreadsheet.py: the notes it takes from the mapping files, and its value summaries."""

import importlib.util
import re

import polars as pl
import pytest
import yaml

from tests.conftest import REPO

_spec = importlib.util.spec_from_file_location(
    "mapping_spreadsheet", REPO / "scripts" / "mapping_spreadsheet.py"
)
spreadsheet = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(spreadsheet)


def test_yaml_notes(tmp_path):
    path = tmp_path / "m.yaml"
    path.write_text(
        "items:\n"
        "  # ── Pain (PA-4) ──────\n"
        "  - name: a # 1,234 rows at 5 hospitals\n"
        "    values: { x: 1 } # 34,061; 205,306\n"
        "    # Not read: empty 12.\n"
        "  - name: b # 2,000\n"
        "  # --- chemistry ---\n"
        '  - name: c # with "Motor\n'
        '    label: d # Response" they sum\n'
        "  # read with the entry below\n"
        "  - name: e # 33,085 (sitting in a chair)\n"
        "  - name: f # 103 rows; the other treatments\n"
        "    # (suctioning, TCDB) are not positions\n"
        "  # Not read: values left out.\n"
        "  - name: g\n"
        "map:\n"
        "  Sensitive: susceptible # 6,005 rows\n"
        "  Intermediate: non_susceptible # 180; no intermediate category\n"
        "ids: [1] # CS-5, CS-6\n"
    )
    notes = spreadsheet.yaml_notes(path)
    # a section heading applies to the entries under it, until the next heading
    assert notes[("items", 0)] == (
        "Pain (PA-4). 1,234 rows at 5 hospitals.",
        "Pain (PA-4). 1,234 rows at 5 hospitals. Not read: empty 12.",
    )
    assert notes[("items", 1)] == ("Pain (PA-4).", "Pain (PA-4).")
    # a heading that only names its section is dropped, and ends the one before
    assert notes[("items", 2)][1] == 'with "Motor Response" they sum.'
    assert notes[("items", 3)][1] == "read with the entry below. sitting in a chair."
    assert (
        notes[("items", 4)][1]
        == "the other treatments (suctioning, TCDB) are not positions."
    )
    assert notes[("items", 5)] == (
        "",
        "",
    )  # a note on values left out, not on the entry
    assert notes[("map", "Sensitive")] == ("", "")
    assert notes[("map", "Intermediate")][1] == "no intermediate category."
    assert notes[("ids",)][1] == "(CS-5, CS-6)"


def test_every_mapping_file_has_notes():
    for path in sorted((REPO / "mappings").glob("*.yaml")):
        assert spreadsheet.yaml_notes(path), path.name
    notes = spreadsheet.yaml_notes(REPO / "mappings/microbiology_susceptibility.yaml")
    assert notes[("not_read",)][1] == "the antibiotic is not named (MS-2)."


@pytest.mark.parametrize(
    "comment, note",
    [
        ("1,868,666: no tool charted", "no tool charted"),
        ("34,061; 205,306", ""),
        ("6,005 rows", ""),
        ("214,819 + 135,965 + 8", ""),
        ("33,085 (sitting in a chair)", "sitting in a chair"),
        ("3,248,821 rows at 201 hospitals", "3,248,821 rows at 201 hospitals"),
        ("17,251; 0-8", "0-8"),
        ("45 spellings of saline", "45 spellings of saline"),
        ("1.5 mg per kg", "1.5 mg per kg"),
    ],
)
def test_counts_are_dropped_from_notes(comment, note):
    assert spreadsheet._note([comment]) == note


@pytest.mark.parametrize(
    "comment, title",
    [
        ("── Glasgow coma scale (PA-2) ──────────", "Glasgow coma scale (PA-2)"),
        ("--- cardiac: ng/mL -> ng/L ---", "cardiac: ng/mL -> ng/L"),
        ("--- liver and protein ---", ""),
        ("values in (0, 3] are litres", None),
    ],
)
def test_headings(comment, title):
    assert spreadsheet._heading(comment) == title


def test_join():
    join = spreadsheet.join
    assert join("a", "", None, "a", "b.") == "a. b."
    assert join("Kept as charted (RS-11)", "x;") == "Kept as charted (RS-11). x."
    assert join("CS-5") == join(join("CS-5")) == "(CS-5)"
    assert join() == ""


@pytest.mark.parametrize(
    "x, text",
    [
        (3.0, "3"),
        (1234.6, "1,235"),
        (0.12345, "0.1235"),
        (-0.5, "-0.5"),
        (1e60, "1e+60"),
        (float("nan"), "NaN"),
    ],
)
def test_fmt(x, text):
    assert spreadsheet.fmt(x) == text


def test_instances():
    freq = pl.DataFrame(
        {
            "k": ["a", "a", "a", "a", "b", "b"],
            "value": ["1", "2", "3", "x", "y", "1"],
            "n": [10, 80, 10, 5, 7, 3],
        }
    )
    out = spreadsheet.instances(freq, ["k"], lambda e: e.cast(pl.Float64, strict=False))
    # mostly numbers: weighted quantiles, and the texts that are not numbers
    assert out[("a",)] == (
        "Min: 1, P1: 1, Median: 2, P99: 3, Max: 3; not a number: 5 [x: 5]"
    )
    # mostly text: the most frequent values, numbers included
    assert out[("b",)] == "y: 7; 1: 3"


def test_top_values():
    freq = pl.DataFrame(
        {"k": [1] * 7, "value": list("abcdefg"), "n": [7, 6, 5, 4, 3, 2, 1]}
    )
    assert spreadsheet.top_values(freq, ["k"], top=2) == {(1,): "a: 7; b: 6; … 5 more"}
    freq = pl.DataFrame({"k": [1, 1], "value": [None, "Off per Dr X"], "n": [2, 1]})
    assert spreadsheet.top_values(freq, ["k"]) == {
        (1,): "(missing): 2; Off per [withheld]: 1"
    }


def test_shown():
    assert spreadsheet.shown(None) == spreadsheet.shown("  ") == "(missing)"
    assert spreadsheet.shown("heparin per Dr X") == "heparin per [withheld]"
    assert spreadsheet.shown(5) == "5"


def test_value_map():
    spec = {"map": {"Yes": 1}, "default": 0, "missing": None}
    assert spreadsheet.value_map(spec, "Yes") == (1, "map")
    assert spreadsheet.value_map(spec, "No") == (0, "default")
    assert spreadsheet.value_map(spec, " ") == (None, "missing")


@pytest.mark.parametrize(
    "name, labtype, start",
    [
        ("HCO3", 7, "Not read: the blood gas's calculated bicarbonate"),
        ("urinary sodium", 4, "Not a blood test"),
        ("glucose - CSF", 4, "Not a blood test"),
        ("uric acid", 4, "No CLIF 2.1 lab_category"),
        ("Digoxin", 2, "A drug or toxin level"),
        ("Base Excess", 7, "Reported with the blood gas"),
        ("Hct", 3, "No CLIF 2.1 lab_category"),
    ],
)
def test_lab_notes(name, labtype, start):
    assert spreadsheet._lab_note(name, labtype).startswith(start)


@pytest.mark.parametrize(
    "text, part",
    [
        (
            "cardiovascular|non-operative procedures|intraaortic balloon pump removal",
            "end",
        ),
        ("notes/Progress Notes/Surgery/Operative Status/Assist Device/ECMO", "ECMO"),
        ("impella", "model"),
        ("medtronic aai/ddd", "pacemaker"),
        ("st. jude", "maker"),
        ("d/c", "discontinued"),
        ("cardiovascular|vascular surgery|vascular bypass", "not mechanical"),
    ],
)
def test_device_notes(text, part):
    assert part in spreadsheet._unnamed_device(text)


def test_where():
    lines = (REPO / "DECISIONS.md").read_text().splitlines()
    found = re.findall(r"(\S+) at line (\d+)", spreadsheet.where("T-3, P-4"))
    assert [d for d, _ in found] == ["T-3", "P-4"]
    for d, i in found:
        assert lines[int(i) - 1].startswith(f"**{d} ")
    with pytest.raises(SystemExit):
        spreadsheet.where("ZZ-99")


def test_issues_file():
    rows = yaml.safe_load(spreadsheet.ISSUES.read_text())
    assert rows
    assert len({r["key"] for r in rows}) == len(rows)
    for row in rows:
        assert set(row) == {"table", "decision", "issue", "current", "priority", "key"}
        assert row["priority"] in {"First", "Next", "Project team"}
        spreadsheet.where(row["decision"])  # every decision is in DECISIONS.md


def test_vocabularies():
    vocab = spreadsheet.vocabularies()
    assert vocab["status"][0] == "pending"
    assert set(vocab["decision"]) == set(spreadsheet.DECISIONS)
    for name, values in vocab.items():
        assert len(values) == len(set(values)), name
        if "." in name and name != "respiratory_support.column":
            assert values[-1] == spreadsheet.NO_MAPPING, name
    assert "device_name / device_category" in vocab["respiratory_support.column"]
