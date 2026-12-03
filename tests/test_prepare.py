import gzip

import polars as pl

from clif_etl.prepare import prepare


def test_prepare_converts_gzip_csv_and_skips_up_to_date(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    with gzip.open(raw / "hospital.csv.gz", "wt") as f:
        f.write(
            "hospitalid,numbedscategory,teachingstatus,region\n1,<100,t,West\n2,,f,\n"
        )
    manifest = prepare(raw, tmp_path / "staged", tables=["hospital"], verify=False)
    df = pl.read_parquet(tmp_path / "staged" / "hospital.parquet")
    assert df.height == 2 and df.schema["hospitalid"] == pl.Int64
    assert df["region"].to_list() == ["West", None]
    assert (
        manifest["hospital"]["rows"] == 2
        and manifest["hospital"]["non_utf8_chunks"] == 0
    )
    assert not list((tmp_path / "staged").glob("*.tmp"))
    mtime = (tmp_path / "staged" / "hospital.parquet").stat().st_mtime
    prepare(raw, tmp_path / "staged", tables=["hospital"], verify=False)
    assert (tmp_path / "staged" / "hospital.parquet").stat().st_mtime == mtime
