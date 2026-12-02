from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from kotan_audit.cli import app

runner = CliRunner()
SMALL = ["--days", "3", "--web-auctions-per-day", "150", "--ctv-pods-per-day", "40"]


def _sample(tmp_path: Path, *args: str) -> Path:
    out = tmp_path / "data"
    result = runner.invoke(app, ["generate-sample", "--output-dir", str(out), *SMALL, *args])
    assert result.exit_code == 0, result.output
    return out


def test_generate_sample_and_run(tmp_path: Path) -> None:
    data = _sample(tmp_path)
    out = tmp_path / "out"
    result = runner.invoke(app, [
        "run",
        "--auctions", str(data / "auctions.parquet"),
        "--bids", str(data / "bids.parquet"),
        "--impressions", str(data / "impressions.parquet"),
        "--bid-requests", str(data / "bid_requests.parquet"),
        "--ssp-fees", str(data / "ssp_fees.csv"),
        "--reported-revenue", str(data / "reported_revenue.csv"),
        "--output-dir", str(out), "--formats", "json,md,html",
        "--company-name", "Example Media", "--report-date", "2026-10-01",
        "--no-pilot-proposal",
    ])  # fmt: skip
    assert result.exit_code == 0, result.output
    assert "Left on the table:" in result.output
    assert "Reports written:" in result.output
    report = json.loads((out / "report.json").read_text())
    assert report["metadata"]["company_name"] == "Example Media"
    assert report["metadata"]["report_date"] == "2026-10-01"
    assert report["pilot"] is None
    assert (out / "report.md").exists()
    assert (out / "report.html").exists()


def test_run_with_native_prebid_gam_infers_adapter(tmp_path: Path) -> None:
    data = _sample(tmp_path, "--type", "open-web", "--layout", "native", "--format", "csv")
    out = tmp_path / "out"
    result = runner.invoke(app, [
        "run", "--prebid", str(data / "prebid_events.csv"),
        "--gam", str(data / "gam_network_impressions.csv"),
        "--ssp-fees", str(data / "ssp_fees.csv"), "--output-dir", str(out), "--formats", "json",
    ])  # fmt: skip
    assert result.exit_code == 0, result.output
    assert json.loads((out / "report.json").read_text())["metadata"]["adapter"] == "prebid-gam"


def test_validate_passes_and_fails(tmp_path: Path) -> None:
    data = _sample(tmp_path, "--type", "ctv", "--layout", "native")
    ok = runner.invoke(app, ["validate", "--ctv-log", str(data / "ctv_auction_log.parquet")])
    assert ok.exit_code == 0, ok.output
    assert "Result: PASSED" in ok.output
    as_json = runner.invoke(
        app, ["validate", "--ctv-log", str(data / "ctv_auction_log.parquet"), "--json"]
    )
    assert json.loads(as_json.output)["adapter"] == "ctv"

    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "a.csv").write_text(
        "auction_id,timestamp_utc,inventory_type,property_id,placement_id,device_type,"
        "geo_country,floor_price_cpm\na1,2026-09-01,SATELLITE,p,pl,d,US,1\n"
    )
    (bad / "b.csv").write_text(
        "bid_id,auction_id,ssp_name,dsp_seat_id,bid_status,raw_bid_cpm\nb1,a1,s,seat,VALID_WIN,1\n"
    )
    (bad / "i.csv").write_text("auction_id,winning_ssp,net_clearing_cpm,is_rendered\na1,s,1,true\n")
    failed = runner.invoke(
        app,
        [
            "validate",
            "--auctions",
            str(bad / "a.csv"),
            "--bids",
            str(bad / "b.csv"),
            "--impressions",
            str(bad / "i.csv"),
        ],
    )
    assert failed.exit_code == 1
    assert "[ERROR]" in failed.output
    assert "SATELLITE" in failed.output


def test_demo(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        ["demo", "--type", "ctv", "--days", "2", "--output-dir", str(tmp_path), "--formats", "md"],
    )
    assert result.exit_code == 0, result.output
    md = (tmp_path / "report" / "report.md").read_text()
    assert "Section 6. CTV/FAST Ad Pod" in md
    assert (tmp_path / "data" / "manifest.json").exists()


def test_errors_exit_2(tmp_path: Path) -> None:
    missing = runner.invoke(
        app,
        [
            "run",
            "--auctions",
            str(tmp_path / "nope.csv"),
            "--bids",
            "x.csv",
            "--impressions",
            "y.csv",
        ],
    )
    assert missing.exit_code == 2
    assert "Error:" in missing.output
    assert "file not found" in missing.output
    bad_fx = runner.invoke(app, ["validate", "--ctv-log", "x.csv", "--fx-rate", "EUR"])
    assert bad_fx.exit_code == 2
    assert "EUR=1.08" in bad_fx.output
    bad_format = runner.invoke(app, ["run", "--ctv-log", "x.csv", "--formats", "docx"])
    assert bad_format.exit_code == 2
    assert "unknown report format" in bad_format.output
    bad_adapter = runner.invoke(app, ["validate", "--adapter", "nope", "--ctv-log", "x.csv"])
    assert bad_adapter.exit_code == 2


def test_help_lists_commands() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for cmd in ("run", "validate", "generate-sample", "demo", "plugins"):
        assert cmd in result.output
