"""연금나침반 자동 테스트 (26개) — 파서 · 대화 흐름 · 금융 계산

실행:  python -m pytest tests/ -q
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import engine  # noqa: E402
import finance as fin  # noqa: E402

EXAMPLE = dict(age=28, retire_age=60, salary=4200, balance=500, monthly=50, profile="중립형")


def run(*turns):
    s = engine.new_state()
    for t in turns:
        engine.handle(s, t)
    return s


def last(s):
    return s["messages"][-1]["content"]


DEMO = ["상담 시작하기", "지원", "스물여덟", "60세", "4천2백만원", "500만원", "월 50만원", "(2)", "(2)", "(3)"]


# ── 1. 금액 파서 ─────────────────────────────────────────────
def test_money_eok_cheon():
    assert engine.parse_money("1억 2천만원") == 12000
    assert engine.parse_money("1억 2천") == 12000


def test_money_cheonman():
    assert engine.parse_money("3천만") == 3000
    assert engine.parse_money("4천2백만원") == 4200


def test_money_won_and_commas():
    assert engine.parse_money("42000000원") == 4200
    assert engine.parse_money("4,200만원") == 4200


def test_money_first_expression_only():
    assert engine.parse_money("월 50만원씩 30년") == 50


def test_money_none_and_unitless():
    assert engine.parse_money("없음") == 0
    assert engine.parse_money("500") == 500
    assert engine.parse_money("오십만원") == 50


def test_money_unparseable():
    assert engine.parse_money("잘 모르겠는데요") is None


# ── 2. 나이 파서 ─────────────────────────────────────────────
def test_age_digits():
    assert engine.parse_age("28") == 28
    assert engine.parse_age("28살") == 28
    assert engine.parse_age("60세") == 60


def test_age_native_korean():
    assert engine.parse_age("스물여덟") == 28
    assert engine.parse_age("마흔다섯살") == 45


def test_age_sino_korean():
    assert engine.parse_age("이십팔") == 28
    assert engine.parse_age("육십") == 60


# ── 3. 대화 흐름 ─────────────────────────────────────────────
def test_intro_to_collect():
    s = run("상담 시작하기")
    assert s["stage"] == "COLLECT" and engine.current_slot(s) == "name"


def test_full_demo_reaches_done():
    s = run(*DEMO)
    assert s["stage"] == "DONE"
    assert s["profile"]["profile"] == "중립형" and s["profile"]["score"] == 7
    assert s["messages"][-1]["kind"] == "report"
    assert "TDF2060" in last(s) and "4억 7,971만원" in last(s)


def test_faq_during_collect_keeps_context():
    s = run(*DEMO[:5], "IRP가 뭐야?")
    assert engine.current_slot(s) == "balance"
    assert "IRP" in last(s) and "이어서 질문드릴게요" in last(s)


def test_previous_command():
    s = run("상담 시작하기", "지원", "28", "이전")
    assert engine.current_slot(s) == "age" and "age" not in s["profile"]


def test_dont_know_gives_help_and_reasks():
    s = run("상담 시작하기", "지원", "28", "60", "4200만원", "500만원", "모르겠어요")
    assert engine.current_slot(s) == "monthly" and "월 75만원" in last(s)


def test_age_range_validation():
    s = run("상담 시작하기", "지원", "15")
    assert engine.current_slot(s) == "age" and "18~69" in last(s)


def test_retire_must_exceed_age():
    s = run("상담 시작하기", "지원", "40", "35")
    assert engine.current_slot(s) == "retire_age"


def test_monthly_over_limit_adjusted():
    s = run("상담 시작하기", "건너뛰기", "30", "60", "5000만원", "0", "월 200만원")
    assert s["profile"]["monthly"] == 150


def test_whatif_and_apply():
    s = run(*DEMO, "65세에 은퇴하면?")
    assert s["messages"][-1]["kind"] == "whatif" and s["pending_whatif"]["value"] == 65
    engine.handle(s, "적용")
    assert s["profile"]["retire_age"] == 65 and s["messages"][-1]["kind"] == "report"


def test_edit_age_conflict_reasks_retire():
    s = run(*DEMO, "나이 수정", "62")
    assert engine.current_slot(s) == "retire_age"
    engine.handle(s, "65")
    assert s["stage"] == "DONE" and s["profile"]["age"] == 62


def test_risk_profile_rediagnosis():
    s = run(*DEMO, "투자성향 다시", "1", "1", "1")
    assert s["profile"]["profile"] == "안정형"


def test_reset_command():
    s = run(*DEMO, "처음부터")
    assert s["stage"] == "INTRO" and s["profile"] == {}


# ── 4. 금융 계산 ─────────────────────────────────────────────
def test_risk_profile_and_vintage():
    assert [fin.risk_profile(x) for x in (3, 4, 5, 7, 8, 9)] == ["안정형"] * 2 + ["중립형"] * 2 + ["적극형"] * 2
    assert [fin.tdf_vintage(2058, k) for k in ("안정형", "중립형", "적극형")] == [2055, 2060, 2065]


def test_glide_path_qualified_tdf():
    assert fin.equity_weight("중립형", 32) == 75 and fin.equity_weight("중립형", 0) == 35
    for k in fin.PROFILES:
        assert fin.equity_weight(k, 40) <= 80 and fin.equity_weight(k, 0) <= 40
        assert fin.equity_weight(k, -10) == fin.PROFILES[k]["retire"] - 5


def test_three_scenarios_match_manual():
    got = [round(fin.final_balance(28, 60, 500, 50, "중립형", k)) for k in ("보수적", "기준", "낙관적")]
    assert got == [35270, 47971, 62719]


def test_tax_credit():
    tc = fin.tax_credit(4200, 50)
    assert round(tc["credit"], 1) == 99.0 and round(tc["max_credit"], 1) == 148.5
    assert fin.tax_credit(6000, 75)["credit"] == 900 * 0.132
    assert fin.tax_credit(0, 50)["credit"] == 0


def test_payout_tax_and_adequacy():
    pay = fin.payout_plan(**{k: EXAMPLE[k] for k in ("age", "retire_age", "balance", "monthly", "profile", "salary")})
    assert round(pay["nominal"]) == 266 and round(pay["pv"]) == 141
    assert round(pay["taxable_annual"]) == 3193 and pay["over_limit"]
    assert round(pay["after_tax"]) == 222 and round(pay["safe_monthly"]) == 125
    ad = fin.adequacy(28, 60, 500, 50, "중립형")
    assert round(ad["ratio_adequate"] * 100) == 71 and round(ad["need_adequate"]) == 71
