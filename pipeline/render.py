"""Ken Burns 프레임 렌더링, 자막 번인, 인코딩, 썸네일."""
import bisect
import os
import subprocess
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from .errors import PipelineError
from .text import wrap_lines

WHITE, YELLOW, BLACK = (255, 255, 255), (255, 228, 0), (0, 0, 0)


def fit_image(path, size):
    """화면을 꽉 채운다. 절반 넘게 잘려 나갈 이미지는 흐린 배경 위에 통째로 얹는다."""
    try:
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im)
            if im.mode in ("RGBA", "LA", "P"):
                im = im.convert("RGBA")
                im = Image.alpha_composite(Image.new("RGBA", im.size, "white"), im)
            im = im.convert("RGB")
    except (OSError, ValueError) as e:
        raise PipelineError(f"이미지를 열 수 없어요: {path.name} ({e})")
    ratio = (im.width / im.height) / (size[0] / size[1])
    cover = ImageOps.fit(im, size, Image.LANCZOS)
    if min(ratio, 1 / ratio) >= 0.5:
        return cover
    small = cover.resize((size[0] // 8, size[1] // 8)).filter(ImageFilter.GaussianBlur(8))
    canvas = small.resize(size, Image.BICUBIC).point(lambda v: int(v * 0.55))
    inner = ImageOps.contain(im, size, Image.LANCZOS)
    canvas.paste(inner, ((size[0] - inner.width) // 2, (size[1] - inner.height) // 2))
    return canvas


def text_image(lines, font, stroke, colors):
    """줄마다 가운데 정렬한 글씨 + 검은 테두리 (투명 배경)."""
    asc, desc = font.getmetrics()
    step = int((asc + desc) * 1.02)
    w = int(max(font.getlength(x) for x in lines)) + 2 * stroke + 4
    im = Image.new("RGBA", (w, step * len(lines) + 2 * stroke), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    # 테두리를 모두 먼저 그려야 윗줄 글씨를 덮지 않는다
    for fill, width in ((BLACK, stroke), (None, 0)):
        for i, line in enumerate(lines):
            color = fill or colors[i]
            d.text((w / 2, stroke + i * step + asc), line, font=font, anchor="ms",
                   fill=color, stroke_width=width, stroke_fill=color)
    return im


def darken(im, amount):
    return im.point(lambda v: int(v * (1 - amount))) if amount else im


class NewsLayout:
    """도파민 잡학사전 채널 형식: 빨간 띠, 흰색·빨간색 제목, 작은 회색 글씨.

    숫자는 1080x1920 화면 기준 좌표다. 가로 화면에서는 높이에 맞춰 줄인다.
    """

    RED, GRAY = (226, 64, 58), (226, 226, 230)

    def __init__(self, size, bold):
        self.size, self.bold = size, str(bold)
        self.im = Image.new("RGBA", size, (0, 0, 0, 0))
        self.tall = size[1] > size[0]

    def _line(self, text, y, px, color, stroke, limit=0.96, x=None):
        w = self.size[0]
        f = ImageFont.truetype(self.bold, max(10, int(px)))
        while f.size > 10 and f.getlength(text) + 2 * stroke * f.size > w * limit:
            f = ImageFont.truetype(self.bold, f.size - 1)
        width = max(1, round(f.size * stroke))
        d = ImageDraw.Draw(self.im)
        pos, anchor = ((w / 2, y), "mm") if x is None else ((x, y), "rm")
        if stroke:
            glow = Image.new("RGBA", self.size, (0, 0, 0, 0))
            ImageDraw.Draw(glow).text(pos, text, font=f, anchor=anchor, fill=(0, 0, 0, 170),
                                      stroke_width=width * 2, stroke_fill=(0, 0, 0, 170))
            self.im.alpha_composite(glow.filter(ImageFilter.GaussianBlur(width)))
            d.text(pos, text, font=f, anchor=anchor, fill=BLACK, stroke_width=width, stroke_fill=BLACK)
        # 채널 글씨처럼 획을 살짝 더 두껍게
        d.text(pos, text, font=f, anchor=anchor, fill=color, stroke_width=round(f.size * 0.022) if stroke else 0,
               stroke_fill=color)
        return f

    def _band(self, text, y, px, tall, pad, u):
        f = ImageFont.truetype(self.bold, max(10, int(px)))
        while f.size > 10 and f.getlength(text) + 2 * pad > self.size[0] * 0.98:
            f = ImageFont.truetype(self.bold, f.size - 1)
        half = f.getlength(text) / 2 + pad
        ImageDraw.Draw(self.im).rectangle((self.size[0] / 2 - half, y - tall / 2, self.size[0] / 2 + half, y + tall / 2),
                                          fill=self.RED, outline=(240, 200, 196), width=max(1, round(1.5 * u)))
        self._line(text, y, f.size, WHITE, 0.07, 1.0)

    def header(self, label, screen, note):
        """영상이 나오는 동안 위쪽에 떠 있는 제목."""
        u = self.size[1] / 1920
        if label:
            self._band(label, 334 * u, 46 * u, 88 * u, 56 * u, u)
        parts = [x.strip() for x in screen.split("|")]
        for text, (y, px, color) in zip(parts, ((480, 108, WHITE), (622, 112, self.RED), (726, 50, self.GRAY))):
            if text:
                self._line(text, y * u, px * u, color, 0.085, 0.88)
        if note:
            self._line(note, 1467 * u, 30 * u, self.GRAY, 0.09, x=self.size[0] * 0.948)
        return self.im

    def cover(self, label, title, subtitle, note):
        """채널 목록에 보이는 썸네일."""
        h = self.size[1]
        u, top = (h / 1920, 0) if self.tall else (h / 1290, 140)
        if label:
            self._band(label, (282 - top) * u, 62 * u, 106 * u, 70 * u, u)
        lines = [x.strip() for x in title.split("|") if x.strip()]
        if len(lines) == 1:
            f = ImageFont.truetype(self.bold, int(150 * u))
            lines = wrap_lines(lines[0], f, self.size[0] * 0.94, 3, 10) or lines
        pitch = min(217, 660 / len(lines))
        for i, line in enumerate(lines):
            color = WHITE if i == 0 and len(lines) > 1 else self.RED
            self._line(line, (455 + i * pitch - top) * u, min(148 if i == 0 else 154, pitch * 0.75) * u, color, 0.05, 0.97)
        for i, line in enumerate(x.strip() for x in subtitle.split("|")[:2] if x.strip()):
            self._line(line, (1175 + i * 103 - top) * u, 66 * u, WHITE, 0.07, 0.95)
        if note:
            self._line(note, (h * 0.864 if self.tall else h * 0.965), 36 * u * (1 if self.tall else 0.7),
                       (150, 150, 155), 0, x=self.size[0] * 0.995)
        return self.im


def shade_edges(im):
    """제목과 자막이 놓이는 위아래를 더 어둡게."""
    w, h = im.size
    ramp = Image.new("L", (1, h))
    for y in range(h):
        p = y / h
        ramp.putpixel((0, y), int(255 * max(0.0, 0.62 * (1 - p / 0.5), 0.7 * (p - 0.62) / 0.38)))
    im.paste(BLACK, (0, 0), ramp.resize((w, h)))
    return im


class Renderer:
    def __init__(self, scenes, captions, total, size, cfg, font_path, caption_size, caption_y, headers=(), news=False):
        self.scenes, self.captions, self.size, self.total = scenes, captions, size, total
        self.fps = int(cfg["fps"])
        self.zoom = max(1.0, float(cfg["zoom"]))
        shortest = min(e - s for _, s, e in scenes)
        self.half = max(0.0, min(float(cfg["crossfade_seconds"]) / 2, shortest / 3))
        self.font_path, self.caption_size, self.caption_y = str(font_path), caption_size, caption_y
        self.starts = [s for _, s, _ in scenes]
        self.cap_starts = [c.start for c in captions]
        self.canvas = tuple(int(v * self.zoom * 1.05) for v in size)
        self.base = lru_cache(maxsize=4)(lambda p: darken(fit_image(p, self.canvas), float(cfg["darken"]) if news else 0))
        self.headers = list(headers)  # [(시작 시각, 투명 배경 이미지)]
        self.header_starts = [t for t, _ in self.headers]
        self.news = news
        if news:
            self.edges = shade_edges(Image.new("RGB", size, "white")).convert("L")
        self.caption = lru_cache(maxsize=8)(self._caption)

    def _caption(self, i):
        text, fs = self.captions[i].text, self.caption_size
        while True:
            font, stroke = ImageFont.truetype(self.font_path, fs), max(4, fs // 11)
            lines = wrap_lines(text, font, self.size[0] * 0.88, 1 if self.news else 2, stroke)
            if lines or fs <= 24:
                break
            fs -= 4
        im = text_image(lines or [text], font, stroke,
                        [NewsLayout.GRAY if self.news else WHITE] * len(lines or [text]))
        x = (self.size[0] - im.width) // 2
        y = min(int(self.size[1] * self.caption_y - im.height / 2), self.size[1] - im.height - 20)
        return im, (x, y)

    def scene_frame(self, i, t):
        path, start, end = self.scenes[i]
        p = (t - start + self.half) / (end - start + 2 * self.half)
        p = min(1.0, max(0.0, p))
        p = 0.7 * p + 0.3 * p * p * (3 - 2 * p)  # 시작과 끝을 살짝 부드럽게
        if i % 2:
            p = 1 - p  # 짝수 번째 장면은 줌아웃
        z = 1 + (self.zoom - 1) * p
        cw, ch = self.canvas
        w, h = cw / z, ch / z
        # 확대되면서 중심도 조금씩 옮겨 가게 한다
        fx, fy = ((0.62, 0.42), (0.38, 0.45), (0.5, 0.35), (0.5, 0.6))[i % 4]
        x, y = (cw - w) * fx, (ch - h) * fy
        return self.base(path).resize(self.size, Image.BICUBIC, box=(x, y, x + w, y + h))

    def frame(self, n):
        t = n / self.fps
        i = max(0, bisect.bisect_right(self.starts, t) - 1)
        _, start, end = self.scenes[i]
        im = self.scene_frame(i, t)
        if self.half:
            if i + 1 < len(self.scenes) and t > end - self.half:
                im = Image.blend(im, self.scene_frame(i + 1, t), (t - end + self.half) / (2 * self.half))
            elif i > 0 and t < start + self.half:
                im = Image.blend(self.scene_frame(i - 1, t), im, (t - start + self.half) / (2 * self.half))
        if self.news:
            im = Image.composite(im, Image.new("RGB", self.size), self.edges)
            h = bisect.bisect_right(self.header_starts, t) - 1
            if h >= 0:
                im.paste(self.headers[h][1], (0, 0), self.headers[h][1])
        c = bisect.bisect_right(self.cap_starts, t) - 1
        if c >= 0 and t < self.captions[c].end:
            cap, pos = self.caption(c)
            im.paste(cap, pos, cap)
        return im.tobytes()

    def encode(self, ffmpeg, audio, out, work):
        frames = max(1, round(self.total * self.fps))
        tmp, log_path = out.with_name(out.stem + ".tmp.mp4"), work / "encode.log"
        cmd = [ffmpeg, "-hide_banner", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
               "-s", f"{self.size[0]}x{self.size[1]}", "-r", str(self.fps), "-i", "-", "-i", str(audio),
               "-map", "0:v", "-map", "1:a", "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
               "-c:v", "libx264", "-preset", "fast", "-crf", "19",
               "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
               "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(tmp)]
        workers = max(2, os.cpu_count() or 2)
        began, done = time.time(), False
        try:
            with open(log_path, "wb") as log, ThreadPoolExecutor(workers) as pool:
                proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=log, stderr=log)
                try:
                    queue, sent = deque(), 0
                    for n in range(frames):
                        queue.append(pool.submit(self.frame, n))
                        if len(queue) >= workers * 2 or n == frames - 1:
                            while queue and (len(queue) >= workers * 2 or n == frames - 1):
                                proc.stdin.write(queue.popleft().result())
                                sent += 1
                                if sent % self.fps == 0 or sent == frames:
                                    left = (time.time() - began) / sent * (frames - sent)
                                    print(f"\r  렌더링 {sent * 100 // frames:3}%  남은 시간 약 {left:4.0f}초 ",
                                          end="", flush=True)
                    proc.stdin.close()
                    done = proc.wait() == 0
                except OSError:
                    pass  # FFmpeg가 먼저 멈춘 경우: 아래에서 로그를 보여 준다
                finally:
                    for f in queue:
                        f.cancel()
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait()
            print()
            if not done:
                tail = log_path.read_text("utf-8", "replace").splitlines()[-8:]
                raise PipelineError("영상 인코딩에 실패했어요:\n" + "\n".join(tail))
            try:
                os.replace(tmp, out)
            except PermissionError:
                raise PipelineError(f"{out.name}이 다른 프로그램에서 열려 있어요. 닫고 다시 실행해 주세요.")
        finally:
            if tmp.exists():
                tmp.unlink()


def _save_thumbnail(im, out):
    im.save(out, optimize=True)
    if out.stat().st_size > 2_000_000:
        im.save(out.with_suffix(".jpg"), quality=92)
        print(f"  {out.name}가 2MB를 넘어요. 업로드가 막히면 같이 만든 {out.with_suffix('.jpg').name}를 쓰세요.")


def make_news_thumbnail(image, size, cover, cfg, out):
    im = darken(shade_edges(fit_image(image, size)), min(0.9, float(cfg["darken"]) + 0.3))
    im.paste(cover, (0, 0), cover)
    _save_thumbnail(im, out)


def make_thumbnail(image, title, size, font_path, out):
    im = fit_image(image, size)
    w, h = size
    band = 0.62 if w > h else 0.45
    # 글씨 뒤쪽만 어둡게 깔아 읽기 쉽게
    shade = Image.linear_gradient("L").resize(size).point(lambda v: int(v * 0.65))
    im.paste(BLACK, (0, 0), shade)

    manual = [x.strip() for x in title.split("|") if x.strip()]
    best = None
    for fs in range(int(h * (0.30 if w > h else 0.16)), 30, -4):
        font, stroke = ImageFont.truetype(str(font_path), fs), max(6, fs // 10)
        if len(manual) > 1:
            lines = manual if all(font.getlength(x) + 2 * stroke <= w * 0.94 for x in manual) else None
        else:
            lines = wrap_lines(manual[0], font, w * 0.94, 3 if w > h else 4, stroke)
        if lines and sum(font.getmetrics()) * 1.02 * len(lines) + 2 * stroke <= h * band:
            best = lines, font, stroke
            break
    if not best:
        raise PipelineError("썸네일 제목이 너무 길어요. config.json의 title을 줄여 주세요.")
    lines, font, stroke = best
    colors = [WHITE] * len(lines)
    if len(lines) > 1:
        colors[-1] = YELLOW
    txt = text_image(lines, font, stroke, colors)
    y = h - txt.height - int(h * 0.04) if w > h else int(h * 0.62 - txt.height / 2)
    im.paste(txt, ((w - txt.width) // 2, y), txt)
    _save_thumbnail(im, out)
