import json

import pytest

from webapp import sector_service


def test_sector_reports_keep_same_date_types_separate(monkeypatch, tmp_path):
    monkeypatch.setitem(sector_service.DEFAULT_CONFIG, "results_dir", str(tmp_path))
    date = "2099-01-03"

    for sector_type in ("market", "industry", "concept"):
        sector_service.save_sector_report(
            {
                "mode": "sector",
                "type": sector_type,
                "type_label": sector_service.SECTOR_TYPES[sector_type],
                "date": date,
                "report": f"{sector_type} report",
                "sectors": [],
            }
        )

    paths = [sector_service.sector_report_path(sector_type, date) for sector_type in ("market", "industry", "concept")]
    assert len(set(paths)) == 3
    assert all(path.exists() for path in paths)

    reports = sector_service.list_sector_reports(limit=10)
    same_date = sorted((report["type"], report["date"]) for report in reports if report["date"] == date)
    assert same_date == [("concept", date), ("industry", date), ("market", date)]

    for sector_type in ("market", "industry", "concept"):
        report = sector_service.load_sector_report(date, sector_type)
        assert report["type"] == sector_type
        assert report["report"] == f"{sector_type} report"


def test_sector_reports_still_read_legacy_market_reports(monkeypatch, tmp_path):
    monkeypatch.setitem(sector_service.DEFAULT_CONFIG, "results_dir", str(tmp_path))
    date = "2099-01-04"
    root = tmp_path / "_sector"
    root.mkdir(parents=True)
    legacy_path = root / f"sector_report_{date}.json"
    legacy_path.write_text(
        json.dumps({"mode": "sector", "date": date, "report": "legacy market", "sectors": []}),
        encoding="utf-8",
    )

    reports = sector_service.list_sector_reports(limit=10)
    assert reports[0]["type"] == "market"
    assert reports[0]["type_label"] == "交易市场板块"
    assert reports[0]["date"] == date

    assert sector_service.load_sector_report(date, "market")["report"] == "legacy market"
    with pytest.raises(FileNotFoundError):
        sector_service.load_sector_report(date, "industry")
