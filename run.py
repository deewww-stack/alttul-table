#!/usr/bin/env python3
"""input/ 폴더의 대본·더빙·이미지로 유튜브 쇼츠/본편을 조립한다.

    python run.py                 config.json의 mode대로 (기본: shorts)
    python run.py --mode main     본편 16:9
    python run.py --mode both     쇼츠와 본편 둘 다
"""
import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SIZES = {"shorts": (1080, 1920), "main": (1920, 1080)}
THUMB_SIZES = {"shorts": (1080, 1920), "main": (1280, 720)}
CAPTION_CHARS = {"shorts": 18, "main": 34}
NAMES = {"shorts": "쇼츠", "main": "본편"}


def load_config():
    from pipeline.errors import PipelineError
    try:
        return json.loads((ROOT / "config.json").read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as e:
        raise PipelineError(f"config.json {e.lineno}번째 줄 근처에 오타가 있어요 (쉼표나 따옴표를 확인해 주세요).")


def parse_args():
    ap = argparse.ArgumentParser(description="유튜브 쇼츠·본편 자동 조립")
    ap.add_argument("--mode", choices=["shorts", "main", "both"], help="쇼츠 / 본편 / 둘 다")
    ap.add_argument("--title", help="썸네일 제목 ('|'로 줄바꿈 지정)")
    ap.add_argument("--thumbnail", help="썸네일에 쓸 이미지 파일 이름 (input/images 안)")
    ap.add_argument("--speed", type=float, help="배속 직접 지정 (예: 1.2)")
    ap.add_argument("--check", action="store_true", help="설치와 입력 파일만 점검")
    return ap.parse_args()


def build(mode, cfg, speed, script, files, title, thumb_image, ffmpeg, out_dir, thumb_name):
    from pipeline import audio, render, timing

    print(f"\n[{NAMES[mode]}] {speed:g}배속")
    news = cfg["style"] == "news"
    prefix = "news_" if news else ""
    font = ROOT / cfg["news_font" if news else "font"]
    with tempfile.TemporaryDirectory(prefix="yt_") as tmp:
        work = Path(tmp)
        voice = audio.prepare_voice(ffmpeg, files["audio"], speed, work)
        total = audio.duration(voice)
        clock = timing.SpeechClock(audio.find_silences(ffmpeg, voice, total), total)
        captions, spans, todo = timing.build_captions(script, clock, CAPTION_CHARS[mode], cfg["usd_krw"],
                                                      keep_periods=news)
        scenes, how = timing.plan_scenes(script, spans, files["images"], total)
        print(f"  길이 {total:.1f}초 · 자막 {len(captions)}개 · 장면 {len(scenes)}개 ({how})")
        if todo:
            print(f"  ! 원화가 빠진 달러 금액: {', '.join(dict.fromkeys(todo))}")
            print("    config.json의 usd_krw에 오늘 환율(예: 원/달러 숫자)을 넣으면 자막에 자동으로 붙어요."
                  if not cfg["usd_krw"] else "    자동 계산이 안 되는 표현이라 대본에 직접 적어 주세요.")
        if mode == "shorts" and total > 180:
            print("  ! 3분을 넘어서 유튜브가 쇼츠로 분류하지 않을 수 있어요.")

        cuts = [s for _, s, _ in scenes[1:]]
        lead = float(cfg["crossfade_seconds"]) / 2
        mixed = audio.mix(ffmpeg, voice, files["bgm"], files["sfx"], [max(0, c - lead) for c in cuts], total, cfg, work)
        timing.write_srt(captions, out_dir / f"{mode}.srt")
        headers = []
        if news:
            def layout(size):
                return render.NewsLayout(size, font)

            screens = [(t, x.screen) for x, (t, _) in zip(script.sentences, spans) if x.screen]
            if not screens or screens[0][0] > spans[0][0]:
                screens.insert(0, (0.0, "|".join(title.split("|")[:2])))
            screens[0] = (0.0, screens[0][1])
            headers = [(t, layout(SIZES[mode]).header(script.label, x, cfg["note"])) for t, x in screens]
            render.make_news_thumbnail(thumb_image or scenes[0][0], THUMB_SIZES[mode], layout(THUMB_SIZES[mode]).cover(
                script.label, title, script.subtitle, cfg["note"]), cfg, out_dir / thumb_name)
        else:
            render.make_thumbnail(thumb_image or scenes[0][0], title, THUMB_SIZES[mode], font, out_dir / thumb_name)
        render.Renderer(scenes, captions, total, SIZES[mode], cfg, font, int(cfg[f"{prefix}{mode}_caption_size"]),
                        float(cfg[f"{prefix}{mode}_caption_y"]), headers, news).encode(ffmpeg, mixed, out_dir / f"{mode}.mp4", work)
    for name in (f"{mode}.mp4", f"{mode}.srt", thumb_name):
        print(f"  → {out_dir / name}")


def main():
    from pipeline import checks, text
    from pipeline.errors import PipelineError

    args = parse_args()
    cfg = load_config()
    ffmpeg = checks.check_environment()
    files = checks.check_inputs(ROOT / "input")

    raw = text.read_text(files["script"])
    text.check_banned("대본(script.txt)", raw)
    script = text.parse_script(raw)
    title = args.title or cfg["title"] or script.title
    if not title:
        title = text.display(script.sentences[0].text)
        print(f"  ! 제목이 없어서 대본 첫 문장을 써요: {title}")
        print("    대본 맨 위에 '제목: …'을 적으면 그 문구로 바뀌어요.")
    text.check_banned("제목", title)
    text.check_banned("설정(config.json)의 note", cfg["note"])
    title, todo = text.annotate_dollars(title, cfg["usd_krw"])
    title = title.replace("(약\u00a0", " (약\u00a0")  # 썸네일에서는 괄호 앞에서 줄을 바꿀 수 있게
    if todo:
        print(f"  ! 제목의 달러 금액에 원화가 없어요: {', '.join(todo)}")

    thumb_image = None
    thumb_name = args.thumbnail or cfg["thumbnail_image"]
    if thumb_name:
        thumb_image = next((p for p in (ROOT / "input" / "images" / thumb_name, ROOT / "input" / thumb_name)
                            if p.is_file()), None)
        if not thumb_image:
            raise PipelineError(f"썸네일 이미지를 찾을 수 없어요: {thumb_name}")
    if args.speed and not 0.5 <= args.speed <= 2:
        raise PipelineError("배속은 0.5에서 2 사이로 넣어 주세요.")
    if args.check:
        print("\n준비 끝! python run.py 를 실행하면 영상이 만들어져요.")
        return

    mode = args.mode or cfg["mode"]
    if mode not in ("shorts", "main", "both"):
        raise PipelineError("config.json의 mode는 shorts, main, both 중 하나여야 해요.")
    out_dir = ROOT / "output"
    out_dir.mkdir(exist_ok=True)
    for m in ("main", "shorts") if mode == "both" else (mode,):
        build(m, cfg, args.speed or float(cfg[f"{m}_speed"]), script, files, title, thumb_image, ffmpeg, out_dir,
              "thumbnail_shorts.png" if mode == "both" and m == "shorts" else "thumbnail.png")
    print("\n완성!")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    from pipeline.errors import PipelineError
    try:
        main()
    except PipelineError as e:
        sys.exit(f"\n[중단] {e}")
    except KeyboardInterrupt:
        sys.exit("\n[중단] 사용자가 멈췄어요.")
