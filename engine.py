"""engine.py — 대화 관리 계층 (Streamlit 의존성 없음)

상태머신(INTRO → COLLECT → DONE) + 슬롯필링 + 자연어 수치 파서 + 의도 분류.
입력 1건 처리 순서: (1) 전역 명령어 → (2) 단계별 처리(슬롯 값 파싱) → (3) FAQ·잡담 → (4) 폴백.

사용법:
    state = new_state()
    handle(state, "시작")        # state["messages"]에 대화가 쌓인다
"""
from __future__ import annotations

import re
from datetime import datetime

import finance as fin
import knowledge as kb

# ════════════════════════════════════════════════════════════
# 1. 자연어 수치 파서
# ════════════════════════════════════════════════════════════
_KDIGIT = {"영": 0, "공": 0, "일": 1, "이": 2, "삼": 3, "사": 4, "오": 5,
           "육": 6, "륙": 6, "칠": 7, "팔": 8, "구": 9}
_KSMALL = {"십": 10, "백": 100, "천": 1000}
_KBIG = {"만": 10 ** 4, "억": 10 ** 8}

_SPAN_RE = re.compile(r"[0-9일이삼사오육칠팔구십백천만억][0-9,.\s일이삼사오육칠팔구십백천만억원]*")
_TOKEN_RE = re.compile(r"\d+(?:\.\d+)?|[일이삼사오육칠팔구영공륙]|[십백천만억원]")
_NONE_RE = re.compile(r"^(없음|없어|없어요|없습니다|없다|없는데|0원?|영|제로|전혀없|하나도없)")


def _normalize(text: str) -> str:
    """공백 정리 + 숫자 사이 쉼표 제거."""
    t = re.sub(r"(?<=\d),(?=\d)", "", text.strip())
    return re.sub(r"\s+", " ", t)


def _eval_korean(span: str):
    """'4천2백만' → (total=42,000,000, rem=0, last_big=만, won=False)."""
    total, section, num = 0.0, 0.0, None
    last_big = None
    won = False
    for tok in _TOKEN_RE.findall(span):
        if tok[0].isdigit():
            num = float(tok)
        elif tok in _KDIGIT:
            num = _KDIGIT[tok]
        elif tok in _KSMALL:
            section += (num if num is not None else 1) * _KSMALL[tok]
            num = None
        elif tok in _KBIG:
            section += num or 0
            total += (section if section else 1) * _KBIG[tok]
            section, num, last_big = 0.0, None, tok
        elif tok == "원":
            won = True
    rem = section + (num or 0)
    return total, rem, last_big, won


def _money_spans(text: str):
    for m in _SPAN_RE.finditer(text):
        span = m.group().strip()
        # '이번', '오늘'처럼 숫자 한 글자만 걸린 경우는 제외
        if re.search(r"\d", span) or re.search(r"[십백천만억]", span):
            yield span


def parse_money(text: str) -> float | None:
    """금액 표현 → 만원. 연속된 첫 표현만 해석, 단위가 없으면 '만원'으로 간주.

    '1억 2천만원'→12000, '3천만'→3000, '42000000원'→4200, '월 50만원씩 30년'→50, '없음'→0
    """
    t = _normalize(text)
    if _NONE_RE.match(t.replace(" ", "")):
        return 0.0
    for span in _money_spans(t):
        total, rem, last_big, won = _eval_korean(span)
        if total == 0 and rem == 0:
            return 0.0
        if total > 0:
            if won or last_big == "만":
                value_won = total + rem
            else:                       # '1억 2천' → 1억 + 2천만
                value_won = total + rem * 10 ** 4
            return round(value_won / 10 ** 4, 2)
        if won or rem >= 10 ** 6:       # '42000000원', '42000000'
            return round(rem / 10 ** 4, 2)
        return float(rem)               # 단위 없음 → 만원
    return None


_NATIVE_TENS = {"열": 10, "스물": 20, "스무": 20, "서른": 30, "마흔": 40, "쉰": 50,
                "예순": 60, "일흔": 70, "여든": 80, "아흔": 90}
_NATIVE_UNITS = {"다섯": 5, "여섯": 6, "일곱": 7, "여덟": 8, "아홉": 9, "하나": 1, "한": 1,
                 "둘": 2, "두": 2, "셋": 3, "세": 3, "넷": 4, "네": 4}
_NATIVE_RE = re.compile(
    "(" + "|".join(_NATIVE_TENS) + ")(" + "|".join(_NATIVE_UNITS) + ")?")


def parse_age(text: str) -> int | None:
    """'28', '28살', '스물여덟', '이십팔', '마흔다섯살', '육십' → 정수 나이."""
    t = _normalize(text)
    m = re.search(r"\d{1,3}", t)
    if m:
        return int(m.group())
    m = _NATIVE_RE.search(t)
    if m:
        age = _NATIVE_TENS[m.group(1)]
        unit = m.group(2)
        if unit:
            rest = t[m.end():].lstrip()
            # '서른세 살'의 '세'는 3, '예순세에'의 '세'는 나이 접미사
            if unit == "세" and not rest.startswith("살"):
                unit = None
        if unit:
            age += _NATIVE_UNITS[unit]
        return age
    m = re.search(r"[일이삼사오육칠팔구]*십[일이삼사오육칠팔구]?", t)
    if m:
        _, rem, _, _ = _eval_korean(m.group())
        return int(rem) if rem else None
    return None


