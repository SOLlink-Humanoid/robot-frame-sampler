# robot_frame_sampler

로봇(또는 HTTP 카메라)의 **MJPEG / 스냅샷 URL**에서 주기적으로 JPEG를 받아, 원하는 **라벨링·데이터 저장소**로 올리는 수집기입니다.

**이 도구의 중심은 HTTP 캡처와 업로드 흐름**이고, 저장소별 전송은 **어댑터**로 열어 두었습니다. 다른 팀/저장소는 그 계약에 맞게 업로드 부분만 구현·등록하면, **캡처·간격·로컬 폴더·재시도**는 그대로 재사용할 수 있습니다.

**Roboflow**는 그 어댑터의 **동봉 구현(레퍼런스이면서 실사용 가능)** 입니다. 인터페이스를 따르는 **예시 코드**이기도 하고, Roboflow를 쓰는 경우 **추가 개발 없이** `local/config.example.yaml`과 같이 설정만 맞추면 그대로 운영할 수 있습니다. 저장소 예시는 README·`roboflow_uploader.py`를 보면 됩니다.

Roboflow 설정(URL·API 키)은 [yolo-train-publish](https://github.com/SOLlink-Humanoid/yolo-train-publish)와 같습니다: `roboflow://…`는 `config.yaml`, 키는 `local/credentials.yaml`.

## 동작 요약

| 단계 | 설명 |
|------|------|
| 연결 | `source.url`로 HTTP 스트림 또는 스냅샷에 접속 (`mode: auto`면 Content-Type으로 구분) |
| 캡처 | `capture.interval_sec`마다 JPEG 1장 → `frames/pending/` |
| 업로드 | 업로드가 켜져 있으면 **캡처 직후** `label_source.url`에 맞는 저장소로 전송 (Roboflow는 같은 batch 유지) |
| 종료 | `capture.duration_sec`이 지나면 자동 종료 (카메라 재연결 대기 중에도 기한 적용). Ctrl+C로 조기 종료 가능 |

## 사전 준비

- Python 3.10+ 권장
- 네트워크에서 접근 가능한 **카메라 HTTP URL** (예: MJPEG `multipart/x-mixed-replace`)
- **업로드 대상**에 맞는 자격 증명·설정 (Roboflow를 쓸 때만 Private API Key와 workspace/project 필요)
- 이 저장소는 **Kubeflow를 사용하지 않습니다**. 상시/배치 수집은 `python run_pipeline.py` 한 프로세스로 실행합니다.

비밀 값은 **`local/config.yaml`**, **`local/credentials.yaml`**에만 두고 커밋하지 마세요 (`.gitignore` 처리됨).

## 설치

```bash
git clone <이 저장소 URL>
cd robot_frame_sampler

python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## 설정

```bash
cp local/config.example.yaml local/config.yaml
cp local/credentials.example.yaml local/credentials.yaml
```

### `local/config.yaml`

| 섹션 | 필수 항목 | 설명 |
|------|-----------|------|
| `source` | `url` | 카메라 HTTP 주소. 예: `http://192.168.x.x:8003/stream/head_color` |
| | `mode` | `auto` (권장), `stream`, `snapshot` |
| `capture` | `interval_sec` | 캡처 간격(초) |
| | `duration_sec` | **이번 run 전체 수집 시간(초)**. 지나면 프로세스 종료 |
| | `output_dir` | 상대 경로는 **저장소 루트** 기준 (기본 `./frames`) |
| `label_source` | `url` | 백엔드 URI. Roboflow: `roboflow://<workspace>/<project>/latest` |
| | `auth` | `none` (키는 credentials에만) |
| `upload` | `enabled` | `false`면 로컬에만 저장 (`upload` 섹션 생략 시 `roboflow.enabled` 호환) |
| | `keep_local_copy` | 성공 시 `frames/uploaded/`로 이동 |
| `roboflow` | `batch_name_template` | `{session_start}` = run 시작 시각(UTC). 한 run = 한 batch |

### `local/credentials.yaml`

```yaml
label_source:
  token: ""      # Roboflow Private API Key
  username: ""
```

## 실행

```bash
.venv/bin/python run_pipeline.py
# 또는
.venv/bin/python run_pipeline.py --config local/config.yaml --credentials local/credentials.yaml
```

로그 예:

- `connected to MJPEG stream`
- `captured frame_….jpg`
- `uploaded … to roboflow (workspace=… batch=…)`
- `capture duration reached (Ns)`
- `captured N, uploaded M, rejected K, still pending P`

성공한 업로드는 `upload.keep_local_copy: true`일 때 `frames/uploaded/`로 옮깁니다. 실패한 파일은 `frames/failed/`입니다.

## Roboflow로 바로 쓰기 (동봉 어댑터)

`label_source.url`을 `roboflow://…`로 두면 **내장 Roboflow 어댑터**가 동작합니다. 별도 파이썬 코드 없이 예시 설정을 채우면 됩니다.

- run마다 `roboflow.batch_name_template`으로 batch 이름이 정해집니다 (기본 `robot-capture-{session_start}`).
- 그 run에서 올라간 이미지는 **같은 batch**에 쌓입니다.
- Roboflow UI에서 해당 batch로 라벨링·검수하면 됩니다.

다른 저장소를 쓰려면 아래 **업로드 어댑터 (개발자용)** 를 참고해, Roboflow 구현과 같은 방식으로 어댑터를 추가하면 됩니다.

## 자주 하는 실수

| 증상 | 확인 |
|------|------|
| 카메라 연결 실패 | `source.url`의 IP·포트·경로, 방화벽, 스트림 서버 실행 여부 |
| `duration`이 지나도 안 끝남 (구버전) | 최신 코드는 재연결 대기 중에도 `duration_sec`을 따릅니다 |
| Roboflow 404 | 업로드 API는 `https://api.roboflow.com/dataset/<project>/upload` 형식입니다 (코드에 반영됨) |
| 인증 오류 | `credentials.yaml`의 `label_source.token`, 프로젝트 slug가 `label_source.url`과 일치하는지 |

## 로컬 파일

```
frames/
  pending/    # 업로드 전·실패 후 남은 파일
  uploaded/   # 업로드 성공 후 보관(keep_local_copy)
  failed/     # 업로드 거절·실패 등
```

## 업로드 어댑터 (개발자용)

카메라에서 JPEG를 받는 부분(`source`, `capture`, `frame_source`)과 **저장소로 보내는 부분**이 분리되어 있습니다.

- **Roboflow**: 인터페이스에 맞춘 **레퍼런스 구현**이 저장소에 포함되어 있고, Roboflow 사용자는 **그대로 설정만으로 사용**하면 됩니다.
- **그 외 저장소**: 같은 계약으로 어댑터를 **직접 구현·등록**해 연결합니다 (`roboflow_uploader.py`를 복사·변형하는 출발점으로 쓰면 됩니다).

### 무엇이 공통인가

`run_pipeline.py`가 담당하는 흐름은 저장소와 무관합니다.

- HTTP 스트림/스냅샷 연결·재연결
- `interval_sec` / `duration_sec`에 따른 캡처
- `frames/pending/` 저장 → 업로드 시도 → 성공 시 `uploaded/`, 실패 시 `failed/`
- 일시 오류 시 `upload.retry_delay_sec` 간격 재시도

### 무엇을 구현하면 되는가

업로드 어댑터는 `upload_base.py`의 **`FrameUploader`** 계약을 따릅니다. 구현자가 채울 것은 세 가지뿐입니다.

| 메서드 | 역할 |
|--------|------|
| `backend_name()` | 로그용 짧은 이름 (예: `roboflow`) |
| `describe_target()` | 목적지 설명 (비밀값·토큰 제외) |
| `upload_file(path)` | JPEG 한 장 전송. 실패 시 `UploadError(…, retryable=True/False)` |

재시도, 통계(`UploadStats`), 로컬 파일 이동은 **기본 클래스**가 처리합니다. **동봉·레퍼런스 구현**: `roboflow_uploader.py` (Roboflow 실사용 가능).

### 설정과 연결

1. **`label_source.url`** — URI **스킴**으로 어댑터를 고릅니다. Roboflow 예: `roboflow://<workspace>/<project>/latest`.
2. **`upload`** — 켜기/끄기, 로컬 사본 유지, 재시도 간격 (저장소 공통).
3. **저장소 전용 YAML** — Roboflow는 `roboflow:` 섹션. 새 백엔드는 `config.py`에 섹션 로딩을 추가하고, URL·자격 증명 규칙을 문서화합니다 (`local/credentials.yaml` 권장).

실행 시 `upload_factory.create_uploader()`가 URL 스킴에 등록된 팩토리를 찾아 어댑터를 만듭니다.

### 등록 방법

팩토리 시그니처: `(config: Config, session_start: str, behavior: UploadBehavior) -> FrameUploader`

```python
from upload_factory import register_uploader

def build_my_uploader(config, session_start, behavior):
    ...

register_uploader("mybackend", build_my_uploader)  # URL: mybackend://…
```

- **코어 수정 없이**: `local/plugins.example.py`를 참고해 `local/plugins.py`를 만들면 기동 시 자동으로 `register_uploader`가 실행됩니다 (`local/plugins.py`는 커밋하지 않음).
- **저장소를 저장소에 포함할 때**: Roboflow와 같이 `upload_factory.py`의 내장 등록에 추가해도 됩니다.

자세한 체크리스트: [label_store_backends.md](label_store_backends.md).

### 한계 (검토 요약)

| 항목 | 상태 |
|------|------|
| 캡처 파이프라인 재사용 | 어댑터만 바꾸면 동일 |
| Roboflow (동봉) | `roboflow://` + `roboflow:` 설정만으로 실사용 |
| 다른 저장소 | 어댑터 + 설정 로딩 + `register_uploader` (Roboflow 구현을 참고) |
| `config.py` | 새 저장소마다 YAML 필드 추가는 **필수** (자동 플러그인 설정은 없음) |

정리하면, **“설정 + 업로드 방식을 인터페이스대로 구현하고 등록하면”** 이 도구의 수집·업로드 루프를 그대로 쓸 수 있다는 이해가 맞습니다. 다만 **설정 파일 형식**은 각 백엔드마다 `config.py`에 한 번씩 연결해 주어야 합니다.

## 다른 도구와 연계

- **[yolo-train-publish](https://github.com/SOLlink-Humanoid/yolo-train-publish)**: Roboflow/HF에 올라간 데이터셋으로 학습·모델 게시 파이프라인. 수집기와 별도로 두고, 라벨링이 끝난 뒤 학습 파이프라인을 실행하는 흐름을 권장합니다.