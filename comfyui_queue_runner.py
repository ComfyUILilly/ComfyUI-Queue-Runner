#!/usr/bin/env python3
"""Continuously submit the latest ComfyUI workflow whenever the queue is empty."""

from __future__ import annotations

import argparse
import json
from datetime import datetime
import math
import os
import secrets
import sys
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

DEFAULT_SERVER = "http://127.0.0.1:8188"
DEFAULT_POLL_INTERVAL = 2.0


class ComfyUIError(RuntimeError):
    """Raised when a ComfyUI API request or response fails."""


def default_workflow_path(project_root: Path) -> Path:
    """Find the default workflow, preferring JSON before YAML."""
    for filename in ("workflow.json", "workflow.yml", "workflow.yaml"):
        candidate = project_root / filename
        if candidate.is_file():
            return candidate
    return project_root / "workflow.json"


def parse_args() -> argparse.Namespace:
    project_root = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(
        description=(
            "Wait until the ComfyUI queue is empty, reload a workflow JSON file, "
            "and submit it. Repeats continuously unless --once is specified."
        )
    )
    parser.add_argument(
        "workflow_file",
        nargs="?",
        help="Workflow .json, .yml, or .yaml path. Defaults to the first available default workflow in the project root.",
    )
    parser.add_argument(
        "--settings",
        help="Settings YAML path. Defaults to settings.yaml in the project root.",
    )
    parser.add_argument(
        "--server",
        default=os.environ.get("COMFYUI_URL", DEFAULT_SERVER),
        help=f"ComfyUI server URL (default: {DEFAULT_SERVER}, or COMFYUI_URL).",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=DEFAULT_POLL_INTERVAL,
        help=f"Queue polling interval in seconds (default: {DEFAULT_POLL_INTERVAL}).",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Submit one workflow only, then exit. The default is continuous repetition.",
    )
    parser.add_argument(
        "--project-root",
        action="store_true",
        help="Show the project root and default workflow path, then exit.",
    )
    args = parser.parse_args()

    if args.project_root:
        print(f"Project root: {project_root}")
        print(f"Default workflow: {default_workflow_path(project_root)}")
        raise SystemExit(0)

    if args.poll_interval <= 0:
        parser.error("--poll-interval must be greater than 0.")

    args.workflow_path = (
        Path(args.workflow_file).expanduser().resolve()
        if args.workflow_file
        else default_workflow_path(project_root)
    )
    args.settings_path = (
        Path(args.settings).expanduser().resolve()
        if args.settings
        else project_root / "settings.yaml"
    )
    args.server = args.server.rstrip("/")
    if not args.server.startswith(("http://", "https://")):
        parser.error("--server must start with http:// or https://.")
    return args


