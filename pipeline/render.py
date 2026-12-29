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


class Renderer:
    def __init__(self, scenes, captions, total, size, cfg, font_path, caption_size, caption_y):
        self.scenes, self.captions, self.size, self.total = scenes, captions, size, total
        self.fps = int(cfg["fps"])
        self.zoom = max(1.0, float(cfg["zoom"]))
        shortest = min(e - s for _, s, e in scenes)
        self.half = max(0.0, min(float(cfg["crossfade_seconds"]) / 2, shortest / 3))
        self.font_path, self.caption_size, self.caption_y = str(font_path), caption_size, caption_y
        self.starts = [s for _, s, _ in scenes]
        self.cap_starts = [c.start for c in captions]
        self.canvas = tuple(int(v * self.zoom * 1.05) for v in size)
        self.base = lru_cache(maxsize=4)(lambda p: fit_image(p, self.canvas))
        self.caption = lru_cache(maxsize=8)(self._caption)

    def _caption(self, i):
        text, fs = self.captions[i].text, self.caption_size
        while True:
            font, stroke = ImageFont.truetype(self.font_path, fs), max(4, fs // 11)
            lines = wrap_lines(text, font, self.size[0] * 0.88, 2, stroke)
            if lines or fs <= 24:
                break
            fs -= 4
        im = text_image(lines or [text], font, stroke, [WHITE] * len(lines or [text]))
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
    im.save(out, optimize=True)
    if out.stat().st_size > 2_000_000:
        im.save(out.with_suffix(".jpg"), quality=92)
        print(f"  {out.name}가 2MB를 넘어요. 업로드가 막히면 같이 만든 {out.with_suffix('.jpg').name}를 쓰세요.")
