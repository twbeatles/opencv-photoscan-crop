# Project Audit

> 감사일: 2026-11-29 | 방식: One-Shot 기능 감사 | 코드 수정 없음 (리포트만 작성)
> 이전 감사(`2026-06-29` 버전, `;opencv/` 시대)의 조치 상태는 §10에 요약.

## 1. Executive Summary

Photo Cropper v9.0은 PySide6 GUI · CLI · Watch Mode · ThreadPoolExecutor 배치 · SQLite 라이브러리 카탈로그를 갖춘 OpenCV 사진 스캔 크롭 데스크톱 앱이다. 이번 감사 환경(Windows 11 ARM64, Python 3.15, `opencv-contrib-python 5.1.0.95`)에서 전체 게이트가 통과했다: `compileall` OK, `selftest` SELFTEST OK, `pytest tests` **131 passed**, `ruff check` clean, `pyright` **0 errors**.

전체 위험도는 **Medium**이다. 데이터 파괴·보안·핵심 크롭 경로에는 Confirmed Critical/High이 없다. 위험은 Watch Mode의 실행 취소·재시작 경합과 파일 감시 이벤트 유실(둘 다 조건부·중간 영향), 그리고 설정 저장의 비원자성 등 복구 가능한 상태 문제에 집중된다. DB(SQLite/WAL/트랜잭션), 처리 인덱스(원자적 저장), 경로 검증(CLI 선행 차단 + 단위 테스트)은 견고하게 설계되어 있어 반증 과정에서 탈락했다.

가장 중요한 문제 3개:

1. **Watch 중지→재시작 시 stale worker 경합** (Likely / Medium) — `stop()`이 실행 중인 워커를 멈추지 못하고, 재시작 후 뒤늦은 완료 신호가 새 세션에 귀속된다.
2. **QFileSystemWatcher 이벤트 유실에 대한 복구 수단 없음** (Likely / Medium) — 감사 중 실제 `FindNextChangeNotification failed` 경고를 관측. 유실된 파일은 다음 FS 이벤트까지 조용히 미처리된다.
3. **설정 저장 비원자성** (Confirmed / Low) — `SettingsManager.save`가 직접 덮어쓰기라 크래시 시 설정이 기본값으로 리셋된다(데이터 손실은 아님).

데이터 손상/유실 가능성: **없음(확인됨)** — 출력물은 덮어쓰기 전 검증되고, 실패 시 원본을 건드리지 않으며, 인덱스·DB 쓰기는 원자적이다. 가장 먼저 수정할 영역은 **Watch Mode의 생명주기(세대 구분 + 주기적 재스캔)** 이다.

## 2. Project Understanding

### 목적

스캔/배경 위 사진을 OpenCV 다단계 알고리즘으로 감지·크롭하고, 얼굴 보정 → 스마트 보정 → 리사이즈 → 분류 라우팅 → 워터마크 후처리를 적용하는 데스크톱 앱. v9.0부터 SQLite 기반 라이브러리·작업 이력·레시피·중복 검출 관리 셸이 포함된다.

### 주요 entrypoint

| 진입점 | 경로 |
|---|---|
| GUI | `opencv/run.py` → `photo_cropper.main.main()` → `MainWindow` |
| CLI | `opencv/photo_cropper/cli.py` → `cli_support/runtime.py` → `cli_support/batch_runner.py::process_batch` |
| Selftest | `opencv/photo_cropper/selftest.py` → `selftests/runner.py::TESTS` |
| PyInstaller | `opencv/photo_cropper.spec`, `photo_cropper_onefile.spec` |

### 핵심 모듈 (CodeGraph 호출 관계 기반)

```text
GUI:     run.py → main.py → MainWindow → ui/main/actions/* → BatchProcessor / WatchModeCoordinator
CLI:     batch_runner.process_batch → build_settings_from_args → validate_settings
         → BatchProcessor.start_async → (선택) JobOrchestrator
Watch:   WatchModeCoordinator.start → AutoProcessor(QTimer+ThreadPoolExecutor, max_workers=1)
         → process_single(clear_stop_event=False)
관리셸:   JobOrchestrator.finalize_job → LibraryRepository (asset/variant/review/job 기록)
```

- `ImageProcessor`(`core/image/`): 파사드 + `DetectionPipeline`(Canny~LSD 8단계, NMS, GrabCut).
- `BatchProcessor`(`core/batch/`): facade + runner/single/post mixins. `BatchProgress.partial_success`로 full/partial 분리 집계.
- `ProcessedIndexStore`(`core/processed_index.py`): 출력 루트별 `status=success|partial` 인덱스(`.photocropper/processed_index.json`).
- `LibrarySqliteStore`(`core/library/sqlite_store.py`): WAL + busy_timeout 30s + 프로세스 내 RLock.
- `FaceDetector`(`core/face/detector.py`): Haar 기본 + Caffe DNN(옵트인). OpenCV 5에서 Caffe 판독기 제거 → Haar 폴백(가드됨).

### 핵심 실행 흐름

