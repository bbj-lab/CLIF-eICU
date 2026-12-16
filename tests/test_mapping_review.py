"""Workbook controls. Run with the same openpyxl dependency as the generator."""

import pytest

from tests.test_mapping_spreadsheet import spreadsheet

xl = pytest.importorskip("openpyxl")
layout = pytest.importorskip("mapping_review")


@pytest.fixture
def review(tmp_path):
    path = tmp_path / "review.xlsx"
    sheet = spreadsheet.Sheet(
        "sex",
        "Test",
        ["gender", "sex_category"],
        vocab={"sex_category": "patient.sex_category"},
    )
    sheet.add("=1+2", "Female")
    sheet.add("unknown", "Unknown")
    lookup = spreadsheet.Sheet(
        "med_names_continuous", "Lookup", ["drugname"], review=False
    )
    lookup.add("example")
    spreadsheet.write(
        path,
        spreadsheet.issues_sheet([]),
        [sheet, lookup],
        spreadsheet.vocabularies(),
        "test",
    )
    return path


def test_review_controls_and_counts(review):
    wb = xl.load_workbook(review)
    issues = wb["ISSUES LOG"]
    assert issues.freeze_panes == "D2"
    assert issues.auto_filter.ref == issues.dimensions
    assert issues["A2"].value == "First"
    assert issues["E2"].value == "pending"
    assert all(issues[f"{c}2"].value is None for c in "FGH")
    assert all(f"{c}2" in issues["I2"].value for c in "EFGH")
    assert "E2" in next(
        d
        for d in issues.data_validations.dataValidation
        if d.type == "list" and d.showErrorMessage and not d.allowBlank
    )
    ids = [row[-1].value for row in list(issues.rows)[1:]]
    assert len(ids) == len(set(ids))
    assert wb["sex"]["A2"].data_type == "s"
    opts = next(d for d in wb["sex"].data_validations.dataValidation if "E2" in d)
    assert opts.formula1.startswith("lists!$") and not opts.showErrorMessage
    assert wb["lists"].sheet_state == "hidden"
    assert "status" not in [c.value for c in wb["med_names_continuous"][1]]
    guide = wb["README"]
    rows = {r[0].value: r for r in guide.rows if r[0].value}
    assert all(c.value is None for c in rows["med_names_continuous"][3:8])
    assert rows["sex"][0].hyperlink.location == "'sex'!A1"
    assert "'sex'!$D$2:$D$3" in rows["sex"][3].value
    assert "'sex'!$H$2:$H$3" in rows["sex"][7].value
    assert "'ISSUES LOG'!$A$2" in rows["First"][2].value
    assert "COUNTIFS" in rows["First"][7].value


@pytest.mark.parametrize(
    "address,value",
    [("E2", "validated"), ("F2", "Alternative"), ("G2", "Reason"), ("H2", "AB")],
)
def test_feedback_prevents_overwrite(review, address, value):
    with pytest.raises(SystemExit, match="exists"):
        layout.check_destination(review, False)
    layout.check_destination(review, True)
    wb = xl.load_workbook(review)
    wb["ISSUES LOG"][address] = value
    wb.save(review)
    with pytest.raises(SystemExit, match="Review entries"):
        layout.check_destination(review, True)


def test_review_ids_independent_of_counts_and_position():
    items = spreadsheet.Sheet(
        "med_rules_continuous",
        "",
        ["rule", "step", "pattern_or_name", "result", "count"],
    )
    items.add("C-033", "drug", "abc", "a", 123)
    old = layout.review_id(items, 0)
    items.add("C-022", "drug", "abc", "a", 999)
    assert layout.review_id(items, 1) == old
    items.add("C-033", "drug", "xyz", "a", 123)
    assert layout.review_id(items, 2) != old
