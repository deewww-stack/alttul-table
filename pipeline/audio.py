"""나레이션 배속·음량 정리, 쉬는 구간 찾기, BGM/효과음 믹싱."""
import re
import subprocess
import wave
from pathlib import Path

from .errors import PipelineError

RATE = 48000
FRAME = 4  # 16bit 스테레오 한 샘플의 바이트 수
VOICE_LUFS = -15.0


def ff(ffmpeg, *args):
    r = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-y", *map(str, args)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode:
        raise PipelineError("FFmpeg 처리 중 오류가 났어요:\n" + "\n".join(r.stderr.splitlines()[-8:]))
    return r.stderr


def to_wav(ffmpeg, src, dst, filters="anull"):
    ff(ffmpeg, "-i", src, "-vn", "-af", filters, "-ar", RATE, "-ac", 2, "-c:a", "pcm_s16le", dst)


def duration(wav_path) -> float:
    with wave.open(str(wav_path)) as w:
        return w.getnframes() / w.getframerate()


def loudness(ffmpeg, path) -> float:
    """전체 평균 음량(LUFS)."""
    log = ff(ffmpeg, "-i", path, "-vn", "-af", "ebur128", "-f", "null", "-")
    hits = re.findall(r"I:\s+(-?[\d.]+|-inf) LUFS", log)
    return float(hits[-1]) if hits else -70.0


def peak(ffmpeg, path) -> float:
    m = re.search(r"max_volume: (-?[\d.]+) dB", ff(ffmpeg, "-i", path, "-vn", "-af", "volumedetect", "-f", "null", "-"))
    return float(m.group(1)) if m else -91.0


def prepare_voice(ffmpeg, src, speed, work: Path):
    """배속을 적용하고 유튜브에 맞는 음량으로 맞춘 나레이션 WAV를 만든다."""
    raw, out = work / "voice_raw.wav", work / "voice.wav"
    to_wav(ffmpeg, src, raw, f"atempo={speed}")
    if duration(raw) < 1:
        raise PipelineError("audio 파일이 1초보다 짧아요. 더빙 파일을 확인해 주세요.")
    level = loudness(ffmpeg, raw)
    if level <= -60:
        raise PipelineError("audio 파일에서 목소리가 들리지 않아요. 더빙 파일을 확인해 주세요.")
    to_wav(ffmpeg, raw, out, f"volume={VOICE_LUFS - level:.2f}dB,alimiter=limit=0.89:level=disabled")
    return out


def find_silences(ffmpeg, wav_path, total):
    log = ff(ffmpeg, "-i", wav_path, "-af", "silencedetect=noise=-38dB:d=0.12", "-f", "null", "-")
    out, start = [], None
    for kind, value in re.findall(r"silence_(start|end): (-?[\d.]+)", log):
        if kind == "start":
            start = max(0.0, float(value))
        elif start is not None:
            out.append((start, min(total, float(value))))
            start = None
    if start is not None:
        out.append((start, total))
    return out


def _sfx_track(ffmpeg, files, cuts, total, peak_db, work: Path):
    """장면 전환 시각마다 효과음을 차례로 돌려 가며 놓은 트랙."""
    clips = []
    for i, f in enumerate(files):
        level = peak(ffmpeg, f)
        if level <= -60:
            print(f"  ! {f.name}: 소리가 거의 없어서 건너뛰어요")
            continue
        clip = work / f"sfx_{i}.wav"
        trim = "silenceremove=start_periods=1:start_threshold=-50dB,atrim=0:1.5,afade=t=out:st=1.1:d=0.4"
        to_wav(ffmpeg, f, clip, f"{trim},volume={peak_db - level:.2f}dB")
        with wave.open(str(clip)) as w:
            data = w.readframes(w.getnframes())
        if data:
            clips.append(data)
    if not clips:
        return None
    track = bytearray(int(total * RATE) * FRAME)
    for i, t in enumerate(cuts):
        pos = int(max(0, t) * RATE) * FRAME
        end = int(cuts[i + 1] * RATE) * FRAME if i + 1 < len(cuts) else len(track)
        data = clips[i % len(clips)][: max(0, min(end, len(track)) - pos)]
        track[pos:pos + len(data)] = data
    out = work / "sfx.wav"
    with wave.open(str(out), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(track)
    return out


def mix(ffmpeg, voice, bgm, sfx, cuts, total, cfg, work: Path):
    inputs, chains, labels = ["-i", voice], [], ["[0:a]"]
    if bgm:
        below = max(18.0, float(cfg["bgm_below_voice_db"]))
        level = loudness(ffmpeg, bgm)
        if level <= -60:
            print("  ! bgm 소리가 거의 없어서 빼고 만들어요")
        else:
            gain = loudness(ffmpeg, voice) - below - level
            fade = min(2.0, total / 4)
            chains.append(f"[1:a]aresample={RATE},volume={gain:.2f}dB,atrim=0:{total:.3f},"
                          f"afade=t=in:d=0.5,afade=t=out:st={total - fade:.3f}:d={fade:.3f}[bgm]")
            inputs += ["-stream_loop", -1, "-i", bgm]
            labels.append("[bgm]")
            print(f"  BGM: 나레이션보다 {below:g}dB 작게")
    track = _sfx_track(ffmpeg, sfx, cuts, total, min(-12.0, float(cfg["sfx_peak_db"])), work) if sfx and cuts else None
    if track:
        labels.append(f"[{inputs.count('-i')}:a]")
        inputs += ["-i", track]
        print(f"  효과음: 장면 전환 {len(cuts)}곳")
    if len(labels) == 1:
        return voice
    chains.append(f"{''.join(labels)}amix=inputs={len(labels)}:duration=first:normalize=0,"
                  "alimiter=limit=0.89:level=disabled[out]")
    out = work / "mix.wav"
    ff(ffmpeg, *inputs, "-filter_complex", ";".join(chains), "-map", "[out]",
       "-ar", RATE, "-ac", 2, "-c:a", "pcm_s16le", out)
    return out