```text
Entry → Handler → Core Logic → DB/File/API → Result

GUI/CLI 입력 → validate_settings + _validate_io_paths (CLI 선행 차단)
→ BatchProcessor.start_async → _process_single_file (stop 확인 → 크기 필터
→ skip_processed 조회 → backup → multi/single 처리 → save_image)
→ record_processed_outputs (인덱스 원자 저장) + JobOrchestrator.finalize_job (SQLite)
→ FileResult(success/partial/failed/cancelled) → exit code 매핑 (0/1/2/130)
```

### 데이터 저장 방식

- 설정: `%APPDATA%/PhotoCropper/settings.json` (Windows) — 직접 덮어쓰기(비원자).
- 처리 인덱스: 출력 루트별 `.photocropper/processed_index.json` — tmp+`os.replace` 원자 저장, 손상 시 unusable 전환(크래시 없음).
- 라이브러리 DB: `%LOCALAPPDATA%/PhotoCropper/library/library.db` (env `PHOTOCROPPER_LIBRARY_DB`로 오버라이드) — WAL, 블록 단위 커밋.
- DNN 모델 캐시: 사용자 캐시 dir + SHA-256 검증. `PHOTOCROPPER_OFFLINE=1`이면 다운로드 차단.

### 외부 의존성 (감사 시점 최신 확인)

`opencv-contrib-python>=5.1,<6` (5.1.0.95 실측: Haar XML 17종·CLAHE·inpaint·GrabCut·dnn 정상, Caffe 판독기만 제거), `numpy>=2.0`, `Pillow>=12`(13.0.0 호환 확인), `PySide6==6.12.0`, `PySide6-Fluent-Widgets==1.11.3`, `darkdetect`, `winotify`(Windows 전용), dev: `pytest/pyright/pytest-qt/pytest-timeout/ruff`. 4.x는 `win-arm64` 휠이 없어 이 기기에서 설치 불가 → contrib 5.x 전환은 필수였다(전회 의존성 감사에서 반영, 미커밋 상태).

## 3. Audit Coverage & Limitations

### 실제 확인한 주요 모듈

`batch/_single_file.py`(전체), `batch/batch_runner.py`(종료·job 추적), `file_watch/auto_processor.py`(전체), `file_watch/folder_watcher.py`(전체), `core/processed_index.py`(전체), `core/library/_repository_jobs.py`(전체), `core/library/sqlite_store.py`(초기화·연결), `settings_model/manager.py`(저장 경로), `settings_model/validation.py`, `face/detector.py`(DNN 가드), `utils/path_validation.py` + `tests/test_path_validation.py`.

### CodeGraph로 분석한 호출 관계

entrypoint 5종(blast radius 포함), batch flow(`process_single → _process_single_file → record_processed_outputs`, caller 7곳), watch flow(`AutoProcessor`·`FolderWatcher`, 64 심볼), library/JOB flow(`finalize_job` caller 4곳, `LibraryRepository` caller 23곳), 설정·인덱스 저장(77 심볼). CodeGraph 인덱스는 `.codegraph/codegraph.db`(15MB)가 존재하고 `codegraph explore` CLI가 정상 동작함을 확인 후 사용했다.

### 실행한 테스트 (모두 현재 트리, 모두 통과)

`compileall` OK, `photo_cropper.selftest` SELFTEST OK, `pytest tests` **131 passed**, `ruff check` clean, `pyright --project pyrightconfig.json` **0 errors**. 실행 환경은 저장소 밖 임시 venv(`opencv-contrib 5.1.0.95` + 신 requirements 전체).

### 확인하지 못한 것

macOS/Linux 실기, 네트워크 드라이브·FAT/SMB 등 특수 FS에서의 Watch 장기 동작, 전원 차단·프로세스 kill 시점의 크래시 복구 실측, PyInstaller 동결 빌드, 실제 스캔 하드웨어 연동.

### 분석상의 한계

정적 분석 + 단발 실행이므로 타이밍 경합은 코드 경로 확정 + 조건 현실성으로 판단하고 런타임 재현까지는 하지 않았다(판정은 Confirmed/Likely로 구분). CodeGraph의 "no covering tests" 경고는 pytest 네이밍 미인식(homonym selftest 존재)이라 무시했다.

## 4. High-Risk Issues

### [ISSUE-001] Watch 중지→재시작 시 stale worker 결과가 새 세션에 귀속

