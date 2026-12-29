"""대본 읽기, 금지 문구 검사, 달러 → 원화 병기, 자막 단위 나누기."""
import re
from dataclasses import dataclass, field
from pathlib import Path

from .errors import PipelineError

BANNED = ["당신이 몰랐던 이야기"]

SMALL_UNITS = {"십": 10, "백": 100, "천": 1000}
BIG_UNITS = {"만": 10**4, "억": 10**8, "조": 10**12}
EN_UNITS = {"k": 10**3, "m": 10**6, "b": 10**9, "million": 10**6, "billion": 10**9}

_KO_AMOUNT = r"(?:\d[\d,]*(?:\.\d+)?|[십백천만억조])(?:\s?(?:\d[\d,]*(?:\.\d+)?|[십백천만억조]))*"
_DOLLAR = re.compile(
    r"\$\s?(?P<sym>\d[\d,]*(?:\.\d+)?(?:\s?[십백천만억조]+|\s?(?:million|billion|[KMBkmb])(?![A-Za-z]))?)(?:\s?달러)?"
    rf"|(?<![가-힣\d.,])(?P<ko>{_KO_AMOUNT})\s?달러"
)
# "수백만 달러", "삼백 달러"처럼 숫자로 바꿀 수 없어 사람이 봐야 하는 표현
_DOLLAR_VAGUE = re.compile(r"[수몇일이삼사오육칠팔구십백천만억조]*[십백천만억조][수몇일이삼사오육칠팔구십백천만억조\s]*달러")
_KRW_NEAR = re.compile(r"^[^.!?。]{0,8}?(?:한화|우리\s?돈|약|\()[^.!?。]{0,25}원|^[^\d.!?。]{0,6}\d[\d,.]*\s?[십백천만억조\d,\s]*원")

_MARKER = re.compile(r"^\s*\[\s*(?:이미지|장면|img|image)\s*[:：]\s*(.+?)\s*\]\s*", re.I)
_SCREEN = re.compile(r"^\s*\[\s*화면\s*[:：]\s*(.+?)\s*\]\s*")
_HEADER = re.compile(r"^\s*(제목|띠|부제)\s*[:：]\s*(.+?)\s*$")
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]")
_KRW_NOTE = re.compile(r"\(약[^)]*원\)")
_DEPENDENT = re.compile(r"(?:때|수|것|거|줄|적|뿐|만큼|채|듯|데)(?:[은는이가을를도만에로]|부터|까지|예요|이에요|죠)?[,.?!]*$")
NBSP = "\u00a0"


@dataclass
class Sentence:
    text: str
    paragraph: int
    image: str = ""  # 이 문장부터 바뀌는 이미지 (비어 있으면 그대로)
    screen: str = ""  # 이 문장부터 바뀌는 화면 위쪽 제목: 흰줄|빨간줄|작은 글씨


@dataclass
class Script:
    sentences: list = field(default_factory=list)
    title: str = ""
    label: str = ""  # 제목 위 빨간 띠
    subtitle: str = ""  # 제목 아래 작은 글씨

    @property
    def paragraphs(self):
        return self.sentences[-1].paragraph + 1 if self.sentences else 0


def read_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp949", "utf-16"):
        try:
            return raw.decode(enc)
        except UnicodeError:
            continue
    raise PipelineError(f"{path.name} 글자를 읽을 수 없어요. 메모장에서 UTF-8로 다시 저장해 주세요.")


def check_banned(label: str, text: str) -> None:
    """띄어쓰기나 문장부호를 바꿔 넣어도 잡아낸다."""
    def squash(s):
        return re.sub(r"[\W_]+", "", s)

    for phrase in BANNED:
        if squash(phrase) in squash(text):
            raise PipelineError(f'{label}에 금지 문구 "{phrase}"가 들어 있어요. 다른 문장으로 바꾼 뒤 다시 실행해 주세요.')


def parse_script(raw: str) -> Script:
    script = Script()
    paragraph, image, screen, started = 0, "", "", False
    for line in raw.splitlines():
        if not line.strip():
            if started:
                paragraph += 1
                started = False
            continue
        m = _HEADER.match(line)
        if m and not script.sentences:
            setattr(script, {"제목": "title", "띠": "label", "부제": "subtitle"}[m.group(1)], m.group(2))
            continue
        while True:
            if m := _MARKER.match(line):
                image = m.group(1)
            elif m := _SCREEN.match(line):
                screen = m.group(1)
            else:
                break
            line = line[m.end():]
        line = " ".join(_EMOJI.sub("", line).split())
        if not re.search(r"\w", line):
            continue
        for text in re.split(r"(?<=[.!?…。])[\"'”’)]*\s+", line):
            if re.search(r"\w", text):
                script.sentences.append(Sentence(text, paragraph, image, screen))
                image, screen, started = "", "", True
    if not script.sentences:
        raise PipelineError("script.txt에 읽을 대본이 없어요.")
    return script


# ---------- 달러 → 원화 ----------

