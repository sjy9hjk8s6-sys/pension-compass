"""finance.py — 계산 계층 (Streamlit 의존성 없음)

투자성향 판정, TDF 빈티지, 글라이드패스, 적립금 시뮬레이션,
세액공제, 연금 수령액·연금소득세, 노후생활비 충족도를 계산한다.
금액 단위는 모두 '만원'이다.
"""
from __future__ import annotations

from dataclasses import dataclass

CURRENT_YEAR = 2026

# ── 투자성향 ────────────────────────────────────────────────
# 성향: (은퇴 25년+ 주식비중, 은퇴시점 주식비중, 빈티지 보정)
PROFILES = {
    "안정형": {"init": 60, "retire": 25, "adj": -5, "desc": "원금 손실을 피하고 꾸준함을 중시"},
    "중립형": {"init": 75, "retire": 35, "adj": 0, "desc": "위험과 수익의 균형을 추구"},
    "적극형": {"init": 80, "retire": 40, "adj": 5, "desc": "변동성을 감수하고 장기 수익을 추구"},
}

GLIDE_YEARS = 25          # 이 기간보다 많이 남으면 초기 비중 유지
POST_RETIRE_CUT = 5       # 은퇴 후 추가 감축(%p)
POST_RETIRE_YEARS = 10    # 추가 감축 기간

# ── 시나리오 (주식 수익률, 채권 수익률) ──────────────────────
SCENARIOS = {
    "보수적": (0.040, 0.025),
    "기준": (0.065, 0.030),
    "낙관적": (0.085, 0.035),
}

# ── 세제 (2026년 기준) ───────────────────────────────────────
ANNUAL_LIMIT = 1800          # 연금계좌 연 납입한도
MONTHLY_LIMIT = 150          # = 1,800 / 12
PENSION_SAVING_CAP = 600     # 연금저축 세액공제 한도
TOTAL_CREDIT_CAP = 900       # 연금저축+IRP 합산 세액공제 한도
SALARY_THRESHOLD = 5500      # 공제율 구간 기준 총급여
SEPARATE_TAX_LIMIT = 1500    # 사적연금 저율 분리과세 기준(연)

# ── 노후생활비 기준 (개인, 월) ──────────────────────────────
# 출처: 국민연금연구원 「2024년 국민노후보장패널조사 제10차 부가조사」
LIVING_MIN = 139.2
LIVING_ADEQUATE = 197.6

DEFAULT_ASSUMPTIONS = {"inflation": 2.0, "payout_years": 20, "payout_return": 3.0}


# ════════════════════════════════════════════════════════════
# 투자성향 · 빈티지 · 글라이드패스
# ════════════════════════════════════════════════════════════
def risk_profile(score: int) -> str:
    """3문항 합계(3~9점) → 성향."""
    if score <= 4:
        return "안정형"
    if score <= 7:
        return "중립형"
    return "적극형"


def tdf_vintage(retire_year: int, profile: str) -> int:
    """은퇴연도를 5년 단위로 반올림한 뒤 성향 보정."""
    base = int(5 * round(retire_year / 5))
    return base + PROFILES[profile]["adj"]


def equity_weight(profile: str, years_to_retire: float) -> float:
    """남은 기간에 따른 주식(위험자산) 비중(%) — 선형 글라이드패스."""
    p = PROFILES[profile]
    if years_to_retire >= 0:
        remain = min(years_to_retire, GLIDE_YEARS)
        return p["retire"] + (p["init"] - p["retire"]) * remain / GLIDE_YEARS
    after = min(-years_to_retire, POST_RETIRE_YEARS)
    return p["retire"] - POST_RETIRE_CUT * after / POST_RETIRE_YEARS


def glide_path(profile: str, age: int, retire_age: int) -> list[dict]:
    """현재 나이부터 은퇴 후 10년까지 연도별 자산배분."""
    rows = []
    for a in range(age, retire_age + POST_RETIRE_YEARS + 1):
        eq = equity_weight(profile, retire_age - a)
        rows.append({"나이": a, "연도": CURRENT_YEAR + (a - age),
                     "주식": round(eq, 1), "채권": round(100 - eq, 1)})
    return rows


