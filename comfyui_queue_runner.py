#!/usr/bin/env python3
"""Wait for an empty ComfyUI queue, then submit the latest workflow JSON."""

from __future__ import annotations

import argparse
import json
import os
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


def parse_args() -> argparse.Namespace:
    project_root = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(
        description=(
            "Wait until the ComfyUI queue is empty, reload a workflow JSON file, "
            "and submit it to the ComfyUI API."
        )
    )
    parser.add_argument(
        "workflow_file",
        nargs="?",
        help="Workflow JSON path. Defaults to workflow.json in the project root.",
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
        "--project-root",
        action="store_true",
        help="Show the project root and default workflow path, then exit.",
    )
    args = parser.parse_args()

    if args.project_root:
        print(f"Project root: {project_root}")
        print(f"Default workflow: {project_root / 'workflow.json'}")
        raise SystemExit(0)

    if args.poll_interval <= 0:
        parser.error("--poll-interval must be greater than 0.")

    args.workflow_path = (
        Path(args.workflow_file).expanduser().resolve()
        if args.workflow_file
        else project_root / "workflow.json"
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
            print("큐가 비었습니다. 워크플로 파일을 새로 읽습니다.")
            return

        time.sleep(poll_interval)


def load_workflow(workflow_path: Path) -> dict[str, Any]:
    if not workflow_path.is_file():
        raise ComfyUIError(
            f"워크플로 파일을 찾을 수 없습니다: {workflow_path}\n"
            "프로젝트 루트에 workflow.json을 만들거나 JSON 파일을 run.bat에 드래그 앤 드롭하세요."
        )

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

    if not isinstance(workflow_data, dict) or not workflow_data:
        raise ComfyUIError("워크플로 JSON 최상위 값은 비어 있지 않은 객체여야 합니다.")

    # Accept either a raw API-format workflow or an already wrapped /prompt body.
    if "prompt" in workflow_data:
        prompt_data = workflow_data["prompt"]
        if not isinstance(prompt_data, dict) or not prompt_data:
            raise ComfyUIError('요청 JSON의 "prompt" 항목은 비어 있지 않은 객체여야 합니다.')
        payload = workflow_data
    else:
        if "nodes" in workflow_data and "links" in workflow_data:
            raise ComfyUIError(
                "이 파일은 ComfyUI 캔버스용 워크플로 JSON으로 보입니다.\n"
                "API 제출에는 'Save (API Format)'으로 저장한 JSON이 필요합니다."
            )
        payload = {"prompt": workflow_data}

    print(f"읽은 워크플로: {workflow_path}")
    return payload


def submit_workflow(server_url: str, payload: dict[str, Any]) -> None:
    print("ComfyUI에 워크플로 제출 중...")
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
    try:
        wait_until_queue_is_empty(args.server, args.poll_interval)
        # Deliberately read the file only after the queue has drained so edits
        # made while waiting are included in the submitted workflow.
        payload = load_workflow(args.workflow_path)
        submit_workflow(args.server, payload)
        return 0
    except KeyboardInterrupt:
        print("\n사용자가 대기를 취소했습니다.")
        return 130
    except ComfyUIError as exc:
        print(f"\n[오류] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
