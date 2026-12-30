#!/usr/bin/env python3
"""ローカルモックを起動し、OpenAPIの全APIへcurlしてステータスとJSONを検証する。"""
import json
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

from build_apigw_mock import METHODS, SOURCE, TARGET, home_period_examples, home_summary_response_template, success_response, to_mock_json
from mock_constants import (
    CURL_TIMEOUT_SECONDS,
    EXPECTED_API_COUNT,
    HTTP_NO_CONTENT,
    HTTP_UNAUTHORIZED,
    MOCK_HOST,
    MOCK_PORT,
    STARTUP_POLL_LIMIT,
    STARTUP_POLL_SECONDS,
)
from validate import resolve, schema_errors

ROOT = Path(__file__).resolve().parent.parent
BASE_URL = f"http://localhost:{MOCK_PORT}"
PATH_SAMPLE = "2026-12-29"
LIST_AUTH_HEADERS = ["Authorization: Bearer mock-token"]


def request(method: str, path: str, list_headers: list[str]) -> tuple[int, str]:
    with tempfile.TemporaryDirectory() as temp_dir:
        body_file = Path(temp_dir) / "body.json"
        list_command = [
            "curl", "--silent", "--show-error", "--noproxy", "*",
            "--max-time", str(CURL_TIMEOUT_SECONDS),
            "--request", method.upper(),
            "--output", str(body_file),
            "--write-out", "%{http_code}",
        ]
        for header in list_headers:
            list_command += ["--header", header]
        completed = subprocess.run(
            list_command + [BASE_URL + path],
            check=True, capture_output=True, text=True,
        )
        return int(completed.stdout), body_file.read_text(encoding="utf-8")


def check_response(spec: dict, method: str, path: str, response: dict, code: str, list_headers: list[str]):
    status, body = request(method, path, list_headers)
    assert status == int(code), f"{method} {path}: ステータス {status}、期待値 {code}、本文 {body}"
    if status == HTTP_NO_CONTENT:
        assert body == "", f"{method} {path}: 204なのに本文があります: {body}"
        return
    content = resolve(spec, response)["content"]["application/json"]
    expected = content.get("example")
    if expected is None and content.get("examples"):
        expected = next(iter(content["examples"].values())).get("value")
    actual = json.loads(body)
    assert actual == expected, f"{method} {path}: JSONがOpenAPIのexampleと異なります: {body}"
    list_errors = schema_errors(spec, content["schema"], actual)
    assert not list_errors, f"{method} {path}: スキーマと一致しません: {list_errors}"
    return actual


