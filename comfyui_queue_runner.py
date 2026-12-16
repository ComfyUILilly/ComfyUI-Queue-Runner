#!/usr/bin/env python3
"""Continuously submit the latest ComfyUI workflow whenever the queue is empty."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
from datetime import datetime
import math
import os
import re
import secrets
import sys
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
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

    # LoRA entries are user-facing model settings only. Node IDs are generated
    # internally; any legacy 'node_id' fields in older settings files are ignored.
    lora_entries_by_tier: dict[str, list[dict[str, Any]]] = {}
    for tier in ("high", "low"):
        entries = lora_cfg.get(tier)
        if entries is None:
            entries = []
        if not isinstance(entries, list):
            raise ComfyUIError(f"설정 'lora.{tier}'는 LoRA 항목 목록이어야 합니다.")
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                raise ComfyUIError(f"설정 'lora.{tier}[{index}]'은 객체여야 합니다.")
        lora_entries_by_tier[tier] = entries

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
    # cleaned model connections. Allocate fresh numeric IDs internally; users
    # never need to know or specify ComfyUI node IDs.
    occupied_node_ids = {str(key) for key in graph}
    numeric_node_ids = [
        int(node_id)
        for node_id in occupied_node_ids
        if node_id.isdecimal()
    ]
    next_generated_id = max(numeric_node_ids, default=0) + 1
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
            while str(next_generated_id) in occupied_node_ids:
                next_generated_id += 1
            node_key = str(next_generated_id)
            next_generated_id += 1
            occupied_node_ids.add(node_key)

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
                    f"자동 생성한 LoRA 노드 ID {node_key}가 기존의 다른 노드와 충돌했습니다."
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


def append_filename_prefix_timestamp(
    payload: dict[str, Any],
    timestamp: str | None,
    profile_name: str | None = None,
) -> int:
    """Append the active model profile name, then an optional timestamp, to output prefixes."""
    suffix_parts: list[str] = []

    if profile_name:
        # Windows filename components cannot contain these characters.
        safe_profile_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", profile_name).strip(" .")
        if safe_profile_name:
            suffix_parts.append(safe_profile_name)

    if timestamp:
        suffix_parts.append(timestamp)

    if not suffix_parts:
        return 0

    suffix = "-".join(suffix_parts)
    updated_count = 0

    def visit(value: Any) -> None:
        nonlocal updated_count

        if isinstance(value, dict):
            for key, child in value.items():
                if key == "filename_prefix" and isinstance(child, str):
                    value[key] = f"{child}-{suffix}"
                    updated_count += 1
                else:
                    visit(child)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(payload)
    return updated_count


def _normalize_profile_sampler(
    raw_sampler: Any,
    default_sampler: dict[str, Any],
    label: str,
) -> dict[str, Any]:
    """Validate one profile's sampler overrides against global sampler defaults."""
    if raw_sampler is None:
        raw_sampler = {}
    if not isinstance(raw_sampler, dict):
        raise ComfyUIError(f"설정 '{label}.sampler'는 객체여야 합니다.")

    allowed_keys = {"steps", "split_step", "cfg", "sampler_name", "scheduler", "shift"}
    unknown_keys = set(raw_sampler) - allowed_keys
    if unknown_keys:
        unknown = ", ".join(sorted(str(key) for key in unknown_keys))
        raise ComfyUIError(
            f"설정 '{label}.sampler'에 알 수 없는 항목이 있습니다: {unknown}"
        )

    effective = {**default_sampler, **raw_sampler}

    steps = effective.get("steps")
    if steps is not None:
        steps = _positive_number(steps, f"{label}.sampler.steps", integer=True)

    split_step = effective.get("split_step")
    if split_step is not None:
        if isinstance(split_step, bool) or not isinstance(split_step, int):
            raise ComfyUIError(f"설정 '{label}.sampler.split_step'은 정수여야 합니다.")
        if split_step < 0:
            raise ComfyUIError(f"설정 '{label}.sampler.split_step'은 0 이상이어야 합니다.")
        if steps is None:
            raise ComfyUIError(
                f"설정 '{label}.sampler.split_step'을 사용하려면 sampler.steps가 필요합니다."
            )
        if split_step >= steps:
            raise ComfyUIError(
                f"설정 '{label}.sampler.split_step'은 sampler.steps보다 작아야 합니다."
            )

    cfg = effective.get("cfg")
    if cfg is not None and (
        isinstance(cfg, bool)
        or not isinstance(cfg, (int, float))
        or not math.isfinite(cfg)
    ):
        raise ComfyUIError(f"설정 '{label}.sampler.cfg'는 유한한 숫자여야 합니다.")

    for key in ("sampler_name", "scheduler"):
        value = effective.get(key)
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ComfyUIError(
                f"설정 '{label}.sampler.{key}'은 비어 있지 않은 문자열이어야 합니다."
            )

    shift = effective.get("shift")
    if shift is not None and (
        isinstance(shift, bool)
        or not isinstance(shift, (int, float))
        or not math.isfinite(shift)
        or shift < 0
    ):
        raise ComfyUIError(
            f"설정 '{label}.sampler.shift'은 0 이상의 유한한 숫자여야 합니다."
        )

    return copy.deepcopy(raw_sampler)