# ════════════════════════════════════════════════════════════
# 적립금 시뮬레이션
# ════════════════════════════════════════════════════════════
def cap_monthly(monthly: float) -> tuple[float, bool]:
    """연 납입한도(1,800만원) 초과 시 월 150만원으로 조정."""
    if monthly > MONTHLY_LIMIT:
        return float(MONTHLY_LIMIT), True
    return float(monthly), False


def simulate(age: int, retire_age: int, balance: float, monthly: float,
             profile: str, scenario: str = "기준") -> list[dict]:
    """연 단위 적립금 추이.

    r = 주식비중×주식수익률 + 채권비중×채권수익률
    잔액 = 전년잔액×(1+r) + 연납입액×(1+r/2)   (납입은 연중 고르게 → 반년치 수익)
    """
    stock_r, bond_r = SCENARIOS[scenario]
    years = retire_age - age
    annual = monthly * 12
    bal = float(balance)
    principal = float(balance)
    rows = [{"나이": age, "적립금": bal, "납입원금": principal}]
    for k in range(years):
        w = equity_weight(profile, years - k) / 100
        r = w * stock_r + (1 - w) * bond_r
        bal = bal * (1 + r) + annual * (1 + r / 2)
        principal += annual
        rows.append({"나이": age + k + 1, "적립금": bal, "납입원금": principal})
    return rows


def final_balance(age, retire_age, balance, monthly, profile, scenario="기준") -> float:
    return simulate(age, retire_age, balance, monthly, profile, scenario)[-1]["적립금"]


# ════════════════════════════════════════════════════════════
# 세액공제
# ════════════════════════════════════════════════════════════
def credit_rate(salary: float) -> float:
    """공제율(지방세 포함). 근로소득 없으면 0."""
    if salary <= 0:
        return 0.0
    return 0.165 if salary <= SALARY_THRESHOLD else 0.132


def tax_credit(salary: float, monthly: float) -> dict:
    """연금저축 600 먼저 → 나머지 IRP (합산 900 한도)."""
    annual = min(monthly * 12, ANNUAL_LIMIT)
    rate = credit_rate(salary)
    saving = min(annual, PENSION_SAVING_CAP)
    irp = min(annual - saving, TOTAL_CREDIT_CAP - saving)
    deductible = saving + irp
    over = annual - deductible
    credit = deductible * rate
    max_credit = TOTAL_CREDIT_CAP * rate
    return {
        "annual": annual, "rate": rate,
        "pension_saving": saving, "irp": irp, "non_deductible": over,
        "deductible": deductible, "credit": credit, "max_credit": max_credit,
        "usage": deductible / TOTAL_CREDIT_CAP if TOTAL_CREDIT_CAP else 0,
        "gap_monthly": max(0.0, (TOTAL_CREDIT_CAP - deductible) / 12),
        "extra_credit": max_credit - credit,
    }


# ════════════════════════════════════════════════════════════
# 수령 단계
# ════════════════════════════════════════════════════════════
def annuity_monthly(balance: float, payout_return: float, payout_years: int) -> float:
    """월 수령액 = 적립금 × i ÷ (1 − (1+i)^−n)."""
    i = payout_return / 100 / 12
    n = payout_years * 12
    if i == 0:
        return balance / n
    return balance * i / (1 - (1 + i) ** -n)


def present_value(amount: float, inflation: float, years: int) -> float:
    return amount / (1 + inflation / 100) ** years


def pension_tax_rate(age_at_payout: int) -> float:
    if age_at_payout >= 80:
        return 0.033
    if age_at_payout >= 70:
        return 0.044
    return 0.055


