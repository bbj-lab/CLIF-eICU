"""Excel review controls for the project's mapping spreadsheet generator."""

import datetime
import hashlib
import json
import textwrap
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter as letter
from openpyxl.utils import quote_sheetname
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.hyperlink import Hyperlink

INPUTS = ("status", "proposed change", "note", "reviewer")
CHECK = "entry check"
ISSUES = "ISSUES LOG"
# Identify source items independently of sort order, row counts and reviewer input.
# Most tabs have a unique first column. For compound keys, use the source labels
# and any rule discriminator needed for a source feeding several categories.
KEYS = {
    "vitals": "table category label name",
    "labs": "labname lab_category conversion_multiplier",
    "respiratory_support": "table label units variable",
    "device_category": "device_name",
    "mode_category": "label mode_name",
    "tracheostomy": "table label value",
    "med_rules_continuous": "step pattern_or_name result",
    "med_rules_intermittent": "step pattern_or_name result",
    "med_hicl": "drughiclseqno med_category",
    "med_order_rules": "field source_value",
    "med_dose_unit": "table eicu_unit",
    "patient_assessments": "table label name scale",
    "assessment_values": "assessment_category item charted_value",
    "position": "table label value",
    "ecmo_mcs": "table source_value",
    "hospital_diagnosis": "clif_column eicu_column eicu_value",
    "fixed_values": "clif_table clif_column value",
}
# Put the eICU identifier in the frozen area of very wide tables.
LEADING = {
    "vitals": ["label", "name"],
    "labs": ["labname", "lab_category"],
    "respiratory_support": ["label", "variable"],
    "device_category": ["device_name"],
    "mode_category": ["mode_name"],
    "patient_assessments": ["label", "assessment_category", "scale"],
    "tracheostomy": ["value"],
    "position": ["value"],
    "ecmo_mcs": ["source_value"],
    "med_dose_unit": ["eicu_unit", "table"],
    "med_order_rules": ["source_value", "field"],
    "assessment_values": ["assessment_category", "charted_value"],
}
# The source tab linked from each open question. The top-level CLIF name
# can differ from the name of the sheet that shows the actual evidence.
LINKS = {
    "pain-default": "patient_assessments",
    "pain-extremes": "assessment_values",
    "exam-gcs": "assessment_values",
    "elective": "admission",
    "synthetic-dates": "discharge",
    "demographics": "race_ethnicity",
    "device": "device_category",
    "mode": "mode_category",
    "airway": "tracheostomy",
    "unknown-organism": "organism_category",
    "mixed-flora": "organism_category",
    "antigen": "organism_category",
    "intermediate": "susceptibility",
    "resistance": "susceptibility",
    "stock": "med_order_rules",
    "patch": "med_dose_unit",
    "doxycycline": "med_hicl",
    "prednisolone": "med_hicl",
    "orders": "fixed_values",
    "fentanyl-infusion": "med_infusion_rates",
    "nss carrier for prima": "med_rules_continuous",
    "nss w/ mg": "med_rules_continuous",
}
HEADER = PatternFill("solid", fgColor="D9E1F2")
ENTRY = PatternFill("solid", fgColor="FFF2CC")
PALE = PatternFill("solid", fgColor="F1F6FB")
WARN = PatternFill("solid", fgColor="FCE0DD")
TEXT = Font(name="Arial", size=10, color="182B40")
BOLD = Font(name="Arial", size=10, bold=True, color="152F4B")
LINK = Font(name="Arial", size=10, color="125C96", underline="single")
CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
WRAP = Alignment(vertical="center", wrap_text=True)


def review_id(sheet, index):
    row = dict(zip(sheet.columns, sheet.rows[index]))
    fields = KEYS.get(sheet.title, sheet.columns[0]).split()
    key = sheet.keys[index] or [row[k] for k in fields]
    if row.get("decision") == "NOT AVAILABLE":
        key = ["unavailable", sheet.rows[index][0]]
    if row.get("pattern_or_name") == "(rule)":
        key.append(row["reading"])
    data = json.dumps([sheet.title, key], ensure_ascii=False).encode()
    return hashlib.sha256(data).hexdigest()[:12].upper()