# ════════════════════════════════════════════════════════════
# 2. 슬롯 정의
# ════════════════════════════════════════════════════════════
SLOTS = ["name", "age", "retire_age", "salary", "balance", "monthly", "q1", "q2", "q3"]
SLOT_LABEL = {"name": "호칭", "age": "현재 나이", "retire_age": "은퇴 희망 나이",
              "salary": "연 총급여", "balance": "현재 적립금", "monthly": "월 납입액",
              "q1": "성향(1) 손실 대응", "q2": "성향(2) 투자 경험", "q3": "성향(3) 운용 목표"}

CHOICES = {
    "q1": {
        "question": "투자한 상품이 1년 사이 **20% 하락**했다면 어떻게 하시겠어요?",
        "options": ["(1) 더 떨어지기 전에 판다", "(2) 그대로 둔다", "(3) 싸졌으니 추가로 산다"],
        "keywords": [(3, ["추가", "더산", "더사", "매수", "물타", "산다"]),
                     (2, ["그대로", "유지", "둔다", "기다", "냅둔", "놔둔"]),
                     (1, ["판다", "팔", "매도", "손절", "정리"])],
    },
    "q2": {
        "question": "지금까지의 **투자 경험**은 어느 쪽에 가까운가요?",
        "options": ["(1) 예·적금만 해봤다", "(2) 펀드를 조금 해봤다", "(3) 주식·ETF를 직접 한다"],
        "keywords": [(3, ["주식", "etf", "직접", "코인", "해외주식"]),
                     (2, ["펀드"]),
                     (1, ["예금", "적금", "예적금", "없", "처음"])],
    },
    "q3": {
        "question": "연금 운용의 **가장 중요한 목표**는 무엇인가요?",
        "options": ["(1) 원금 보존", "(2) 물가 이상 안정적 성장", "(3) 수익 극대화"],
        "keywords": [(3, ["극대화", "수익", "공격", "최대"]),
                     (2, ["물가", "안정적", "균형", "성장"]),
                     (1, ["원금", "보존", "안전", "잃지"])],
    },
}

QUESTIONS = {
    "name": ("먼저, 어떻게 불러드릴까요? (10자 이내 · 원하지 않으면 **건너뛰기**)", ["건너뛰기"]),
    "age": ("현재 **만 나이**를 알려주세요. (예: 28, 28살, 스물여덟)", ["25세", "28세", "35세", "모르겠어요"]),
    "retire_age": ("몇 살에 **은퇴**하고 싶으세요? (예: 60, 60세, 육십)", ["55세", "60세", "65세", "모르겠어요"]),
    "salary": ("**연 총급여**(세전 연봉)는 얼마인가요? 소득이 없으면 '없음'이라고 해주세요.",
               ["3,000만원", "4,200만원", "6,000만원", "없음"]),
    "balance": ("연금저축·IRP·DC에 **지금까지 모인 적립금**은 얼마인가요?", ["없음", "500만원", "1,000만원", "모르겠어요"]),
    "monthly": ("앞으로 연금계좌에 **매월 얼마씩** 넣을 계획인가요?", ["월 30만원", "월 50만원", "월 75만원", "모르겠어요"]),
}

HELP_BY_SLOT = {
    "name": "편하게 부를 이름이나 닉네임을 10자 이내로 적어 주세요. 원하지 않으면 **건너뛰기**라고 입력하면 돼요.",
    "age": "**만 나이**를 숫자로 적어 주세요. ‘28’, ‘28살’, ‘스물여덟’, ‘이십팔’ 모두 인식해요. (상담 가능: 만 18~69세)",
    "retire_age": ("일반적인 은퇴 나이는 **55~65세**예요.\n\n"
                   "- 연금계좌는 **만 55세부터** 연금으로 받을 수 있어요.\n"
                   "- 국민연금은 1969년 이후 출생자 기준 **65세**부터 나와요.\n\n"
                   "잘 모르겠다면 **60**으로 시작해 보고, 결과 화면에서 ‘65세에 은퇴하면?’처럼 비교할 수 있어요."),
    "salary": ("원천징수영수증의 **총급여**(비과세 제외 세전 연봉)를 적어 주세요.\n\n"
               "- **5,500만원 이하** → 공제율 16.5%\n- **5,500만원 초과** → 공제율 13.2%\n"
               "- 근로소득이 없으면 **없음** (세액공제 0원)\n\n예: 4천2백만원, 4,200만원, 42000000원"),
    "balance": ("연금저축·IRP·DC형 퇴직연금의 **현재 잔액 합계**예요. 증권사·은행 앱에서 확인할 수 있어요. "
                "모르겠거나 아직 없다면 **없음**(0원)으로 해도 괜찮아요."),
    "monthly": ("기준을 알려드릴게요.\n\n"
                "| 목적 | 월 납입액 |\n|---|---|\n"
                "| 세액공제 **최대**(연 900만원) | **월 75만원** |\n"
                "| 연금저축 공제한도(연 600만원)만 | 월 50만원 |\n"
                "| 부담 없이 시작 | 월 10~30만원 |\n\n"
                "연 납입한도는 1,800만원(월 150만원)이에요."),
    "q1": "정답은 없어요. 실제로 손실을 봤을 때 **가장 하고 싶을 행동**을 고르면 돼요. 번호나 핵심 단어(예: ‘그대로 둔다’)로 답해 주세요.",
    "q2": "가장 많이 해본 투자 방식을 골라 주세요. 번호나 ‘펀드 조금’처럼 답하면 돼요.",
    "q3": "연금을 굴리면서 **가장 포기하기 싫은 것**을 떠올려 보세요. 번호나 ‘수익 극대화’처럼 답하면 돼요.",
}