- **위치:** `opencv/photo_cropper/core/file_watch/auto_processor.py` — `stop()`(L137–156), `start()`(L86–135), `_handle_worker_result()`(L473–510)
- **우선순위:** Medium
- **신뢰도:** Likely (경로는 확정, 발동은 타이밍 조건)
- **문제:** `stop()`은 `_active_future.cancel()`을 호출하지만 실행 중인 워커(`process_single` 콜백)는 중단되지 않는다(`Future.cancel()`은 실행 중 태스크에 무효). 이후 `start()`가 `_halted=False`, `_active_future=None`으로 초기화하면, 뒤늦게 끝난 구 워커의 `worker_result_ready` 신호가 `_handle_worker_result`에서 현 세션 결과로 처리된다. 즉 (a) 중지 후에도 출력 파일이 기록될 수 있고, (b) 재시작 직후 관련 없는 파일의 `processing_completed` 신호·지표가 새 세션에 오염된다. 세대(epoch) 구분자가 없다(파일 전체에 generation 카운터 없음 — 직접 확인).
- **발생 조건:** 처리 시간이 긴 파일(고해상도 스캔) 처리 중 Watch 중지 후 즉시 재시작. Watch UI 토글로 현실적.
- **영향:** 잘못된 완료 신호·대기열 지표 왜곡, 사용자 의도와 다른 출력 파일 생성. DB 손상·원본 훼손은 없음.
- **근거:** `stop()` L147–149 (`cancel()` 후 `None` 대입, 실행 중 스레드는 생존), `start()` L110–131 (큐·플래그만 초기화), `_handle_worker_result` L473 이후 (발신자 검증 없이 `_halted`만 확인).
- **반증 확인:** `_halted` 체크는 중지 상태 유지 시에만 유효하고 재시작 후에는 무력하다. `max_workers=1` + `_active_future` 단일 추적은 동시 실행은 막지만 세대 구분은 못 한다. `process_single(clear_stop_event=False)` 경로의 `_is_stop_requested()`는 진입 시점 1회만 확인(`_single_file.py` L36)이라 실행 중 취소가 전파되지 않는다.
- **호출/영향 범위:** `AutoProcessor` ← `WatchModeCoordinator` ← Watch UI 액션. 영향은 Watch 세션의 신호·지표·출력에 한정, 배치/CLI 경로와 무관.
- **권장 수정 방향:** 세대 카운터 도입(`stop()`/`start()`마다 증가, `_emit_worker_result`·`_handle_worker_result`에서 세대 일치 검증 후 폐기). 또는 워커에 협조적 취소 토큰 전달.
- **필요한 회귀 테스트:** 느린 콜백(수면 2s) 처리 중 `stop()` → 즉시 `start()` → 구 결과 신호가 새 세션 지표에 반영되지 않음을 단언. 중지 후 출력 파일 미생성 단언.

### [ISSUE-002] 파일 감시 이벤트 유실 시 복구 수단 없음

- **위치:** `opencv/photo_cropper/core/file_watch/folder_watcher.py` (전체), `auto_processor.py` 큐잉 경로
- **우선순위:** Medium
- **신뢰도:** Likely (유실 메커니즘 확정 + 경고 실측)
- **문제:** `QFileSystemWatcher` 신호가 유실되면(핸들 고갈, 네트워크 드라이브, 감시 경로 삭제 후 재생성 등) 해당 파일은 다음 FS 이벤트가 같은 디렉터리에 발생할 때까지 영원히 큐에 들어가지 않는다. 주기적 재스캔(reconciliation) 타이머가 없다. 감사 중 `pytest` 실행 로그에 실제 경고가 나타났다: `QFileSystemWatcher: FindNextChangeNotification failed ...` (Windows TEMP dir). 테스트는 통과했지만 운영 환경의 동일 경고는 곧 감시 공백이다.
- **발생 조건:** 감시 핸들 한계·일시적 FS 오류·Qt 백엔드 경고 조건. NAS/이동식 미디어 감시에서 현실적.
- **영향:** Watch Mode의 핵심 약속("폴더에 들어온 사진 자동 처리")이 조용히 깨진다. 오류 신호도 없어 사용자가 인지 못 한다.
- **근거:** `_on_directory_changed`/`_on_file_changed` 외에 디렉터리를 다시 훑는 경로가 없음(파일 전체 확인). `_check_file_ready`의 재시도는 큐 진입 후 단계라 미진입 파일과 무관.
- **반증 확인:** 재귀 하위디렉터리 신규 생성은 `_refresh_recursive_directories`로 보완됨(확인済). 그러나 이는 이벤트 수신 전제라 유실 자체는 못 막는다. `debounce`·`stable window`는 복사 중 파일 판별용이지 유실 복구용이 아니다.
- **호출/영향 범위:** `FolderWatcher` ← `AutoProcessor` ← Watch UI/서비스. 배치·CLI 무관.
- **권장 수정 방향:** `AutoProcessor`에 주기적 재스캔 타이머(예: 30–60s, `_scan_directory_images`와 known 집합 대조) 추가, 또는 `error_occurred`·Qt 경고를 카운트해 임계치 초과 시 자동 전체 재스캔.
- **필요한 회귀 테스트:** 감시 신호를 인위적으로 차단한 뒤 파일 투입 → 재스캔 주기 내 처리됨을 단언. Qt 경고 발생 시 `error_occurred` 전파 단언.

### [ISSUE-003] 설정 저장이 비원자적이라 크래시 시 설정 리셋

