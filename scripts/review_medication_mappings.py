"""Write a workbook in which a clinician can review how eICU drug names are mapped (MC-2, MI-4).

The rules sheets have one row per rule of mappings/medication_admin_continuous.yaml and
mappings/medication_admin_intermittent.yaml: each exception, pattern and listed name, with the names it
decides, their row counts and the most frequent examples, and columns for a verdict and a comment. The
names sheets list every distinct drug name with its result and the rules that decided it.

The workbook holds drug names and counts from eICU-CRD: share it only with people credentialed for it.
Text after a standalone "per" in a name is withheld, as it can name a clinician (MC-2).

    uv run --with openpyxl python scripts/review_medication_mappings.py [--config config.yaml]

writes <output_path>/review/medication_mapping_review.xlsx.
"""

import argparse
import datetime
import itertools
import re
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import polars as pl
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from clif_etl.config import load_config
from clif_etl.name_patterns import collapse
from clif_etl.transformers.medication_admin_continuous import (
    DEXTROSE_OTHER,
    FLUID_COMPONENTS,
    MedicationAdminContinuousTransformer,
    base_name,
)
from clif_etl.transformers.medication_admin_intermittent import (
    MedicationAdminIntermittentTransformer,
)

NOT_MAPPED = "not mapped"
UNMATCHED = "not matched"
STEPS = {  # Match.step -> the step as the workbook names it
    "exception": "1 Exception",
    "exclude": "2 Exclusion",
    "medication": "3 Medication",
    "fluid": "4 Fluid",
    "unmatched": UNMATCHED,
}
VERDICTS = ("Agree", "Disagree", "Unsure")
EXAMPLES = 5  # example names per rule

# Readings of the patterns that `reading` cannot spell out.
READINGS = {
    r"^s-": 'a name beginning "s-"',
    r"\d ?g mg\b": 'a number, then "g mg": "2 g mg", "4g mg"',
    r"\bd ?\d": 'a word beginning "d" and a digit, with or without a space: "d5", "d 5", "d10", "d50"',
    r"\b\d+d\b": 'a number followed by "d", as a word: "5d", "10d"',
    r"(?<![a-z])ns": '"ns" not preceded by a letter: "ns", "nss", "0.9ns", "1/2ns", but not the "ns" of "insulin"',
    r"\b0?\.\d+ ?%": 'a decimal percentage: "0.9%", ".9%", "0.45 %"',
    r"^0\.9 ?w": 'a name beginning "0.9w" or "0.9 w"',
    r"\bd\d+ ?n\b": '"d", a number and "n", as a word: "d5n", "d5 n"',
    r"\bd\d+ ?(lr|rl)": 'a word beginning "d", a number, then "lr" or "rl": "d5lr", "d5 rl"',
    r"\bd ?(\d+(?:\.\d+)?)": 'the number after a word-initial "d": "d5" gives 5, "d 10" 10, "d12.5" 12.5',
    r"(\d+(?:\.\d+)?) ?% ?dext": 'the number before "% dext": "10% dextrose" gives 10',
    r"dextrose ?(\d+(?:\.\d+)?)": 'the number after "dextrose": "dextrose 5%" gives 5',
}

# Why the names of an exclusion group are not mapped.
EXCLUDED = {
    "exclude.bolus": "not mapped: bolus or challenge",
    "exclude.neuraxial": "not mapped: neuraxial",
    "exclude.site": "not mapped: not a systemic IV infusion",
    "fluids.exclude.other_products": "not mapped: fluid with another product",
}

# Questions for the reviewer: the text, and names (as compared) whose current result it is about.
QUESTIONS = [
    (
        (
            "Saline carrier lines that name the drug they carry are not mapped, as the rate may be the "
            "carrier's or the mixture's ('nss carrier heparin', 'nss carrier lasix', 'nss w/ protonix': "
            "exceptions, step 1 of 'Continuous rules'). 'nss carrier for prima' (Primacor, i.e. milrinone?) "
            "is mapped to sodium_chloride. Should it be not mapped like the others?"
        ),
        ["nss carrier for prima"],
    ),
    (
        (
            "Saline with additives is mapped to sodium_chloride ('ns + 20 kcl', 'nss w/ mvi'), so 'nss w/ mg' "
            "is sodium_chloride, while magnesium premixes such as 'ns w/5g mag sulfate' are magnesium_sulfate. "
            "Is sodium_chloride right for 'nss w/ mg'?"
        ),
        ["nss w/ mg", "ns w/5g mag sulfate"],
    ),
]


