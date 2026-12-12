# ComfyUI Queue Runner

ComfyUI 작업 큐가 완전히 비워질 때까지 기다린 다음, 워크플로와 사용자 설정을 다시 읽어 API로 제출하는 반복 실행기입니다.

## 폴더 구성

```text
ComfyUI-Queue-Runner/
├─ run.bat
├─ comfyui_queue_runner.py
├─ workflow.json              # 기존 API 워크플로 (직접 보관)
├─ settings.yaml              # 자주 바꾸는 설정
└─ Prompts/
   ├─ positive/
   │  ├─ 01_body_motion.txt
   │  ├─ 02_object_motion.txt
   │  ├─ 03_facial_expression.txt
   │  ├─ 04_camera.txt
   │  ├─ 05_loop.txt
   │  └─ 06_additional.txt
   └─ negative_prompt.txt
```

워크플로 파일은 저장소에 올릴 필요가 없습니다. 프로젝트 폴더에 기존 `workflow.json`, `workflow.yml` 또는 `workflow.yaml`을 두면 됩니다.

## 실행

`run.bat`을 실행하면 기본적으로 무한 반복합니다.

1. ComfyUI 실행/대기 큐가 모두 비워질 때까지 기다립니다.
2. 매회 워크플로 파일과 `settings.yaml`을 다시 읽습니다.
3. 지정된 프롬프트 TXT 파일을 다시 읽고 설정을 워크플로에 적용합니다.
4. seed 난수화와 파일명 타임스탬프를 적용한 뒤 ComfyUI에 제출합니다.
5. 완료될 때까지 기다린 뒤 다음 회차를 시작합니다.

중지는 `Ctrl+C`입니다. 한 번만 제출하려면 `run.bat --once`를 사용합니다.

다른 워크플로를 지정할 수도 있습니다.

```bat
run.bat "D:\Workflows\my workflow.json"
run.bat "D:\Workflows\my workflow.yaml" --once
```

설정 파일을 다른 경로에서 사용하려면 `--settings`를 지정합니다.

```bat
run.bat --settings "D:\Profiles\wan_settings.yaml"
```

## settings.yaml

`settings.yaml`에는 사용자가 자주 조정할 값을 모아 둡니다.

| 섹션 | 기능 | 현재 워크플로 노드 |
|---|---|---|
| `input` | 입력 이미지 폴더, 하위 폴더, 이미지 수, 정렬 | 99 |
| `resolution` | 메가픽셀, 해상도 단계, 업스케일 방식 | 98 |
| `video` | 프레임 수와 FPS | 67, 60 |
| `sampler` | Steps, 분할 단계, CFG, Sampler, Scheduler, Shift | 57, 58, 54, 55 |
| `models` | High/Low UNET 모델 파일명 | 37, 56 |
| `lora` | High/Low 여러 LoRA 파일명과 강도 | 설정 목록의 노드 ID |
| `output` | 저장 경로 접두사와 타임스탬프 사용 여부 | 61 |
| `seed` | 매회 seed 무작위 변경 여부 | seed가 있는 모든 노드 |
| `prompts` | Positive/Negative TXT 파일 경로 | 102, 7 |

### 모델 파일 변경

`models.high_unet_name`과 `models.low_unet_name`에 ComfyUI `models/unet` 폴더 기준 모델 파일명을 지정합니다. 하위 폴더를 사용하는 경우 `wan\모델파일명.safetensors`처럼 상대 경로를 적습니다. 두 값은 각각 High UNET(노드 37)과 Low UNET(노드 56)의 `unet_name` 입력에 적용됩니다.

### 여러 개의 LoRA 설정

`lora.high`와 `lora.low`에 각 단계에서 사용할 LoRA 노드를 목록으로 지정합니다. 각 항목은 `name`, `strength`, 선택 항목인 `node_id`로 구성됩니다. `node_id`는 숫자뿐 아니라 문자열 ID도 사용할 수 있습니다. 생략하면 사용하지 않는 숫자 ID를 자동 할당하고 `LoraLoaderModelOnly` 노드를 생성합니다. `lora` 섹션을 통째로 생략하거나 `lora: {}` 또는 `high: []`, `low: []`로 비워 두면 LoRA 노드를 생성하거나 기존 연결을 변경하지 않습니다. 설정에서 제외된 High/Low UNET의 기존 `LoraLoaderModelOnly` 노드는 API 제출 전에 제거하고, 연결된 모델 입력은 해당 UNET(또는 직전의 비-LoRA 모델 노드)로 되돌립니다. High만 비우면 High 체인만 제거하고 Low는 별도로 처리합니다. UNET과 연결되지 않은 독립적인 LoRA 노드는 건드리지 않습니다. 아래 예시는 High/Low 각각 두 개의 LoRA를 순서대로 연결하는 설정입니다.

```yaml
lora:
  high:
    - node_id: '91'
      name: 'wan\\SmoothXXXAnimation_High.safetensors'
      strength: 1.0
    - node_id: '107'
      name: 'wan\\wan2.2_i2v_A14b_high_noise_lora_rank64_lightx2v_4step_1022.safetensors'
      strength: 1.0
  low:
    - node_id: '92'
      name: 'wan\\SmoothXXXAnimation_Low.safetensors'
      strength: 1.0
    - node_id: '108'
      name: 'wan\\wan2.2_i2v_A14b_low_noise_lora_rank64_lightx2v_4step_1022.safetensors'
      strength: 1.0
```

