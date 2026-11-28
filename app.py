"""app.py — 프레젠테이션 계층 (Streamlit)

연금나침반: 대화형 퇴직연금·TDF 설계 상담 시스템
실행:  streamlit run app.py

실행 모델: 매 입력마다 스크립트 전체가 다시 실행(rerun)되므로
(1) 입력 수집 → (2) engine.handle()로 상태 갱신 → (3) 화면 렌더링 순서로 구성한다.
"""
from __future__ import annotations

import hashlib
import hmac

import pandas as pd
import streamlit as st

import engine
import finance as fin

st.set_page_config(page_title="연금나침반 | 퇴직연금·TDF 설계 상담", page_icon="🧭",
                   layout="wide", initial_sidebar_state="expanded")

MAX_FAIL = 5
# 비밀번호 평문은 코드에 두지 않는다. st.secrets["APP_PASSWORD"]가 우선이며,
# Secrets가 비어 있을 때를 대비해 SHA-256 해시만 보관한다.
_FALLBACK_SHA256 = "673e2c891578b2eee583e6db47ce41eb744198505afb4253142ea3902b23f3c5"

# ────────────────────────────────────────────────────────────
# 스타일
# ────────────────────────────────────────────────────────────
st.markdown("""
<style>
.block-container {padding-top: 1.6rem; max-width: 1100px;}
.pc-banner {background: linear-gradient(120deg, #0B3D46 0%, #0F5E66 60%, #137A7F 100%);
  color: #fff; border-radius: 16px; padding: 22px 26px; margin-bottom: 14px;}
.pc-banner h1 {color: #fff; font-size: 1.7rem; margin: 0 0 4px 0; padding: 0;}
.pc-banner p {color: #D5ECEC; margin: 0 0 12px 0; font-size: 0.95rem;}
.pc-chip {display: inline-block; background: rgba(255,255,255,0.14); color: #fff;
  border: 1px solid rgba(255,255,255,0.25); border-radius: 999px;
  padding: 3px 11px; margin: 2px 6px 2px 0; font-size: 0.8rem;}
.pc-note {color: #6B7280; font-size: 0.8rem;}
div[data-testid="stMetricValue"] {font-size: 1.55rem;}
</style>
""", unsafe_allow_html=True)


def banner():
    chips = ["💬 대화형 상담", "🎯 TDF 빈티지 추천", "📈 3개 시나리오 시뮬레이션", "💰 세액공제 계산", "📚 연금 용어 Q&A"]
    st.markdown(
        '<div class="pc-banner"><h1>🧭 연금나침반</h1>'
        '<p>대화로 투자성향을 진단하고, 내 은퇴 시점에 맞는 TDF와 절세 전략을 설계해 드려요.</p>'
        + "".join(f'<span class="pc-chip">{c}</span>' for c in chips) + "</div>",
        unsafe_allow_html=True)


# ────────────────────────────────────────────────────────────
# 인증 게이트
# ────────────────────────────────────────────────────────────
def _expected_hash() -> str:
    try:
        if "APP_PASSWORD" in st.secrets:
            return hashlib.sha256(str(st.secrets["APP_PASSWORD"]).encode()).hexdigest()
    except Exception:            # secrets.toml 자체가 없는 로컬 환경
        pass
    return _FALLBACK_SHA256


def _check(pw: str) -> bool:
    given = hashlib.sha256(pw.encode()).hexdigest()
    return hmac.compare_digest(given, _expected_hash())


def login_gate() -> bool:
    ss = st.session_state
    if ss.get("authed"):
        return True
    ss.setdefault("fail", 0)
    banner()
    left, mid, right = st.columns([1, 1.4, 1])
    with mid:
        st.markdown("#### 🔒 접속 인증")
        if ss.fail >= MAX_FAIL:
            st.error(f"비밀번호를 {MAX_FAIL}회 잘못 입력해 이 세션이 잠겼어요. 브라우저를 새로고침(F5)한 뒤 다시 시도해 주세요.")
            return False
        st.caption("과도한 접속을 막기 위해 비밀번호로 보호되고 있어요.")
        with st.form("login", clear_on_submit=True):
            pw = st.text_input("비밀번호", type="password", placeholder="비밀번호를 입력하고 Enter")
            ok = st.form_submit_button("입장하기", use_container_width=True, type="primary")
        if ok:
            if _check(pw):
                ss.authed = True
                ss.fail = 0
                st.rerun()
            else:
                ss.fail += 1
                left_n = MAX_FAIL - ss.fail
                if left_n > 0:
                    st.error(f"비밀번호가 올바르지 않아요. (남은 시도 {left_n}회)")
                else:
                    st.rerun()
    return False