def payout_plan(age: int, retire_age: int, balance: float, monthly: float,
                profile: str, salary: float, assumptions: dict | None = None,
                scenario: str = "기준") -> dict:
    a = {**DEFAULT_ASSUMPTIONS, **(assumptions or {})}
    m, _ = cap_monthly(monthly)
    years = retire_age - age
    final = final_balance(age, retire_age, balance, m, profile, scenario)
    nominal = annuity_monthly(final, a["payout_return"], int(a["payout_years"]))
    pv = present_value(nominal, a["inflation"], years)

    # 세액공제를 받지 않은 납입원금은 비과세 → 과세대상 비율
    tc = tax_credit(salary, m)
    if salary <= 0:
        non_deductible = tc["annual"] * years
    else:
        non_deductible = tc["non_deductible"] * years
    ratio = max(0.0, min(1.0, 1 - non_deductible / final)) if final > 0 else 0.0
    taxable_annual = nominal * 12 * ratio

    low_rate = pension_tax_rate(max(retire_age, 55))
    over_limit = taxable_annual > SEPARATE_TAX_LIMIT
    applied = 0.165 if over_limit else low_rate
    after_tax = nominal - nominal * ratio * applied
    safe_monthly = SEPARATE_TAX_LIMIT / 12 / ratio if ratio > 0 else None
    return {
        "final": final, "nominal": nominal, "pv": pv, "years": years,
        "taxable_ratio": ratio, "taxable_annual": taxable_annual,
        "low_rate": low_rate, "over_limit": over_limit, "applied_rate": applied,
        "after_tax": after_tax, "safe_monthly": safe_monthly,
        "assumptions": a,
    }


# ════════════════════════════════════════════════════════════
# 노후생활비 충족도
# ════════════════════════════════════════════════════════════
def adequacy(age, retire_age, balance, monthly, profile, assumptions=None) -> dict:
    a = {**DEFAULT_ASSUMPTIONS, **(assumptions or {})}
    years = retire_age - age

    def pv_for(m):
        fb = final_balance(age, retire_age, balance, m, profile)
        return present_value(annuity_monthly(fb, a["payout_return"], int(a["payout_years"])),
                             a["inflation"], years)

    m, _ = cap_monthly(monthly)
    pv = pv_for(m)
    # 적립금은 월 납입액에 선형 → 0원·1만원 두 번 계산해 기울기로 역산
    base, slope = pv_for(0), pv_for(1) - pv_for(0)

    def need(target):
        if slope <= 0:
            return None
        return max(0.0, (target - base) / slope)

    need_adequate = need(LIVING_ADEQUATE)
    need_min = need(LIVING_MIN)
    return {
        "pv": pv,
        "ratio_min": pv / LIVING_MIN,
        "ratio_adequate": pv / LIVING_ADEQUATE,
        "need_adequate": need_adequate,
        "need_min": need_min,
        "extra_adequate": None if need_adequate is None else max(0.0, need_adequate - m),
        "over_limit": need_adequate is not None and need_adequate > MONTHLY_LIMIT,
        "current_monthly": m,
    }


# ════════════════════════════════════════════════════════════
# 서식
# ════════════════════════════════════════════════════════════
def won(x: float, digits: int = 0) -> str:
    """만원 단위 금액 → '4억 7,971만원' 형식."""
    if x is None:
        return "-"
    neg = x < 0
    x = abs(x)
    if digits:
        s = f"{x:,.{digits}f}만원"
    else:
        v = int(round(x))
        eok, man = divmod(v, 10000)
        if eok and man:
            s = f"{eok}억 {man:,}만원"
        elif eok:
            s = f"{eok}억원"
        else:
            s = f"{man:,}만원"
    return ("-" if neg else "") + s


@dataclass
class Summary:
    vintage: int
    equity_now: float
    equity_retire: float
    final: float
    pv: float
    credit: float
    rate: float


def summarize(p: dict, assumptions: dict | None = None) -> Summary:
    """프로필 dict(age, retire_age, salary, balance, monthly, profile) → 핵심 지표."""
    m, _ = cap_monthly(p["monthly"])
    pay = payout_plan(p["age"], p["retire_age"], p["balance"], m,
                      p["profile"], p["salary"], assumptions)
    tc = tax_credit(p["salary"], m)
    return Summary(
        vintage=tdf_vintage(CURRENT_YEAR + p["retire_age"] - p["age"], p["profile"]),
        equity_now=equity_weight(p["profile"], p["retire_age"] - p["age"]),
        equity_retire=PROFILES[p["profile"]]["retire"],
        final=pay["final"], pv=pay["pv"], credit=tc["credit"], rate=tc["rate"],
    )
