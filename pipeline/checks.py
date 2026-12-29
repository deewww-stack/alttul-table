"""실행 전 점검: 파이썬 버전, FFmpeg, Pillow, 입력 파일."""
import importlib.util
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

from .errors import PipelineError

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}


def natural_key(p: Path):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", p.name)]


def find_ffmpeg():
    exe = shutil.which("ffmpeg")
    if not exe and importlib.util.find_spec("imageio_ffmpeg"):
        import imageio_ffmpeg
        try:
            exe = imageio_ffmpeg.get_ffmpeg_exe()
        except RuntimeError:
            return None
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "-hide_banner", "-encoders"], capture_output=True, text=True, errors="replace")
    except OSError:
        return None
    return exe if "libx264" in out.stdout else None


def check_environment() -> str:
    """모자란 것을 한꺼번에 모아서 설치 방법과 함께 알려 준다."""
    print("[점검] 필요한 프로그램")
    ok = True
    if sys.version_info < (3, 9):
        ok = False
        print(f"  ✗ Python {platform.python_version()} → 3.9 이상이 필요해요: https://www.python.org/downloads/")
    else:
        print(f"  ✓ Python {platform.python_version()}")

    pillow = importlib.util.find_spec("PIL") is not None
    print("  ✓ Pillow" if pillow else "  ✗ Pillow (이미지·자막 처리)")
    ffmpeg = find_ffmpeg()
    print(f"  ✓ FFmpeg ({ffmpeg})" if ffmpeg else "  ✗ FFmpeg (영상 인코딩, libx264 포함 버전)")

    if not (pillow and ffmpeg):
        ok = False
        req = Path(__file__).resolve().parent.parent / "requirements.txt"
        print("\n아래 한 줄이면 둘 다 설치돼요. 끝나면 다시 실행해 주세요.")
        # PowerShell은 따옴표로 시작하는 명령을 실행하지 못한다
        python = sys.executable if " " not in sys.executable else "python"
        print(f'  {python} -m pip install -r "{req}"')
        if not ffmpeg:
            manual = {"Windows": "winget install Gyan.FFmpeg  (설치 후 터미널을 새로 열기)",
                      "Darwin": "brew install ffmpeg"}.get(platform.system(), "sudo apt install ffmpeg")
            print(f"FFmpeg를 직접 설치하려면: {manual}")
    if not ok:
        raise PipelineError("필요한 프로그램이 아직 없어요. 위 안내대로 설치해 주세요.")
    return ffmpeg


def _audio(folder: Path, stem: str):
    hits = [p for p in folder.glob("*") if p.stem.lower() == stem and p.suffix.lower() in AUDIO_EXT]
    return sorted(hits, key=lambda p: p.suffix.lower() != ".mp3")[0] if hits else None


def _files(folder: Path, exts):
    if not folder.is_dir():
        return []
    return sorted((p for p in folder.iterdir() if p.suffix.lower() in exts and not p.name.startswith(".")),
                  key=natural_key)


def check_inputs(folder: Path) -> dict:
    print("[점검] input 폴더")
    script = folder / "script.txt"
    found = {
        "script": script if script.is_file() else None,
        "audio": _audio(folder, "audio"),
        "images": _files(folder / "images", IMAGE_EXT),
        "bgm": _audio(folder, "bgm"),
        "sfx": _files(folder / "sfx", AUDIO_EXT),
    }
    for key, label in (("script", "script.txt (대본)"), ("audio", "audio.mp3 (더빙)"),
                       ("images", "images/ (장면 이미지: png, jpg, webp)")):
        n = f" {len(found[key])}장" if key == "images" and found[key] else ""
        print(f"  {'✓' if found[key] else '✗'} {label}{n}")
    print("  ✓ bgm" if found["bgm"] else "  - bgm 없음 → 배경음악 없이 만들어요")
    print(f"  ✓ sfx {len(found['sfx'])}개" if found["sfx"] else "  - sfx 없음 → 효과음 없이 만들어요")
    if not (found["script"] and found["audio"] and found["images"]):
        raise PipelineError(f"✗ 표시된 파일을 넣고 다시 실행해 주세요: {folder}")
    return found