@dataclass
class Name:
    """A distinct drug name: as recorded, as shown, its row count and how it was classified."""

    raw: str
    rows: int
    result: str  # med_category(ies), or NOT_MAPPED
    step: str
    rules: tuple[
        tuple[str, str], ...
    ]  # (YAML section, pattern or name) pairs that decided
    notes: str = ""
    ids: list[str] = field(
        default_factory=list
    )  # the rule ids, filled in once rules are numbered

    @property
    def shown(self) -> str:
        return redact(self.raw)


@dataclass
class Rule:
    step: str
    result: str
    pattern: str
    reading: str
    note: str
    names: list[Name]
    id: str = ""


def redact(name: str) -> str:
    """Withhold the text after a standalone "per", which can name a clinician (MC-2)."""
    found = re.search(r"\bper\b", name, flags=re.IGNORECASE)
    return name if found is None else f"{name[: found.end()]} [withheld]"


# ---------------------------------------------------------------------------------------------------
# Readings and the mapping's own comments


def _variants(body: str) -> list[str] | None:
    """Every text a pattern of literals, [classes] and optional (?) parts matches, or None."""
    atoms, i = [], 0
    while i < len(body):
        c = body[i]
        if c == "\\" and body[i + 1 : i + 2] == ".":
            atom, i = ["."], i + 2
        elif c == "[":
            j = body.index("]", i)
            atom, i = list(body[i + 1 : j]), j + 1
        elif c in "\\()|^$*+{}.?":
            return None
        else:
            atom, i = [c], i + 1
        if body[i : i + 1] == "?":
            atom, i = [*atom, ""], i + 1
        atoms.append(atom)
    return sorted(
        {"".join(t) for t in itertools.product(*atoms)}, key=lambda v: (-len(v), v)
    )


def reading(pattern: str) -> str:
    """A pattern in words."""
    if pattern in READINGS:
        return READINGS[pattern]
    start, end = pattern.startswith(r"\b"), pattern.endswith(r"\b")
    body = pattern[2 if start else 0 : len(pattern) - 2 if end else len(pattern)]
    variants = _variants(body)
    if variants is None or len(variants) > 6:
        raise ValueError(f"no reading for the pattern {pattern!r}: add one to READINGS")
    quoted = [f'"{v}"' for v in variants]
    texts = (
        quoted[0] if len(quoted) == 1 else ", ".join(quoted[:-1]) + " or " + quoted[-1]
    )
    if start and end:
        return f"the word {texts}"
    if start:
        return f"a word beginning {texts}"
    if end:
        return f"a word ending {texts}"
    return f"contains {texts}"


def _split_comment(line: str) -> tuple[str, str]:
    """A YAML line without its comment, and the comment; a # inside quotes is not a comment."""
    quote, i = None, 0
    while i < len(line):
        c = line[i]
        if quote == "'":
            if c == "'":
                if line[i + 1 : i + 2] == "'":
                    i += 1
                else:
                    quote = None
        elif quote == '"':
            if c == "\\":
                i += 1
            elif c == '"':
                quote = None
        elif c in "'\"":
            quote = c
        elif c == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i].rstrip(), line[i + 1 :].strip()
        i += 1
    return line.rstrip(), ""


def mapping_comments(path: Path) -> tuple[dict, dict]:
    """The comments of a mapping YAML, keyed by dotted section, e.g. "exclude.site".

    {(section, item): (above, after)} holds the comment lines above each list item or entry of a section
    and the comment after it on its line; {section: comment} the comments above and after the section's
    own key.
    """
    items, sections, stack, pending = {}, {}, [], []
    for line in path.read_text().splitlines():
        text = line.strip()
        if not text:
            pending = []
            continue
        if text.startswith("#"):
            pending.append(text.lstrip("#").strip())
            continue
        indent = len(line) - len(line.lstrip())
        content, comment = _split_comment(line)
        above, pending = " ".join(pending), []
        notes = f"{above} {comment}".strip()
        if text.startswith("- "):
            item = yaml.safe_load(content.strip()[2:])
            if notes and isinstance(item, str | int):
                items[(".".join(str(k) for _, k in stack), item)] = (above, comment)
            continue
        key = re.match(r"\s*(\"[^\"]*\"|'[^']*'|[^:#\s][^:#]*):", content)
        if key is None:
            continue
        while stack and stack[-1][0] >= indent:
            stack.pop()
        name = yaml.safe_load(key.group(1))
        if notes:
            items[(".".join(str(k) for _, k in stack), name)] = (above, comment)
        stack.append((indent, name))
        if notes:
            sections[".".join(str(k) for _, k in stack)] = notes
    return items, sections