def read_json_response(response_bytes: bytes, description: str) -> Any:
    try:
        return json.loads(response_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ComfyUIError(f"{description}: 서버가 올바른 JSON을 반환하지 않았습니다: {exc}") from exc


def api_request(server_url: str, endpoint: str, method: str = "GET", payload: Any = None) -> Any:
    url = f"{server_url}{endpoint}"
    body = None
    headers = {"Accept": "application/json"}

    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"

    request = Request(url, data=body, headers=headers, method=method)

    try:
        with urlopen(request) as response:
            response_body = response.read()
    except HTTPError as exc:
        error_body = exc.read()
        try:
            error_detail = json.loads(error_body.decode("utf-8", errors="replace"))
            error_text = json.dumps(error_detail, ensure_ascii=False)
        except (UnicodeDecodeError, json.JSONDecodeError):
            error_text = error_body.decode("utf-8", errors="replace").strip()
        raise ComfyUIError(
            f"ComfyUI API 오류: {method} {endpoint} (HTTP {exc.code})\n{error_text}"
        ) from exc
    except URLError as exc:
        reason = getattr(exc, "reason", exc)
        raise ComfyUIError(
            f"ComfyUI 서버에 연결할 수 없습니다: {url}\n"
            f"서버가 실행 중인지, 주소와 포트가 맞는지 확인하세요.\n원인: {reason}"
        ) from exc

    if not response_body:
        return {}
    return read_json_response(response_body, f"{method} {endpoint}")


def get_queue_counts(server_url: str) -> tuple[int, int]:
    queue_info = api_request(server_url, "/queue")
    if not isinstance(queue_info, dict):
        raise ComfyUIError("/queue 응답 형식이 올바르지 않습니다.")

    running = queue_info.get("queue_running", [])
    pending = queue_info.get("queue_pending", [])
    if not isinstance(running, list) or not isinstance(pending, list):
        raise ComfyUIError("/queue 응답에 queue_running 또는 queue_pending 목록이 없습니다.")

    return len(running), len(pending)


def wait_until_queue_is_empty(server_url: str, poll_interval: float) -> None:
    print(f"ComfyUI 서버: {server_url}")
    print("큐 상태 확인 중...")
    previous_state: tuple[int, int] | None = None

    while True:
        running, pending = get_queue_counts(server_url)
        state = (running, pending)

        if state != previous_state:
            print(f"현재 큐: 실행 중 {running}개 / 대기 중 {pending}개")
            previous_state = state

        if running == 0 and pending == 0:
            print("큐가 비었습니다.")
            return

        time.sleep(poll_interval)


def load_workflow(workflow_path: Path) -> dict[str, Any]:
    if not workflow_path.is_file():
        raise ComfyUIError(
            f"워크플로 파일을 찾을 수 없습니다: {workflow_path}\n"
            "프로젝트 루트에 workflow.json, workflow.yml 또는 workflow.yaml을 만들거나 "
            "JSON/YAML 파일을 run.bat에 드래그 앤 드롭하세요."
        )

    extension = workflow_path.suffix.lower()
    if extension not in {".json", ".yml", ".yaml"}:
        raise ComfyUIError(
            f"지원하지 않는 워크플로 확장자입니다: {extension or '(확장자 없음)'}\n"
            "지원 형식: .json, .yml, .yaml"
        )

    if extension == ".json":
        try:
            with workflow_path.open("r", encoding="utf-8-sig") as file:
                workflow_data = json.load(file)
        except json.JSONDecodeError as exc:
            raise ComfyUIError(
                f"워크플로 JSON 문법 오류: {workflow_path}\n"
                f"줄 {exc.lineno}, 열 {exc.colno}: {exc.msg}"
            ) from exc
        except OSError as exc:
            raise ComfyUIError(f"워크플로 파일을 읽을 수 없습니다: {exc}") from exc
    else:
        try:
            import yaml
        except ImportError as exc:
            raise ComfyUIError(
                "YAML 파일을 읽으려면 PyYAML이 필요합니다.\n"
                "ComfyUI의 임베디드 Python에 설치하세요:\n"
                r"..\ComfyUI_windows_portable2\python_embeded\python.exe -m pip install pyyaml"
            ) from exc

        try:
            with workflow_path.open("r", encoding="utf-8-sig") as file:
                workflow_data = yaml.safe_load(file)
        except yaml.YAMLError as exc:
            mark = getattr(exc, "problem_mark", None)
            if mark is not None:
                location = f"줄 {mark.line + 1}, 열 {mark.column + 1}"
            else:
                location = "위치 확인 불가"
            detail = getattr(exc, "problem", None) or str(exc)
            raise ComfyUIError(
                f"워크플로 YAML 문법 오류: {workflow_path}\n{location}: {detail}"
            ) from exc
        except OSError as exc:
            raise ComfyUIError(f"워크플로 파일을 읽을 수 없습니다: {exc}") from exc

    if not isinstance(workflow_data, dict) or not workflow_data:
        raise ComfyUIError(
            "워크플로 파일의 최상위 값은 비어 있지 않은 객체여야 합니다."
        )

    # Accept either a raw API-format workflow or an already wrapped /prompt body.
    if "prompt" in workflow_data:
        prompt_data = workflow_data["prompt"]
        if not isinstance(prompt_data, dict) or not prompt_data:
            raise ComfyUIError('요청 파일의 "prompt" 항목은 비어 있지 않은 객체여야 합니다.')
        payload = workflow_data
    else:
        if "nodes" in workflow_data and "links" in workflow_data:
            raise ComfyUIError(
                "이 파일은 ComfyUI 캔버스용 워크플로 형식으로 보입니다.\n"
                "API 제출에는 'Save (API Format)'으로 저장한 JSON/YAML 데이터가 필요합니다."
            )
        payload = {"prompt": workflow_data}

    print(f"읽은 워크플로: {workflow_path}")
    return payload

def load_settings(settings_path: Path) -> dict[str, Any]:
    """Load the user-editable settings YAML file."""
    if not settings_path.is_file():
        raise ComfyUIError(
            f"설정 파일을 찾을 수 없습니다: {settings_path}\n"
            "프로젝트 루트에 settings.yaml을 만들거나 --settings로 지정하세요."
        )

    try:
        import yaml
    except ImportError as exc:
        raise ComfyUIError(
            "settings.yaml을 읽으려면 PyYAML이 필요합니다.\n"
            r"..\ComfyUI_windows_portable2\python_embeded\python.exe -m pip install pyyaml"
        ) from exc

    try:
        with settings_path.open("r", encoding="utf-8-sig") as file:
            data = yaml.safe_load(file)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = (
            f"줄 {mark.line + 1}, 열 {mark.column + 1}"
            if mark is not None else "위치 확인 불가"
        )
        detail = getattr(exc, "problem", None) or str(exc)
        raise ComfyUIError(
            f"설정 YAML 문법 오류: {settings_path}\n{where}: {detail}"
        ) from exc
    except OSError as exc:
        raise ComfyUIError(f"설정 파일을 읽을 수 없습니다: {exc}") from exc

    if not isinstance(data, dict):
        raise ComfyUIError("settings.yaml의 최상위 값은 YAML 객체여야 합니다.")

    print(f"읽은 설정: {settings_path}")
    return data


def _section(settings: dict[str, Any], name: str) -> dict[str, Any]:
    value = settings.get(name, {})
    if not isinstance(value, dict):
        raise ComfyUIError(f"settings.yaml의 '{name}' 항목은 객체여야 합니다.")
    return value


def _positive_number(value: Any, label: str, *, integer: bool = False) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ComfyUIError(f"설정 '{label}'은 숫자여야 합니다.")
    if integer and not isinstance(value, int):
        raise ComfyUIError(f"설정 '{label}'은 정수여야 합니다.")
    if not math.isfinite(value):
        raise ComfyUIError(f"설정 '{label}'은 유한한 숫자여야 합니다.")
    if value <= 0:
        raise ComfyUIError(f"설정 '{label}'은 0보다 커야 합니다.")
    return value


def _set_node_input(
    graph: dict[str, Any],
    node_ids: dict[str, Any],
    node_key: str,
    input_name: str,
    value: Any,
    label: str,
) -> None:
    node_id = str(node_ids.get(node_key, ""))
    node = graph.get(node_id)
    if not isinstance(node, dict):
        raise ComfyUIError(
            f"워크플로에서 설정 대상 노드를 찾지 못했습니다: {label} (노드 ID {node_id!r})\n"
            "settings.yaml의 node_ids 값을 현재 워크플로에 맞게 확인하세요."
        )
    inputs = node.get("inputs")
    if not isinstance(inputs, dict):
        raise ComfyUIError(f"워크플로 노드 {node_id}에 inputs 객체가 없습니다: {label}")
    if input_name not in inputs:
        raise ComfyUIError(
            f"워크플로 노드 {node_id}에 '{input_name}' 입력이 없습니다: {label}"
        )
    inputs[input_name] = value


def _remove_lora_model_nodes_for_unet(
    graph: dict[str, Any],
    unet_node_id: str,
    tier: str,
) -> int:
    """Remove model-only LoRA nodes reachable from a UNET through model links.

    Every removed LoRA output is bypassed to the model that fed that LoRA,
    preserving downstream model connections. Unrelated/disconnected LoRA nodes
    are left alone.
    """
    if unet_node_id not in graph:
        return 0

    # Traverse model-input connections so this also finds LoRA nodes that are
    # not immediately adjacent to the UNET (for example, after another model
    # wrapper node).
    predecessor_by_lora: dict[str, str] = {}
    visited_sources = {unet_node_id}
    pending_sources = [unet_node_id]

    while pending_sources:
        source_id = pending_sources.pop()
        for candidate_id, candidate in list(graph.items()):
            candidate_key = str(candidate_id)
            if candidate_key in visited_sources or not isinstance(candidate, dict):
                continue
            inputs = candidate.get("inputs")
            if not isinstance(inputs, dict):
                continue

            model_link = inputs.get("model")
            if (
                not isinstance(model_link, list)
                or len(model_link) != 2
                or str(model_link[0]) != source_id
                or model_link[1] != 0
            ):
                continue

            visited_sources.add(candidate_key)
            pending_sources.append(candidate_key)
            if candidate.get("class_type") == "LoraLoaderModelOnly":
                predecessor_by_lora[candidate_key] = source_id

    if not predecessor_by_lora:
        return 0

    removed_ids = set(predecessor_by_lora)

    def bypass_removed_nodes(source_id: str) -> str:
        seen: set[str] = set()
        while source_id in predecessor_by_lora:
            if source_id in seen:
                raise ComfyUIError(
                    f"{tier.upper()} LoRA 모델 연결에서 순환 참조가 발견되었습니다: {source_id}"
                )
            seen.add(source_id)
            source_id = predecessor_by_lora[source_id]
        return source_id

    # Rewire all surviving consumers before deleting the LoRA nodes. If a
    # consumer referenced the tail of a multi-LoRA chain, it now references
    # the original upstream model (or the last non-LoRA model wrapper).
    for consumer_id, consumer in list(graph.items()):
        if str(consumer_id) in removed_ids or not isinstance(consumer, dict):
            continue
        inputs = consumer.get("inputs")
        if not isinstance(inputs, dict):
            continue
        for input_name, connection in list(inputs.items()):
            if (
                isinstance(connection, list)
                and len(connection) == 2
                and str(connection[0]) in removed_ids
            ):
                inputs[input_name] = [
                    bypass_removed_nodes(str(connection[0])),
                    connection[1],
                ]

    for node_id in removed_ids:
        graph.pop(node_id, None)

    print(
        f"기존 LoRA 제거: {tier.upper()} {len(removed_ids)}개 "
        f"(원래 모델 연결로 복구)"
    )
    return len(removed_ids)


def _read_prompt_file(project_root: Path, configured_path: Any, label: str) -> str:
    if not isinstance(configured_path, str) or not configured_path.strip():
        raise ComfyUIError(f"설정 '{label}'은 비어 있지 않은 파일 경로여야 합니다.")
    path = Path(configured_path).expanduser()
    if not path.is_absolute():
        path = project_root / path
    try:
        text = path.read_text(encoding="utf-8-sig").strip()
    except OSError as exc:
        raise ComfyUIError(f"{label} 파일을 읽을 수 없습니다: {path}\n{exc}") from exc
    if not text:
        raise ComfyUIError(f"{label} 파일이 비어 있습니다: {path}")
    print(f"읽은 프롬프트: {path}")
    return text


def apply_settings(
    payload: dict[str, Any],
    settings: dict[str, Any],
    project_root: Path,
) -> tuple[bool, bool]:
    """Apply user settings and external prompt files to the in-memory API workflow."""
    graph = payload.get("prompt", payload)
    if not isinstance(graph, dict):
        raise ComfyUIError("API 워크플로의 prompt 데이터가 객체가 아닙니다.")

    node_ids = settings.get("node_ids", {})
    if not isinstance(node_ids, dict):
        raise ComfyUIError("settings.yaml의 'node_ids' 항목은 객체여야 합니다.")

    input_cfg = _section(settings, "input")
    resolution_cfg = _section(settings, "resolution")
    video_cfg = _section(settings, "video")
    sampler_cfg = _section(settings, "sampler")
    models_cfg = _section(settings, "models")
    # LoRA is optional. An omitted or YAML-null section means no LoRA changes.
    lora_value = settings.get("lora")
    if lora_value is None:
        lora_cfg: dict[str, Any] = {}
    elif isinstance(lora_value, dict):
        lora_cfg = lora_value
    else:
        raise ComfyUIError("settings.yaml의 'lora' 항목은 객체여야 합니다.")
    output_cfg = _section(settings, "output")
    seed_cfg = _section(settings, "seed")
    prompts_cfg = _section(settings, "prompts")

    # Random source-image selection (node 99 in the supplied workflow).
    input_map = {
        "folder_path": ("folder_path", str),
        "search_subfolders": ("search_subfolders", bool),
        "n_images": ("n_images", int),
        "sort": ("sort", bool),
    }
    for config_key, (node_input, expected_type) in input_map.items():
        if config_key not in input_cfg:
            continue
        value = input_cfg[config_key]
        if expected_type is bool:
            valid = isinstance(value, bool)
        elif expected_type is int:
            valid = isinstance(value, int) and not isinstance(value, bool)
        else:
            valid = isinstance(value, expected_type)
        if not valid:
            raise ComfyUIError(f"설정 'input.{config_key}'의 자료형이 올바르지 않습니다.")
        if config_key == "folder_path" and not value.strip():
            raise ComfyUIError("설정 'input.folder_path'는 비어 있을 수 없습니다.")
        if config_key == "n_images" and value <= 0:
            raise ComfyUIError("설정 'input.n_images'는 0보다 커야 합니다.")
        _set_node_input(graph, node_ids, "input_image", node_input, value, f"input.{config_key}")

    # Source-image resolution.
    resolution_map = {
        "megapixels": ("megapixels", "number"),
        "resolution_steps": ("resolution_steps", "integer"),
        "upscale_method": ("upscale_method", "string"),
    }
    for config_key, (node_input, value_type) in resolution_map.items():
        if config_key not in resolution_cfg:
            continue
        value = resolution_cfg[config_key]
        if value_type == "number":
            value = _positive_number(value, f"resolution.{config_key}")
        elif value_type == "integer":
            value = _positive_number(value, f"resolution.{config_key}", integer=True)
        elif not isinstance(value, str) or not value:
            raise ComfyUIError(f"설정 'resolution.{config_key}'은 문자열이어야 합니다.")
        _set_node_input(graph, node_ids, "resolution", node_input, value, f"resolution.{config_key}")

    # WAN video length and output FPS.
    if "length" in video_cfg:
        value = _positive_number(video_cfg["length"], "video.length", integer=True)
        _set_node_input(graph, node_ids, "wan_video", "length", value, "video.length")
    if "fps" in video_cfg:
        value = _positive_number(video_cfg["fps"], "video.fps")
        _set_node_input(graph, node_ids, "create_video", "fps", value, "video.fps")

    # Two-stage KSampler: both nodes share steps/settings and meet at split_step.
    steps = sampler_cfg.get("steps")
    split_step = sampler_cfg.get("split_step")
    if steps is not None:
        steps = _positive_number(steps, "sampler.steps", integer=True)
        for node_key in ("sampler_first", "sampler_second"):
            _set_node_input(graph, node_ids, node_key, "steps", steps, "sampler.steps")
    if split_step is not None:
        if isinstance(split_step, bool) or not isinstance(split_step, int):
            raise ComfyUIError("설정 'sampler.split_step'은 정수여야 합니다.")
        if split_step < 0:
            raise ComfyUIError("설정 'sampler.split_step'은 0 이상이어야 합니다.")
        if steps is None:
            raise ComfyUIError(
                "sampler.split_step을 변경하려면 sampler.steps도 settings.yaml에 지정해야 합니다."
            )
        if split_step >= steps:
            raise ComfyUIError("sampler.split_step은 sampler.steps보다 작아야 합니다.")
        _set_node_input(
            graph, node_ids, "sampler_first", "end_at_step",
            split_step, "sampler.split_step (첫 번째 단계 끝)"
        )
        _set_node_input(
            graph, node_ids, "sampler_second", "start_at_step",
            split_step, "sampler.split_step (두 번째 단계 시작)"
        )

    for config_key, expected in (("cfg", "number"), ("sampler_name", "string"), ("scheduler", "string")):
        if config_key not in sampler_cfg:
            continue
        value = sampler_cfg[config_key]
        if expected == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ComfyUIError(f"설정 'sampler.{config_key}'은 유한한 숫자여야 합니다.")
        elif not isinstance(value, str) or not value:
            raise ComfyUIError(f"설정 'sampler.{config_key}'은 문자열이어야 합니다.")
        for node_key in ("sampler_first", "sampler_second"):
            _set_node_input(graph, node_ids, node_key, config_key, value, f"sampler.{config_key}")

    if "shift" in sampler_cfg:
        value = sampler_cfg["shift"]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ComfyUIError("설정 'sampler.shift'은 0 이상의 유한한 숫자여야 합니다.")
        for node_key in ("sampling_high", "sampling_low"):
            _set_node_input(graph, node_ids, node_key, "shift", value, "sampler.shift")

    # High/Low UNET model filenames.
    for config_key, node_key in (("high_unet_name", "unet_high"), ("low_unet_name", "unet_low")):
        if config_key in models_cfg:
            value = models_cfg[config_key]
            if not isinstance(value, str) or not value.strip():
                raise ComfyUIError(f"설정 'models.{config_key}'는 비어 있지 않은 문자열이어야 합니다.")
            _set_node_input(graph, node_ids, node_key, "unet_name", value, f"models.{config_key}")

    # Validate and reserve explicit IDs across BOTH tiers before assigning any
    # generated IDs. IDs are opaque strings; numeric-looking IDs are not required.
    explicit_lora_ids: set[str] = set()
    lora_entries_by_tier: dict[str, list[dict[str, Any]]] = {}
    for tier in ("high", "low"):
        entries = lora_cfg.get(tier)
        if entries is None:
            entries = []
        if not isinstance(entries, list):
            raise ComfyUIError(f"설정 'lora.{tier}'는 LoRA 항목 목록이어야 합니다.")
        lora_entries_by_tier[tier] = entries

        for index, entry in enumerate(entries):
            label = f"lora.{tier}[{index}]"
            if not isinstance(entry, dict):
                raise ComfyUIError(f"설정 '{label}'은 객체여야 합니다.")
            node_id = entry.get("node_id")
            if node_id is None or (isinstance(node_id, str) and not node_id.strip()):
                continue
            if not isinstance(node_id, (str, int)) or isinstance(node_id, bool):
                raise ComfyUIError(
                    f"설정 '{label}.node_id'는 문자열 또는 정수여야 합니다."
                )
            node_key = str(node_id).strip()
            if not node_key:
                raise ComfyUIError(f"설정 '{label}.node_id'는 비어 있을 수 없습니다.")
            if node_key in explicit_lora_ids:
                raise ComfyUIError(
                    f"LoRA node_id가 중복되었습니다: {node_key!r}. "
                    "High/Low 목록 전체에서 서로 다른 ID를 사용하세요."
                )
            explicit_lora_ids.add(node_key)

    occupied_node_ids = {str(key) for key in graph}
    numeric_node_ids = [
        int(node_id)
        for node_id in occupied_node_ids
        if node_id.isdecimal()
    ]
    next_generated_id = max(numeric_node_ids, default=0) + 1
    reserved_node_ids = set(explicit_lora_ids)

    # Remove the previous LoRA chain for each tier first. This makes the
    # settings authoritative: an omitted/empty tier means no configured LoRA.
    # Legacy scalar strength settings keep their original pre-existing node.
    unet_ids_by_tier: dict[str, str | None] = {}
    for tier, unet_key, legacy_key in (
        ("high", "unet_high", "high_strength"),
        ("low", "unet_low", "low_strength"),
    ):
        unet_id_value = node_ids.get(unet_key)
        unet_id = (
            str(unet_id_value).strip()
            if isinstance(unet_id_value, (str, int)) and not isinstance(unet_id_value, bool)
            else None
        )
        unet_ids_by_tier[tier] = unet_id

        if legacy_key in lora_cfg and not lora_entries_by_tier[tier]:
            continue

        if unet_id and isinstance(graph.get(unet_id), dict):
            _remove_lora_model_nodes_for_unet(graph, unet_id, tier)
        elif lora_entries_by_tier[tier]:
            raise ComfyUIError(
                f"LoRA {tier.upper()} 체인의 시작 UNET 노드를 찾지 못했습니다. "
                f"node_ids.{unet_key} 설정을 확인하세요."
            )

    # Build the configured High/Low model-only LoRA chains on top of the
    # cleaned model connections.
    first_lora_node_ids: dict[str, str] = {}
    for tier, unet_key in (("high", "unet_high"), ("low", "unet_low")):
        entries = lora_entries_by_tier[tier]
        if not entries:
            continue

        unet_id = unet_ids_by_tier[tier]
        if not unet_id or not isinstance(graph.get(unet_id), dict):
            raise ComfyUIError(
                f"LoRA {tier.upper()} 체인의 시작 UNET 노드를 찾지 못했습니다. "
                f"node_ids.{unet_key} 설정을 확인하세요."
            )

        previous_id = unet_id
        chain_ids: list[str] = []
        for index, entry in enumerate(entries):
            label = f"lora.{tier}[{index}]"
            node_id = entry.get("node_id")

            if node_id is None or (isinstance(node_id, str) and not node_id.strip()):
                while (
                    str(next_generated_id) in occupied_node_ids
                    or str(next_generated_id) in reserved_node_ids
                ):
                    next_generated_id += 1
                node_key = str(next_generated_id)
                next_generated_id += 1
                reserved_node_ids.add(node_key)
            else:
                # Preserve arbitrary textual IDs exactly (apart from surrounding whitespace).
                node_key = str(node_id).strip()

            name = entry.get("name")
            strength = entry.get("strength", 1.0)
            if not isinstance(name, str) or not name.strip():
                raise ComfyUIError(f"설정 '{label}.name'은 비어 있지 않은 모델 파일명이 필요합니다.")
            if isinstance(strength, bool) or not isinstance(strength, (int, float)) or not math.isfinite(strength):
                raise ComfyUIError(f"설정 '{label}.strength'는 유한한 숫자여야 합니다.")

            node = graph.get(node_key)
            if node is None:
                node = {
                    "class_type": "LoraLoaderModelOnly",
                    "inputs": {},
                    "_meta": {"title": f"{tier.upper()} LoRA {index + 1}"},
                }
                graph[node_key] = node
                occupied_node_ids.add(node_key)
                print(f"LoRA 노드 자동 생성: {tier.upper()} 노드 {node_key}")
            elif not isinstance(node, dict):
                raise ComfyUIError(f"워크플로 노드 {node_key}의 형식이 올바르지 않습니다.")
            elif node.get("class_type") != "LoraLoaderModelOnly":
                raise ComfyUIError(
                    f"노드 {node_key}의 class_type이 LoraLoaderModelOnly가 아닙니다. "
                    "설정한 node_id가 다른 노드에서 사용 중인지 확인하세요."
                )

            inputs = node.setdefault("inputs", {})
            if not isinstance(inputs, dict):
                raise ComfyUIError(f"워크플로 노드 {node_key}의 inputs 형식이 올바르지 않습니다.")
            inputs["model"] = [previous_id, 0]
            inputs["lora_name"] = name
            inputs["strength_model"] = strength

            chain_ids.append(node_key)
            previous_id = node_key
            if index == 0:
                first_lora_node_ids[tier] = node_key
            print(
                f"LoRA 적용: {tier.upper()} 노드 {node_key} / "
                f"{name} / strength {strength}"
            )

        # Route existing model consumers through the final LoRA node.
        # This also works when the source workflow had no LoRA nodes at all.
        chain_id_set = set(chain_ids)
        chain_tail = chain_ids[-1]
        redirect_source_ids = chain_id_set | {unet_id}
        for consumer_id, consumer in graph.items():
            if str(consumer_id) in chain_id_set or not isinstance(consumer, dict):
                continue
            inputs = consumer.get("inputs")
            if not isinstance(inputs, dict):
                continue
            for input_name, connection in list(inputs.items()):
                if (
                    isinstance(connection, list)
                    and len(connection) == 2
                    and str(connection[0]) in redirect_source_ids
                ):
                    inputs[input_name] = [chain_tail, connection[1]]

    # Backward compatibility with the previous single-High/Low strength settings.
    # When a modern list is also present, apply the legacy strength to its first node.
    for config_key, node_key, tier in (
        ("high_strength", "lora_high", "high"),
        ("low_strength", "lora_low", "low"),
    ):
        if config_key in lora_cfg:
            value = lora_cfg[config_key]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ComfyUIError(f"설정 'lora.{config_key}'은 유한한 숫자여야 합니다.")
            first_node_id = first_lora_node_ids.get(tier)
            if first_node_id is not None:
                first_node = graph[first_node_id]
                first_inputs = first_node.get("inputs")
                if not isinstance(first_inputs, dict):
                    raise ComfyUIError(f"워크플로 LoRA 노드 {first_node_id}의 inputs 형식이 올바르지 않습니다.")
                first_inputs["strength_model"] = value
            else:
                _set_node_input(graph, node_ids, node_key, "strength_model", value, f"lora.{config_key}")

    # Output prefix; the timestamp is appended later if enabled.
    if "filename_prefix" in output_cfg:
        prefix = output_cfg["filename_prefix"]
        if not isinstance(prefix, str) or not prefix.strip():
            raise ComfyUIError("설정 'output.filename_prefix'는 비어 있지 않은 문자열이어야 합니다.")
        _set_node_input(graph, node_ids, "save_video", "filename_prefix", prefix, "output.filename_prefix")

    timestamp_enabled = output_cfg.get("timestamp", True)
    if not isinstance(timestamp_enabled, bool):
        raise ComfyUIError("설정 'output.timestamp'은 true 또는 false여야 합니다.")

    randomize_seeds = seed_cfg.get("randomize", True)
    if not isinstance(randomize_seeds, bool):
        raise ComfyUIError("설정 'seed.randomize'는 true 또는 false여야 합니다.")

    # External prompt text files replace the long inline prompt fields.
    if "positive_files" in prompts_cfg:
        positive_files = prompts_cfg["positive_files"]
        if not isinstance(positive_files, list) or not positive_files:
            raise ComfyUIError("설정 'prompts.positive_files'는 파일 경로 목록이어야 합니다.")
        positive_parts = [
            _read_prompt_file(project_root, item, f"prompts.positive_files[{index}]")
            for index, item in enumerate(positive_files)
        ]
        positive_text = "\n\n".join(positive_parts)
        positive_node = str(node_ids.get("positive_prompt", ""))
        _set_node_input(
            graph, node_ids, "positive_prompt", "wildcard_text",
            positive_text, "prompts.positive_files -> positive wildcard_text"
        )
        _set_node_input(
            graph, node_ids, "positive_prompt", "populated_text",
            positive_text, "prompts.positive_files -> positive populated_text"
        )
        print(f"Positive Prompt: {len(positive_text)}자 -> 노드 {positive_node}")

    if "negative_file" in prompts_cfg:
        negative_text = _read_prompt_file(project_root, prompts_cfg["negative_file"], "prompts.negative_file")
        negative_node = str(node_ids.get("negative_prompt", ""))
        _set_node_input(
            graph, node_ids, "negative_prompt", "text",
            negative_text, "prompts.negative_file -> negative text"
        )
        print(f"Negative Prompt: {len(negative_text)}자 -> 노드 {negative_node}")

    return randomize_seeds, timestamp_enabled


def randomize_seed_inputs(payload: dict[str, Any]) -> list[tuple[str, int]]:
    """Replace numeric seed inputs in every API node with fresh 64-bit values."""
    graph = payload.get("prompt", payload)
    if not isinstance(graph, dict):
        return []

    changed: list[tuple[str, int]] = []
    for node_id, node in graph.items():
        if not isinstance(node, dict):
            continue

        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue

        for input_name, old_value in list(inputs.items()):
            normalized_name = str(input_name).lower()
            if normalized_name != "seed" and not normalized_name.endswith("_seed"):
                continue

            is_integer = isinstance(old_value, int) and not isinstance(old_value, bool)
            is_integer_text = (
                isinstance(old_value, str)
                and old_value.strip().lstrip("+-").isdigit()
            )
            if not (is_integer or is_integer_text):
                # Connected inputs are represented by link arrays and are left alone.
                continue

            new_seed = secrets.randbits(64)
            inputs[input_name] = new_seed
            changed.append((f"{node_id}.{input_name}", new_seed))

    return changed


def append_filename_prefix_timestamp(payload: dict[str, Any], timestamp: str) -> int:
    """Append one timestamp suffix to every string filename_prefix in the workflow."""
    updated_count = 0

    def visit(value: Any) -> None:
        nonlocal updated_count

        if isinstance(value, dict):
            for key, child in value.items():
                if key == "filename_prefix" and isinstance(child, str):
                    value[key] = f"{child}-{timestamp}"
                    updated_count += 1
                else:
                    visit(child)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(payload)
    return updated_count


def submit_workflow(server_url: str, payload: dict[str, Any], cycle: int) -> None:
    print(f"ComfyUI에 워크플로 제출 중... (반복 {cycle}회차)")
    result = api_request(server_url, "/prompt", method="POST", payload=payload)

    if not isinstance(result, dict):
        raise ComfyUIError("/prompt 응답 형식이 올바르지 않습니다.")

    if result.get("error"):
        detail = json.dumps(result["error"], ensure_ascii=False)
        raise ComfyUIError(f"워크플로 제출 실패: {detail}")

    prompt_id = result.get("prompt_id")
    if not prompt_id:
        raise ComfyUIError(
            "서버 응답에 prompt_id가 없습니다. 응답 내용: "
            + json.dumps(result, ensure_ascii=False)
        )

    print("제출 완료")
    print(f"Prompt ID: {prompt_id}")
    if "number" in result:
        print(f"ComfyUI 작업 번호: {result['number']}")

    node_errors = result.get("node_errors")
    if node_errors:
        print("주의: 서버가 노드 관련 경고/오류 정보를 반환했습니다:")
        print(json.dumps(node_errors, ensure_ascii=False, indent=2))


def main() -> int:
    args = parse_args()
    cycle = 0

    try:
        if args.once:
            print("실행 모드: 1회 제출 후 종료")
        else:
            print("실행 모드: 반복 제출 (중지하려면 Ctrl+C)")

        while True:
            cycle += 1
            if not args.once:
                print(f"\n========== 반복 실행 {cycle}회차 ==========")

            # Wait for both previously queued work and the previous submission
            # to finish before preparing the next submission.
            wait_until_queue_is_empty(args.server, args.poll_interval)

            # Reload all editable inputs on every cycle.
            payload = load_workflow(args.workflow_path)
            settings = load_settings(args.settings_path)
            randomize_seeds, timestamp_enabled = apply_settings(
                payload, settings, Path(__file__).resolve().parent
            )

            if randomize_seeds:
                randomized_seeds = randomize_seed_inputs(payload)
                if randomized_seeds:
                    print(f"랜덤 seed 적용: {len(randomized_seeds)}개")
                    for seed_target, seed_value in randomized_seeds:
                        print(f"  {seed_target} = {seed_value}")
                else:
                    print("주의: 변경 가능한 숫자형 seed 입력을 찾지 못했습니다.")
            else:
                print("랜덤 seed: 설정에서 비활성화됨")

            if timestamp_enabled:
                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                changed_prefixes = append_filename_prefix_timestamp(payload, timestamp)
                if changed_prefixes:
                    print(
                        f"filename_prefix suffix: -{timestamp} "
                        f"({changed_prefixes} field(s) updated)"
                    )
                else:
                    print("주의: workflow에서 filename_prefix 항목을 찾지 못했습니다.")
            else:
                print("파일명 타임스탬프: 설정에서 비활성화됨")

            submit_workflow(args.server, payload, cycle)

            if args.once:
                return 0

            print(
                "다음 작업이 끝나 큐가 비워지면 워크플로 파일을 다시 읽어 "
                "자동으로 다음 작업을 제출합니다."
            )
    except KeyboardInterrupt:
        print("\n사용자가 반복 실행을 중지했습니다.")
        print("이미 ComfyUI에 제출된 작업은 ComfyUI에서 계속 실행될 수 있습니다.")
        return 130
    except ComfyUIError as exc:
        print(f"\n[오류] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
