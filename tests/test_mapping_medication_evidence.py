from scripts import mapping_spreadsheet as spreadsheet
from tests.test_medication_admin_intermittent import APAP_OXY, MDZ, med, write_meds


def test_intermittent_evidence_uses_order_category_pairs(project):
    write_meds(
        project,
        [
            med(1, 100, 10, APAP_OXY, dosage="2 tab"),
            med(2, 100, 20, MDZ, dosage="1-2 mg"),
            med(3, 100, 30, hicl=22724, dosage="50 mcg"),
        ],
    )
    ctx = spreadsheet.Context(spreadsheet.load_config(project))
    inter = spreadsheet.MedicationAdminIntermittentTransformer(ctx.config)
    cont = spreadsheet.MedicationAdminContinuousTransformer(ctx.config)
    routes, units = spreadsheet._routes_and_units(ctx, cont, inter, [])
    assert sum(row[1] for row in routes.rows) == 4
    intermittent = {
        row[1]: row for row in units.rows if row[0] == "medication_admin_intermittent"
    }
    assert intermittent["tab"][5:7] == [2, 0]
    assert intermittent["mg"][5:7] == [0, 1]
    categories = spreadsheet._intermittent_categories(ctx, inter, [])
    fentanyl = next(row for row in categories.rows if row[0] == "fentanyl")
    assert fentanyl[7:9] == [1, 0]


def test_blank_infusion_name_has_visible_key():
    name = spreadsheet.meds.Name(
        "", 1, spreadsheet.meds.NOT_MAPPED, spreadsheet.meds.UNMATCHED, ()
    )
    sheet = spreadsheet._names_sheet("names", "", [name])
    assert sheet.rows[0][0] == spreadsheet.MISSING