def _notes(comments: tuple[dict, dict], section: str, items: list) -> list[str]:
    """The note for each item of a section: its own comments. The first item also gets the section's,
    unless a comment above it starts a group of its own, as among the exceptions."""
    own, sections = comments
    found = [own.get((section, item), ("", "")) for item in items]
    notes = [f"{above} {after}".strip() for above, after in found]
    if notes and section in sections and not found[0][0]:
        notes[0] = f"{sections[section]} {notes[0]}".strip()
    return notes


# ---------------------------------------------------------------------------------------------------
# Rules and the names they decide


def _credit(names: list[Name]) -> dict[tuple[str, str], list[Name]]:
    by_rule = defaultdict(list)
    for n in names:
        for rule in n.rules:
            by_rule[rule].append(n)
    return by_rule


def _composition(n: Name) -> str | None:
    """The fluid composition rule (MC-3) that decided a name, or None."""
    parts = [
        s.removeprefix("fluids.components.")
        for s, _ in n.rules
        if s.startswith("fluids.components.")
    ]
    if not parts:
        return None
    if n.step == STEPS["fluid"]:
        if "dextrose" not in parts:
            return "one"
        if len(parts) > 1:
            return "dextrose+"
        return n.result  # dextrose alone: by strength
    return "dextrose none" if parts == ["dextrose"] else "several"


COMPOSITION = [  # (key, result, rule in words)
    (
        "dextrose+",
        DEXTROSE_OTHER,
        "dextrose and another base fluid (saline, LR or Plasma-Lyte)",
    ),
    ("dextrose_5_water", "dextrose_5_water", "dextrose alone, strength 5"),
    ("dextrose_10_water", "dextrose_10_water", "dextrose alone, strength 10"),
    (DEXTROSE_OTHER, DEXTROSE_OTHER, "dextrose alone, any other strength"),
    ("dextrose none", NOT_MAPPED, "dextrose alone, no strength found"),
    (
        "one",
        "the fluid named: sodium_chloride, lactated_ringers_solution or plasma_lyte",
        "one base fluid other than dextrose, alone or with additives (KCl, multivitamins)",
    ),
    ("several", NOT_MAPPED, "two or more base fluids other than dextrose"),
]


def _exact(_) -> str:
    return "this name exactly"


def continuous(
    t: MedicationAdminContinuousTransformer, path: Path
) -> tuple[list[Rule], list[Name]]:
    rows = (
        t.scan("infusionDrug")
        .group_by("drugname")
        .agg(pl.len().alias("rows"))
        .collect()
    )
    names = []
    for raw, n in sorted(
        zip(rows["drugname"], rows["rows"], strict=True), key=lambda x: str(x[0])
    ):
        if raw is None:
            continue
        m = t.classify(raw)
        step = STEPS[m.step]
        if m.rules and m.rules[0][0].startswith("fluids.exclude."):
            step = "4 Fluid: exclusion"
        names.append(Name(raw, n, m.category or NOT_MAPPED, step, m.rules))
    decided = _credit([n for n in names if n.step != UNMATCHED])
    comments = mapping_comments(path)
    mp = t.mapping
    rules = []

    def add(step, result, section, patterns, read=reading):
        for p, note in zip(patterns, _notes(comments, section, patterns), strict=True):
            rules.append(Rule(step, result(p), p, read(p), note, decided[(section, p)]))

    exceptions = mp["exceptions"]
    add(
        "1 Exception",
        lambda k: exceptions[k] or NOT_MAPPED,
        "exceptions",
        list(exceptions),
        read=_exact,
    )
    for group, patterns in mp["exclude"].items():
        add(
            "2 Exclusion",
            lambda p, g=group: EXCLUDED[f"exclude.{g}"],
            f"exclude.{group}",
            patterns,
        )
    for cat, spec in mp["medications"].items():
        add("3 Medication", lambda p, c=cat: c, f"medications.{cat}", spec["patterns"])
    for group, patterns in mp["fluids"]["exclude"].items():
        section = f"fluids.exclude.{group}"
        add("4 Fluid: exclusion", lambda p, s=section: EXCLUDED[s], section, patterns)
    for c in FLUID_COMPONENTS:
        add(
            "4 Fluid: component",
            lambda p, c=c: f"names {c}",
            f"fluids.components.{c}",
            mp["fluids"]["components"][c],
        )
    add(
        "4 Fluid: strength",
        lambda p: "dextrose strength",
        "fluids.dextrose_strength",
        mp["fluids"]["dextrose_strength"],
    )
    by_composition = defaultdict(list)
    for n in names:
        by_composition[_composition(n)].append(n)
    for key, result, words in COMPOSITION:
        if not by_composition[key]:  # eICU v2.0 is fixed: nothing to review
            continue
        rules.append(
            Rule(
                "4 Fluid: composition",
                result,
                "(rule)",
                words,
                "MC-3",
                by_composition[key],
            )
        )
        for n in by_composition[key]:
            n.rules = (*n.rules, ("composition", key))
    return rules, names