- **위치:** `opencv/photo_cropper/core/settings_model/manager.py` — `save()`(L124–145)
- **우선순위:** Low
- **신뢰도:** Confirmed (코드 확정)
- **문제:** `open(config_file, "w")` 직접 덮어쓰기라 기록 중 크래시/전원 차단 시 잘린 JSON이 남는다. 다음 `load()`는 파싱 실패 → 조용히 기본값으로 부팅된다(경고 로그만). 사용자는 커스텀 설정 전체를 잃는다.
- **발생 조건:** 저장 찰나의 프로세스 kill·전원 차단. 빈도는 낮으나 조건은 현실적.
- **영향:** 설정 유실(복구 가능 — 다시 설정하면 됨). 사진·DB·출력물 무관.
- **근거:** L138–139 직접 기록, tmp+replace 없음. 대조적으로 `ProcessedIndexStore._save_locked`은 tmp+`os.replace` 원자 저장을 사용.
- **반증 확인:** `load()`가 `JSONDecodeError`를 잡아 기본값으로 폴백하므로 크래시는 안 난다 — 즉 가용성은 지키나 설정 보존은 못 지킨다.
- **호출/영향 범위:** `SettingsManager.save` ← 설정 UI 저장·마이그레이션·CLI. 영향은 로컬 설정 파일 1개.
- **권장 수정 방향:** 인덱스 저장과 동일한 tmp+`os.replace` 패턴 적용(10줄 내외).
- **필요한 회귀 테스트:** 기록 중 예외 주입(디스크 가득 모의) 후 기존 설정 파일 바이트 동일 단언, 손상 JSON 배치 후 기본값 부팅 단언.

### [ISSUE-004] `getsize` 실패 시 대용량 차단이 조용히 우회

- **위치:** `opencv/photo_cropper/core/batch/_single_file.py` L79–93
- **우선순위:** Low
- **신뢰도:** Confirmed (코드 확정)
- **문제:** `max_image_size_mb` 검사의 `os.path.getsize`가 예외(권한·경합·일시적 FS 오류)면 `except Exception: pass`로 검사를 통과한다. 구 코어는 작은 이미지를 거부하지만 거대 이미지는 그대로 처리되어 성능 가드 목적이 무너진다.
- **발생 조건:** getsize 실패 조건 자체가 드묾. 구간의 의도(성능 가드)와 어긋나는 것만 확실.
- **영향:** 대용량 파일 1건 처리 시 메모리·시간 급증 가능. 보안·무결성 영향 없음.
- **근거:** L92–93. 대조적으로 같은 파일의 백업 실패(L182–183)는 warning을 남긴다.
- **반증 확인:** 코어의 최소 크기 거부는 별개 하한이라 상한 우회를 못 막는다. `lookup` 경로의 인덱스는 이 분기와 무관.
- **호출/영향 범위:** `_process_single_file` ← 배치 전체 진입점. 영향은 해당 파일 1건.
- **권장 수정 방향:** `except`에서 warning 로그 + 해당 파일을 SKIPPED(또는 FAILED)로 처리, 또는 설정에 `max_size_on_stat_failure` 정책 추가.
- **필요한 회귀 테스트:** getsize 강제 실패 주입 시 스킵/warning 발생 단언.

### [ISSUE-005] 취소 exit 130이 실패 카운트를 덮고 문서에도 없음

- **위치:** `opencv/photo_cropper/cli_support/batch_runner.py` L185–193
- **우선순위:** Low
- **신뢰도:** Confirmed (코드 확정)
- **문제:** `fatal(1) → cancelled(130) → failed>0(1)` 순서라 Ctrl+C 취소와 동시에 실패 파일이 있으면 130만 반환된다. README·CLI 도움말·docs 어디에도 130과 우선순위가 문서화되어 있지 않다(감사 시점 `130` 언급 없음 확인).
- **발생 조건:** 취소 시점에 실패 파일 존재. 자동화 스크립트에서 흔함.
- **영향:** CI/스크립트가 "부분 실패"를 인지 못 하고 취소로만 처리. 데이터 영향 없음.
- **근거:** L190–193. summary 출력은 있으나 exit code에는 미반영.
- **반증 확인:** 혼합 케이스는 `_test_cli_cancel_with_failed_still_returns_130`(failed=2 + 취소 → 130 + summary에 `failed=2`)으로 보장됨. 동작 자체는 테스트로 잠겨 있고 빠진 것은 문서화뿐이므로, 수정 범위는 README 종료 코드 표 추가로 축소되었다(2026-11-29 반영됨).
- **호출/영향 범위:** CLI `process_batch` 반환값 → 셸·CI. GUI/Watch 무관.
- **권장 수정 방향:** 문서에 우선순위 표 추가, 또는 summary에 failed>0 병기 + `--strict` 계열 옵션에서 혼합 시 1 반환.
- **필요한 회귀 테스트:** cancelled=True + failed=2 혼합 progress로 exit code·stderr summary 단언.

### [ISSUE-006] OpenCV 5에서 DNN 얼굴 설정이 조용한 no-op