def run_checks():
    spec = yaml.safe_load(SOURCE.read_text(encoding="utf-8"))
    aws_spec = yaml.safe_load(TARGET.read_text(encoding="utf-8"))
    case_number = 0
    for template, path_item in spec["paths"].items():
        path = re.sub(r"\{[^}]+\}", PATH_SAMPLE, template)
        for method, operation in path_item.items():
            if method not in METHODS or method == "options":
                continue
            case_number += 1
            code, _ = success_response(operation)
            actual = check_response(spec, method, path, operation["responses"][code], code, LIST_AUTH_HEADERS)

            integration = aws_spec["paths"][template][method]["x-amazon-apigateway-integration"]["responses"]["default"]
            assert integration["statusCode"] == code
            aws_template = integration.get("responseTemplates", {}).get("application/json")
            if template == "/v1/home/summary" and method == "get":
                assert aws_template == home_summary_response_template(operation)
                examples = home_period_examples(operation)
                assert actual == examples["week"]
                for period_name in ("month", "start"):
                    assert json.loads(to_mock_json(examples[period_name])) == examples[period_name]
                    assert examples[period_name]["period"] == period_name
            else:
                assert aws_template is None or actual == json.loads(aws_template)

            for error_code, error_response in operation["responses"].items():
                if error_code != code:
                    check_response(
                        spec, method, path, error_response, error_code,
                        LIST_AUTH_HEADERS + [f"Prefer: code={error_code}"],
                    )
            for error_status, error_response in operation["responses"].items():
                if not error_status.startswith(("4", "5")):
                    continue
                content = resolve(spec, error_response)["content"]["application/json"]
                for example_name, example in (content.get("examples") or {}).items():
                    status, body = request(
                        method, path,
                        LIST_AUTH_HEADERS + [f"Prefer: code={error_status}, example={example_name}"],
                    )
                    case_name = f"ケース{case_number}：{method.upper()} {template} で {error_status} の {example_name} を指定するとき"
                    assert status == int(error_status), f"{case_name}、ステータス {status}、期待値 {error_status}"
                    actual_error = json.loads(body)
                    assert actual_error == example["value"], (
                        f"{case_name}、JSON {actual_error}、期待値 {example['value']}"
                    )
                    list_errors = schema_errors(spec, content["schema"], actual_error)
                    assert not list_errors, f"{case_name}、スキーマと一致しません: {list_errors}"

            if operation.get("security", spec.get("security", [])):
                no_auth_status, no_auth_body = request(method, path, [])
                assert no_auth_status == HTTP_UNAUTHORIZED, f"{method} {path}: 認証なしで {no_auth_status} が返りました"
                unauthorized = spec["components"]["responses"]["Unauthorized"]["content"]["application/json"]["example"]
                assert json.loads(no_auth_body) == unauthorized
            print(f"ケース{case_number}：{method.upper()} {template} のとき、OpenAPIと一致するレスポンスであることを確認する")
    assert case_number == EXPECTED_API_COUNT, f"API数が {case_number} 件です（期待値 {EXPECTED_API_COUNT}）"

    home = spec["paths"]["/v1/home/summary"]["get"]["responses"]["200"]["content"]["application/json"]
    me_stage = spec["paths"]["/v1/me"]["get"]["responses"]["200"]["content"]["application/json"]["example"]["body_stage"]
    for period in ("week", "month", "start"):
        status, body = request("GET", f"/v1/home/summary?period={period}", LIST_AUTH_HEADERS)
        assert status == 200, f"GET /v1/home/summary?period={period}: ステータス {status}、本文 {body}"
        actual = json.loads(body)
        expected = home["example"] if period == "week" else home["x-period-examples"][period]["value"]
        assert actual == expected, f"GET /v1/home/summary?period={period}: JSONが example と異なります: {body}"
        assert actual["period"] == period, f"GET /v1/home/summary?period={period}: period が {actual['period']}"
        assert actual["me"]["body_stage"] == me_stage, (
            f"GET /v1/home/summary?period={period}: me.body_stage {actual['me']['body_stage']} が /v1/me の {me_stage} と違う"
        )
        print(f"ケース{case_number}：GET /v1/home/summary?period={period} のとき、期間と体型ステージが example と一致することを確認する")
        case_number += 1

    invalid_period = spec["paths"]["/v1/home/summary"]["get"]["responses"]["400"]["content"]["application/json"]["example"]
    for path in ("/v1/home/summary?period=foo", "/v1/weights?period=foo"):
        status, body = request("GET", path, LIST_AUTH_HEADERS)
        assert status == 400, f"GET {path}: ステータス {status}、期待値 400、本文 {body}"
        assert json.loads(body) == invalid_period, f"GET {path}: JSONが INVALID_PERIOD の example と異なります: {body}"
        print(f"ケース{case_number}：GET {path} のとき、400 INVALID_PERIOD を返すことを確認する")
        case_number += 1


def is_listening() -> bool:
    try:
        with socket.create_connection((MOCK_HOST, MOCK_PORT), timeout=STARTUP_POLL_SECONDS):
            return True
    except OSError:
        return False


def wait_for_server(server: subprocess.Popen):
    for _ in range(STARTUP_POLL_LIMIT):
        if server.poll() is not None:
            raise RuntimeError("ローカルモックが起動直後に終了しました。")
        if is_listening():
            return
        time.sleep(STARTUP_POLL_SECONDS)
    raise RuntimeError("ローカルモックが起動しませんでした。")


def main():
    if is_listening():
        raise SystemExit(f"ポート {MOCK_PORT} は使用中です。起動中のサーバーを止めてから再実行してください。")
    # リクエストごとのアクセスログは省き、失敗時は起動エラーを表示する
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as log_file:
        server = subprocess.Popen(
            [sys.executable, str(ROOT / "scripts" / "mock_server.py")],
            stdout=log_file, stderr=log_file,
        )
        try:
            wait_for_server(server)
            run_checks()
        except BaseException:
            log_file.seek(0)
            print(log_file.read(), file=sys.stderr)
            raise
        finally:
            server.terminate()
            server.wait()


if __name__ == "__main__":
    main()