GLOBAL_RESET = ["처음부터", "초기화", "새상담", "다시시작", "리셋", "reset"]
GLOBAL_HELP = ["도움말", "명령어", "help", "사용법"]
DONT_KNOW = ["모르겠", "몰라", "모름", "글쎄", "잘모르", "어떻게답", "뭐라고답"]
EDIT_VERBS = ["수정", "변경", "바꿀", "바꾸", "바꿔", "고칠", "고쳐", "재입력", "다시입력", "틀렸", "잘못"]
QUESTION_HINT = re.compile(r"\?|뭐|뭔|무엇|알려|설명|어떻게|왜|차이|이란|란\b")

HELP_TABLE = (
    "### 📖 사용할 수 있는 명령어\n\n"
    "| 입력 | 동작 |\n|---|---|\n"
    "| `시작` · 상담 시작하기 | 9개 질문 상담 시작 |\n"
    "| `이전` | (상담 중) 바로 앞 질문으로 |\n"
    "| `모르겠어요` | 지금 질문에 답하는 방법 안내 |\n"
    "| `65세에 은퇴하면?` | 은퇴 나이 What-if 비교 |\n"
    "| `월 100만원 넣으면?` | 납입액 What-if 비교 |\n"
    "| `적용` | 직전 What-if 조건을 프로필에 반영 |\n"
    "| `나이 수정` · `연봉 변경` | 해당 항목만 다시 입력 |\n"
    "| `투자성향 다시` | 성향 3문항만 재진단 |\n"
    "| `결과` · `리포트` | 맞춤 리포트 다시 보기 |\n"
    "| `노후생활비 충분할까?` | 최소·적정 생활비 대비 충족률 |\n"
    "| `처음부터` · `초기화` | 새 상담 시작 |\n"
    "| `도움말` | 이 표 보기 |\n\n"
    f"**물어볼 수 있는 연금 주제(17개)**: {kb.topic_list_md()}"
)

INTRO_TEXT = (
    "안녕하세요! 🧭 **연금나침반**이에요.\n\n"
    "몇 가지 질문에 답하시면 다음을 바로 계산해 드려요.\n\n"
    "1. **투자성향 진단** (안정형·중립형·적극형)\n"
    "2. 은퇴 연도에 맞는 **TDF 빈티지**와 연도별 **자산배분 경로**\n"
    "3. 보수·기준·낙관 **3개 시나리오** 은퇴 시 적립금과 월 수령액\n"
    "4. 2026년 세제를 반영한 **세액공제·연금소득세** 절세 전략\n\n"
    "상담은 **총 9개 질문**, 2분 정도 걸려요. 상담 전에도 ‘TDF가 뭐예요?’처럼 궁금한 용어를 물어보셔도 돼요."
)

DONE_SUGGEST = ["65세에 은퇴하면?", "월 100만원 넣으면?", "노후생활비 충분할까?", "도움말"]


# ════════════════════════════════════════════════════════════
# 3. 상태
# ════════════════════════════════════════════════════════════
def new_state(assumptions: dict | None = None) -> dict:
    state = {
        "stage": "INTRO",
        "queue": [],          # 앞으로 물어볼 슬롯 (맨 앞이 현재 질문)
        "history": [],        # 답한 슬롯 순서 ('이전'용)
        "mode": "full",       # full | edit
        "profile": {},
        "pending_whatif": None,
        "report_ver": 0,
        "assumptions": dict(assumptions or fin.DEFAULT_ASSUMPTIONS),
        "messages": [],
    }
    _bot(state, INTRO_TEXT, ["상담 시작하기", "TDF가 뭐예요?", "도움말"])
    return state


def progress(state: dict) -> tuple[int, int]:
    done = sum(1 for s in SLOTS if s in state["profile"])
    return done, len(SLOTS)


def current_slot(state: dict) -> str | None:
    return state["queue"][0] if state["stage"] == "COLLECT" and state["queue"] else None


def _bot(state, content, buttons=None, kind=None, data=None):
    state["messages"].append({"role": "assistant", "content": content,
                              "buttons": buttons or [], "kind": kind, "data": data or {}})


def _norm(text: str) -> str:
    return "".join(text.lower().split())


def _has(t: str, words) -> bool:
    return any(w in t for w in words)


def _name(state) -> str:
    n = state["profile"].get("name")
    return f"{n}님" if n else "고객님"