# ────────────────────────────────────────────────────────────
# 세션 상태
# ────────────────────────────────────────────────────────────
def init_state():
    ss = st.session_state
    ss.setdefault("inflation", fin.DEFAULT_ASSUMPTIONS["inflation"])
    ss.setdefault("payout_years", fin.DEFAULT_ASSUMPTIONS["payout_years"])
    ss.setdefault("payout_return", fin.DEFAULT_ASSUMPTIONS["payout_return"])
    if "conv" not in ss:
        ss.conv = engine.new_state(current_assumptions())


def current_assumptions() -> dict:
    ss = st.session_state
    return {"inflation": float(ss.inflation), "payout_years": int(ss.payout_years),
            "payout_return": float(ss.payout_return)}


def queue_input(text: str):
    st.session_state.pending = text


def new_consult():
    st.session_state.conv = engine.new_state(current_assumptions())


def logout():
    for k in list(st.session_state.keys()):
        del st.session_state[k]


# ────────────────────────────────────────────────────────────
# 사이드바
# ────────────────────────────────────────────────────────────
def sidebar(state: dict):
    with st.sidebar:
        st.markdown("## 🧭 연금나침반")
        st.caption("대화형 퇴직연금·TDF 설계 상담")

        done, total = engine.progress(state)
        st.markdown("**상담 진행률**")
        st.progress(done / total, text=f"{done} / {total} 질문 완료")

        st.markdown("#### 👤 나의 프로필")
        p = state["profile"]
        rows = []
        for key in engine.SLOTS[:6]:
            if key in p:
                v = p[key]
                if key == "name":
                    v = v or "(생략)"
                elif key in ("age", "retire_age"):
                    v = f"{v}세"
                else:
                    v = "없음" if v == 0 and key == "salary" else fin.won(v)
                rows.append((engine.SLOT_LABEL[key], v))
        if "profile" in p:
            rows.append(("투자성향", f"{p['profile']} ({p['score']}점)"))
        if rows:
            st.dataframe(pd.DataFrame(rows, columns=["항목", "값"]), hide_index=True, use_container_width=True)
        else:
            st.caption("상담을 시작하면 입력한 정보가 여기에 정리돼요.")

        st.markdown("#### ⚙️ 시뮬레이션 가정")
        st.slider("물가상승률 (%)", 0.0, 5.0, step=0.1, key="inflation")
        st.slider("수령 기간 (년)", 10, 30, step=1, key="payout_years")
        st.slider("수령기 수익률 (%)", 0.0, 6.0, step=0.1, key="payout_return")

        st.markdown("#### 🧰 도구")
        st.button("🔄 새 상담", on_click=new_consult, use_container_width=True)
        st.download_button("💾 대화 기록 내보내기 (.txt)", engine.transcript(state),
                           file_name="연금나침반_대화기록.txt", mime="text/plain", use_container_width=True)
        st.button("🚪 로그아웃", on_click=logout, use_container_width=True)
        st.markdown('<p class="pc-note">입력 정보는 서버에 저장하지 않고 이 세션에만 유지돼요.<br>'
                    '교육용 시뮬레이션이며 투자 권유가 아닙니다.</p>', unsafe_allow_html=True)