def check_destination(path: Path, replace: bool) -> None:
    """Never replace a returned review, even with --replace-unreviewed."""
    if path.suffix.lower() != ".xlsx":
        raise SystemExit("Use --output with an .xlsx filename.")
    if not path.exists():
        return
    if not replace:
        raise SystemExit(
            f"{path} exists. Use a different --output or --replace-unreviewed."
        )
    old = load_workbook(path, read_only=True)
    try:
        if not {"README", ISSUES, "lists"}.issubset(old.sheetnames):
            raise SystemExit(
                f"{path} is not a mapping review. Choose another --output."
            )
        for ws in old:
            if ws.title in ("README", "lists"):
                continue
            rows = ws.values
            headers = next(rows)
            if "status" not in headers:
                if ws.title in (
                    "med_hicl_coverage",
                    "med_infusion_rates",
                ) or ws.title.startswith("med_names_"):
                    continue
                raise SystemExit(
                    f"Unrecognized review layout in {ws.title}. Choose another --output."
                )
            if not {"note", "reviewer"}.issubset(headers):
                raise SystemExit(
                    f"Missing review columns in {ws.title}. Choose another --output."
                )
            cols = [headers.index(h) for h in INPUTS[1:] if h in headers]
            for i, values in enumerate(rows, 2):
                if values[headers.index("status")] not in ("pending", None) or any(
                    values[k] is not None for k in cols
                ):
                    raise SystemExit(
                        f"Review entries in {ws.title} row {i}. Choose a different --output to preserve them."
                    )
    finally:
        old.close()


def _link(cell, title, address="A1"):
    cell.hyperlink = Hyperlink(
        ref=cell.coordinate,
        location=f"{quote_sheetname(title)}!{address}",
        display=cell.value,
    )
    cell.font = LINK


def _value(v):
    if isinstance(v, (list, tuple)):
        v = ", ".join(map(str, v))
    if isinstance(v, str):
        return ILLEGAL_CHARACTERS_RE.sub("", v)[:32_000]
    return v


def _line_count(value, width):
    if not isinstance(value, str):
        return 1
    chars = max(5, int((width - 1) * 0.90))
    return sum(max(1, len(textwrap.wrap(line, chars))) for line in value.splitlines())


def _highlight(ws, ref, formula):
    ws.conditional_formatting.add(
        ref,
        FormulaRule(formula=[formula], fill=WARN, font=Font(bold=True, color="962B1C")),
    )


def _validate(ws, ref, formula, *, status=False, baseline=False):
    dv = DataValidation(
        type="custom" if baseline else "list",
        formula1=formula,
        allow_blank=not (status or baseline),
        showErrorMessage=status or baseline,
        errorStyle="stop",
        errorTitle="Check your entry",
        error="Select a status from the list."
        if status
        else "Record feedback in the review fields. Keep the current evidence unchanged.",
    )
    dv.add(ref)
    ws.add_data_validation(dv)


def _response_formula(pos, r):
    st, proposal, note, who = [f"{pos[h]}{r}" for h in INPUTS]
    # A blank or an invalid pasted status must never vanish from the progress counts.
    return (
        f'=IF({st}="pending",IF(COUNTA({proposal}:{who})=0,"Pending","Set status"),'
        f'IF(AND({st}<>"validated",{st}<>"change requested",{st}<>"needs discussion"),"Check status",'
        f'IF(TRIM({who})="","Add initials",'
        f'IF({st}="validated",IF(TRIM({proposal})="","OK","Check proposal"),'
        f'IF(TRIM({note})="","Add note",IF(AND({st}="change requested",TRIM({proposal})=""),"Add proposal","OK"))))))'
    )