# ════════════════════════════════════════════════════════════
# 4. 메인 핸들러
# ════════════════════════════════════════════════════════════
def handle(state: dict, text: str) -> dict:
    text = (text or "").strip()
    if not text:
        return state
    state["messages"].append({"role": "user", "content": text})
    t = _norm(text)

    # (1) 전역 명령어
    if _has(t, GLOBAL_RESET):
        keep = state["assumptions"]
        state.clear()
        state.update(new_state(keep))
        state["messages"].insert(0, {"role": "user", "content": text})
        state["messages"][-1]["content"] = "새 상담을 시작할게요. 이전 입력은 모두 지웠어요.\n\n" + INTRO_TEXT
        return state
    if _has(t, GLOBAL_HELP):
        _bot(state, HELP_TABLE, _default_buttons(state))
        return state

    # (2) 단계별 처리
    if state["stage"] == "INTRO":
        if _has(t, ["시작", "상담", "start", "네", "좋아", "ㄱㄱ", "고고"]) and not kb.find_faq(text):
            _start_collect(state, SLOTS, mode="full")
            return state
    elif state["stage"] == "COLLECT":
        if _collect(state, text, t):
            return state
    elif state["stage"] == "DONE":
        if _done(state, text, t):
            return state

    # (3) FAQ·잡담
    if _answer_faq(state, text):
        return state
    # (4) 폴백
    _fallback(state)
    return state


def _default_buttons(state):
    if state["stage"] == "INTRO":
        return ["상담 시작하기", "TDF가 뭐예요?"]
    if state["stage"] == "DONE":
        return DONE_SUGGEST
    return QUESTIONS.get(current_slot(state), ("", []))[1] or CHOICES.get(current_slot(state), {}).get("options", [])


def _answer_faq(state, text, resume=False) -> bool:
    item = kb.find_faq(text)
    small = None if item else kb.find_smalltalk(text)
    if not item and not small:
        return False
    body = f"#### 💡 {item['topic']}\n\n{item['answer']}" if item else small
    if resume and current_slot(state):
        q, btns = _question(state, current_slot(state))
        _bot(state, body + "\n\n---\n이어서 질문드릴게요. " + q, btns)
    else:
        _bot(state, body, _default_buttons(state))
    return True


def _fallback(state):
    if state["stage"] == "DONE":
        msg = ("죄송해요, 이해하지 못했어요. 🙏 이렇게 물어볼 수 있어요.\n\n"
               "- 조건 바꿔 보기: **65세에 은퇴하면?**, **월 100만원 넣으면?**\n"
               "- 항목 고치기: **나이 수정**, **연봉 변경**\n"
               f"- 연금 용어: {kb.topic_list_md()}")
        _bot(state, msg, DONE_SUGGEST)
    else:
        msg = ("죄송해요, 이해하지 못했어요. 🙏 **상담 시작하기**를 누르거나, "
               f"아래 주제 중 궁금한 걸 물어보세요.\n\n{kb.topic_list_md()}")
        _bot(state, msg, ["상담 시작하기"] + kb.SUGGESTED_QUESTIONS[:3])


# ════════════════════════════════════════════════════════════
# 5. COLLECT — 슬롯필링
# ════════════════════════════════════════════════════════════
def _question(state, slot):
    done, total = SLOTS.index(slot) + 1, len(SLOTS)
    prefix = f"**[{done}/{total}]** " if state["mode"] == "full" else ""
    if slot in CHOICES:
        c = CHOICES[slot]
        lines = "\n".join(f"- {o}" for o in c["options"])
        return f"{prefix}{c['question']}\n\n{lines}", c["options"] + ["모르겠어요"]
    q, btns = QUESTIONS[slot]
    return prefix + q, btns


def _ask(state, lead=""):
    q, btns = _question(state, current_slot(state))
    if state["mode"] == "full" and len(state["history"]) > 0:
        btns = btns + ["이전"]
    _bot(state, (lead + "\n\n" if lead else "") + q, btns)


def _start_collect(state, slots, mode="full", lead=None):
    state["stage"] = "COLLECT"
    state["queue"] = list(slots)
    state["mode"] = mode
    if mode == "full":
        state["history"] = []
        state["profile"] = {}
        lead = lead or "좋아요! 총 **9개 질문**을 순서대로 드릴게요. 언제든 ‘이전’, ‘모르겠어요’, ‘도움말’을 입력할 수 있어요."
    _ask(state, lead or "")


def _collect(state, text, t) -> bool:
    slot = current_slot(state)

    # 이전
    if t in ("이전", "뒤로", "앞으로", "이전질문", "back") or t.startswith("이전"):
        if state["mode"] == "full" and state["history"]:
            prev = state["history"].pop()
            state["profile"].pop(prev, None)
            if prev in ("q1", "q2", "q3"):
                state["profile"].pop("score", None)
                state["profile"].pop("profile", None)
            state["queue"].insert(0, prev)
            _ask(state, "바로 앞 질문으로 돌아갈게요.")
        else:
            _ask(state, "돌아갈 이전 질문이 없어요.")
        return True

    # 모르겠어요
    if _has(t, DONT_KNOW):
        _ask(state, "💡 " + HELP_BY_SLOT[slot])
        return True

    # 질문형 입력이면 FAQ 먼저 (문맥 유지 후 복귀)
    if QUESTION_HINT.search(text) and kb.find_faq(text):
        return _answer_faq(state, text, resume=True)

    ok, reply = _fill(state, slot, text, t)
    if ok is None:          # 해석 실패 → FAQ·잡담이면 답하고 복귀
        if _answer_faq(state, text, resume=True):
            return True
        _ask(state, reply)
        return True
    if ok is False:         # 범위 오류 → 재질문
        _ask(state, reply)
        return True

    # 저장 성공 → 다음 슬롯
    state["queue"].pop(0)
    if state["mode"] == "full":
        state["history"].append(slot)
    _after_fill(state, slot, reply)
    return True