# ────────────────────────────────────────────────────────────
# 리포트
# ────────────────────────────────────────────────────────────
def render_report(p: dict, a: dict):
    s = fin.summarize(p, a)
    tc = fin.tax_credit(p["salary"], p["monthly"])
    pay = fin.payout_plan(p["age"], p["retire_age"], p["balance"], p["monthly"],
                          p["profile"], p["salary"], a)
    years = p["retire_age"] - p["age"]

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("추천 TDF", f"TDF{s.vintage}", f"주식 {s.equity_now:.0f}% → {s.equity_retire}%", delta_color="off")
    c2.metric("은퇴 시 적립금", fin.won(s.final), "기준 시나리오", delta_color="off")
    c3.metric("월 수령액", fin.won(s.pv), "현재가치 기준", delta_color="off")
    c4.metric("연 세액공제", fin.won(s.credit, 1), f"공제율 {s.rate * 100:.1f}%", delta_color="off")

    t1, t2, t3, t4, t5 = st.tabs(["📈 적립금 시뮬레이션", "🧭 자산배분 경로", "💰 절세 전략", "🏦 은퇴 후 수령", "✅ 체크포인트"])

    with t1:
        sims = {k: fin.simulate(p["age"], p["retire_age"], p["balance"], p["monthly"], p["profile"], k)
                for k in fin.SCENARIOS}
        df = pd.DataFrame({"나이": [r["나이"] for r in sims["기준"]]})
        for k, rows in sims.items():
            df[k] = [round(r["적립금"] / 10000, 3) for r in rows]
        df["납입원금"] = [round(r["납입원금"] / 10000, 3) for r in sims["기준"]]
        st.line_chart(df.set_index("나이")[["보수적", "기준", "낙관적", "납입원금"]],
                      x_label="나이(세)", y_label="적립금(억원)",
                      color=["#9CA3AF", "#0F5E66", "#E08E2B", "#D1D5DB"])
        principal = sims["기준"][-1]["납입원금"]
        summary = pd.DataFrame([
            {"시나리오": k, "주식/채권 수익률": f"{sr * 100:.1f}% / {br * 100:.1f}%",
             "은퇴 시 적립금": fin.won(sims[k][-1]["적립금"]),
             "운용수익": fin.won(sims[k][-1]["적립금"] - principal)}
            for k, (sr, br) in fin.SCENARIOS.items()])
        st.dataframe(summary, hide_index=True, use_container_width=True)
        st.caption(f"납입원금 {fin.won(principal)} (현재 적립금 + 월 {fin.won(p['monthly'])} × {years}년). "
                   "연수익률 r = 주식비중×주식수익률 + 채권비중×채권수익률, 잔액 = 전년잔액×(1+r) + 연납입액×(1+r/2)")

    with t2:
        gp = pd.DataFrame(fin.glide_path(p["profile"], p["age"], p["retire_age"]))
        st.area_chart(gp.set_index("나이")[["주식", "채권"]], x_label="나이(세)", y_label="비중(%)",
                      color=["#0F5E66", "#A7D3D2"])
        retire_year = fin.CURRENT_YEAR + years
        adj = fin.PROFILES[p["profile"]]["adj"]
        adj_txt = "보정 없음" if adj == 0 else f"{adj:+d}년 보정"
        st.markdown(
            f"**빈티지 근거** — 은퇴 예정 {retire_year}년 → 5년 단위 반올림 "
            f"**{int(5 * round(retire_year / 5))}** → {p['profile']} {adj_txt} → **TDF{s.vintage}**\n\n"
            f"- 은퇴 25년 이상 전: 주식 {fin.PROFILES[p['profile']]['init']}% 유지 → 은퇴까지 선형 감소 → "
            f"은퇴 시 {s.equity_retire}%\n- 은퇴 후 10년간 5%p 추가 감축으로 인출기 변동성 완화\n"
            "- 적격 TDF 기준(가입 기간 주식 80% 이내, 은퇴 후 40% 이내) 충족")

    with t3:
        alloc = pd.DataFrame([
            {"계좌": "연금저축", "연 납입": fin.won(tc["pension_saving"]), "공제 한도": "600만원"},
            {"계좌": "IRP", "연 납입": fin.won(tc["irp"]), "공제 한도": "합산 900만원"},
            {"계좌": "공제 초과분", "연 납입": fin.won(tc["non_deductible"]), "공제 한도": "- (인출 시 비과세)"},
        ])
        st.dataframe(alloc, hide_index=True, use_container_width=True)
        st.markdown(f"**세액공제 한도 활용률** {tc['usage'] * 100:.0f}% "
                    f"(연 {fin.won(tc['deductible'])} / 900만원)")
        st.progress(min(tc["usage"], 1.0))
        if p["salary"] <= 0:
            st.info("근로소득이 없어 세액공제는 0원이에요. **ISA를 먼저** 활용하는 것을 검토해 보세요.")
        elif tc["usage"] < 1:
            st.success(f"IRP에 **월 {fin.won(tc['gap_monthly'])}**을 더 넣어 900만원을 채우면 연 "
                       f"**{fin.won(tc['max_credit'], 1)}** 공제 (+{fin.won(tc['extra_credit'], 1)})")
        else:
            st.success("세액공제 한도를 모두 활용하고 있어요. 👍")

    with t4:
        d1, d2, d3 = st.columns(3)
        d1.metric("월 수령액(명목)", fin.won(pay["nominal"]), f"{a['payout_years']}년 수령", delta_color="off")
        d2.metric("현재가치", fin.won(pay["pv"]), f"물가 {a['inflation']}% 반영", delta_color="off")
        d3.metric("세후 월 수령액", fin.won(pay["after_tax"]), f"세율 {pay['applied_rate'] * 100:.1f}%", delta_color="off")
        st.markdown(f"과세대상 비율 **{pay['taxable_ratio'] * 100:.0f}%** → 과세대상 연금 연 **{fin.won(pay['taxable_annual'])}**")
        if pay["over_limit"]:
            st.warning(f"연 1,500만원 기준을 **초과**해 16.5% 분리과세로 보수 계산했어요. "
                       f"월 **{fin.won(pay['safe_monthly'])}** 이내로 나눠 받으면 {pay['low_rate'] * 100:.1f}% 저율을 유지할 수 있어요.")
        else:
            st.success(f"연 1,500만원 이하로 {pay['low_rate'] * 100:.1f}% 저율 분리과세가 적용돼요.")
        ad = fin.adequacy(p["age"], p["retire_age"], p["balance"], p["monthly"], p["profile"], a)
        st.markdown(f"**적정 생활비(월 {fin.LIVING_ADEQUATE}만원) 충족률** {ad['ratio_adequate'] * 100:.0f}%")
        st.progress(min(ad["ratio_adequate"], 1.0))

    with t5:
        for tip in engine.advice(p, a):
            st.markdown(f"- {tip}")
        st.download_button("📄 리포트 다운로드 (.md)", engine.report_markdown(p, a),
                           file_name="연금나침반_리포트.md", mime="text/markdown", type="primary")
        st.caption("※ 교육용 시뮬레이션이며 투자 권유가 아닙니다. 기대수익률은 장기 평균을 단순화한 가정치예요.")


