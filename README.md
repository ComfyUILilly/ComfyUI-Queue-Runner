# ComfyUI Queue Runner

ComfyUI의 작업 큐가 완전히 비워질 때까지 기다렸다가 워크플로 JSON을 제출합니다. 기본 동작은 반복 실행이며, 각 반복마다 워크플로 파일을 다시 읽습니다.

## 파일 구성

- `comfyui_queue_runner.py` — 큐 확인 및 API 요청
- `run.bat` — 지정된 임베디드 Python으로 실행
- `workflow.json` — 기본 워크플로 파일명. 프로젝트 루트에 직접 넣어 사용합니다.

## 실행 방법

### 1. 기본 반복 실행

프로젝트 루트에 `workflow.json`을 저장하고 `run.bat`을 실행합니다.

기본 실행은 다음을 무한 반복합니다.

1. ComfyUI의 실행 중 작업과 대기 작업이 모두 끝날 때까지 기다립니다.
2. 큐가 비워지면 워크플로 JSON 파일을 새로 읽습니다.
3. `POST /prompt`로 워크플로를 제출합니다.
4. 제출한 작업이 끝나 큐가 다시 비워지면 1번부터 반복합니다.

반복 실행을 중지하려면 콘솔 창에서 **Ctrl+C**를 누릅니다. 이미 ComfyUI에 제출된 작업은 Runner를 중지한 뒤에도 ComfyUI에서 계속 실행될 수 있습니다.

### 2. 한 번만 실행

한 번 제출한 뒤 종료하려면 다음과 같이 실행합니다.

```bat
run.bat --once
```

### 3. 다른 워크플로 실행

JSON 파일을 `run.bat` 위로 드래그 앤 드롭합니다. 반복 실행 중에도 지정한 파일을 매 회차 다시 읽습니다.

```bat
run.bat "D:\Workflows\my workflow.json"
```

드래그 앤 드롭한 파일 경로가 기본 `workflow.json`보다 우선합니다. 1회 실행을 함께 지정하려면 다음과 같이 사용합니다.

```bat
run.bat "D:\Workflows\my workflow.json" --once
```

## 워크플로 JSON 형식

ComfyUI의 일반 캔버스용 JSON이 아니라 **API Format JSON**을 사용해야 합니다. ComfyUI에서 개발자 모드 옵션을 활성화한 뒤 `Save (API Format)`으로 저장한 파일을 사용하세요.

스크립트는 다음 두 가지 입력 형태를 지원합니다.

1. API Format 워크플로 객체: 내부 데이터를 `{"prompt": ...}`로 감싸서 `/prompt`에 전송합니다.
2. 이미 `prompt` 항목으로 감싸진 API 요청 객체: 해당 JSON 객체를 그대로 전송합니다.

## Python 경로

`run.bat`은 BAT 파일의 위치를 기준으로 아래 경로를 사용합니다.

```text
..\ComfyUI_windows_portable2\python_embeded\python.exe
```

프로젝트 폴더와 `ComfyUI_windows_portable2` 폴더는 같은 상위 폴더 아래에 있어야 합니다. BAT는 실행 전에 작업 디렉터리를 프로젝트 폴더로 변경하므로, 명령 프롬프트에서 상대 경로로 전달한 워크플로 파일도 프로젝트 폴더 기준으로 해석됩니다.

`run.bat`은 Windows 명령 프롬프트의 코드페이지 및 한글 파일 인코딩 문제를 피하기 위해 ASCII 문자만 사용합니다. `chcp`로 코드페이지를 변경하지 않습니다.

추가 Python 패키지는 필요하지 않습니다. Python 표준 라이브러리만 사용합니다.

## 서버 주소 및 대기 간격 변경

기본 서버 주소는 `http://127.0.0.1:8188`입니다. 다른 주소를 쓰는 경우 다음처럼 실행할 수 있습니다.

```bat
run.bat --server http://127.0.0.1:8188
```

대기 확인 간격은 초 단위로 지정할 수 있습니다. 기본값은 2초입니다.

```bat
run.bat --poll-interval 1.0
```

또는 `COMFYUI_URL` 환경 변수를 설정할 수 있습니다.

## 참고

- 큐가 비었는지 확인한 직후 다른 프로그램이 작업을 추가할 수 있습니다. ComfyUI API에는 큐 확인과 제출을 하나의 원자적 작업으로 묶는 기능이 없으므로, 외부 프로그램과 동시에 제출하는 상황까지 완전히 직렬화하지는 못합니다.
- JSON 파일을 각 회차 제출 직전에 다시 읽습니다. 이전 작업이 실행되는 동안 파일을 편집하고 저장하면 다음 회차에 반영됩니다.
- ComfyUI 서버가 실행 중이어야 합니다.
