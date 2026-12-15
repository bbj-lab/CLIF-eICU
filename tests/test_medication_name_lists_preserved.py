"""The name patterns keep every decision of the reviewed name lists they replaced (MC-2, MI-4).

Until commit 441abda (2026-12-15) the two medication mappings listed every mapped eICU drug name, each
reviewed by hand; that commit replaced the lists with patterns matched at run time. These tests read the
lists from the commit before it (REFERENCE, in this repository's git history) and check that:

- every setting besides the names is unchanged: dose units, stop texts, groups, accepted units, HICL
  codes, routes and the rest;
- every name the lists held gets the same decision from the patterns: its categories and, for
  intermittent drugs, whether it is a combination product, its strengths and whether it is an infusion
  container;
- so does every distinct drug name of the prepared eICU v2.0 tables, listed or not, so that a name the
  lists left out is still left out (skipped without data/parquet).

The lists were matched exactly, so under them a name got its entry, or nothing if it had none. A change
made on purpose since then, e.g. on the physician's advice, goes in CHANGED with its decision.
"""

import re
import subprocess
from collections import defaultdict
from dataclasses import replace
from typing import NamedTuple

import polars as pl
import pytest
import yaml

from clif_etl.config import load_config
from clif_etl.name_patterns import collapse
from clif_etl.transformers.medication_admin_continuous import (
    MedicationAdminContinuousTransformer,
)
from clif_etl.transformers.medication_admin_intermittent import (
    MedicationAdminIntermittentTransformer,
)
from tests.conftest import REPO

# the last commit with the name lists
REFERENCE = "e28bcf330206a10a5731e738ab2762469a215867"
CONTINUOUS = "medication_admin_continuous"
INTERMITTENT = "medication_admin_intermittent"
CONFIG = load_config(REPO / "config.yaml")


class Decision(NamedTuple):
    """What the intermittent mapping decides for a drug name (MI-4, MI-9, MI-11)."""

    categories: frozenset = frozenset()
    combination: bool = False  # a combination product: no whole-product dose (MI-11)
    strengths: tuple = ()  # (category, mg per tablet), sorted (MI-11)
    container: bool = False  # a ready-to-infuse container (MI-9)


# Changes made on purpose since the lists were retired, each with its decision in a comment. "names": a
# drug name as recorded -> what it gets now (continuous: a category or None; intermittent: a Decision).
# "settings": a setting's path -> its value now, e.g. {"medications.heparin.units": ["units/hr"]}.
# Anything else that departs from the lists fails.
CHANGED = {
    CONTINUOUS: {"names": {}, "settings": {}},
    INTERMITTENT: {"names": {}, "settings": {}},
}

needs_data = pytest.mark.skipif(
    not all(
        (CONFIG.staged_path / f"{t}.parquet").exists()
        for t in ("infusionDrug", "medication")
    ),
    reason="needs the prepared eICU tables in data/parquet",
)


def _shown(text: str) -> str:
    """A drug name for a failure message, with the text after a standalone "per" withheld (MC-2)."""
    return re.sub(r"(?i)\bper\b.*", "per [withheld]", text)


