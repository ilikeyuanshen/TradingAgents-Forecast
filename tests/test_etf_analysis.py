from webapp import sector_service


def test_etf_keyword_variants_expand_cpo_theme():
    variants = sector_service._keyword_variants("共封装光学(CPO)")

    assert "CPO" in variants
    assert "CPO概念" in variants
    assert "通信" in variants


def test_placeholder_etf_report_is_replaced_with_data_driven_report(monkeypatch):
    monkeypatch.setattr(
        sector_service,
        "find_related_etfs",
        lambda keyword, trade_date=None: [
            {
                "code": "515880",
                "name": "通信ETF国泰",
                "match_method": "持仓与概念成分股重合",
                "overlap_count": 2,
                "overlap_ratio": 18.5,
                "amount": 1000000,
                "change_pct": 1.2,
                "matched_constituents": [{"code": "300502", "name": "新易盛"}],
            }
        ],
    )
    monkeypatch.setattr(
        sector_service,
        "_fund_holdings",
        lambda code, year: [
            {"code": "300502", "name": "新易盛", "ratio": 10.5, "leader_score": 7.35},
            {"code": "300308", "name": "中际旭创", "ratio": 9.6, "leader_score": 6.72},
        ],
    )
    monkeypatch.setattr(
        sector_service,
        "_board_constituents",
        lambda keyword, limit=40: [{"code": "300502", "name": "新易盛"}],
    )

    result = sector_service.build_etf_analysis(
        "共封装光学(CPO)",
        "2026-06-22",
        report="由于您提供的 ETF 与持仓数据是一个空的 JSON 数组，我只能假设 ETF1 和公司A。",
        persist=False,
    )

    assert result["etfs"]
    assert "通信ETF国泰" in result["report"]
    assert "ETF1" not in result["report"]
    assert "公司A" not in result["report"]