def _fill(state, slot, text, t):
    """반환: (True, 확인메시지) | (False, 범위오류) | (None, 해석실패)."""
    p = state["profile"]

    if slot == "name":
        if t in ("건너뛰기", "건너뛸게", "스킵", "skip", "생략", "패스", "없음"):
            p["name"] = ""
            return True, "좋아요, 호칭 없이 진행할게요."
        if QUESTION_HINT.search(text) or kb.find_smalltalk(text):
            return None, "호칭을 10자 이내로 알려주세요."
        name = re.sub(r"(이라고|라고)?\s*(불러\s*주세요|불러줘|해주세요|해줘|입니다|이에요|예요|요)$", "", text).strip()
        if not name or len(name) > 10:
            return False, "⚠️ 호칭은 **10자 이내**로 적어 주세요."
        p["name"] = name
        return True, f"반가워요, **{name}님**! 😊"

    if slot in ("age", "retire_age"):
        v = parse_age(text)
        if v is None:
            return None, ("⚠️ 나이를 이해하지 못했어요. 숫자로 적어 주세요. (예: 28, 28살, 스물여덟)"
                          if slot == "age" else "⚠️ 은퇴 나이를 이해하지 못했어요. (예: 60, 60세, 육십)")
        if slot == "age":
            if not 18 <= v <= 69:
                return False, f"⚠️ 만 {v}세는 상담 범위를 벗어나요. **만 18~69세**만 입력할 수 있어요."
            p["age"] = v
            return True, f"만 **{v}세**로 기록했어요."
        age = p.get("age")
        if age is not None and v <= age:
            return False, f"⚠️ 은퇴 나이는 **현재 나이({age}세)보다 많아야** 해요."
        if v > 80:
            return False, "⚠️ 은퇴 나이는 **80세 이하**로 입력해 주세요."
        p["retire_age"] = v
        msg = f"**{v}세 은퇴** — 앞으로 **{v - age}년** 동안 준비하시게 돼요." if age else f"{v}세 은퇴로 기록했어요."
        if v < 55:
            msg += ("\n\n📌 참고: 연금계좌는 **만 55세 이후**에 연금으로 받을 수 있어요. "
                    f"{v}세에 은퇴해도 연금 개시는 55세로 계산할게요.")
        return True, msg

    if slot in ("salary", "balance", "monthly"):
        v = parse_money(text)
        if v is None:
            ex = {"salary": "4천2백만원, 4,200만원, 없음", "balance": "500만원, 1억 2천, 없음",
                  "monthly": "월 50만, 75만원"}[slot]
            return None, f"⚠️ 금액을 이해하지 못했어요. 숫자와 단위를 함께 적어 주세요. (예: {ex})"
        if v < 0:
            return False, "⚠️ 0 이상의 금액을 입력해 주세요."
        if slot == "salary":
            if v > 100000:
                return False, "⚠️ 금액이 너무 커요. 연 총급여를 **만원 단위**로 확인해 주세요. (예: 4,200만원)"
            p["salary"] = v
            if v == 0:
                return True, ("근로소득 **없음**으로 기록했어요. 이 경우 세액공제는 0원이라, "
                              "리포트에서 **ISA 우선 활용**도 함께 안내해 드릴게요.")
            rate = fin.credit_rate(v)
            return True, f"연 **{fin.won(v)}** — 공제율 **{rate * 100:.1f}%** 구간이에요."
        if slot == "balance":
            if v > 1000000:
                return False, "⚠️ 금액이 너무 커요. 만원 단위로 다시 확인해 주세요."
            p["balance"] = v
            return True, "현재 적립금 **0원**으로 시작할게요." if v == 0 else f"현재 적립금 **{fin.won(v)}**으로 기록했어요."
        # monthly
        capped, adjusted = fin.cap_monthly(v)
        p["monthly"] = capped
        if adjusted:
            return True, (f"⚠️ 월 {fin.won(v)}은 연 납입한도(1,800만원)를 넘어서 "
                          f"**월 {fin.won(capped)}**으로 자동 조정했어요.")
        if capped == 0:
            return True, "월 납입 **0원**(추가 납입 없음)으로 계산할게요."
        return True, f"월 **{fin.won(capped)}**(연 {fin.won(capped * 12)}) 납입으로 기록했어요."

    if slot in CHOICES:
        v = _parse_choice(slot, t)
        if v is None:
            return None, "⚠️ 보기 중에서 골라 주세요. 번호((1)·1)나 핵심 단어로 답하면 돼요."
        p[slot] = v
        return True, f"**{CHOICES[slot]['options'][v - 1]}** — {v}점"

    return None, ""


def _parse_choice(slot, t) -> int | None:
    m = re.match(r"^\(?([1-3])\)?(번)?", t)
    if m:
        return int(m.group(1))
    for score, words in CHOICES[slot]["keywords"]:
        if _has(t, words):
            return score
    return None


