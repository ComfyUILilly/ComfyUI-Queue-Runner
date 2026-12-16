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
| `sampler` | 기본 sampler 설정 및 모델 프로필별 Steps, 분할 단계, CFG, Sampler, Scheduler, Shift 재정의 | 57, 58, 54, 55 |
| `models` | High/Low UNET 모델 파일명 및 모델 순환 프로필 | 37, 56 |
| `lora` | High/Low LoRA 파일명과 강도 (모델 프로필별 지정 가능) | 자동 생성 |
| `output` | 저장 경로 접두사와 타임스탬프 사용 여부 | 61 |
| `seed` | 매회 seed 무작위 변경 여부 | seed가 있는 모든 노드 |
| `prompts` | Positive/Negative TXT 파일 경로 | 102, 7 |

### 일정 횟수마다 모델 무작위 교체

여러 모델을 등록해 일정 수의 **생성 성공**이 누적될 때마다 다음 모델을 무작위로 선택할 수 있습니다. WAN 2.2처럼 High/Low UNET을 한 쌍의 프로필로 등록하고, 프로필마다 반드시 적용할 LoRA 목록도 함께 지정합니다.

```yaml
models:
  rotation:
    every: 8
    profiles:
      - name: 'Model 1'
        high_unet_name: 'wan\\Model1_HIGH.safetensors'
        low_unet_name: 'wan\\Model1_LOW.safetensors'
        sampler:
          steps: 8
          split_step: 2
          cfg: 2.0
          sampler_name: euler
          scheduler: simple
          shift: 5
        lora:
          high:
            - name: 'wan\\Model1_Required_HIGH.safetensors'
              strength: 1.0
          low:
            - name: 'wan\\Model1_Required_LOW.safetensors'
              strength: 1.0

      - name: 'Model 2'
        high_unet_name: 'wan\\Model2_HIGH.safetensors'
        low_unet_name: 'wan\\Model2_LOW.safetensors'
        lora:
          high:
            - name: 'wan\\Model2_Required_HIGH.safetensors'
              strength: 0.8
          low:
            - name: 'wan\\Model2_Required_LOW.safetensors'
              strength: 0.8

      - name: 'Model 3'
        high_unet_name: 'wan\\Model3_HIGH.safetensors'
        low_unet_name: 'wan\\Model3_LOW.safetensors'
        # No lora section: both High and Low use empty LoRA lists.
```

- `every: 8`: 한 프로필로 생성 성공이 8회 확인되면 다음 프로필을 선택합니다.
- 첫 프로필도 무작위로 선택합니다. 다음 프로필은 직전과 다른 프로필 중에서 무작위로 선택합니다(프로필이 하나뿐이면 그대로 유지).
- 각 프로필의 `lora.high`와 `lora.low`는 해당 모델 전용입니다. 다른 프로필이나 전역 LoRA 설정이 섞이지 않습니다.
- 각 프로필에 `sampler`를 지정하면 해당 프로필이 선택된 동안만 적용됩니다. `steps`, `split_step`, `cfg`, `sampler_name`, `scheduler`, `shift`를 프로필마다 다르게 설정할 수 있습니다. 지정하지 않은 항목은 최상위 `sampler` 값을 상속합니다. `split_step`은 최종 `steps`보다 작아야 합니다.
- 특정 모델에 LoRA가 필요 없다면 프로필에서 `lora` 항목 자체를 생략하면 됩니다. High/Low 모두 빈 목록으로 처리됩니다. 한쪽만 제외하려면 `lora.high: []` 또는 `lora.low: []`처럼 해당 목록을 비우면 됩니다. 제외된 단계에 기존 `LoraLoaderModelOnly` 노드가 있으면 제거하고 원래 모델 연결을 복구합니다.
- `models.high_unet_name`, `models.low_unet_name` 및 최상위 `lora` 설정은 순환 기능을 사용하지 않을 때 기본값으로 적용됩니다.
- 현재 모델, 배치 내 성공 횟수, 진행 중인 Prompt ID는 설정 파일 옆의 `model_rotation_state.json`에 저장됩니다. 이 상태 파일은 실행 중 자동 생성되며 Git 저장소에는 올라가지 않습니다. 프로그램을 다시 실행해도 이어집니다. 프로필 구성이 바뀌면 새 순환으로 시작합니다.
- 배치 횟수는 제출 수가 아니라 ComfyUI의 `/history/{prompt_id}`에서 성공 상태가 확인된 작업만 셉니다. 실패하거나 실행 기록을 확인할 수 없는 작업은 횟수에 포함하지 않고 같은 모델을 유지합니다.

