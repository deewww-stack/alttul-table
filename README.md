# 유튜브 쇼츠·본편 자동 조립

대본, 더빙, 이미지를 `input/`에 넣고 `run.py`를 한 번 실행하면 `output/`에 완성 영상, 자막, 썸네일이 나옵니다.

## 처음 한 번만

1. [Python](https://www.python.org/downloads/) 3.9 이상 설치 (Windows는 설치 화면에서 **Add python.exe to PATH** 체크)
2. 이 폴더에서 터미널을 열고 실행 (FFmpeg까지 같이 설치돼요)

```
python -m pip install -r requirements.txt
```

Mac은 `python` 대신 `python3`를 쓰세요.

## 파일 넣기

```
input/
  script.txt     대본 (필수)
  audio.mp3      더빙 (필수)
  images/        1.png, 2.png … 이름 순서대로 나옴 (필수)
  bgm.mp3        배경음악 (없어도 됨)
  sfx/           효과음, 여러 개면 돌아가며 사용 (없어도 됨)
```

대본은 **더빙에서 실제로 읽은 그대로** 적어야 자막 싱크가 맞습니다.

```
제목: 10원짜리 라면의 비밀

[이미지: 1.png]
라면 한 봉지가 처음 나왔을 때 얼마였는지 아세요?
겨우 십 원이었어요.

[이미지: 2.png]
그때 커피 한 잔이 삼십오 원이었거든요.
```

- `제목:` 줄은 썸네일에만 쓰입니다. `|`를 넣으면 그 자리에서 줄이 바뀝니다.
- `[이미지: …]`는 그 문장부터 해당 이미지로 바꿉니다.
- 표시가 없으면, 문단(빈 줄로 구분) 수와 이미지 수가 같을 때 문단마다 한 장씩, 다르면 균등하게 배치합니다.

## 실행

```
python run.py                 쇼츠 (1080x1920, 1.15배속)
python run.py --mode main     본편 (1920x1080, 1.0배속)
python run.py --mode both     둘 다
python run.py --check         설치·파일 점검만
```

`--title "제목"`, `--thumbnail 3.png`, `--speed 1.2`도 쓸 수 있습니다.

## 결과

- `shorts.mp4` / `main.mp4`, 같은 이름의 `.srt`
- `thumbnail.png` (`--mode both`면 본편용이고, 쇼츠용은 `thumbnail_shorts.png`)

다시 실행하면 같은 이름의 파일을 덮어씁니다.

## 설정 (config.json)

| 항목 | 뜻 |
|---|---|
| `mode` | 기본 실행 방식: `shorts`, `main`, `both` |
| `usd_krw` | 원/달러 환율. 넣으면 자막·제목의 달러 금액 뒤에 `(약 ○○원)`이 붙음. `null`이면 경고만 표시 |
| `shorts_speed`, `main_speed` | 배속 |
| `zoom` | 줌 정도 (1.12 = 12%) |
| `bgm_below_voice_db` | BGM을 나레이션보다 몇 dB 작게 할지 (18보다 작게 넣어도 18로 적용) |
| `sfx_peak_db` | 효과음 크기 (-18보다 -24가 더 작음) |
| `*_caption_size`, `*_caption_y` | 자막 크기, 세로 위치 (0=맨 위, 1=맨 아래) |

## 알아 둘 점

- 자막 시각은 음성 인식이 아니라 글자 수와 쉬는 구간으로 추정합니다. 대본과 더빙이 다르거나 더빙에 배경음이 깔려 있으면 어긋날 수 있어요.
- "당신이 몰랐던 이야기"가 대본이나 제목에 있으면 실행을 멈춥니다. 이미지 안에 그려진 글자는 검사하지 못합니다.
- 글꼴은 [Pretendard](https://github.com/orioncactus/pretendard) (SIL OFL 1.1)입니다.