LoRA를 더 추가하려면 해당 단계 목록에 항목을 추가하면 됩니다. Runner가 API 워크플로에 `LoraLoaderModelOnly` 노드를 자동 생성하고, 첫 노드는 해당 High/Low UNET에, 이후 노드는 직전 LoRA 노드에 연결합니다. 마지막 LoRA 노드를 기존 하위 모델 입력에 자동 연결하므로 워크플로 편집기에서 노드를 직접 추가하거나 선을 연결할 필요가 없습니다. `node_id`를 지정하면 숫자 또는 문자 ID 모두 해당 ID를 사용하며, 생략하면 현재 워크플로의 숫자 ID와 설정에서 예약한 ID를 피해서 비어 있는 숫자 ID를 할당합니다. 기존에 해당 ID의 `LoraLoaderModelOnly` 노드가 있으면 재사용합니다. 기존 `high_strength`/`low_strength` 설정도 이전 버전 호환을 위해 지원합니다.

### 두 단계 KSampler

현재 워크플로는 KSamplerAdvanced 두 개를 연결한 2단계 구성입니다.

- `sampler.steps`: 두 노드의 총 Steps를 동일하게 설정합니다.
- `sampler.split_step`: 첫 번째 노드의 `end_at_step`과 두 번째 노드의 `start_at_step`을 동시에 설정합니다.

`split_step`은 0 이상이며 총 Steps보다 작아야 합니다. 예를 들어 Steps가 4이고 split_step이 2이면 첫 번째 단계는 0~2, 두 번째 단계는 2~4에 해당합니다.

### 노드 ID 변경

다른 버전의 워크플로에서 노드 ID가 달라졌다면 `node_ids` 섹션을 수정하세요. 나머지 설정은 노드 ID를 직접 수정할 필요가 없습니다.

## 프롬프트 편집

긴 프롬프트를 YAML 안에서 편집하지 않아도 됩니다.

- `Prompts/positive/*.txt`: Positive Prompt의 각 부분
- `Prompts/negative_prompt.txt`: Negative Prompt 전체

Positive TXT 파일은 `settings.yaml`의 `prompts.positive_files` 순서대로 읽어 빈 줄을 사이에 두고 합칩니다. 파일을 추가/삭제하거나 순서를 바꾸려면 이 목록을 편집하세요.

현재 워크플로의 ImpactWildcardProcessor(노드 102)는 `mode: populate`를 유지합니다. Runner는 외부 프롬프트를 `wildcard_text`와 `populated_text` 양쪽에 넣어, populate/fixed 모드 모두에서 입력 내용이 일관되게 적용되도록 합니다. Wildcard 확장 기능은 계속 노드에서 처리됩니다.

## 매회 자동 적용 기능

- **랜덤 Seed**: `seed.randomize: true`이면 모든 숫자형 `seed` 및 `*_seed` 입력을 새 64비트 난수로 변경합니다. 값은 콘솔에 출력합니다. 연결된 seed 입력은 변경하지 않습니다.
- **파일명 타임스탬프**: `output.timestamp: true`이면 모든 `filename_prefix` 뒤에 `-yyyyMMdd_HHmmss`를 추가합니다.
- 원본 워크플로, 설정 파일, 프롬프트 TXT는 수정하지 않습니다.
- 설정과 TXT는 큐가 비워진 뒤 매회 다시 읽으므로, 작업이 실행되는 동안 저장한 변경 사항은 다음 제출에 반영됩니다.

## 테스트\n\n프로젝트 루트에서 `python -m unittest discover -s tests -v`를 실행하면 LoRA 노드 생성, 문자열 ID, 자동 ID 예약, 중복 ID, LoRA 미사용 시나리오를 검사할 수 있습니다.\n\n## YAML 라이브러리

`settings.yaml`과 YAML 워크플로에는 PyYAML이 필요합니다. JSON 워크플로를 쓰더라도 설정 파일은 YAML이므로 PyYAML이 필요합니다. ComfyUI에 포함된 임베디드 Python에 없으면 설치합니다.

```bat
..\ComfyUI_windows_portable2\python_embeded\python.exe -m pip install pyyaml
```

## 주의

- 이 설정 매핑은 제공된 WAN 2.2 워크플로의 노드 ID를 기준으로 만들어졌습니다.
- 노드 ID나 입력 이름이 다르면 제출 전에 명확한 오류를 표시합니다.
- ComfyUI 서버가 실행 중이어야 합니다.


## API 요청 대기

ComfyUI API 요청에는 별도의 HTTP 시간 제한을 적용하지 않습니다. ComfyUI가 긴 생성 작업 중이거나 응답이 늦어도 Runner가 20초 제한으로 요청을 중단하지 않고 응답을 기다립니다. 단, ComfyUI 서버가 응답하지 않으면 해당 API 요청도 계속 대기할 수 있습니다.