def _after_fill(state, slot, reply):
    p = state["profile"]

    # 나이 수정으로 은퇴 나이와 충돌 → 은퇴 나이 재확인
    if slot == "age" and state["mode"] == "edit" and p.get("retire_age") is not None \
            and p["retire_age"] <= p["age"] and "retire_age" not in state["queue"]:
        p.pop("retire_age")
        state["queue"].insert(0, "retire_age")
        reply += f"\n\n⚠️ 은퇴 나이가 현재 나이 이하가 되어 **은퇴 나이도 다시** 여쭤볼게요."

    if slot in ("q1", "q2", "q3") and all(k in p for k in ("q1", "q2", "q3")):
        p["score"] = p["q1"] + p["q2"] + p["q3"]
        p["profile"] = fin.risk_profile(p["score"])

    if state["queue"]:
        if slot == "monthly" and state["mode"] == "full":
            reply += "\n\n이제 **투자성향 3문항**만 남았어요."
        _ask(state, reply)
        return

    # 모든 슬롯 완료 → 요약 + 리포트
    state["stage"] = "DONE"
    state["mode"] = "full"
    lead = reply
    if "profile" in p and slot in ("q1", "q2", "q3"):
        lead += (f"\n\n🧭 투자성향 진단 결과: **{p['profile']}** ({p['score']}점) — "
                 f"{fin.PROFILES[p['profile']]['desc']}")
    _bot(state, lead + "\n\n" + summary_table(p))
    _report(state)


def summary_table(p: dict) -> str:
    rows = [("호칭", p.get("name") or "(생략)"),
            ("현재 나이", f"만 {p['age']}세"),
            ("은퇴 희망 나이", f"{p['retire_age']}세 ({p['retire_age'] - p['age']}년 후)"),
            ("연 총급여", "없음" if p["salary"] == 0 else fin.won(p["salary"])),
            ("현재 적립금", fin.won(p["balance"])),
            ("월 납입액", fin.won(p["monthly"])),
            ("투자성향", f"{p['profile']} ({p['score']}점)")]
    body = "\n".join(f"| {k} | {v} |" for k, v in rows)
    return "#### 📋 입력 요약\n\n| 항목 | 내용 |\n|---|---|\n" + body


# ════════════════════════════════════════════════════════════
# 6. DONE — 리포트 · What-if · 수정 · 충족도
# ════════════════════════════════════════════════════════════
EDIT_TARGETS = [
    (["은퇴"], ["retire_age"]),
    (["나이"], ["age"]),
    (["연봉", "급여", "소득", "월급"], ["salary"]),
    (["적립금", "잔액", "모은돈"], ["balance"]),
    (["납입", "월납", "저축액"], ["monthly"]),
    (["이름", "호칭"], ["name"]),
]


def _done(state, text, t) -> bool:
    p = state["profile"]

    # 투자성향 다시
    if "성향" in t and _has(t, ["다시", "재진단", "수정", "변경", "바꾸", "바꿀"]):
        for k in ("q1", "q2", "q3", "score", "profile"):
            p.pop(k, None)
        _start_collect(state, ["q1", "q2", "q3"], mode="edit",
                       lead="투자성향 **3문항**만 다시 진단할게요.")
        return True

    # 항목 수정
    if _has(t, EDIT_VERBS) and not _has(t, ["넣으면", "하면?"]):
        for words, slots in EDIT_TARGETS:
            if _has(t, words):
                for s in slots:
                    p.pop(s, None)
                _start_collect(state, slots, mode="edit",
                               lead=f"**{SLOT_LABEL[slots[0]]}**만 다시 입력할게요. 나머지는 그대로 유지돼요.")
                return True

    # 적용
    if t in ("적용", "적용해줘", "적용할게", "반영", "반영해줘", "그걸로", "적용하기"):
        w = state.get("pending_whatif")
        if not w:
            _bot(state, "적용할 What-if 조건이 없어요. 먼저 ‘65세에 은퇴하면?’처럼 물어봐 주세요.", DONE_SUGGEST)
            return True
        p[w["key"]] = w["value"]
        state["pending_whatif"] = None
        _bot(state, f"✅ **{w['label']}**을(를) 프로필에 반영하고 리포트를 다시 계산했어요.")
        _report(state)
        return True

    # What-if: 은퇴 나이
    if "은퇴" in t and re.search(r"면|\?|라면|경우", text):
        v = parse_age(text)
        if v is not None:
            if v <= p["age"] or v > 80:
                _bot(state, f"⚠️ 은퇴 나이는 현재 나이({p['age']}세)보다 많고 80세 이하여야 해요.", DONE_SUGGEST)
                return True
            _whatif(state, "retire_age", v, f"{v}세 은퇴")
            return True

    # What-if: 월 납입액
    if _has(t, ["넣으면", "납입하면", "내면", "저축하면", "늘리면", "줄이면", "부으면"]):
        v = parse_money(text)
        if v is not None:
            capped, adjusted = fin.cap_monthly(v)
            note = f" (한도 초과로 월 {fin.won(capped)}으로 조정)" if adjusted else ""
            _whatif(state, "monthly", capped, f"월 {fin.won(capped)} 납입{note}")
            return True

    # 노후생활비 충족도
    if _has(t, ["생활비", "충분", "충족", "부족", "먹고살", "노후자금"]):
        _bot(state, adequacy_md(p, state["assumptions"]), ["월 100만원 넣으면?", "결과", "도움말"])
        return True

    # 결과 다시 보기
    if _has(t, ["결과", "리포트", "보고서", "요약"]):
        _report(state, again=True)
        return True

    # 새 상담 시작 버튼
    if _has(t, ["상담시작"]):
        _start_collect(state, SLOTS, mode="full")
        return True
    return False