def load_model_rotation_config(settings: dict[str, Any]) -> dict[str, Any] | None:
    """Validate model rotation profiles and create a stable configuration signature."""
    models_cfg = _section(settings, "models")
    default_sampler = _section(settings, "sampler")
    rotation = models_cfg.get("rotation")
    if rotation is None:
        return None
    if not isinstance(rotation, dict):
        raise ComfyUIError("settings.yaml의 'models.rotation'은 객체여야 합니다.")

    every = _positive_number(rotation.get("every", 8), "models.rotation.every", integer=True)
    profiles = rotation.get("profiles")
    if not isinstance(profiles, list) or not profiles:
        raise ComfyUIError("models.rotation.profiles에는 하나 이상의 모델 프로필이 필요합니다.")

    validated_profiles: list[dict[str, Any]] = []
    names: set[str] = set()
    for index, raw_profile in enumerate(profiles):
        label = f"models.rotation.profiles[{index}]"
        if not isinstance(raw_profile, dict):
            raise ComfyUIError(f"설정 '{label}'은 객체여야 합니다.")

        name = raw_profile.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ComfyUIError(f"설정 '{label}.name'은 비어 있지 않은 문자열이어야 합니다.")
        name = name.strip()
        if name in names:
            raise ComfyUIError(f"모델 프로필 이름이 중복되었습니다: {name}")
        names.add(name)

        profile: dict[str, Any] = {"name": name}
        for key in ("high_unet_name", "low_unet_name"):
            value = raw_profile.get(key)
            if not isinstance(value, str) or not value.strip():
                raise ComfyUIError(
                    f"설정 '{label}.{key}'는 비어 있지 않은 모델 파일명이 필요합니다."
                )
            profile[key] = value.strip()

        # A profile without a 'lora' section means no High/Low LoRAs.
        # Missing individual tiers are also normalized to empty lists below.
        profile_lora = raw_profile.get("lora", {})
        if profile_lora is None:
            profile_lora = {}
        if not isinstance(profile_lora, dict):
            raise ComfyUIError(f"설정 '{label}.lora'는 객체여야 합니다.")

        normalized_lora: dict[str, list[dict[str, Any]]] = {}
        for tier in ("high", "low"):
            entries = profile_lora.get(tier, [])
            if entries is None:
                entries = []
            if not isinstance(entries, list):
                raise ComfyUIError(f"설정 '{label}.lora.{tier}'는 목록이어야 합니다.")

            normalized_entries: list[dict[str, Any]] = []
            for lora_index, entry in enumerate(entries):
                lora_label = f"{label}.lora.{tier}[{lora_index}]"
                if not isinstance(entry, dict):
                    raise ComfyUIError(f"설정 '{lora_label}'은 객체여야 합니다.")
                lora_name = entry.get("name")
                strength = entry.get("strength", 1.0)
                if not isinstance(lora_name, str) or not lora_name.strip():
                    raise ComfyUIError(f"설정 '{lora_label}.name'은 파일명이 필요합니다.")
                if (
                    isinstance(strength, bool)
                    or not isinstance(strength, (int, float))
                    or not math.isfinite(strength)
                ):
                    raise ComfyUIError(f"설정 '{lora_label}.strength'는 유한한 숫자여야 합니다.")
                normalized_entries.append({"name": lora_name.strip(), "strength": strength})
            normalized_lora[tier] = normalized_entries

        profile["lora"] = normalized_lora

        # Profile values override only the matching global sampler settings.
        # Unspecified fields inherit the regular top-level sampler section.
        profile["sampler"] = _normalize_profile_sampler(
            raw_profile.get("sampler", {}),
            default_sampler,
            label,
        )
        validated_profiles.append(profile)

    signature_payload = {"every": every, "profiles": validated_profiles}
    signature = hashlib.sha256(
        json.dumps(
            signature_payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return {"every": every, "profiles": validated_profiles, "signature": signature}


def apply_model_profile(
    settings: dict[str, Any],
    profile: dict[str, Any],
) -> dict[str, Any]:
    """Create a per-submission settings snapshot for one model and its required LoRAs."""
    effective_settings = copy.deepcopy(settings)
    models_cfg = effective_settings.setdefault("models", {})
    if not isinstance(models_cfg, dict):
        raise ComfyUIError("settings.yaml의 'models' 항목은 객체여야 합니다.")
    models_cfg["high_unet_name"] = profile["high_unet_name"]
    models_cfg["low_unet_name"] = profile["low_unet_name"]

    # Replace the global LoRA lists as a pair so another profile's LoRAs
    # cannot leak into this model.
    effective_settings["lora"] = copy.deepcopy(profile["lora"])

    profile_sampler = profile.get("sampler", {})
    if profile_sampler:
        sampler_cfg = effective_settings.setdefault("sampler", {})
        if not isinstance(sampler_cfg, dict):
            raise ComfyUIError("settings.yaml의 'sampler' 항목은 객체여야 합니다.")
        effective_settings["sampler"] = {
            **sampler_cfg,
            **copy.deepcopy(profile_sampler),
        }
    return effective_settings


def load_model_rotation_state(state_path: Path) -> dict[str, Any]:
    """Read the persistent model-rotation state file, if it exists."""
    if not state_path.is_file():
        return {}
    try:
        with state_path.open("r", encoding="utf-8-sig") as file:
            data = json.load(file)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"주의: 모델 순환 상태 파일을 읽지 못해 초기화합니다: {exc}")
        return {}
    if not isinstance(data, dict):
        print("주의: 모델 순환 상태 파일 형식이 올바르지 않아 초기화합니다.")
        return {}
    return data


def save_model_rotation_state(state_path: Path, state: dict[str, Any]) -> None:
    """Atomically persist the selected profile, batch count, and pending prompt."""
    temporary_path = state_path.with_name(state_path.name + ".tmp")
    try:
        with temporary_path.open("w", encoding="utf-8", newline="\n") as file:
            json.dump(state, file, ensure_ascii=False, indent=2)
            file.write("\n")
        os.replace(temporary_path, state_path)
    except OSError as exc:
        try:
            temporary_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise ComfyUIError(
            f"모델 순환 상태 파일을 저장하지 못했습니다: {state_path}\n{exc}"
        ) from exc


def choose_next_model_profile(
    profiles: list[dict[str, Any]],
    previous_name: str | None,
) -> dict[str, Any]:
    """Choose randomly, avoiding the immediately preceding profile when possible."""
    candidates = [profile for profile in profiles if profile["name"] != previous_name]
    return secrets.choice(candidates or profiles)


def prompt_finished_successfully(server_url: str, prompt_id: str) -> bool:
    """Return True only when ComfyUI records this prompt as successful."""
    history = api_request(server_url, f"/history/{quote(prompt_id, safe='')}")
    if not isinstance(history, dict):
        raise ComfyUIError(f"Prompt {prompt_id}의 history 응답 형식이 올바르지 않습니다.")

    entry = history.get(prompt_id)
    if not isinstance(entry, dict):
        raise ComfyUIError(
            f"Prompt {prompt_id}의 실행 기록을 찾을 수 없습니다. "
            "ComfyUI 기록이 삭제되었거나 서버가 재시작되었을 수 있습니다."
        )

    status = entry.get("status")
    if not isinstance(status, dict):
        raise ComfyUIError(f"Prompt {prompt_id}의 실행 상태 정보가 없습니다.")

    if status.get("status_str") == "success":
        return True
    if status.get("completed") is True:
        return False
    raise ComfyUIError(
        f"Prompt {prompt_id}가 큐에서는 사라졌지만 완료 상태를 확인할 수 없습니다: "
        f"{status.get('status_str')!r}"
    )


def update_model_rotation_state(
    state: dict[str, Any],
    rotation: dict[str, Any],
    server_url: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Resolve the previous submission and select the profile for the next one."""
    every = rotation["every"]
    profiles = rotation["profiles"]
    signature = rotation["signature"]
    profile_names = {profile["name"] for profile in profiles}

    same_configuration = state.get("config_signature") == signature
    if not same_configuration:
        if state.get("pending_prompt_id"):
            print("모델 순환 설정이 변경되어 이전 작업은 새 순환 횟수에 포함하지 않습니다.")
        state = {
            "config_signature": signature,
            "current_profile": None,
            "completed_in_batch": 0,
            "pending_prompt_id": None,
        }
    else:
        completed = state.get("completed_in_batch", 0)
        if (
            isinstance(completed, bool)
            or not isinstance(completed, int)
            or completed < 0
            or completed >= every
        ):
            completed = 0
        state["completed_in_batch"] = completed

        pending_prompt_id = state.get("pending_prompt_id")
        if isinstance(pending_prompt_id, str) and pending_prompt_id:
            try:
                succeeded = prompt_finished_successfully(server_url, pending_prompt_id)
            except ComfyUIError as exc:
                succeeded = False
                print(
                    "주의: 이전 생성의 성공 여부를 확인하지 못했습니다. "
                    f"횟수에 포함하지 않습니다.\n{exc}"
                )

            if succeeded:
                state["completed_in_batch"] += 1
                print(
                    f"모델 배치 진행: {state['completed_in_batch']}/{every}개 "
                    "(생성 성공 확인)"
                )
            else:
                print(
                    "이전 생성이 성공으로 확인되지 않아 배치 횟수를 올리지 않습니다. "
                    "같은 모델로 다시 시도합니다."
                )
            state["pending_prompt_id"] = None
            state["pending_profile"] = None

    current_name = state.get("current_profile")
    if current_name not in profile_names:
        selected = choose_next_model_profile(profiles, None)
        state["current_profile"] = selected["name"]
        state["completed_in_batch"] = 0
        print(f"모델 프로필 최초 선택: {selected['name']}")
    else:
        selected = next(profile for profile in profiles if profile["name"] == current_name)

    if state["completed_in_batch"] >= every:
        previous_name = selected["name"]
        selected = choose_next_model_profile(profiles, previous_name)
        state["current_profile"] = selected["name"]
        state["completed_in_batch"] = 0
        print(
            f"모델 교체: {previous_name} -> {selected['name']} "
            f"(이전 모델 {every}회 생성 완료)"
        )

    return state, selected


def submit_workflow(server_url: str, payload: dict[str, Any], cycle: int) -> str:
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

    return str(prompt_id)


def main() -> int:
    args = parse_args()
    cycle = 0
    project_root = Path(__file__).resolve().parent
    rotation_state_path = args.settings_path.with_name("model_rotation_state.json")

    try:
        if args.once:
            print("실행 모드: 1회 제출 후 종료")
        else:
            print("실행 모드: 반복 제출 (중지하려면 Ctrl+C)")

        while True:
            cycle += 1
            if not args.once:
                print(f"\n========== 반복 실행 {cycle}회차 ==========")

            # Wait for the previous prompt to finish before updating the batch count.
            wait_until_queue_is_empty(args.server, args.poll_interval)

            payload = load_workflow(args.workflow_path)
            settings = load_settings(args.settings_path)
            rotation = load_model_rotation_config(settings)
            active_settings = settings
            selected_profile: dict[str, Any] | None = None
            rotation_state: dict[str, Any] | None = None

            if rotation is not None:
                rotation_state = load_model_rotation_state(rotation_state_path)
                rotation_state, selected_profile = update_model_rotation_state(
                    rotation_state,
                    rotation,
                    args.server,
                )
                save_model_rotation_state(rotation_state_path, rotation_state)
                active_settings = apply_model_profile(settings, selected_profile)
                print(
                    f"현재 name: {selected_profile['name']} "
                    f"({rotation_state['completed_in_batch']}/{rotation['every']}개 성공)"
                )

            randomize_seeds, timestamp_enabled = apply_settings(
                payload, active_settings, project_root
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

            timestamp = (
                datetime.now().strftime("%Y%m%d_%H%M%S")
                if timestamp_enabled else None
            )
            profile_name = selected_profile["name"] if selected_profile is not None else None

            if timestamp is not None or profile_name:
                changed_prefixes = append_filename_prefix_timestamp(
                    payload,
                    timestamp,
                    profile_name,
                )
                if changed_prefixes:
                    suffix_parts = []
                    if profile_name:
                        suffix_parts.append(profile_name)
                    if timestamp:
                        suffix_parts.append(timestamp)
                    print(
                        f"filename_prefix suffix: -{ '-'.join(suffix_parts) } "
                        f"({changed_prefixes} field(s) updated)"
                    )
                else:
                    print("주의: workflow에서 filename_prefix 항목을 찾지 못했습니다.")

            if not timestamp_enabled:
                print("파일명 타임스탬프: 설정에서 비활성화됨")

            prompt_id = submit_workflow(args.server, payload, cycle)

            if rotation_state is not None and selected_profile is not None:
                rotation_state["pending_prompt_id"] = prompt_id
                rotation_state["pending_profile"] = selected_profile["name"]
                save_model_rotation_state(rotation_state_path, rotation_state)

            if args.once:
                return 0

            print(
                "다음 작업이 끝나면 ComfyUI의 실행 성공 여부를 확인하고, "
                "필요하면 다음 모델 프로필로 교체합니다."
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
