from clif_etl.config import load_config
from scripts import mapping_spreadsheet as spreadsheet
from tests.test_patient_assessments import write_sources


def test_assessment_review_counts_and_eligible_values(project):
    write_sources(project)
    items, values = spreadsheet.patient_assessments(
        spreadsheet.Context(load_config(project))
    )
    unmapped = {
        row[6]: row[7] for row in items.rows if row[2] == spreadsheet.NO_MAPPING
    }
    assert unmapped["MAAS"] == 1
    assert unmapped["Faces"] == 1
    braden = next(
        row
        for row in values.rows
        if "Braden Score Total" in row[1] and row[2] == "(any number)"
    )
    assert braden[3] == 1
    assert "Min: 15" in braden[-1]
    gcs = next(
        row
        for row in items.rows
        if row[3] == "physicalExam" and row[4].endswith("GCS/Score")
    )
    assert gcs[2] == "SPECIAL"