def _whatif(state, key, value, label):
    p = state["profile"]
    a = state["assumptions"]
    alt = {**p, key: value}
    cur_s, alt_s = fin.summarize(p, a), fin.summarize(alt, a)
    cur_tc = fin.tax_credit(p["salary"], p["monthly"])
    alt_tc = fin.tax_credit(alt["salary"], alt["monthly"])

    def diff(x, y, fmt):
        d = y - x
        sign = "+" if d > 0 else ""
        return f"{sign}{fmt(d)}" if abs(d) > 0.05 else "변화 없음"

    rows = [
        ("은퇴 나이", f"{p['retire_age']}세", f"{alt['retire_age']}세", diff(p['retire_age'], alt['retire_age'], lambda d: f"{d:.0f}년")),
        ("월 납입액", fin.won(p["monthly"]), fin.won(alt["monthly"]), diff(p["monthly"], alt["monthly"], fin.won)),
        ("추천 TDF", f"TDF{cur_s.vintage}", f"TDF{alt_s.vintage}", ""),
        ("은퇴 시 적립금(기준)", fin.won(cur_s.final), fin.won(alt_s.final), diff(cur_s.final, alt_s.final, fin.won)),
        ("월 수령액(현재가치)", fin.won(cur_s.pv), fin.won(alt_s.pv), diff(cur_s.pv, alt_s.pv, fin.won)),
        ("연 세액공제", fin.won(cur_tc["credit"], 1), fin.won(alt_tc["credit"], 1),
         diff(cur_tc["credit"], alt_tc["credit"], lambda d: fin.won(d, 1))),
    ]
    table = "| 항목 | 현재 | What-if | 차이 |\n|---|---|---|---|\n" + \
            "\n".join(f"| {a_} | {b} | **{c}** | {d} |" for a_, b, c, d in rows)
    state["pending_whatif"] = {"key": key, "value": value, "label": label}
    _bot(state, f"### 🔍 What-if: {label}\n\n{table}\n\n이 조건을 프로필에 반영하려면 **적용**을 눌러 주세요.",
         ["적용", "결과", "노후생활비 충분할까?"], kind="whatif")


def _report(state, again=False):
    p = state["profile"]
    s = fin.summarize(p, state["assumptions"])
    state["report_ver"] += 1
    head = "다시 보여드릴게요. " if again else ""
    text = (f"### 🧭 {_name(state)} 맞춤 연금 설계 리포트\n\n"
            f"{head}추천 상품은 **TDF{s.vintage}**, 기준 시나리오 은퇴 시 적립금은 **{fin.won(s.final)}**, "
            f"월 수령액은 현재가치로 **{fin.won(s.pv)}**이에요. 아래 탭에서 자세히 확인하세요.")
    _bot(state, text, DONE_SUGGEST, kind="report", data={"ver": state["report_ver"]})


def adequacy_md(p: dict, assumptions: dict) -> str:
    a = fin.adequacy(p["age"], p["retire_age"], p["balance"], p["monthly"], p["profile"], assumptions)
    lines = [
        "### 🏠 노후생활비 충족도 (현재가치 기준)\n",
        f"예상 월 수령액은 현재가치로 **{fin.won(a['pv'])}**이에요.\n",
        "| 기준(개인·월) | 금액 | 충족률 |\n|---|---|---|",
        f"| 최소 생활비 | {fin.LIVING_MIN}만원 | {a['ratio_min'] * 100:.0f}% |",
        f"| 적정 생활비 | {fin.LIVING_ADEQUATE}만원 | **{a['ratio_adequate'] * 100:.0f}%** |\n",
    ]
    if a["ratio_adequate"] >= 1:
        lines.append("✅ 연금계좌만으로도 **적정 생활비 수준**을 채울 수 있어요!")
    elif a["need_adequate"] is not None:
        need = a["need_adequate"]
        lines.append(f"연금계좌만으로 적정 수준을 채우려면 **월 {fin.won(need)}** 납입이 필요해요. "
                     f"현재 월 {fin.won(a['current_monthly'])} → **{fin.won(a['extra_adequate'])}**을 더 넣으면 돼요.")
        if a["over_limit"]:
            lines.append("\n필요액이 납입한도(월 150만원)를 넘어요. **국민연금·퇴직금·ISA**를 함께 활용하는 "
                         "3층 연금 설계를 권해요.")
    lines.append("\n> 국민연금은 포함하지 않은 보수적 기준이에요. 출처: 국민연금연구원 「2024년 국민노후보장패널조사 제10차 부가조사」")
    return "\n".join(lines)