- **위치:** `opencv/photo_cropper/core/face/detector.py` `_load_dnn_detector` (가드 추가됨), 설정 UI 문구 `settings.face_use_dnn` ("DNN 얼굴 감지 사용 (초기 모델 다운로드)")
- **우선순위:** Low
- **신뢰도:** Confirmed (런타임 실측)
- **문제:** OpenCV 5에서 `readNetFromCaffe`가 제거되어 `use_dnn=True`여도 모델 다운로드 없이 Haar로 폴백한다(로그 warning 1줄). 설정 UI·i18n 문구는 여전히 "다운로드 후 정밀 검출"을 약속하므로 사용자는 DNN이 도는 줄 안다. 기능 실패는 아니나(폴백이 정상 동작함을 실측) 안내 불일치다.
- **발생 조건:** OpenCV 5 환경에서 DNN 얼굴 감지 ON. 현재 기본 의존성이므로 모든 신규 설치 해당.
- **영향:** 기대 정확도 미달을 사용자가 인지 못 함. 크래시·오작동 없음.
- **근거:** 임시 venv 실측 — `FaceDetector(use_dnn=True)` → warning + `_dnn_net None` + 정상 Haar 결과.
- **반증 확인:** `_test_face_dnn_fallback_when_download_fails`가 폴백 계약을 보장. 문제는 계약이 아니라 문구.
- **호출/영향 범위:** 설정 UI 체크박스·CLI `--face-dnn`·`ai_metadata` 경로. 영향은 얼굴 검출 정확도 기대치.
- **권장 수정 방향:** YuNet(`FaceDetectorYN`, 5.x 내장·~230KB ONNX 번들 가능) 백엔드 교체 시까지 문구를 "정밀 얼굴 감지 (OpenCV 5에서는 Haar 사용)"로 수정, 또는 5.x에서 체크박스 비활성화 + 툴팁 안내.
- **필요한 회귀 테스트:** 5.x 환경에서 `use_dnn=True` 생성 시 반환되는 backend 식별자 단언(문구·로그와 일치).

### [ISSUE-007] 라이브러리 기록 실패 시 job 이력 공백 (의도적이나 추적 공백)

- **위치:** `opencv/photo_cropper/cli_support/batch_runner.py` L107–118, L127–140
- **우선순위:** Low
- **신뢰도:** Confirmed (코드 확정)
- **문제:** `get_library_repository()` 또는 `create_job` 실패 시 warning 1줄 후 배치는 기록 없이 계속된다. 최종화 실패도 warning만 남는다. 크롭 결과물 자체는 정상이라 가용성 우선 설계이나, 작업 이력·리뷰 큐에 공백이 생긴다.
- **발생 조건:** DB 잠금·디스크 문제·권한 오류. 드묾.
- **영향:** 처리 결과는 있으나 이력DB에 job 없음 → "작업 기록" 메뉴와 실제 처리 불일치.
- **근거:** L115–118, L139–140. 예외를 삼키되 로그는 남긴다.
- **반증 확인:** 콘솔 warning + BatchProgress 자체 통계는 유지되므로 완전 침묵은 아니다. DB 트랜잭션 자체는 블록 단위 커밋으로 안전(§2 참조).
- **호출/영향 범위:** CLI 배치 경로. GUI 배치는 `ui/main/actions/batch.py`의 별도 finalize 경로(동일 패턴 여부 미확인 — §8 테스트로 커버).
- **권장 수정 방향:** 현행 유지 가능. 단 summary에 "job 기록 안 됨" 명시 + GUI 경로 동일 여부 확인 후 통일.
- **필요한 회귀 테스트:** DB 경로를 읽기전용으로 만든 CLI 실행 → exit 0 + warning + 결과물 존재 + job 부재 단언.

### [ISSUE-008] 멀티포토 예외 시 단일 모드 조용한 재처리

- **위치:** `opencv/photo_cropper/core/batch/_single_file.py` L185–217
- **우선순위:** Low
- **신뢰도:** Likely (폴백 경로 확정, 중복 기록 조건부)
- **문제:** `_process_multi_photo`가 출력 파일 기록 후 예외를 던지면 `except`에서 warning 후 단일 모드로 처음부터 재처리한다. 동일 입력이 두 모드로 처리되어 출력이 덮어쓰여지고(단일 모드 파일명 규칙), 사용자는 멀티 분할 실패를 warning 1줄로만 알게 된다.
- **발생 조건:** 멀티 처리 후반부 예외(디스크·메모리·특이 윤곽). 드묾.
- **영향:** 중복 연산 + 멀티 분할 결과 소실 가능. 원본 불변.
- **근거:** L198–215(성공 시에만 인덱스 기록) + L216–217(예외 시 단일 폴백).
- **반증 확인:** `skip_processed` 조회는 이미 통과한 시점이라 재처리를 막지 못한다. 단 단일 모드도 실패하면 FAILED로 정상 집계.
- **호출/영향 범위:** multi_photo ON 배치. 영향은 해당 입력 1건.
- **권장 수정 방향:** 멀티 예외 시 단일 폴백 전에 부분 출력을 `PARTIAL`로 기록하거나, 폴백을 설정 토글(`multi_fallback_to_single`)로 분리.
- **필요한 회귀 테스트:** 멀티 후반 예외 주입 → 단일 재처리 여부·최종 상태값 단언.

## 5. Potential Functional Gaps

### Confirmed Gap

- **verify 게이트가 `tests/test_ui_fluent.py`를 실행하지 않음** — `scripts/verify.*`는 `tests/test_path_validation.py` 1개 파일만 실행한다. `test_selftest_registry.py`는 `@pytest.mark.selftest`(opt-in, 느림)라 제외가 합리적이지만, 빠르고 QApplication 불필요한 `test_ui_fluent.py`(디자인 토큰·테마)는 게이트에 포함될 수 있는데 빠져 있다. UI 회귀가 CI를 통과한다.

### Likely Gap