def _widths(sheet, headers, data):
    fixed = {
        "AI note": 48,
        "status": 22,
        "proposed change": 32,
        "reviewer": 14,
        "note": 36,
        "entry check": 20,
        "review ID": 18,
        "priority": 17,
        "issue": 43,
        "current": 55,
        "value_instances": 38,
        "most_frequent_names": 44,
        "names_with_this_code": 48,
        "reading": 36,
        "code_status_name": 44,
        "drugname": 42,
    }
    if sheet.title == ISSUES:
        fixed.update({"decision": 17, "table": 28, "AI note": 33})
    for j, h in enumerate(headers):
        if h in fixed:
            yield fixed[h]
            continue
        wide = sorted(len(str(r[j])) for r in data if r[j] is not None)
        typical = wide[int(0.9 * len(wide))] if wide else 0
        cap = 30 if j < len(LEADING.get(sheet.title, [])) else 42
        yield min(max(13, len(h) + 4, typical + 3), cap)


def _tab(ws, sheet, statuses, vocab, lists, destinations):
    columns = [*sheet.columns, "AI note"]
    leading = LEADING.get(sheet.title, [])
    headers = [*leading, *(h for h in columns if h not in leading)]
    if not sheet.review and not any(row[-1] for row in sheet.rows):
        headers.remove("AI note")
    if sheet.review:
        start = 4 if sheet.title == ISSUES else len(headers)
        headers[start:start] = [*INPUTS, CHECK]
        headers.append("review ID")
    pos = {h: letter(i) for i, h in enumerate(headers, 1)}
    if len(pos) != len(headers):
        raise ValueError(f"Duplicate headers in {sheet.title}")
    data, ids = [], set()
    for i, row in enumerate(sheet.rows):
        record = dict(zip(columns, row, strict=True))
        if sheet.review:
            key = review_id(sheet, i)
            if key in ids:
                raise ValueError(f"Duplicate review ID in {sheet.title} at row {i + 2}")
            ids.add(key)
            record.update(
                {
                    "status": "pending",
                    "review ID": key,
                    CHECK: _response_formula(pos, i + 2),
                }
            )
        data.append([_value(record.get(h)) for h in headers])
    widths = list(_widths(sheet, headers, data))
    ws.append(headers)
    for col, h in enumerate(headers, 1):
        ws.column_dimensions[letter(col)].width = widths[col - 1]
        cell = ws.cell(1, col)
        cell.font, cell.alignment = BOLD, CENTER
        cell.fill = ENTRY if h in INPUTS else HEADER
    ws.row_dimensions[1].height = 35
    for r, values in enumerate(data, 2):
        ws.append(values)
        lines = 1
        for j, (h, width) in enumerate(zip(headers, widths, strict=True), 1):
            cell = ws.cell(r, j)
            if cell.value is not None and h != CHECK:
                if isinstance(cell.value, str):
                    # Even text beginning with an equals sign is source evidence.
                    cell.data_type = "s"
                    lines = max(lines, _line_count(cell.value, width))
                if (
                    isinstance(cell.value, int)
                    and not isinstance(cell.value, bool)
                    and h != "drughiclseqno"
                ):
                    cell.number_format = "#,##0"
            cell.font = TEXT
            cell.alignment = (
                CENTER if h in ("status", "priority", "reviewer", CHECK) else WRAP
            )
            if h in INPUTS:
                cell.fill = ENTRY
                if h != "status":
                    cell.number_format = "@"
            elif h == "priority":
                cell.fill = HEADER if cell.value == "First" else PALE
                cell.font = BOLD
            elif r % 2 == 0:
                cell.fill = PALE
            if h in ("decision", "table") and sheet.title == ISSUES:
                dest = LINKS.get(sheet.keys[r - 2], values[headers.index("table")])
                if dest in destinations:
                    _link(cell, dest)
        ws.row_dimensions[r].height = min(
            405, max(32 if sheet.review else 17, lines * 15 + 4)
        )
    n = len(data) + 1
    ws.freeze_panes = (
        f"{letter(1 + max(1, len(leading), 3 if sheet.title == ISSUES else 1))}2"
    )
    ws.auto_filter.ref = f"A1:{letter(len(headers))}{n}"
    ws.sheet_view.showGridLines = False
    ws.sheet_view.zoomScale = 90
    if not sheet.review or n < 2:
        return pos
    status = pos["status"]
    _validate(ws, f"{status}2:{status}{n}", '"' + ",".join(statuses) + '"', status=True)
    # Preserve filtering and sorting. Prevent typing over the source by mistake.
    end = letter(headers.index("status"))
    _validate(ws, f"A2:{end}{n}", "FALSE", baseline=True)
    _validate(ws, f"{pos[CHECK]}2:{pos['review ID']}{n}", "FALSE", baseline=True)
    if sheet.vocab:
        # Suggest allowed categories without restricting free-text rule changes.
        options = list(
            dict.fromkeys(str(v) for key in sheet.vocab.values() for v in vocab[key])
        )
        if options:
            target = lists.setdefault(tuple(options), len(lists) + 1)
            col = letter(target)
            change = pos["proposed change"]
            _validate(
                ws,
                f"{change}2:{change}{n}",
                f"lists!${col}$2:${col}${len(options) + 1}",
            )
    check = pos[CHECK]
    _highlight(ws, f"{check}2:{check}{n}", f'AND({check}2<>"OK",{check}2<>"Pending")')
    return pos