def intermittent(
    t: MedicationAdminIntermittentTransformer, path: Path
) -> tuple[list[Rule], list[Name]]:
    t.names()  # the pipeline's own checks of the names
    mp = t.mapping
    combos, cont = mp["combinations"], mp["continuous"]
    orders = (
        t.scan("medication")
        .filter(pl.col("drugname").is_not_null())
        .group_by("drugname")
        .agg((pl.col("drugordercancelled") == "No").sum().alias("orders"))
        .collect(engine="streaming")
    )
    names = []
    for raw, n in sorted(zip(orders["drugname"], orders["orders"], strict=True)):
        key, excluded, cats = collapse(raw), t.excluded_by(raw), t.classify(raw)
        rules = [("excluded_drug_patterns", excluded)] if excluded else []
        rules += [(f"drug_patterns.{c}", p) for c, p in sorted(cats.items())]
        notes, step = (
            [],
            "2 Drug" if cats else ("1 Exclusion" if excluded else UNMATCHED),
        )
        if key in combos["strengths"]:
            rules.append(("combinations.strengths", key))
            mg = " + ".join(
                f"{c} {v:g} mg" for c, v in combos["strengths"][key].items()
            )
            notes.append(f"combination product: {mg} per tablet")
            step = "3 Combination"
        if key in combos["no_strength_names"]:
            rules.append(("combinations.no_strength_names", key))
            notes.append("combination product without strengths: dose left empty")
            step = "3 Combination"
        result = " + ".join(sorted(cats)) or NOT_MAPPED
        if key in cont["drug_names"]:
            rules.append(("continuous.drug_names", key))
            notes.append(f"an infusion bag of {result}, not a dose")
            step, result = "4 Infusion container", NOT_MAPPED
        names.append(Name(raw, n, result, step, tuple(rules), "; ".join(notes)))
    decided = _credit(names)
    comments = mapping_comments(path)
    rules = []

    def add(step, result, section, items, read=reading):
        for item, note in zip(items, _notes(comments, section, items), strict=True):
            rules.append(
                Rule(
                    step, result(item), item, read(item), note, decided[(section, item)]
                )
            )

    add(
        "1 Exclusion",
        lambda p: "not mapped: not a dose",
        "excluded_drug_patterns",
        mp["excluded_drug_patterns"],
    )
    for cat, patterns in mp["drug_patterns"].items():
        add("2 Drug", lambda p, c=cat: c, f"drug_patterns.{cat}", patterns)
    add(
        "3 Combination",
        lambda k: (
            " + ".join(f"{c} {v:g} mg" for c, v in combos["strengths"][k].items())
            + " per tablet"
        ),
        "combinations.strengths",
        list(combos["strengths"]),
        read=_exact,
    )
    add(
        "3 Combination",
        lambda k: "combination product without strengths: dose left empty",
        "combinations.no_strength_names",
        combos["no_strength_names"],
        read=_exact,
    )
    add(
        "4 Infusion container",
        lambda k: "not mapped: an infusion bag, not a dose",
        "continuous.drug_names",
        cont["drug_names"],
        read=_exact,
    )
    return rules, names


def number(rules: list[Rule], prefix: str) -> None:
    """Give rules ids and record them on the names they decide."""
    for i, rule in enumerate(rules, 1):
        rule.id = f"{prefix}-{i:03d}"
        for n in rule.names:
            n.ids.append(rule.id)


