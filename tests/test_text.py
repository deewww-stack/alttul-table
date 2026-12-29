import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline.errors import PipelineError
from pipeline.text import annotate_dollars, check_banned, parse_script, split_caption
from pipeline.timing import SpeechClock, sentence_spans


def won(s, rate=1000):
    return annotate_dollars(s, rate)[0].replace("\u00a0", " ")


@pytest.mark.parametrize("src,out", [
    ("100달러를 냈다", "100달러(약 10만 원)를 냈다"),
    ("3억 5천만 달러였다", "3억 5천만 달러(약 3,500억 원)였다"),
    ("1만 2천 달러", "1만 2천 달러(약 1,200만 원)"),
    ("백만 달러짜리", "백만 달러(약 10억 원)짜리"),
    ("$1.5 million 투자", "$1.5 million(약 15억 원) 투자"),
    ("$20만 벌었다", "$20만(약 2억 원) 벌었다"),
    ("$1,250이다", "$1,250(약 125만 원)이다"),
    ("0.5달러", "0.5달러(약 500원)"),
])
def test_krw(src, out):
    assert won(src) == out


@pytest.mark.parametrize("src", ["100달러(약 14만 원)를", "100달러, 한화 약 14만 원", "100달러, 우리 돈 14만 원", "달러 환율이 올랐다",
                                 "5천 달러, 한 670만 원", "2만 4천 달러, 3,200만 원이"])
def test_krw_untouched(src):
    assert annotate_dollars(src, 1000) == (src, [])


def test_krw_needs_human():
    assert annotate_dollars("100달러", None)[1] == ["100달러"]
    assert annotate_dollars("수백만 달러", 1000)[1] == ["수백만 달러"]
    assert annotate_dollars("삼백 달러", 1000)[1] == ["삼백 달러"]


@pytest.mark.parametrize("s", ["당신이 몰랐던 이야기", "당신이몰랐던 이야기!", "당신이\n몰랐던, 이야기"])
def test_banned(s):
    with pytest.raises(PipelineError):
        check_banned("제목", s)


def test_parse():
    s = parse_script("띠: 1963년\n제목: 라면값\n부제: 가|나\n\n[이미지: 1.png] [화면: 가|나] 첫 문장이다. 3.5배 올랐다!\n둘째\n\n\n[장면: 2]\n마지막 😀\n")
    assert (s.title, s.label, s.subtitle) == ("라면값", "1963년", "가|나")
    assert [x.screen for x in s.sentences] == ["가|나", "", "", ""]
    assert [(x.text, x.paragraph, x.image) for x in s.sentences] == [
        ("첫 문장이다.", 0, "1.png"), ("3.5배 올랐다!", 0, ""), ("둘째", 0, ""), ("마지막", 1, "2")]


def test_split_keeps_text():
    t = "그런데 말이죠, 이 라면 한 봉지가 처음 나왔을 때는 겨우 십 원이었습니다"
    parts = split_caption(t, 18)
    assert " ".join(parts) == t and max(map(len, parts)) <= 18


def test_split_keeps_money_and_dependent_words_together():
    text, _ = annotate_dollars("그런데 사장님은 정부에서 5만 달러를 빌려서 기계를 들여왔어요", 1400)
    parts = split_caption(text, 18)
    assert any("5만\u00a0달러(약\u00a07,000만\u00a0원)를" in p for p in parts) and len(parts) <= 4
    assert not any(p.startswith("때") for p in split_caption("라면 한 봉지가 처음 나왔을 때 얼마였는지 아세요?", 18))


def test_sentence_boundary_prefers_real_pause():
    # 비율로는 5초지만 실제 쉼은 4.4~5.0초
    spans = sentence_spans([10, 10], SpeechClock([(4.4, 5.0)], 10.0))
    assert spans == [(0.0, 4.4), (5.0, 10.0)]