def _progress(ws, sheet, pos, row, statuses, priority=None):
    """The four counts are raw statuses. Incomplete entries also need attention."""
    end = len(sheet.rows) + 1
    if end == 1:
        return

    def cells(h):
        col = pos[h]
        return f"{quote_sheetname(sheet.title)}!${col}$2:${col}${end}"

    def count(h, value):
        if priority:
            return f'COUNTIFS({cells("priority")},$A{row},{cells(h)},"{value}")'
        return f'COUNTIF({cells(h)},"{value}")'

    total = (
        f"COUNTIF({cells('priority')},$A{row})"
        if priority
        else f"ROWS({cells(sheet.columns[0])})"
    )
    formulas = [total]
    if sheet.review:
        formulas.extend(count("status", status) for status in statuses)
        formulas.append(f"C{row}-{count(CHECK, 'OK')}-{count(CHECK, 'Pending')}")
    for i, formula in enumerate(formulas, 3):
        c = ws.cell(row, i, "=" + formula)
        c.number_format = "#,##0"
        c.font = TEXT
        c.alignment = CENTER
    if sheet.review:
        _highlight(ws, f"H{row}", f"H{row}>0")


def _guide(ws, tabs, positions, statuses, decisions, version):
    for col, w in zip("ABCDEFGH", [31, 54, 10, 11, 12, 15, 15, 14]):
        ws.column_dimensions[col].width = w
    ws.sheet_view.showGridLines = False
    ws.sheet_view.zoomScale = 90
    ws.freeze_panes = "B2"
    ws.sheet_properties.tabColor = "1C527D"
    ws.merge_cells("A1:H1")
    title = ws.cell(1, 1, "Clinical mapping review for eICU-CRD v2.0 to CLIF 2.1")
    title.font = Font(name="Arial", size=14, bold=True, color="FFFFFF")
    title.fill = PatternFill("solid", fgColor="1E4567")
    title.alignment = WRAP
    ws.row_dimensions[1].height = 32

    def line(label, content):
        r = ws.max_row + 1
        ws.merge_cells(start_row=r, end_row=r, start_column=2, end_column=8)
        a, b = ws.cell(r, 1, label), ws.cell(r, 2, content)
        a.font, b.font = BOLD, TEXT
        a.alignment = b.alignment = WRAP
        ws.row_dimensions[r].height = max(
            23, 15 * max(_line_count(label, 30), _line_count(content, 118)) + 6
        )
        return a

    def band(label, detail):
        ws.append([label, detail, "Rows", *statuses, "Incomplete"])
        r = ws.max_row
        for c in ws[r]:
            c.font, c.fill, c.alignment = BOLD, HEADER, CENTER
        ws.row_dimensions[r].height = 34

    _link(
        line(
            "Start with ISSUES LOG",
            "Begin with First, then Next. Click a decision code for evidence. Record each answer once in the issue log. Leave Project team questions for the data team.",
        ),
        ISSUES,
    )
    line(
        "1    Record your decision",
        "Choose validated to keep the current rule, change requested to revise it, or needs discussion if unsure. Add your initials in reviewer.",
    )
    line(
        "2    Explain a change",
        "Enter the proposed value or rule in proposed change and the reason in note. For needs discussion, use note to describe the uncertainty. Keep source columns intact.",
    )
    line(
        "3    Check your entries",
        "Use the filter arrows to show pending questions. Entry check flags missing or inconsistent responses. Incomplete overlaps the status counts. Return this same file with your entries.",
    )
    line(
        "Access",
        "Share only with credentialed eICU-CRD users. The file contains source values and counts. Keep patient and staff identifiers out of notes.",
    )
    line(
        "Version",
        f"{version}. Generated {datetime.date.today().isoformat()}. Counts in the issue log refer to the full eICU-CRD v2.0 review.",
    )
    band(
        "Review order",
        "Open the linked questions",
    )
    issues = tabs[0]
    for priority, detail in [
        ("First", "Start here for decisions with substantial clinical impact."),
        ("Next", "Follow up on specific measurements, devices and drugs."),
        ("Project team", "Resolve data limitations and export policy separately."),
    ]:
        rows = [i for i, v in enumerate(issues.rows, 2) if v[0] == priority]
        if not rows:
            continue
        ws.append([priority, detail])
        r = ws.max_row
        ws.cell(r, 2).font = TEXT
        ws.cell(r, 2).alignment = WRAP
        ws.row_dimensions[r].height = 36
        _link(ws.cell(r, 1), ISSUES, f"A{rows[0]}")
        _progress(ws, issues, positions[ISSUES], r, statuses, priority)

    line(
        "Mapping details",
        "Use the tabs below to check exceptions or review assigned mappings. A pending mapping is available for review. You do not need to repeat an answer already in ISSUES LOG.",
    )
    line(
        "Reference tabs",
        "Use these for lookup only. Flag an incorrect name or rate on the matching rule or category tab. Include the exact name or unit in your note.",
    )
    band("Open tab", "What it shows")
    for sheet in tabs:
        ws.append(
            [sheet.title, ("Reference. " if not sheet.review else "") + sheet.about]
        )
        r = ws.max_row
        a, b = ws.cell(r, 1), ws.cell(r, 2)
        _link(a, sheet.title)
        a.alignment = b.alignment = WRAP
        b.font = TEXT
        _progress(ws, sheet, positions[sheet.title], r, statuses)
        if r % 2 == 0:
            for c in ws[r]:
                c.fill = PALE
        ws.row_dimensions[r].height = 6 + 15 * max(
            2, _line_count(b.value, 53), _line_count(a.value, 30)
        )

    def section(name):
        r = ws.max_row + 1
        ws.merge_cells(start_row=r, end_row=r, start_column=1, end_column=8)
        cell = ws.cell(r, 1, name)
        cell.fill, cell.font, cell.alignment = HEADER, BOLD, WRAP
        ws.row_dimensions[r].height = 25

    section("Reading the evidence")
    line(
        "AI note",
        "Explanations and flags drawn from the mapping files and the review. Codes such as PA-4 refer to decisions in DECISIONS.md. A proposed change requires a separate update to the mapping code.",
    )
    line(
        "Review ID",
        "This identifies the same source rule after sorting. Include it when referring to another row. Use this file’s version when reporting decisions. Rule numbers such as C-021 can change on regeneration.",
    )
    line(
        "Source and eligible counts",
        "Counts refer to source rows unless otherwise labeled. Lab source_count appears once per lab name. Unit_match_count applies the unit rule. Eligible_count also applies the same-minute exclusion, before revisions and deduplication.",
    )
    line(
        "Respiratory evidence",
        "Source counts cover the full label. Eligible counts reflect site or unit selection before final source precedence. A charted value may still fail parsing or range checks.",
    )
    line(
        "Value distributions",
        "P1 and P99 are the 1st and 99th percentiles. Text summaries show frequent entries with counts. Mapped labs show converted numbers. Reported units and counts appear in uom_instances.",
    )
    line(
        "Missing information",
        "(missing) denotes an empty source value. NO MAPPING describes an excluded item. NOT AVAILABLE marks a CLIF target without a source. Some source values are pooled or withheld.",
    )
    section("Medication rules")
    line(
        "Name matching",
        "Read the plain-language reading and common examples on med_rules_continuous and med_rules_intermittent. Names are compared in lowercase after extra spaces are removed. Text after a standalone “per” is withheld in free-text examples.",
    )
    line(
        "Infusions",
        "The final parenthesized unit is processed separately. Exact exceptions precede exclusions, then drug patterns and base fluids. Several component rules can contribute to one fluid name. Rule counts can overlap.",
    )
    line(
        "Infusion rates",
        "The dose and unit are kept as recorded when allowed for the drug. A volume rate in mL/hr cannot establish the active drug dose without a concentration. The med_infusion_rates tab summarizes positive doses by unit.",
    )
    line(
        "Intermittent medication",
        "These are noncancelled orders and dispensing records. An order start cannot establish administration. Name rules identify drugs after exclusions. For unnamed orders the pipeline uses selected HICL codes.",
    )
    line(
        "Order counts",
        "The route and unit tabs count 1,703,162 identified order–category pairs from 1,665,442 distinct orders before exclusions. A combination can contribute several pairs. Passing one test does not guarantee inclusion.",
    )
    line(
        "Doses",
        "The pipeline normalizes unit spellings. For known combination strengths, it converts tablet counts to component mg. For dose ranges it can withhold both dose and unit. Some orders survive without a usable dose or route.",
    )
    line(
        "Infusion orders",
        "The intermittent rules exclude continuous orders. Continuous infusion records come independently from infusionDrug. The med_order_rules tab gives the relevant exclusions, limits and dispensing markers.",
    )
    section("Mapping decisions")
    for name, text in decisions.items():
        line(name, text)


def write_workbook(path, issues, sheets, vocab, version, decisions):
    wb = Workbook()
    wb.active.title = "README"
    tabs = [issues, *sheets]
    lists, positions = {}, {}
    destinations = {sheet.title for sheet in tabs}
    for sheet in tabs:
        ws = wb.create_sheet(sheet.title)
        if sheet.title == ISSUES:
            ws.sheet_properties.tabColor = "267C79"
        positions[sheet.title] = _tab(
            ws, sheet, vocab["status"], vocab, lists, destinations
        )
    ls = wb.create_sheet("lists")
    for options, col in lists.items():
        ls.cell(1, col, f"Proposal options {col}")
        for r, v in enumerate(options, 2):
            ls.cell(r, col, v).data_type = "s"
    ls.sheet_state = "hidden"
    _guide(wb.active, tabs, positions, vocab["status"], decisions, version)
    wb.calculation.fullCalcOnLoad = True
    wb.calculation.calcMode = "autoNoTable"
    wb.calculation.iterate = True
    wb.calculation.iterateCount = 100
    wb.calculation.iterateDelta = 0.001
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