# ════════════════════════════════════════════════════════════
# 7. 조언 · 리포트 내보내기
# ════════════════════════════════════════════════════════════
def advice(p: dict, assumptions: dict) -> list[str]:
    tips = []
    tc = fin.tax_credit(p["salary"], p["monthly"])
    pay = fin.payout_plan(p["age"], p["retire_age"], p["balance"], p["monthly"],
                          p["profile"], p["salary"], assumptions)
    ad = fin.adequacy(p["age"], p["retire_age"], p["balance"], p["monthly"], p["profile"], assumptions)
    if p["salary"] <= 0:
        tips.append("근로소득이 없어 세액공제 혜택이 없어요. **ISA를 먼저** 활용하고, 만기 자금을 연금계좌로 옮기면 추가 공제를 받을 수 있어요.")
    elif tc["usage"] < 1:
        tips.append(f"IRP에 **월 {fin.won(tc['gap_monthly'])}**을 더 넣어 900만원을 채우면 연 세액공제가 "
                    f"{fin.won(tc['credit'], 1)} → **{fin.won(tc['max_credit'], 1)}**(+{fin.won(tc['extra_credit'], 1)})로 늘어요.")
    else:
        tips.append("세액공제 한도(900만원)를 모두 활용하고 있어요. 👍")
    if tc["non_deductible"] > 0:
        tips.append(f"연 {fin.won(tc['non_deductible'])}은 공제 한도를 넘는 납입이에요. 이 원금은 나중에 **비과세**로 인출돼요.")
    if pay["over_limit"]:
        tips.append(f"과세대상 연금이 연 {fin.won(pay['taxable_annual'])}로 **1,500만원 기준을 초과**해요. "
                    f"월 **{fin.won(pay['safe_monthly'])}** 이내로 나눠 받으면 {pay['low_rate'] * 100:.1f}% 저율을 유지할 수 있어요.")
    if p["retire_age"] < 55:
        tips.append("55세 전에 은퇴하더라도 연금계좌 **연금 개시는 만 55세 이후**로 잡아야 저율 과세를 받아요.")
    if ad["ratio_adequate"] < 1 and ad["need_adequate"] is not None:
        tips.append(f"적정 생활비 충족률은 {ad['ratio_adequate'] * 100:.0f}%예요. 월 {fin.won(ad['need_adequate'])} 납입 시 연금계좌만으로 적정 수준에 도달해요.")
    tips.append("같은 빈티지라도 **총보수**가 다르니, 온라인 클래스·TDF ETF처럼 저비용 상품을 비교해 보세요.")
    tips.append("DC·IRP 계좌는 **디폴트옵션**을 내 성향에 맞게 지정해 두세요.")
    return tips


def report_markdown(p: dict, assumptions: dict) -> str:
    s = fin.summarize(p, assumptions)
    tc = fin.tax_credit(p["salary"], p["monthly"])
    pay = fin.payout_plan(p["age"], p["retire_age"], p["balance"], p["monthly"],
                          p["profile"], p["salary"], assumptions)
    scen = {k: fin.final_balance(p["age"], p["retire_age"], p["balance"], p["monthly"], p["profile"], k)
            for k in fin.SCENARIOS}
    a = pay["assumptions"]
    lines = [
        "# 연금나침반 맞춤 연금 설계 리포트",
        f"생성일: {datetime.now():%Y-%m-%d %H:%M}\n",
        summary_table(p).replace("#### ", "## "),
        "\n## 1. 추천 TDF와 자산배분",
        f"- 추천 상품: **TDF{s.vintage}** (은퇴연도 {fin.CURRENT_YEAR + p['retire_age'] - p['age']}년, {p['profile']} 보정)",
        f"- 주식 비중: 현재 {s.equity_now:.0f}% → 은퇴 시 {s.equity_retire}% (은퇴 후 10년간 5%p 추가 감축)",
        "\n## 2. 은퇴 시 적립금 (3개 시나리오)",
        "| 시나리오 | 주식/채권 수익률 | 은퇴 시 적립금 |\n|---|---|---|",
    ]
    for k, (sr, br) in fin.SCENARIOS.items():
        lines.append(f"| {k} | {sr * 100:.1f}% / {br * 100:.1f}% | {fin.won(scen[k])} |")
    lines += [
        f"\n납입원금 합계: {fin.won(p['balance'] + p['monthly'] * 12 * (p['retire_age'] - p['age']))}",
        "\n## 3. 절세 전략",
        f"- 연 납입 {fin.won(tc['annual'])} → 연금저축 {fin.won(tc['pension_saving'])} · IRP {fin.won(tc['irp'])}",
        f"- 공제율 {tc['rate'] * 100:.1f}% · 연 세액공제 **{fin.won(tc['credit'], 1)}** (한도 활용률 {tc['usage'] * 100:.0f}%)",
        "\n## 4. 은퇴 후 수령",
        f"- 가정: 수령 {a['payout_years']}년 · 수령기 수익률 {a['payout_return']}% · 물가상승률 {a['inflation']}%",
        f"- 월 수령액(명목) **{fin.won(pay['nominal'])}** · 현재가치 {fin.won(pay['pv'])}",
        f"- 과세대상 연 {fin.won(pay['taxable_annual'])} → 적용 세율 {pay['applied_rate'] * 100:.1f}% · 세후 월 {fin.won(pay['after_tax'])}",
        "\n## 5. 체크포인트",
    ]
    lines += [f"- {t}" for t in advice(p, assumptions)]
    lines.append("\n---\n※ 본 리포트는 교육용 시뮬레이션이며 투자 권유가 아닙니다. 기대수익률은 장기 평균을 단순화한 가정치입니다.")
    return "\n".join(lines)


def transcript(state: dict) -> str:
    out = [f"연금나침반 대화 기록 ({datetime.now():%Y-%m-%d %H:%M})", "=" * 40]
    for m in state["messages"]:
        who = "나" if m["role"] == "user" else "연금나침반"
        out.append(f"[{who}]\n{m['content']}\n")
    return "\n".join(out)
