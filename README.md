# robot_frame_sampler

로봇(또는 HTTP 카메라)의 **MJPEG / 스냅샷 URL**에서 주기적으로 JPEG를 받아 **라벨링/데이터 저장소**에 올리는 도구입니다. 기본 제공 백엔드는 **Roboflow**이며, `label_source.url`의 **스킴**으로 백엔드를 고릅니다 (`roboflow://…`). 다른 저장소는 동일 인터페이스(`FrameUploader`)만 구현하면 됩니다 → [label_store_backends.md](label_store_backends.md).

Roboflow **프로젝트·API 키** 설정 방식은 [yolo-train-publish](../yolo-train-publish)와 같습니다: `local/config.yaml`에는 `roboflow://…` URL만 두고, 키는 `local/credentials.yaml`에 둡니다.

## 동작 요약

| 단계 | 설명 |
|------|------|
| 연결 | `source.url`로 HTTP 스트림 또는 스냅샷에 접속 (`mode: auto`면 Content-Type으로 구분) |
| 캡처 | `capture.interval_sec`마다 JPEG 1장 → `frames/pending/` |
| 업로드 | Roboflow가 켜져 있으면 **캡처 직후** 해당 파일을 업로드 (같은 batch 이름 유지) |
| 종료 | `capture.duration_sec`이 지나면 자동 종료 (카메라 재연결 대기 중에도 기한 적용). Ctrl+C로 조기 종료 가능 |

## 사전 준비

- Python 3.10+ 권장
- 네트워크에서 접근 가능한 **카메라 HTTP URL** (예: MJPEG `multipart/x-mixed-replace`)
- Roboflow **Private API Key**, 업로드할 **workspace / project**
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

## Roboflow batch

- run이 시작될 때 `batch_name_template`으로 batch 이름이 정해집니다 (기본 `robot-capture-{session_start}`).
- 그 run에서 올라간 모든 이미지가 **같은 batch**에 쌓입니다.
- Roboflow UI에서 해당 batch로 라벨링·검수하면 됩니다.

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
  uploaded/   # Roboflow 수락 후 보관(keep_local_copy)
  failed/     # Roboflow 거절 등
```

## 다른 도구와 연계

- **yolo-train-publish**: Roboflow/HF에 올라간 데이터셋으로 학습·모델 게시 파이프라인. 수집기와 별도로 두고, 라벨링이 끝난 뒤 학습 파이프라인을 실행하는 흐름을 권장합니다.