순환을 끄려면 `models.rotation` 항목을 제거하면 됩니다.

### 여러 개의 LoRA 설정

사용자는 LoRA 모델 파일명과 강도만 지정하면 됩니다. 노드 ID는 Runner가 현재 워크플로와 충돌하지 않도록 자동으로 생성하고 연결하므로 직접 입력하거나 관리할 필요가 없습니다.

```yaml
lora:
  high:
    - name: 'wan\\SmoothXXXAnimation_High.safetensors'
      strength: 1.0
    - name: 'wan\\wan2.2_i2v_A14b_high_noise_lora_rank64_lightx2v_4step_1022.safetensors'
      strength: 1.0
  low:
    - name: 'wan\\SmoothXXXAnimation_Low.safetensors'
      strength: 1.0
    - name: 'wan\\wan2.2_i2v_A14b_low_noise_lora_rank64_lightx2v_4step_1022.safetensors'
      strength: 1.0
```

목록 순서대로 LoRA를 연결합니다. 첫 번째 LoRA는 해당 High/Low UNET에 연결되고, 다음 LoRA는 직전 LoRA에 연결됩니다. 마지막 LoRA 출력은 기존 후속 모델 입력에 자동 연결됩니다.

LoRA를 사용하지 않으려면 `lora` 항목을 통째로 생략하거나 `lora: {}`로 설정하면 됩니다. 특정 단계만 제외하려면 해당 목록을 비웁니다(`high: []` 또는 `low: []`). 제외된 단계에 기존 `LoraLoaderModelOnly` 노드가 있으면 제거하고 원래 모델 연결을 복구합니다. 기존 설정 파일에 남아 있는 `node_id` 값은 호환성을 위해 무시되며, 새 노드 ID는 항상 자동으로 정해집니다.

기존 `high_strength`/`low_strength` 설정도 이전 버전 호환을 위해 지원합니다.

### 두 단계 KSampler

현재 워크플로는 KSamplerAdvanced 두 개를 연결한 2단계 구성입니다.

- `sampler.steps`: 두 노드의 총 Steps를 동일하게 설정합니다.
- `sampler.split_step`: 첫 번째 노드의 `end_at_step`과 두 번째 노드의 `start_at_step`을 동시에 설정합니다.

`split_step`은 0 이상이며 총 Steps보다 작아야 합니다. 예를 들어 Steps가 4이고 split_step이 2이면 첫 번째 단계는 0~2, 두 번째 단계는 2~4에 해당합니다.

### 워크플로 노드 ID 변경

다른 버전의 워크플로에서 입력 대상 노드 ID가 달라졌다면 `node_ids` 섹션을 수정하세요. LoRA 노드 ID는 자동으로 할당되므로 직접 수정할 필요가 없습니다.

## 프롬프트 편집

긴 프롬프트를 YAML 안에서 편집하지 않아도 됩니다.

- `Prompts/positive/*.txt`: Positive Prompt의 각 부분
- `Prompts/negative_prompt.txt`: Negative Prompt 전체

Positive TXT 파일은 `settings.yaml`의 `prompts.positive_files` 순서대로 읽어 빈 줄을 사이에 두고 합칩니다. 파일을 추가/삭제하거나 순서를 바꾸려면 이 목록을 편집하세요.

현재 워크플로의 ImpactWildcardProcessor(노드 102)는 `mode: populate`를 유지합니다. Runner는 외부 프롬프트를 `wildcard_text`와 `populated_text` 양쪽에 넣어, populate/fixed 모드 모두에서 입력 내용이 일관되게 적용되도록 합니다. Wildcard 확장 기능은 계속 노드에서 처리됩니다.

## 매회 자동 적용 기능

- **랜덤 Seed**: `seed.randomize: true`이면 모든 숫자형 `seed` 및 `*_seed` 입력을 새 64비트 난수로 변경합니다. 값은 콘솔에 출력합니다. 연결된 seed 입력은 변경하지 않습니다.
- **파일명 접두사**: 모델 순환을 사용하면 활성 프로필 이름을 각 `filename_prefix` 뒤에 `-Model 1` 형식으로 추가합니다. `output.timestamp: true`이면 그 뒤에 `-yyyyMMdd_HHmmss`를 붙입니다. 타임스탬프를 꺼도 모델 프로필 이름은 유지됩니다.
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