- **그림자·조명 불균일 제거 없음** — 문서 스캔 표준 기법(dilate→medianBlur 배경 추정→정규화, 순수 main-module cv2로 5.x 호환)이 없다. CLAHE·노이즈제거·스크래치 inpaint·화이트밸런스 계열은 존재. 스캐너 광원 얼룩·그림자가 있는 입력에서 검출률 저하 가능. 버그가 아니라 기능 부재로 분류.
- **YuNet 마이그레이션 미착수** (전회 의존성 감사 후속) — Caffe DNN은 5.x에서 영구 no-op(ISSUE-006). `FaceDetectorYN`은 5.x 내장·~230KB ONNX로 오프라인 번들이 가능하고 눈 랜드마크 5점까지 제공해 eye-cascade 대체까지 가능. 별도 spec 필요.

### 추정

- **CI 매트릭스 Python 3.11 단일** (전회 후속) — 4.x 시절 잔재. contrib 5.x는 abi3 휠이라 3.11~3.15 모두 설치 가능(PyPI 메타데이터 확인). 3.12/3.13 추가는 로컬 검증 후 가능. 당장 고장은 아님.
- **프로젝트 `.venv` 깨짐** (전회 후속) — `opencv/.venv`의 베이스 인터프리터(`pythoncore-3.14-64`)가 사라져 실행 불가. CI·감사 실행과 무관하나 로컬 개발 진입 장벽. Python 3.15 + 신 requirements로 재생성 요망.
- **Watch 삭제→재생성 레이스의 known 집합 잔류** — `_process_pending_files`에서 emit 전 삭제된 파일은 건너뛰지만 `_known_files`에는 남는다. 이후 같은 경로 재생성 + 디렉터리 이벤트 조합에 따라 신규로 인식 못 할 여지. 재현 조건이 까다로워 추정으로만 기록.
- **구 `;opencv/` 잔재** (`build/`, `dist/`, 구 `photo_cropper/` 스냅샷) — 런타임 무관(dead, 6월 리네임 잔재). 에이전트가 구 코드를 참조할 위험 + 디스크 낭비. 정리 권장.

## 6. Documentation Mismatches

없다고 하지 않는다 — 다음 3건이 확인되었다.

1. **`opencv/CLAUDE.md` 의존성 블록이 구버전** (Confirmed) — `opencv-python>=4.14,<5` 표기. 현재 `requirements.txt`는 `opencv-contrib-python>=5.1,<6`. 전회 의존성 전환 시 CLAUDE.md 갱신 누락.
2. **`CONTRIBUTING.md` 검증 파이프라인 설명이 구버전** (Confirmed) — "Runs: `compileall` → `selftest` → `pytest` → `pyright`"라 적혀 있으나 실제 `scripts/verify.*`는 ruff 단계가 추가되었다. 같은 파일의 pytest 예시(`tests/test_path_validation.py`)는 현행과 일치.
3. **DNN 얼굴 감지 문구 vs 5.x 현실** (Confirmed, ISSUE-006 참조) — 설정 UI·i18n·CLI 도움말이 "모델 다운로드 후 정밀 검출"을 약속하나 5.x에서는 항상 Haar 폴백.

이 외 README의 기능 설명·단축키·메뉴 구성은 코드와 대체로 일치했고, `AGENTS.md`의 spec 포인터(`specs/001-photoscan-verify-gate`, `tasks.md` 부재 명시)는 실측과 일치했다.

## 7. Recommended Fix Plan

실제 코드는 수정하지 않는다. 아래는 우선순위 순 작업 제안이다.

### Phase 1 — Immediate (Watch 생명주기)

1. ISSUE-001: `AutoProcessor` 세대 카운터 + stale 결과 폐기 (+ 회귀 테스트 2건).
2. ISSUE-002: 주기적 재스캔 타이머 또는 `error_occurred` 임계치 기반 전체 재스캔 (+ 회귀 테스트).
3. ISSUE-003: `SettingsManager.save` 원자 저장 (tmp+replace, 인덱스 저장과 동일 패턴).

### Phase 2 — Stability (예외·입력·상태·문서)

4. ISSUE-004: getsize 실패 시 스킵+경고 정책화.
5. ISSUE-005: exit code 우선순위 문서화(README/CLI help) + 혼합 케이스 selftest.
6. ISSUE-006: 5.x DNN 문구 정정(또는 체크박스 비활성화). YuNet은 별도 spec으로 분리.
7. ISSUE-007: summary에 job 기록 여부 명시. GUI finalize 경로 동일 패턴인지 확인.
8. ISSUE-008: 멀티→단일 폴백 시 PARTIAL 기록 또는 토글 분리.
9. 문서 불일치 3건 수정(CLAUDE.md 의존성, CONTRIBUTING 파이프라인).
10. verify 게이트에 `tests/test_ui_fluent.py` 추가(빠르고 headless 안전).

### Phase 3 — Structural (후속 spec 대상)

11. YuNet 번들 DNN 백엔드 (Caffe 경로 대체, eye-cascade 대체 검토 포함).
12. 그림자·조명 불균일 제거 파이프라인 (설정 토글 + selftest).
13. CI 매트릭스 3.12/3.13 확대 + 깨진 프로젝트 `.venv` 재생성 + `;opencv/` 잔재 정리.
14. `get_review_item`의 전건 스캔(L261–268, LIMIT 2000 로드 후 선형 탐색) — 기능상 무해하나 쿼리 1건으로 축소 가능. 측정 후 판단.