def parse_amount(text: str) -> float:
    text = text.strip()
    m = re.fullmatch(r"([\d,.]+)\s?([A-Za-z]+)", text)
    if m:
        return float(m.group(1).replace(",", "")) * EN_UNITS[m.group(2).lower()]
    total = section = 0.0
    number = None
    for tok in re.findall(r"\d[\d,]*(?:\.\d+)?|[십백천만억조]", text):
        if tok in SMALL_UNITS:
            section += (1 if number is None else number) * SMALL_UNITS[tok]
            number = None
        elif tok in BIG_UNITS:
            total += ((section + (number or 0)) or 1) * BIG_UNITS[tok]
            section, number = 0.0, None
        else:
            number = float(tok.replace(",", ""))
    return total + section + (number or 0)


def format_krw(won: float) -> str:
    """앞 세 자리만 남겨 '약 1억 4,200만 원'처럼 읽기 쉽게."""
    n = int(round(won))
    if n >= 1000:
        step = 10 ** (len(str(n)) - 3)
        n = int(n / step + 0.5) * step
    if n >= 10**4:
        parts = []
        for name, size in (("조", 10**12), ("억", 10**8), ("만", 10**4)):
            q, n = divmod(n, size)
            if q:
                parts.append(f"{q:,}{name}")
        if n:
            parts.append(f"{n:,}")
        return f"약 {' '.join(parts)} 원"
    return f"약 {n:,}원"


def annotate_dollars(text: str, rate):
    """(원화가 병기된 문장, 직접 확인이 필요한 달러 표현들)"""
    todo, spans = [], []

    def repl(m):
        spans.append(m.span())
        if _KRW_NEAR.match(text[m.end():]):
            return m.group(0)
        if not rate:
            todo.append(m.group(0).strip())
            return m.group(0)
        krw = format_krw(parse_amount(m.group("sym") or m.group("ko")) * rate)
        return f"{m.group(0)}({krw})".replace(" ", NBSP)  # 금액이 두 자막으로 쪼개지지 않게

    out = _DOLLAR.sub(repl, text)
    for m in _DOLLAR_VAGUE.finditer(text):
        covered = any(a < m.end() and m.start() < b for a, b in spans)
        if not covered and not _KRW_NEAR.match(text[m.end():]):
            todo.append(m.group(0).strip())
    return out, todo


# ---------- 자막 단위 ----------

def weight(text: str) -> float:
    """읽는 데 걸리는 시간의 대략적 비율. 병기한 원화는 음성에 없으므로 뺀다."""
    text = _KRW_NOTE.sub("", text.replace(NBSP, " "))
    w = 0.0
    for ch in text:
        if "가" <= ch <= "힣":
            w += 1
        elif ch.isdigit():
            w += 1.6
        elif ch.isalpha():
            w += 0.6
        elif ch in "%$":
            w += 2
        elif ch in ",":
            w += 0.5
    return max(w, 0.5)


def _balance(words, n, max_len):
    """단어들을 n덩이로, 길이가 고르고 쉼표에서 끊기도록 나눈다."""
    target = (sum(map(len, words)) + len(words) - 1) / n
    pre = [0]
    for w in words:
        pre.append(pre[-1] + len(w) + 1)

    def cost(i, j):
        length = pre[j] - pre[i] - 1
        c = (length - target) ** 2 + 40 * max(0, length - max_len) ** 2
        if j < len(words) and words[j - 1][-1] in ",;:":
            c -= 12
        if i and _DEPENDENT.match(words[i]):
            c += 60  # "나왔을 / 때"처럼 앞말에 기대는 단어로 시작하지 않게
        return c

    best = [[(float("inf"), 0)] * (len(words) + 1) for _ in range(n + 1)]
    best[0][0] = (0.0, 0)
    for k in range(1, n + 1):
        for j in range(k, len(words) + 1):
            best[k][j] = min((best[k - 1][i][0] + cost(i, j), i) for i in range(k - 1, j))
    out, j = [], len(words)
    for k in range(n, 0, -1):
        i = best[k][j][1]
        out.append(" ".join(words[i:j]))
        j = i
    return out[::-1]


def split_caption(text: str, max_len: int):
    words = text.split(" ")
    max_len = max(max_len, *map(len, words))
    n = min(len(words), -(-len(text) // max_len))
    while True:
        chunks = _balance(words, n, max_len)
        if n >= len(words) or max(map(len, chunks)) <= max_len:
            return chunks
        n += 1


def display(text: str) -> str:
    """화면용: 덩이 끝의 쉼표·마침표는 떼고 물음표·느낌표는 남긴다."""
    return text.rstrip(" .,。") or text


def wrap_lines(text: str, font, max_width: float, max_lines: int, stroke: int = 0):
    """max_width 안에 들어가는 가장 적은 줄로 고르게 나눈다. 안 되면 None."""
    words = text.split(" ")
    for n in range(1, min(max_lines, len(words)) + 1):
        lines = _balance(words, n, 10**6)
        if all(font.getlength(x) + 2 * stroke <= max_width for x in lines):
            return lines
    return None
