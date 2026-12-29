"""대본과 음성을 맞춰 자막 시각과 장면 전환 시각을 정한다.

음성 인식 없이, 글자 수 비율과 실제 쉬는 구간을 함께 써서 추정한다.
"""
import bisect
import math
from dataclasses import dataclass

from .errors import PipelineError
from .text import annotate_dollars, display, split_caption, weight


@dataclass
class Caption:
    start: float
    end: float
    text: str


class SpeechClock:
    """실제 시각 ↔ 쉬는 구간을 뺀 '말한 시간'."""

    def __init__(self, silences, total):
        self.silences, self.total = silences, total
        self.spans, t = [], 0.0
        for a, b in silences:
            if a > t:
                self.spans.append((t, a))
            t = b
        if t < total:
            self.spans.append((t, total))
        if not self.spans:
            self.spans = [(0.0, total)]
        self.acc = [0.0]
        for a, b in self.spans:
            self.acc.append(self.acc[-1] + b - a)
        self.speech = self.acc[-1]

    def to_speech(self, t):
        i = max(0, bisect.bisect_right([a for a, _ in self.spans], t) - 1)
        a, b = self.spans[i]
        return self.acc[i] + max(0.0, min(t, b) - a)

    def to_real(self, s):
        i = min(max(0, bisect.bisect_right(self.acc, s) - 1), len(self.spans) - 1)
        a, b = self.spans[i]
        return min(b, a + s - self.acc[i])


def sentence_spans(weights, clock: SpeechClock):
    """문장 경계를 쉬는 구간에 붙이되, 문장 길이 비율에서 덜 벗어나는 조합을 고른다."""
    rate = clock.speech / sum(weights)
    gaps = [(clock.to_speech((a + b) / 2), a, b) for a, b in clock.silences
            if a > 0.05 and b < clock.total - 0.05]
    window = max(2.5, clock.speech * 0.06)
    # 후보: (말한 시간, 앞 문장 끝, 다음 문장 시작, 벌점)
    first = clock.spans[0][0]
    layers, acc = [[(0.0, first, first, 0.0)]], 0.0
    for w in weights[:-1]:
        acc += w * rate
        t = clock.to_real(acc)
        layer = [(acc, t, t, 1.5)]
        layer += [(s, a, b, math.exp(-(b - a) / 0.25)) for s, a, b in gaps if abs(s - acc) <= window]
        layers.append(layer)
    last = clock.spans[-1][1]
    layers.append([(clock.speech, last, last, 0.0)])

    costs, back = [0.0], []
    for k, w in enumerate(weights, 1):
        expect, new, links = w * rate, [], []
        for s, _, _, penalty in layers[k]:
            best = (float("inf"), 0)
            for i, prev in enumerate(layers[k - 1]):
                d = s - prev[0]
                if d >= expect * 0.3:
                    best = min(best, (costs[i] + 4 * (d - expect) ** 2 / (expect + 0.5), i))
            new.append(best[0] + penalty)
            links.append(best[1])
        costs = new
        back.append(links)
    path, i = [], 0
    for k in range(len(weights), 0, -1):
        path.append(layers[k][i])
        i = back[k - 1][i]
    path.append(layers[0][0])
    path.reverse()
    return [(path[k][2], path[k + 1][1]) for k in range(len(weights))]


def build_captions(script, clock, max_len, usd_krw, keep_periods=False):
    """(자막 목록, 문장별 시작·끝, 확인이 필요한 달러 표현)"""
    spans = sentence_spans([weight(s.text) for s in script.sentences], clock)
    captions, todo = [], []
    for sent, (start, end) in zip(script.sentences, spans):
        text, unresolved = annotate_dollars(sent.text, usd_krw)
        todo += unresolved
        chunks = split_caption(text, max_len)
        ws = [weight(c) for c in chunks]
        s0, s1 = clock.to_speech(start), clock.to_speech(end)
        edges, acc = [start], 0.0
        for w in ws[:-1]:
            acc += w
            t = clock.to_real(s0 + (s1 - s0) * acc / sum(ws))
            near = [b for a, b in clock.silences if start < a and b < end and abs((a + b) / 2 - t) < 0.35]
            edges.append(max(edges[-1] + 0.05, min(near, key=lambda b: abs(b - t)) if near else t))
        edges.append(max(end, edges[-1] + 0.05))
        captions += [Caption(a, b, c if keep_periods else display(c)) for a, b, c in zip(edges, edges[1:], chunks)]
    for cur, nxt in zip(captions, captions[1:]):
        # 짧은 쉼에서는 자막이 깜빡이지 않게 이어 붙인다
        if nxt.start - cur.end < 0.6 or cur.end > nxt.start:
            cur.end = nxt.start
    return captions, spans, todo


def _find_image(name, images):
    for test in (lambda p: p.name.lower() == name.lower(),
                 lambda p: p.stem.lower() == name.lower(),
                 lambda p: name.isdigit() and p.stem.isdigit() and int(p.stem) == int(name)):
        for p in images:
            if test(p):
                return p
    raise PipelineError(f"대본의 [이미지: {name}]에 해당하는 파일이 input/images에 없어요.")


def plan_scenes(script, spans, images, total):
    """[(이미지, 시작, 끝)]와 배치 방식 설명."""
    starts = []
    if any(s.image for s in script.sentences):
        how = "대본의 [이미지: …] 표시대로"
        for s, (t, _) in zip(script.sentences, spans):
            if s.image:
                starts.append((_find_image(s.image, images), t))
    elif len(images) > 1 and script.paragraphs == len(images):
        how = "대본 문단마다 한 장씩"
        seen = set()
        for s, (t, _) in zip(script.sentences, spans):
            if s.paragraph not in seen:
                seen.add(s.paragraph)
                starts.append((images[s.paragraph], t))
    else:
        how = "음성 길이에 맞춰 균등하게"
        starts = [(p, total * i / len(images)) for i, p in enumerate(images)]
    starts[0] = (starts[0][0], 0.0)
    ends = [t for _, t in starts[1:]] + [total]
    return [(p, t, e) for (p, t), e in zip(starts, ends)], how


def write_srt(captions, path):
    def stamp(t):
        ms = round(t * 1000)
        return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"

    blocks = [f"{i}\n{stamp(c.start)} --> {stamp(c.end)}\n{c.text}\n" for i, c in enumerate(captions, 1)]
    path.write_text("\n".join(blocks).replace("\u00a0", " "), encoding="utf-8")