def examples(rule: Rule, compared) -> str:
    """The most frequent names a rule decides, one spelling per name as `compared`; for a fluid component
    or a drug pattern, with the result of the names whose result differs from the rule's."""
    by_key = defaultdict(list)
    for n in rule.names:
        by_key[compared(n.raw)].append(n)
    groups = sorted(by_key.items(), key=lambda kv: (-sum(n.rows for n in kv[1]), kv[0]))
    shown = []
    for _, g in groups[:EXAMPLES]:
        top = max(g, key=lambda n: (n.rows, n.raw))
        text = f"{top.shown} ({sum(n.rows for n in g):,})"
        if rule.step in ("4 Fluid: component", "2 Drug") and top.result != rule.result:
            text += f" → {top.result}"
        shown.append(text)
    if len(groups) > EXAMPLES:
        shown.append(f"… {len(groups) - EXAMPLES} more")
    return "; ".join(shown)


# ---------------------------------------------------------------------------------------------------
# The workbook


def _version() -> str:
    def git(*args):
        return subprocess.run(
            ["git", *args], cwd=REPO, capture_output=True, text=True, check=False
        ).stdout.strip()

    commit = git("rev-parse", "--short", "HEAD") or "unknown"
    dirty = git("status", "--porcelain", "--", "mappings", "clif_etl")
    return f"commit {commit}" + (" with uncommitted changes" if dirty else "")


