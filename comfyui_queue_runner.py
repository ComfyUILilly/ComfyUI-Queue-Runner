#!/usr/bin/env python3
"""Continuously submit the latest ComfyUI workflow whenever the queue is empty."""

from __future__ import annotations

import argparse
import json
from datetime import datetime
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
HTTP_TIMEOUT_SECONDS = 20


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
        with urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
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
    except TimeoutError as exc:
        raise ComfyUIError(f"ComfyUI 요청 시간 초과: {url}") from exc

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

            # Reload on every cycle so edits made while waiting are included.
            payload = load_workflow(args.workflow_path)

            # Replace every numeric seed input before submitting this run.
            randomized_seeds = randomize_seed_inputs(payload)
            if randomized_seeds:
                print(f"랜덤 seed 적용: {len(randomized_seeds)}개")
                for seed_target, seed_value in randomized_seeds:
                    print(f"  {seed_target} = {seed_value}")
            else:
                print(
                    "주의: 변경 가능한 seed 입력을 찾지 못했습니다. "
                    "seed가 연결형 입력이거나 워크플로에 seed 항목이 없을 수 있습니다."
                )

            # Use one local-time timestamp for every filename_prefix in this submission.
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            changed_prefixes = append_filename_prefix_timestamp(payload, timestamp)
            if changed_prefixes:
                print(
                    f"filename_prefix suffix: -{timestamp} "
                    f"({changed_prefixes} field(s) updated)"
                )
            else:
                print("주의: workflow에서 filename_prefix 항목을 찾지 못했습니다.")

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
