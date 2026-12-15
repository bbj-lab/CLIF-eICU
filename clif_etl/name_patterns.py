"""Matching free-text eICU drug names with the regular expressions in a mapping YAML (MC-2, MI-4).

Names are compared in lower case with runs of whitespace made one space. Patterns are Python regular
expressions searched anywhere in the compared name. Matching runs once per distinct name, in Python, so
a transformer collects its distinct names first and joins the result back to the rows.
"""

import re

Patterns = list[tuple[str, re.Pattern]]


def collapse(text: str) -> str:
    """Lower case, every run of whitespace one space, no leading or trailing space."""
    return re.sub(r"\s+", " ", text.lower()).strip()


def compile_patterns(patterns, where: str, *, allow_empty: bool = False) -> Patterns:
    """Compile a YAML list of distinct regular expressions; `where` names the list in error messages."""
    if not (
        isinstance(patterns, list)
        and all(isinstance(p, str) and p for p in patterns)
        and len(set(patterns)) == len(patterns)
        and (patterns or allow_empty)
    ):
        raise ValueError(f"{where}: must be a list of distinct, non-empty patterns")
    compiled = []
    for p in patterns:
        # names are compared in lower case, so an upper-case letter (other than in an escape such as
        # \D) would never match
        if re.search(r"[A-Z]", re.sub(r"\\.", "", p)):
            raise ValueError(f"{where}: pattern {p!r} must be in lower case")
        try:
            compiled.append((p, re.compile(p)))
        except re.error as e:
            raise ValueError(
                f"{where}: pattern {p!r} is not a regular expression ({e})"
            ) from None
    return compiled


def compile_groups(groups, where: str) -> dict[str, Patterns]:
    """Compile a YAML {reason: [patterns]} section, e.g. the exclusions grouped by why they apply."""
    if not (isinstance(groups, dict) and groups):
        raise ValueError(f"{where}: must map reasons to lists of patterns")
    return {
        reason: compile_patterns(ps, f"{where}.{reason}")
        for reason, ps in groups.items()
    }


def first_match(patterns: Patterns, name: str) -> str | None:
    """The first pattern found in `name`, or None."""
    return next((p for p, rx in patterns if rx.search(name)), None)


def first_group_match(groups: dict[str, Patterns], name: str) -> tuple[str, str] | None:
    """(reason, pattern) for the first pattern of `groups` found in `name`, or None."""
    for reason, patterns in groups.items():
        p = first_match(patterns, name)
        if p is not None:
            return reason, p
    return None