def _reference(table: str) -> dict:
    """The mapping as it was at REFERENCE."""
    try:
        text = subprocess.run(
            ["git", "show", f"{REFERENCE}:mappings/{table}.yaml"],
            cwd=REPO,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip(f"needs commit {REFERENCE[:7]} of the git history (the name lists)")
    return yaml.safe_load(text)


def _distinct(table: str) -> list[str]:
    """The distinct drug names of a prepared eICU table, as the transformers read them."""
    return (
        pl.scan_parquet(CONFIG.staged_path / f"{table}.parquet")
        .select(pl.col("drugname").drop_nulls().unique())
        .collect()["drugname"]
        .to_list()
    )


@pytest.fixture(scope="module")
def reference():
    return {t: _reference(t) for t in (CONTINUOUS, INTERMITTENT)}


@pytest.fixture(scope="module")
def continuous():
    """The transformer of the repository's mapping; classify() reads no data."""
    return MedicationAdminContinuousTransformer(CONFIG)


# ---------------------------------------------------------------------------------------------------------
# Settings: everything but the names


def _leaves(value, path=""):
    """A mapping as (path, value) pairs, descending into dicts; anything else is a leaf."""
    if isinstance(value, dict) and value:
        for k, v in value.items():
            yield from _leaves(v, f"{path}.{k}" if path else str(k))
    else:
        yield path, value


def _continuous_settings(m: dict) -> dict:
    """The continuous mapping without its names (listed then, patterns now)."""
    return {
        "dose_units": m["dose_units"],
        "off_rates": m["off_rates"],
        "medications": {
            cat: {"group": spec["group"], "units": spec["units"]}
            for cat, spec in m["medications"].items()
        },
    }


def _intermittent_settings(m: dict) -> dict:
    """The intermittent mapping without its drug names (listed then, patterns now).

    The combination products and infusion containers are still listed by name; their names are put in
    lower case with spaces collapsed, as they are compared now.
    """
    names = {
        "drug_names",
        "excluded_drug_names",
        "drug_patterns",
        "excluded_drug_patterns",
    }
    combos, cont = m["combinations"], m["continuous"]
    return {
        **{k: v for k, v in m.items() if k not in names},
        "combinations": {
            **combos,
            "strengths": {collapse(n): s for n, s in combos["strengths"].items()},
            "no_strength_names": sorted(
                {collapse(n) for n in combos["no_strength_names"]}
            ),
        },
        "continuous": {
            **cont,
            "drug_names": sorted({collapse(n) for n in cont["drug_names"]}),
        },
    }


@pytest.mark.parametrize(
    "table, transformer, settings",
    [
        (CONTINUOUS, MedicationAdminContinuousTransformer, _continuous_settings),
        (INTERMITTENT, MedicationAdminIntermittentTransformer, _intermittent_settings),
    ],
)
def test_settings_unchanged(reference, table, transformer, settings):
    missing = object()
    old = dict(_leaves(settings(reference[table])))
    expected = {**old, **CHANGED[table]["settings"]}
    now = dict(_leaves(settings(transformer(CONFIG).mapping)))
    differ = sorted(
        p
        for p in expected.keys() | now.keys()
        if expected.get(p, missing) != now.get(p, missing)
    )
    assert len(old) > 100  # the comparison saw the settings
    assert not differ, (
        f"{table}: settings that differ from the reviewed lists: {differ}"
    )


# ---------------------------------------------------------------------------------------------------------
# medication_admin_continuous: drugname -> med_category (MC-2, MC-3)


def _listed_categories(m: dict) -> dict[str, str]:
    """Each name the continuous lists held -> its category (a name was listed once, MC-2)."""
    return {n: cat for cat, spec in m["medications"].items() for n in spec["names"]}


def _category(rules, drugname: str) -> str | None:
    try:
        return rules.classify(drugname).category
    except ValueError:
        # it matches two categories; the error message would show the name in full
        return "<two categories>"


def _continuous_departures(rules, m: dict, drugnames) -> list[str]:
    """The names whose category now differs from what the lists gave them, as messages."""
    listed, changed = _listed_categories(m), CHANGED[CONTINUOUS]["names"]
    out = []
    for name in sorted(drugnames):
        want = changed[name] if name in changed else listed.get(name)
        got = _category(rules, name)
        if got != want:
            out.append(f"{_shown(name)!r}: {want} in the lists, {got} now")
    return out


def test_continuous_listed_names(reference, continuous):
    """Each of the 2,865 listed names keeps its category; no data needed."""
    m = reference[CONTINUOUS]
    listed = _listed_categories(m)
    assert len(listed) == 2865  # MC-2
    departures = _continuous_departures(continuous, m, listed)
    assert not departures, (
        f"departures from the lists ({len(departures)}): {departures[:50]}"
    )


@needs_data
def test_continuous_every_eicu_name(reference, continuous):
    """Each distinct infusionDrug drugname gets the category the lists gave it, or none if unlisted."""
    drugnames = _distinct("infusionDrug")
    assert len(drugnames) == 3961  # MC-2: eICU v2.0
    departures = _continuous_departures(continuous, reference[CONTINUOUS], drugnames)
    assert not departures, (
        f"departures from the lists ({len(departures)}): {departures[:50]}"
    )


# ---------------------------------------------------------------------------------------------------------
# medication_admin_intermittent: drugname -> categories, combination products, containers (MI-4, MI-9,
# MI-11)


def _strengths(by_category: dict) -> tuple:
    return tuple(sorted((cat, float(mg)) for cat, mg in by_category.items()))


def _listed_decisions(m: dict) -> dict[str, Decision]:
    """What the intermittent lists decided for each name they held; any other name got Decision()."""
    categories = defaultdict(set)
    for cat, names in m["drug_names"].items():
        for name in names:
            categories[name].add(cat)
    combos, cont = m["combinations"], m["continuous"]
    combo_names = set(combos["strengths"]) | set(combos["no_strength_names"])
    return {
        name: Decision(
            frozenset(cats),
            name in combo_names,
            _strengths(combos["strengths"].get(name, {})),
            name in cont["drug_names"],
        )
        for name, cats in categories.items()
    }


def _decisions_now(config) -> dict[str, Decision]:
    """What the transformer decides for the drug names of config's medication table (its names())."""
    try:
        got = MedicationAdminIntermittentTransformer(config).names()
    except ValueError as e:  # the error message shows the drug name in full
        raise AssertionError(_shown(str(e))) from None
    categories, strengths = defaultdict(set), defaultdict(dict)
    for name, cat in got["categories"]:
        categories[name].add(cat)
    for name, cat, mg in got["strengths"]:
        strengths[name][cat] = mg
    combos, containers = set(got["combinations"]), set(got["containers"])
    return {
        name: Decision(
            frozenset(categories[name]),
            name in combos,
            _strengths(strengths[name]),
            name in containers,
        )
        for name in {*categories, *combos, *strengths, *containers}
    }


def _intermittent_departures(now: dict, m: dict, drugnames) -> list[str]:
    """The names whose decision now differs from what the lists gave them, as messages."""
    listed, changed = _listed_decisions(m), CHANGED[INTERMITTENT]["names"]
    out = []
    for name in sorted(drugnames):
        want = changed.get(name, listed.get(name, Decision()))
        got = now.get(name, Decision())
        if got != want:
            out.append(f"{_shown(name)!r}: {want} in the lists, {got} now")
    return out


def test_intermittent_listed_names(reference, tmp_path):
    """Each of the 330 listed names, and the excluded one, keeps its decision; no eICU data needed."""
    m = reference[INTERMITTENT]
    listed = _listed_decisions(m)
    assert len(listed) == 330  # MI-4
    drugnames = [*listed, *m["excluded_drug_names"]]
    pl.DataFrame({"drugname": drugnames}).write_parquet(tmp_path / "medication.parquet")
    now = _decisions_now(replace(CONFIG, staged_path=tmp_path))
    departures = _intermittent_departures(now, m, drugnames)
    assert not departures, (
        f"departures from the lists ({len(departures)}): {departures[:50]}"
    )


@needs_data
def test_intermittent_every_eicu_name(reference):
    """Each distinct medication drugname gets the decision the lists gave it, or none if unlisted."""
    drugnames = _distinct("medication")
    assert len(drugnames) == 1411  # MI-4: eICU v2.0
    now = _decisions_now(CONFIG)
    departures = _intermittent_departures(now, reference[INTERMITTENT], drugnames)
    assert not departures, (
        f"departures from the lists ({len(departures)}): {departures[:50]}"
    )