## 8. Test Recommendations

게이트 현황: `verify.*` = compileall + selftest(전체) + pytest 1파일 + ruff + pyright. 아래는 파일·조건·기대값을 명시한 추가 제안이다.

### Unit

- `test_ui_fluent.py`를 verify 게이트에 포함 (입력: 없음, 기대: 전원 통과 <5s, headless).
- 설정 손상 JSON → `SettingsManager.load()` 기본값 폴백 (입력: 잘린 settings.json, 기대: 예외 없이 `AppSettings()` + error 로그).
- 설정 저장 원자성 (입력: 기록 중 `OSError` 주입, 기대: 기존 파일 바이트 불변 + `False` 반환).
- exit code 혼합 (입력: cancelled=True, failed=2 progress, 기대: 130 + summary에 failed 병기 — 문서 정책 확정 후).
- `validate_settings` — `failed_folder_name=".."`, `"CON"`, 분류 폴더 예약어 (입력: 변조 settings, 기대: issue key별 차단).

### Integration

- Watch stop→restart 경합 (입력: 2s 지연 콜백 처리 중 stop→start, 기대: 구 결과 미반영 + 신 세션 지표 오염 없음).
- Watch 이벤트 유실 복구 (입력: 신호 차단 + 파일 투입, 기대: 재스캔 주기 내 처리).
- CLI 읽기전용 DB (입력: `PHOTOCROPPER_LIBRARY_DB` 읽기전용 경로, 기대: exit 0 + 결과물 존재 + job 부재 + warning).
- 멀티 후반 예외 (입력: `_process_multi_photo` 후반 raise 주입, 기대: 최종 상태·출력 경로 정책과 일치).
- Offline DNN (입력: `PHOTOCROPPER_OFFLINE=1` + `use_dnn=True`, 기대: 다운로드 시도 없음 + Haar 결과).

### End-to-End

- GUI/CLI/Watch 동일 입출력 계약: recursive + output-in-input 차단이 세 경로에서 동일 에러로 거부됨.
- `skip_processed` + `partial` 인덱스 왕복: 부분 저장 → 재실행 시 재처리 + warning, 성공 저장 → 스킵.
- 분류 폴더 locale 변경 → signature 변경 → 재처리 (서명 민감도).

### Concurrency

- 배치 `--jobs N` 병렬 처리에서 출력 예약 락(`_output_reservation_lock`) 경합 시 파일명 충돌 없음(동일 입력 N회 동시 투입).
- Watch 고속 연속 투입(100개瞬時) 시 큐·지표 정합성.

### Regression

- synthetic no-photo accurate 모드 false positive 회귀 (기존 selftest 유지).
- EXIF 회전·unicode 경로·grayscale 워터마크 (기존 io_enhance 계열 유지).
- Pillow 13 / numpy 2.5 / contrib 5.x 조합 selftest 전체 (이번 감사에서 통과 — 게이트로 유지).

### Platform-specific