def write(out: Path, cont_rules, cont_names, int_rules, int_names, categories) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    font = Font(name="Arial", size=10)
    bold = Font(name="Arial", size=10, bold=True)
    head_fill = PatternFill("solid", fgColor="D9E1F2")
    input_fill = PatternFill("solid", fgColor="FFF2CC")
    wrap = Alignment(wrap_text=True, vertical="top")
    top = Alignment(vertical="top")
    rule_line = Border(bottom=Side(style="thin", color="BFBFBF"))

    wb = Workbook()
    guide = wb.active
    guide.title = "How to review"

    def table(ws, headers, widths, rows, inputs, wrapped, counts):
        """A sheet with one header row, filters, frozen panes; `inputs` are the columns to fill in."""
        for col, (h, w) in enumerate(zip(headers, widths, strict=True), 1):
            c = ws.cell(row=1, column=col, value=h)
            c.font, c.fill, c.alignment, c.border = bold, head_fill, wrap, rule_line
            ws.column_dimensions[get_column_letter(col)].width = w
        for r, values in enumerate(rows, 2):
            for col, v in enumerate(values, 1):
                c = ws.cell(row=r, column=col, value=v)
                c.font = font
                c.alignment = wrap if headers[col - 1] in wrapped else top
                c.border = rule_line
                if headers[col - 1] in counts:
                    c.number_format = "#,##0"
                if headers[col - 1] in inputs:
                    c.fill = input_fill
        last = get_column_letter(len(headers))
        ws.auto_filter.ref = f"A1:{last}{len(rows) + 1}"
        ws.freeze_panes = "B2"
        return len(rows) + 1

    def rules_sheet(title, rules, rows_label, compared):
        ws = wb.create_sheet(title)
        headers = [
            "Rule",
            "Step",
            "Result",
            "Pattern or name",
            "Reading",
            "Note (from the mapping)",
            "Names",
            rows_label,
            "Most frequent names (rows)",
            "Verdict",
            "Comment",
        ]
        widths = [8, 13, 22, 24, 36, 30, 8, 10, 60, 11, 40]
        rows = [
            [
                r.id,
                r.step,
                r.result,
                r.pattern,
                r.reading,
                r.note,
                len(r.names),
                sum(n.rows for n in r.names),
                examples(r, compared),
                None,
                None,
            ]
            for r in rules
        ]
        last = table(
            ws,
            headers,
            widths,
            rows,
            {"Verdict", "Comment"},
            {
                "Result",
                "Pattern or name",
                "Reading",
                "Note (from the mapping)",
                "Most frequent names (rows)",
                "Comment",
            },
            {"Names", rows_label},
        )
        dv = DataValidation(
            type="list", formula1='"' + ",".join(VERDICTS) + '"', allow_blank=True
        )
        dv.error, dv.errorTitle = "Choose Agree, Disagree or Unsure.", "Verdict"
        dv.prompt, dv.promptTitle = "Agree, Disagree or Unsure", "Verdict"
        dv.showErrorMessage = dv.showInputMessage = True
        ws.add_data_validation(dv)
        dv.add(f"J2:J{last}")
        return last

    def names_sheet(title, names, rows_label):
        ws = wb.create_sheet(title)
        headers = [
            "Name (as recorded)",
            "Result",
            "Step",
            "Rules",
            "Patterns, or why not mapped",
            "Notes",
            rows_label,
            "Comment",
        ]
        widths = [48, 26, 16, 16, 40, 34, 11, 40]

        def why(n):
            if n.step != UNMATCHED:
                return "; ".join(f"{s}: {p}" for s, p in n.rules if s != "composition")
            if not n.rules:
                return "no rule matched"
            comp = dict(n.rules).get("composition")
            return {
                "dextrose none": "dextrose without a strength",
                "several": "more than one base fluid",
            }.get(comp, "no rule matched")

        order = sorted(
            names, key=lambda n: (n.result == NOT_MAPPED, n.result, -n.rows, n.raw)
        )
        rows = [
            [n.shown, n.result, n.step, ", ".join(n.ids), why(n), n.notes, n.rows, None]
            for n in order
        ]
        return table(
            ws,
            headers,
            widths,
            rows,
            {"Comment"},
            {"Name (as recorded)", "Patterns, or why not mapped", "Notes", "Comment"},
            {rows_label},
        )

    c_last = rules_sheet("Continuous rules", cont_rules, "Rows", base_name)
    i_last = rules_sheet("Intermittent rules", int_rules, "Orders", collapse)
    cn_last = names_sheet("Continuous names", cont_names, "Rows")
    in_last = names_sheet("Intermittent names", int_names, "Orders")

    # --- the guide -------------------------------------------------------------------------------
    for col, w in zip("ABCDE", (14, 90, 16, 16, 44), strict=True):
        guide.column_dimensions[col].width = w
    r = 1

    def line(a=None, b=None, *, style=font, b_style=None):
        nonlocal r
        if a is not None:
            guide.cell(row=r, column=1, value=a).font = style
        if b is not None:
            c = guide.cell(row=r, column=2, value=b)
            c.font, c.alignment = b_style or font, wrap
        r += 1

    title = guide.cell(
        row=r,
        column=1,
        value="Review of the medication name mappings: eICU-CRD v2.0 to CLIF 2.1",
    )
    title.font = Font(name="Arial", size=14, bold=True)
    r += 1
    line(
        None,
        f"Mappings as of {_version()}; counts from eICU-CRD v2.0; written "
        f"{datetime.date.today().isoformat()} by scripts/review_medication_mappings.py.",
    )
    line(
        None,
        "This workbook contains drug names and counts from eICU-CRD v2.0: share it only with people "
        "credentialed for eICU-CRD. Text after a standalone 'per' in a name is withheld because it can name "
        "a clinician, so a few names show '[withheld]' where the text a rule matched would be.",
        b_style=Font(name="Arial", size=10, italic=True),
    )
    r += 1

    def heading(text):
        nonlocal r
        guide.cell(row=r, column=1, value=text).font = Font(
            name="Arial", size=12, bold=True
        )
        r += 1

    n_cont, n_int = len(cont_names), len(int_names)
    heading("What we ask")
    for i, text in enumerate(
        [
            (
                f"eICU records drug names as free text, so one drug appears under many spellings. The pipeline gives each "
                f"name a CLIF medication category by a few rules. Instead of each of the {n_cont:,} infusion names and "
                f"{n_int:,} medication order names, please review the {len(cont_rules) + len(int_rules)} rules: "
                f"{len(cont_rules)} on 'Continuous rules' (infusions, medication_admin_continuous) and {len(int_rules)} on "
                "'Intermittent rules' (medication orders, medication_admin_intermittent). Each row shows a rule, what it "
                "does, the names it decides, how many rows they have, and the most frequent of them."
            ),
            (
                "In the yellow Verdict column choose Agree, Disagree or Unsure. In Comment say what is wrong and what the "
                "result should be, or name a drug the rule should also match."
            ),
            "Answer the questions below in the yellow cells.",
            (
                "If you want to check further: 'Continuous names' and 'Intermittent names' list every distinct name with "
                "its result and the rules that decided it. Use the filter arrows to find a name or a category, or to look "
                "through the names that are not mapped for drugs we missed, and comment on any name whose result is "
                f"wrong. Only drugs with a CLIF 2.1 category can be mapped: {categories[0]} categories for infusions, "
                f"{categories[1]} for medication orders, mostly antibiotics, sedatives, analgesics and steroids. Drugs "
                "such as furosemide or potassium chloride therefore have no medication order category."
            ),
        ],
        1,
    ):
        line(f"{i}.", text)
    r += 1
    heading("Example (not one of the rules)")
    for col, h in enumerate(
        ["Rule", "Pattern and reading", "Result", "Verdict", "Comment"], 1
    ):
        c = guide.cell(row=r, column=col, value=h)
        c.font, c.fill = bold, head_fill
    r += 1
    for col, v in enumerate(
        [
            "C-000",
            'dopa: contains "dopa"',
            "dopamine",
            "Disagree",
            "Too broad: also matches levodopa; use 'dopamin'.",
        ],
        1,
    ):
        c = guide.cell(row=r, column=col, value=v)
        c.font, c.alignment = font, wrap
        if col >= 4:
            c.fill = input_fill
    r += 2

    heading("How a name is matched")
    for text in [
        (
            "Names are compared in lower case, with runs of spaces made one space. For infusions the unit in the "
            "trailing parentheses, e.g. '(mcg/kg/min)', is removed first and decides the dose unit separately."
        ),
        (
            "Infusions: the first step that applies decides. 1 Exception: a name listed exactly gets the result shown. "
            "2 Exclusion: a name matching an exclusion pattern is not mapped (boluses, neuraxial infusions, lines that "
            "are not systemic IV infusions). 3 Medication: a name matching the patterns of one category gets that "
            "category; a name matching the patterns of two categories stops the pipeline until it is resolved, so this "
            "cannot happen unnoticed. 4 Fluid: a name that names no medication is classified by the base fluids it "
            "names (dextrose, saline, lactated Ringer's, Plasma-Lyte) and the composition rules at the end of the "
            "sheet; fluids carrying another product are not mapped. Any other name is not mapped."
        ),
        (
            "Medication orders: 1 Exclusion: a name matching an exclusion pattern is not mapped. 2 Drug: a name gets "
            "every category whose patterns it matches. A name may match two categories only if it is a listed "
            "combination product (3), whose dose is split by the per-tablet strengths. Only components that are CLIF "
            "categories get a row: hydrocodone is not a CLIF 2.1 category, so a hydrocodone-acetaminophen tablet "
            "gives one acetaminophen row. 4 Infusion container: ready-to-infuse bags that are infusions, not doses, "
            "are not mapped."
        ),
        (
            "Names: the number of distinct recorded names a rule decides. Rows: infusionDrug rows with those names. "
            "Orders: medication orders with those names, cancelled orders excluded. A composition rule is credited "
            "with the fluid names it decided; each component pattern with every fluid name it was used for. "
            "Not every row of a mapped name reaches the CLIF tables: rows without a usable dose unit or route, for "
            "example, are dropped by later steps that are not part of this review."
        ),
        "References such as MC-4 or MI-11 in the notes are decisions recorded in DECISIONS.md in the repository.",
    ]:
        line(None, text)
    r += 1

    heading("Pattern notation")
    line(
        None,
        "The Reading column says each pattern in words; this is only needed to check a reading.",
        b_style=Font(name="Arial", size=10, italic=True),
    )
    for notation, meaning in [
        (
            "text",
            "these letters anywhere in the name, also inside a word: 'vanc' matches 'vancomycin'",
        ),
        (
            r"\b",
            (
                "the start or end of a word. A word is a run of letters and digits; spaces, punctuation and the "
                r"ends of the name separate words: '\bepi\b' matches 'epi drip' and 'fent/epi' but not 'epinephrine'"
            ),
        ),
        (
            "?",
            "the character or [bracket] before it is optional: 'g-?tube' matches 'g-tube' and 'gtube'",
        ),
        (
            "[ ]",
            "any one of the characters inside: 'nor[ -]?epi' matches 'nor epi', 'nor-epi' and 'norepi'",
        ),
        (r"\d   \d+", "a digit; one or more digits, i.e. a number"),
        (r"\.", "a full stop (period)"),
        ("^", "the start of the name"),
        ("(a|b)", "a or b"),
        ("( )", "in a dextrose strength pattern: the number taken as the strength"),
        ("(?<![a-z])", "not preceded by a letter"),
    ]:
        line(notation, meaning, style=bold)
    r += 1

    heading("Questions")
    for col, h in enumerate(["", "Question", "Names", "Rows now", "Your answer"], 1):
        c = guide.cell(row=r, column=col, value=h)
        c.font, c.fill = bold, head_fill
    r += 1
    by_key = defaultdict(list)
    for n in cont_names:
        by_key[base_name(n.raw)].append(n)
    for i, (question, keys) in enumerate(QUESTIONS, 1):
        missing = [k for k in keys if k not in by_key]
        if missing:
            raise ValueError(f"question {i}: no infusionDrug name {missing}")
        now = "; ".join(f"{k}: {by_key[k][0].result}" for k in keys)
        rows = "; ".join(f"{sum(n.rows for n in by_key[k]):,}" for k in keys)
        for col, v in enumerate([f"Q{i}", question, now, rows, None], 1):
            c = guide.cell(row=r, column=col, value=v)
            c.font, c.alignment = font, wrap
            if col == 5:
                c.fill = input_fill
        r += 1
    r += 1

    heading("Progress")
    for col, h in enumerate(["", "", "Continuous", "Intermittent"], 1):
        c = guide.cell(row=r, column=col, value=h or None)
        c.font, c.fill = bold, head_fill
    r += 1
    progress = [
        ("Rules to review", "=COUNTA('{s}'!A2:A{n})", "=COUNTA('{s}'!A2:A{n})"),
        ("Rules with a verdict", "=COUNTA('{s}'!J2:J{n})", "=COUNTA('{s}'!J2:J{n})"),
        *[
            (
                f"   {v}",
                f"=COUNTIF('{{s}}'!J2:J{{n}},\"{v}\")",
                f"=COUNTIF('{{s}}'!J2:J{{n}},\"{v}\")",
            )
            for v in VERDICTS
        ],
        ("Distinct names", "=COUNTA('{t}'!A2:A{m})", "=COUNTA('{t}'!A2:A{m})"),
        (
            "Names mapped",
            f"=COUNTIF('{{t}}'!B2:B{{m}},\"<>{NOT_MAPPED}\")",
            f"=COUNTIF('{{t}}'!B2:B{{m}},\"<>{NOT_MAPPED}\")",
        ),
        ("Rows or orders, all names", "=SUM('{t}'!G2:G{m})", "=SUM('{t}'!G2:G{m})"),
        (
            "Rows or orders with a mapped name",
            f"=SUMIF('{{t}}'!B2:B{{m}},\"<>{NOT_MAPPED}\",'{{t}}'!G2:G{{m}})",
            f"=SUMIF('{{t}}'!B2:B{{m}},\"<>{NOT_MAPPED}\",'{{t}}'!G2:G{{m}})",
        ),
    ]
    sheets = [
        ("Continuous rules", c_last, "Continuous names", cn_last),
        ("Intermittent rules", i_last, "Intermittent names", in_last),
    ]
    for label, *formulas in progress:
        guide.cell(row=r, column=2, value=label).font = font
        for col, (f, (s, n, t_, m)) in enumerate(zip(formulas, sheets, strict=True), 3):
            c = guide.cell(row=r, column=col, value=f.format(s=s, n=n, t=t_, m=m))
            c.font, c.number_format = font, "#,##0"
        r += 1

    for ws in wb.worksheets:
        ws.sheet_view.zoomScale = 110
    guide.sheet_view.showGridLines = False
    wb.calculation.fullCalcOnLoad = True
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=REPO / "config.yaml")
    args = parser.parse_args(argv)
    config = load_config(args.config)
    mappings = config.mappings_path
    cont = MedicationAdminContinuousTransformer(config)
    inter = MedicationAdminIntermittentTransformer(config)
    cont_rules, cont_names = continuous(
        cont, mappings / "medication_admin_continuous.yaml"
    )
    int_rules, int_names = intermittent(
        inter, mappings / "medication_admin_intermittent.yaml"
    )
    number(cont_rules, "C")
    number(int_rules, "I")
    out = config.output_path / "review" / "medication_mapping_review.xlsx"
    categories = (len(cont.mapping["medications"]), len(inter.mapping["med_group"]))
    write(out, cont_rules, cont_names, int_rules, int_names, categories)
    unused = [r.id for r in cont_rules + int_rules if not r.names]
    print(
        f"wrote {out}: {len(cont_rules)} continuous and {len(int_rules)} intermittent rules, "
        f"{len(cont_names):,} and {len(int_names):,} names; rules deciding no name: {unused or 'none'}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