# ────────────────────────────────────────────────────────────
# 메인
# ────────────────────────────────────────────────────────────
def main():
    if not login_gate():
        return
    init_state()
    state = st.session_state.conv
    state["assumptions"] = current_assumptions()

    # (1) 입력 수집 — 렌더링보다 먼저 처리해야 방금 보낸 메시지가 즉시 반영된다
    prompt = st.chat_input("메시지를 입력하세요 (예: 시작, TDF가 뭐예요?, 도움말)")
    text = st.session_state.pop("pending", None) or prompt
    # (2) 상태 갱신
    if text:
        engine.handle(state, text)

    # (3) 화면 렌더링
    sidebar(state)
    banner()
    msgs = state["messages"]
    last = len(msgs) - 1
    for i, m in enumerate(msgs):
        avatar = "🧑" if m["role"] == "user" else "🧭"
        with st.chat_message(m["role"], avatar=avatar):
            st.markdown(m["content"])
            if m.get("kind") == "report" and m["data"].get("ver") == state["report_ver"] \
                    and state["stage"] == "DONE":
                render_report(state["profile"], state["assumptions"])
            if i == last and m.get("buttons"):
                btns = m["buttons"]
                per_row = 4 if max(len(b) for b in btns) < 14 else 2
                for r in range(0, len(btns), per_row):
                    cols = st.columns(per_row)
                    for j, label in enumerate(btns[r:r + per_row]):
                        cols[j].button(label, key=f"qb_{i}_{r + j}", on_click=queue_input,
                                       args=(label,), use_container_width=True)


main()