- Linux headless(`QT_QPA_PLATFORM=offscreen`)에서 Qt selftest 전원 통과 (CI에서 이미 수행 중 — 유지).
- Windows 예약어·대소문자 경로, 긴 경로(`\\?\` 아님)에서의 출력·인덱스·DB 경로 처리.
- NAS/이동식 미디어 감시 1시간 soak + 재스캔 동작 확인 (ISSUE-002 수정 후).

## 9. Final Assessment

| 영역 | 평가 | 근거 |
|---|---|---|
| Functional Correctness | Good | 핵심 크롭·배치·CLI·라이브러리 경로 selftest+131 pytest 통과, 폴백 계약 selftest 보유 |
| Runtime Stability | Acceptable | Watch 생명주기 경합 2건이 조건부로 안정성 저하, 그 외 가드·타임아웃·폴백 양호 |
| Data Integrity | Good | SQLite WAL+트랜잭션+파라미터 쿼리, 인덱스 원자 저장, 출력 전 검증. 손상 가능 경로 없음 |
| Error Resilience | Good | 폴백 4종(Haar/DNN·단일/멀티·기본값 설정·최종화 경고) 동작 확인, 남은 것은 조용한 우회 2건 |
| Cross-platform Robustness | Acceptable | Windows 실측 통과, Linux CI 존재. Watch의 FS 의존 실패 모드가 미흡 |
| Test Confidence | Good | selftest 전체 + pytest 131 + ruff + pyright 0. 느린 registry는 opt-in, UI fluent는 게이트 밖(갭) |

**먼저 수정할 문제 3개:** (1) Watch stale worker 세대 구분 — ISSUE-001, (2) 감시 유실 복구 재스캔 — ISSUE-002, (3) 설정 저장 원자화 — ISSUE-003.

## 10. 이전 감사(2026-06-29) 조치 상태 업데이트

| 구 권고 | 상태 |
|---|---|
| `;opencv/` → `opencv/` 리네이밍 | 완료 (잔재 `build/`·`dist/`만 남음 — §5 추정) |
| `scripts/verify.ps1`/`.sh` | 완료 (+ 이번에 ruff 단계 추가됨) |
| selftest 러너 개선 | 완료 (이름 출력·필터·traceback) |
| winotify pyright 호환 | 완료 (감사 시점 pyright 0 errors) |
| Git + CI | 완료 (git 존재, `verify.yml` Win+Linux) |
| 싱글톤 reset + env 오버라이드 | 완료 (`test_reset`, `PHOTOCROPPER_LIBRARY_DB`, `PHOTOCROPPER_OFFLINE`) |
| pytest + `tests/` | 완료 (3개 파일, 131 테스트) |
| `CONTRIBUTING.md` | 완료 (단 ruff 단계 문구만 구버전 — §6) |
| 문서 동기화 | 부분 완료 (CLAUDE.md 의존성 블록이 이번 전환에서 다시 어긋남 — §6) |
| 벤치마크 synthetic CI 게이트 | 부분 완료 (라벨 없으면 skip 유지) |
| DetectionPipeline·프리셋 | 완료 |
| `getsize` silent pass | **미해결** — 본 감사 ISSUE-004로 승격 |
| CLI 130 vs failed 우선순위 | **미해결** — 본 감사 ISSUE-005로 승격 (여전히 미문서) |
| DNN 최초 실행 네트워크 의존 | **변화** — 5.x에서 Caffe 경로 자체가 소멸, 조용한 Haar 폴백으로 전환 (ISSUE-006). `PHOTOCROPPER_OFFLINE` 가드는 유효 |
| 싱글톤 격리 | 완료 (reset 헬퍼 + 테스트 주입). 잔여 Watch 경합은 싱글톤이 아닌 생명주기 문제 |
| selftest 모듈 패치 | 완료 (try/finally + registry 유지). 패치 실패 시 오염 가능성은 구조적으로 잔존하나 미발현 |

---

*감사 수행: 2026-11-29 | 코드 수정 없음. 검증 실행: compileall OK · selftest SELFTEST OK · pytest 131 passed · ruff clean · pyright 0 errors (모두 현재 트리에서 실행). CodeGraph MCP 대신 동등 CLI(`codegraph explore`)를 사용했다.*

## 11. 조치 기록 (2026-11-29 — 본 감사 제안 전체 반영)

사용자 요청으로 §4·§5·§6·§7의 전 항목을 구현했다. 검증은 재생성된 프로젝트 venv(Python 3.15.2, 신 requirements 전체 설치)에서 실행: **compileall OK · selftest SELFTEST OK · pytest 142 passed(신규 11건 포함) · ruff clean · pyright 0 errors**.

| 항목 | 조치 |
|---|---|
| ISSUE-001 | `AutoProcessor` 세대 카운터 + stale 결과 폐기 (`auto_processor.py`). 테스트 1건 추가 |
| ISSUE-002 | `FolderWatcher.rescan_known_directories()` + 60s 주기 재스캔 타이머. 테스트 1건 추가 |
| ISSUE-003 | `SettingsManager.save` tmp+`os.replace` 원자 저장. 테스트 1건 추가 |
| ISSUE-004 | getsize 실패 시 SKIPPED+warning (조용한 우회 제거). 테스트 1건 추가 |
| ISSUE-005 | 동작은 테스트로 잠겨 있었음을 확인(§4 정정). README 종료 코드 표 추가로 문서화 완료 |
| ISSUE-006 | **YuNet 백엔드로 해소**: `detect_yunet.py` 신규 + `FaceDetector`가 YuNet(5.x/4.x)→Caffe(4.x)→Haar 순으로 선택. eye 랜드마크가 있으면 Haar eye cascade 건너뜀. 툴팁은 backend 유무에 따라 분기. 테스트 4건 추가 |
| ISSUE-007 | job 기록 불가 시 stderr NOTE 명시. 테스트 1건 추가 |
| ISSUE-008 | `multi_photo.fallback_to_single` 설정 추가(기본 True, 기존 동작 유지). 테스트 1건 추가 |
| 문서 불일치 3건 | CLAUDE.md 의존성 블록·CONTRIBUTING 파이프라인 갱신, DNN 문구 backend 분기 |
| verify 게이트 | `tests/test_ui_fluent.py` 추가 (19 passed 확인) |
| YuNet (Likely Gap) | 구현 완료. 모델 SHA-256 검증 다운로드 + 오프라인 폴백. 실측: backend=yunet 로드·검출 정상 |
| 그림자 제거 (Likely Gap) | `normalize_illumination()` + `smart_enhancement.normalize_lighting` opt-in(기본 off) + 배치 파이프라인 연결. 테스트 1건 추가 |
| CI 매트릭스 | 3.11 → 3.11/3.12/3.13 (contrib abi3 휠 근거) |
| 깨진 `.venv` | Python 3.15로 재생성 + requirements-dev 전체 설치 |
| `;opencv/` 잔재 | 삭제 (build/ 355+dist/스냅샷·`__pycache__`, 미추적·gitignore 지정 레거시) |
| `get_review_item` 전건 스캔 | `WHERE id = ?` 직접 조회로 변경 (기존 review 테스트로 계약 검증) |

