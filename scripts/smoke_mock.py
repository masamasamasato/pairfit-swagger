#!/usr/bin/env python3
"""ローカルモックを起動し、OpenAPIの全APIへcurlしてステータスとJSONを検証する。"""
import contextlib
import io
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.request import ProxyHandler, Request, build_opener

import yaml

from build_apigw_mock import METHODS, SOURCE, TARGET, home_period_examples, home_summary_response_template, success_response, to_mock_json
from mock_constants import (
    ARGUMENT_ERROR_CODE,
    CURL_TIMEOUT_SECONDS,
    EXPECTED_API_COUNT,
    HTTP_NO_CONTENT,
    HTTP_OK,
    HTTP_UNAUTHORIZED,
    MAX_PORT,
    MIN_PORT,
    MOCK_ALL_HOSTS,
    MOCK_HOST,
    MOCK_PORT,
    STARTUP_POLL_LIMIT,
    STARTUP_POLL_SECONDS,
    WALKING_DISTANCE_MAX_PAST_DAYS,
)
from mock_server import japan_today
from validate import resolve, schema_errors

import mock_server

ROOT = Path(__file__).resolve().parent.parent
BASE_URL = f"http://localhost:{MOCK_PORT}"
PATH_SAMPLE = "2026-12-29"
LIST_AUTH_HEADERS = ["Authorization: Bearer mock-token"]


def smoke_path(template: str) -> str:
    if "{recorded_date}" in template and template.startswith("/v1/walking-distances/"):
        return template.replace("{recorded_date}", japan_today().isoformat())
    return re.sub(r"\{[^}]+\}", PATH_SAMPLE, template)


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
        path = smoke_path(template)
        for method, operation in path_item.items():
            if method not in METHODS or method == "options":
                continue
            case_number += 1
            code, _ = success_response(operation)
            request_headers = list(LIST_AUTH_HEADERS)
            if operation.get("operationId") == "deleteAccount":
                request_headers.append("Deletion-Request-Key: req_7f3c9a1e5b8d2f4a6c0e9b1d3f5a7c9e")
            actual = check_response(spec, method, path, operation["responses"][code], code, request_headers)

            integration = aws_spec["paths"][template][method]["x-amazon-apigateway-integration"]["responses"]["default"]
            assert integration["statusCode"] == code
            aws_template = integration.get("responseTemplates", {}).get("application/json")
            if template == "/v1/home/summary" and method == "get":
                assert aws_template == home_summary_response_template(operation)
                examples = home_period_examples(operation)
                assert actual == examples["week"]
                for period_name in ("month", "start", "last_week"):
                    assert json.loads(to_mock_json(examples[period_name])) == examples[period_name]
                    assert examples[period_name]["period"] == period_name
            else:
                assert aws_template is None or actual == json.loads(aws_template)

            for error_code, error_response in operation["responses"].items():
                if error_code != code:
                    check_response(
                        spec, method, path, error_response, error_code,
                        request_headers + [f"Prefer: code={error_code}"],
                    )
            for error_status, error_response in operation["responses"].items():
                if not error_status.startswith(("4", "5")):
                    continue
                content = resolve(spec, error_response)["content"]["application/json"]
                for example_name, example in (content.get("examples") or {}).items():
                    status, body = request(
                        method, path,
                        request_headers + [f"Prefer: code={error_status}, example={example_name}"],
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
                if operation.get("operationId") == "deleteAccount":
                    assert no_auth_status == 400, f"{method} {path}: 再試行キーなしで {no_auth_status} が返りました"
                    assert json.loads(no_auth_body) == {
                        "code": "INVALID_REQUEST",
                        "message": "入力内容を確認してください。",
                    }
                else:
                    assert no_auth_status == HTTP_UNAUTHORIZED, f"{method} {path}: 認証なしで {no_auth_status} が返りました"
                    unauthorized = spec["components"]["responses"]["Unauthorized"]["content"]["application/json"]["examples"]["unauthorized"]["value"]
                    assert json.loads(no_auth_body) == unauthorized
            print(f"ケース{case_number}：{method.upper()} {template} のとき、OpenAPIと一致するレスポンスであることを確認する")
    assert case_number == EXPECTED_API_COUNT, f"API数が {case_number} 件です（期待値 {EXPECTED_API_COUNT}）"

    receipt_status, receipt_body = request(
        "GET", "/v1/account/deletion", ["Deletion-Receipt: rcpt_7f3c9a1e5b8d2f4a6c0e9b1d3f5a7c9"]
    )
    deletion_example = spec["paths"]["/v1/account/deletion"]["get"]["responses"]["200"]["content"]["application/json"]["example"]
    assert receipt_status == HTTP_OK, f"GET /v1/account/deletion: receipt だけで {receipt_status} が返りました"
    assert json.loads(receipt_body) == deletion_example, f"GET /v1/account/deletion: receipt だけの JSON が example と異なります: {receipt_body}"
    assert "deletion_receipt" not in json.loads(receipt_body)
    print(f"ケース{case_number}：GET /v1/account/deletion を receipt だけで呼ぶとき、状態を返すことを確認する")
    case_number += 1

    unauthorized = spec["components"]["responses"]["Unauthorized"]["content"]["application/json"]["examples"]["unauthorized"]["value"]
    unknown_receipt = "rcpt_" + ("a" * 32)
    for label, receipt in (
        ("形式不正", "x"),
        ("形式不正の長すぎ", "a" * 129),
        ("形式不正の記号", "rcpt_7f3c9a1e5b8d2f4a6c0e9b1d3f5a7c9!"),
        ("存在しない", unknown_receipt),
    ):
        bad_status, bad_body = request("GET", "/v1/account/deletion", [f"Deletion-Receipt: {receipt}"])
        assert bad_status == HTTP_UNAUTHORIZED, f"GET /v1/account/deletion: {label} receipt で {bad_status} が返りました"
        assert json.loads(bad_body) == unauthorized, f"GET /v1/account/deletion: {label} receipt の JSON が 401 と異なります: {bad_body}"
        print(f"ケース{case_number}：GET /v1/account/deletion を{label}の receipt で呼ぶとき、401 を返すことを確認する")
        case_number += 1

    jwt_and_bad_status, jwt_and_bad_body = request(
        "GET",
        "/v1/account/deletion",
        LIST_AUTH_HEADERS + ["Deletion-Receipt: x"],
    )
    assert jwt_and_bad_status == HTTP_UNAUTHORIZED, (
        f"GET /v1/account/deletion: JWT と形式不正 receipt で {jwt_and_bad_status} が返りました"
    )
    assert json.loads(jwt_and_bad_body) == unauthorized
    print(f"ケース{case_number}：GET /v1/account/deletion を JWT と形式不正の receipt で呼ぶとき、401 を返すことを確認する")
    case_number += 1

    receipt_and_deleted_status, receipt_and_deleted_body = request(
        "GET",
        "/v1/account/deletion",
        [
            "Authorization: Bearer deleted-account",
            "Deletion-Receipt: rcpt_7f3c9a1e5b8d2f4a6c0e9b1d3f5a7c9",
        ],
    )
    assert receipt_and_deleted_status == HTTP_OK, (
        f"GET /v1/account/deletion: 有効な receipt と削除済みトークンで {receipt_and_deleted_status} が返りました"
    )
    assert json.loads(receipt_and_deleted_body) == deletion_example
    print(f"ケース{case_number}：GET /v1/account/deletion を有効な receipt と削除済みトークンで呼ぶとき、receipt だけで状態を返すことを確認する")
    case_number += 1

    bad_receipt_and_deleted_status, bad_receipt_and_deleted_body = request(
        "GET",
        "/v1/account/deletion",
        ["Authorization: Bearer deleted-account", "Deletion-Receipt: x"],
    )
    assert bad_receipt_and_deleted_status == HTTP_UNAUTHORIZED, (
        f"GET /v1/account/deletion: 形式不正 receipt と削除済みトークンで {bad_receipt_and_deleted_status} が返りました"
    )
    assert json.loads(bad_receipt_and_deleted_body) == unauthorized
    print(f"ケース{case_number}：GET /v1/account/deletion を形式不正の receipt と削除済みトークンで呼ぶとき、UNAUTHORIZED を返すことを確認する")
    case_number += 1

    deleted_status, deleted_body = request("GET", "/v1/me", ["Authorization: Bearer deleted-account"])
    account_deleted = spec["components"]["responses"]["Unauthorized"]["content"]["application/json"]["examples"]["accountDeleted"]["value"]
    assert deleted_status == HTTP_UNAUTHORIZED, f"GET /v1/me: 削除済みアカウントの古いトークンで {deleted_status} が返りました"
    assert json.loads(deleted_body) == account_deleted, f"GET /v1/me: 削除済みアカウントの JSON が ACCOUNT_DELETED と異なります: {deleted_body}"
    print(f"ケース{case_number}：GET /v1/me を削除済みアカウントの古いトークンで呼ぶとき、401 ACCOUNT_DELETED を返すことを確認する")
    case_number += 1

    lower_scheme_status, lower_scheme_body = request("GET", "/v1/me", ["Authorization: bearer deleted-account"])
    assert lower_scheme_status == HTTP_UNAUTHORIZED, f"GET /v1/me: 小文字の bearer で {lower_scheme_status} が返りました"
    assert json.loads(lower_scheme_body) == account_deleted, f"GET /v1/me: 小文字の bearer の JSON が ACCOUNT_DELETED と異なります: {lower_scheme_body}"
    print(f"ケース{case_number}：GET /v1/me を小文字の bearer と削除済みトークンで呼ぶとき、401 ACCOUNT_DELETED を返すことを確認する")
    case_number += 1

    retry_status, retry_body = request(
        "DELETE", "/v1/account", ["Deletion-Request-Key: req_7f3c9a1e5b8d2f4a6c0e9b1d3f5a7c9e"]
    )
    delete_example = spec["paths"]["/v1/account"]["delete"]["responses"]["202"]["content"]["application/json"]["example"]
    assert retry_status == 202, f"DELETE /v1/account: 再試行キーだけで {retry_status} が返りました"
    assert json.loads(retry_body) == delete_example, f"DELETE /v1/account: 再試行キーだけの JSON が example と異なります: {retry_body}"
    print(f"ケース{case_number}：DELETE /v1/account を再試行キーだけで呼ぶとき、削除ジョブを返すことを確認する")
    case_number += 1

    unknown_key_status, unknown_key_body = request(
        "DELETE", "/v1/account", ["Deletion-Request-Key: req_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"]
    )
    assert unknown_key_status == HTTP_UNAUTHORIZED, (
        f"DELETE /v1/account: 未登録の再試行キーだけで {unknown_key_status} が返りました"
    )
    assert json.loads(unknown_key_body) == unauthorized
    print(f"ケース{case_number}：DELETE /v1/account を未登録の再試行キーだけで呼ぶとき、401 を返すことを確認する")
    case_number += 1

    fresh_key = "req_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    fresh_status, fresh_body = request(
        "DELETE",
        "/v1/account",
        LIST_AUTH_HEADERS + [f"Deletion-Request-Key: {fresh_key}"],
    )
    assert fresh_status == 202, f"DELETE /v1/account: 初回の乱数キーで {fresh_status} が返りました"
    assert json.loads(fresh_body) == delete_example, f"DELETE /v1/account: 初回の乱数キーの JSON が example と異なります: {fresh_body}"
    print(f"ケース{case_number}：DELETE /v1/account を JWT と未使用の再試行キーで呼ぶとき、削除ジョブを返すことを確認する")
    case_number += 1

    fresh_retry_status, fresh_retry_body = request(
        "DELETE", "/v1/account", [f"Deletion-Request-Key: {fresh_key}"]
    )
    assert fresh_retry_status == 202, f"DELETE /v1/account: 受け付けた乱数キーだけで {fresh_retry_status} が返りました"
    assert json.loads(fresh_retry_body) == delete_example
    print(f"ケース{case_number}：DELETE /v1/account を受け付けた乱数キーだけで再送するとき、削除ジョブを返すことを確認する")
    case_number += 1

    for rejected_status in ("400", "401"):
        rejected_key = "req_c" + rejected_status + ("d" * 30)
        rejected_status_code, _ = request(
            "DELETE",
            "/v1/account",
            LIST_AUTH_HEADERS + [
                f"Deletion-Request-Key: {rejected_key}",
                f"Prefer: code={rejected_status}",
            ],
        )
        assert rejected_status_code == int(rejected_status), (
            f"DELETE /v1/account: Prefer {rejected_status} で {rejected_status_code} が返りました"
        )
        retry_rejected_status, retry_rejected_body = request(
            "DELETE", "/v1/account", [f"Deletion-Request-Key: {rejected_key}"]
        )
        assert retry_rejected_status == HTTP_UNAUTHORIZED, (
            f"DELETE /v1/account: {rejected_status} で拒否したキーの再送が {retry_rejected_status} になりました"
        )
        assert json.loads(retry_rejected_body) == unauthorized
        print(f"ケース{case_number}：DELETE /v1/account を {rejected_status} で拒否した未登録キーだけで再送するとき、401 を返すことを確認する")
        case_number += 1

    missing_key_status, missing_key_body = request("DELETE", "/v1/account", LIST_AUTH_HEADERS)
    assert missing_key_status == 400, f"DELETE /v1/account: 再試行キーなしで {missing_key_status} が返りました"
    assert json.loads(missing_key_body) == {
        "code": "INVALID_REQUEST",
        "message": "入力内容を確認してください。",
    }, f"DELETE /v1/account: 再試行キーなしの JSON が異なります: {missing_key_body}"
    print(f"ケース{case_number}：DELETE /v1/account を再試行キーなしで呼ぶとき、400 を返すことを確認する")
    case_number += 1

    invalid_request = {
        "code": "INVALID_REQUEST",
        "message": "入力内容を確認してください。",
    }
    for invalid_key in ("x", "a" * 129, "req_7f3c9a1e5b8d2f4a6c0e9b1d3f5a7c9!"):
        invalid_status, invalid_body = request(
            "DELETE",
            "/v1/account",
            LIST_AUTH_HEADERS + [f"Deletion-Request-Key: {invalid_key}"],
        )
        assert invalid_status == 400, f"DELETE /v1/account: 不正な再試行キーで {invalid_status} が返りました"
        assert json.loads(invalid_body) == invalid_request, (
            f"DELETE /v1/account: 不正な再試行キーの JSON が異なります: {invalid_body}"
        )
        print(f"ケース{case_number}：DELETE /v1/account を不正な再試行キーで呼ぶとき、400 を返すことを確認する")
        case_number += 1

    unauth_invalid_status, unauth_invalid_body = request(
        "DELETE", "/v1/account", ["Deletion-Request-Key: x"]
    )
    assert unauth_invalid_status == 400, (
        f"DELETE /v1/account: 認証なしの形式不正キーで {unauth_invalid_status} が返りました"
    )
    assert json.loads(unauth_invalid_body) == invalid_request
    print(f"ケース{case_number}：DELETE /v1/account を認証なしの形式不正キーで呼ぶとき、400 を返すことを確認する")
    case_number += 1

    unauth_missing_status, unauth_missing_body = request("DELETE", "/v1/account", [])
    assert unauth_missing_status == 400, (
        f"DELETE /v1/account: 認証なしでキー欠落のとき {unauth_missing_status} が返りました"
    )
    assert json.loads(unauth_missing_body) == invalid_request
    print(f"ケース{case_number}：DELETE /v1/account を認証なしでキー欠落のとき、400 を返すことを確認する")
    case_number += 1

    home = spec["paths"]["/v1/home/summary"]["get"]["responses"]["200"]["content"]["application/json"]
    me_stage = spec["paths"]["/v1/me"]["get"]["responses"]["200"]["content"]["application/json"]["example"]["body_stage"]
    for period in ("week", "month", "start", "last_week"):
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

    for example_name in ("last_week_no_result", "last_week_pending"):
        expected = home["x-period-examples"][example_name]["value"]
        status, body = request(
            "GET",
            "/v1/home/summary?period=last_week",
            LIST_AUTH_HEADERS + [f"Prefer: code=200, example={example_name}"],
        )
        assert status == 200, f"GET /v1/home/summary example={example_name}: ステータス {status}、本文 {body}"
        actual = json.loads(body)
        assert actual == expected, f"GET /v1/home/summary example={example_name}: JSONが example と異なります: {body}"
        print(f"ケース{case_number}：GET /v1/home/summary で example={example_name} を指定するとき、その example を返すことを確認する")
        case_number += 1

    invalid_home_period = spec["paths"]["/v1/home/summary"]["get"]["responses"]["400"]["content"]["application/json"]["example"]
    invalid_weight_period = spec["paths"]["/v1/weights"]["get"]["responses"]["400"]["content"]["application/json"]["example"]
    for path, invalid_period in (
        ("/v1/home/summary?period=foo", invalid_home_period),
        ("/v1/weights?period=foo", invalid_weight_period),
        ("/v1/weights?period=last_week", invalid_weight_period),
    ):
        status, body = request("GET", path, LIST_AUTH_HEADERS)
        assert status == 400, f"GET {path}: ステータス {status}、期待値 400、本文 {body}"
        assert json.loads(body) == invalid_period, f"GET {path}: JSONが INVALID_PERIOD の example と異なります: {body}"
        print(f"ケース{case_number}：GET {path} のとき、400 INVALID_PERIOD を返すことを確認する")
        case_number += 1

    walking_examples = spec["paths"]["/v1/walking-distances/{recorded_date}"]["put"]["responses"]["400"]["content"]["application/json"]["examples"]
    invalid_date = walking_examples["invalidDate"]["value"]
    today = japan_today()
    rejected_dates = (
        today.fromordinal(today.toordinal() + 1).isoformat(),
        (today.fromordinal(today.toordinal() - WALKING_DISTANCE_MAX_PAST_DAYS - 1)).isoformat(),
        today.strftime("%Y%m%d"),
        today.strftime("%G-W%V-%u"),
    )
    for recorded_date in rejected_dates:
        path = f"/v1/walking-distances/{recorded_date}"
        status, body = request("PUT", path, LIST_AUTH_HEADERS)
        assert status == 400, f"PUT {path}: ステータス {status}、期待値 400、本文 {body}"
        assert json.loads(body) == invalid_date, f"PUT {path}: JSONが範囲外の記録日の example と異なります: {body}"
        print(f"ケース{case_number}：PUT {path} のとき、400 を返すことを確認する")
        case_number += 1

    closed_response = resolve(spec, spec["paths"]["/v1/walking-distances/{recorded_date}"]["put"]["responses"]["409"])
    closed_examples = closed_response["content"]["application/json"]["examples"]
    closed_week = closed_examples["weeklyResultClosed"]["value"]
    previous_sunday = today - timedelta(days=today.weekday() + 1)
    closed_path = f"/v1/walking-distances/{previous_sunday.isoformat()}"
    status, body = request("PUT", closed_path, LIST_AUTH_HEADERS)
    if mock_server.weekly_result_closed(previous_sunday, mock_server.japan_now()):
        assert status == 409, f"PUT {closed_path}: ステータス {status}、期待値 409、本文 {body}"
        assert json.loads(body) == closed_week, f"PUT {closed_path}: JSONが WEEKLY_RESULT_CLOSED の example と異なります: {body}"
        print(f"ケース{case_number}：PUT {closed_path} のとき、409 WEEKLY_RESULT_CLOSED を返すことを確認する")
    else:
        assert status == 200, f"PUT {closed_path}: ステータス {status}、期待値 200、本文 {body}"
        print(f"ケース{case_number}：PUT {closed_path} のとき、最終確定の前なら 200 を返すことを確認する")
    case_number += 1

    invalid_request = walking_examples["invalidRequest"]["value"]
    manual_path = f"/v1/walking-distances/{today.isoformat()}"
    with tempfile.TemporaryDirectory() as temp_dir:
        body_file = Path(temp_dir) / "manual.json"
        completed = subprocess.run(
            [
                "curl", "--silent", "--show-error", "--noproxy", "*",
                "--max-time", str(CURL_TIMEOUT_SECONDS),
                "--output", str(body_file),
                "--write-out", "%{http_code}",
                "--request", "PUT",
                "--header", "Authorization: Bearer mock-token",
                "--header", "Content-Type: application/json",
                "--data", json.dumps({"distance_km": 1.2, "source": "manual"}),
                BASE_URL + manual_path,
            ],
            check=True, capture_output=True, text=True,
        )
        status = int(completed.stdout)
        body = body_file.read_text(encoding="utf-8")
    assert status == 400, f"PUT {manual_path}: ステータス {status}、期待値 400、本文 {body}"
    assert json.loads(body) == invalid_request, f"PUT {manual_path}: JSONが入力不正の example と異なります: {body}"
    print(f"ケース{case_number}：PUT {manual_path} で source が manual のとき、400 を返すことを確認する")
    case_number += 1

    closed_walk_response = resolve(spec, spec["paths"]["/v1/walks"]["post"]["responses"]["409"])
    closed_walk = closed_walk_response["content"]["application/json"]["examples"]["weeklyResultClosed"]["value"]
    walk_body = json.dumps({"started_at": f"{previous_sunday.isoformat()}T09:00:00+09:00"})
    with tempfile.TemporaryDirectory() as temp_dir:
        body_file = Path(temp_dir) / "walk.json"
        completed = subprocess.run(
            [
                "curl", "--silent", "--show-error", "--noproxy", "*",
                "--max-time", str(CURL_TIMEOUT_SECONDS),
                "--output", str(body_file),
                "--write-out", "%{http_code}",
                "--header", "Authorization: Bearer mock-token",
                "--header", "Content-Type: application/json",
                "--data", walk_body,
                BASE_URL + "/v1/walks",
            ],
            check=True, capture_output=True, text=True,
        )
        status = int(completed.stdout)
        body = body_file.read_text(encoding="utf-8")
    if mock_server.weekly_result_closed(previous_sunday, mock_server.japan_now()):
        assert status == 409, f"POST /v1/walks: ステータス {status}、期待値 409、本文 {body}"
        assert json.loads(body) == closed_walk, f"POST /v1/walks: JSONが WEEKLY_RESULT_CLOSED の example と異なります: {body}"
        print(f"ケース{case_number}：POST /v1/walks で前週の散歩をあとから送るとき、409 WEEKLY_RESULT_CLOSED を返すことを確認する")
    else:
        assert status == 201, f"POST /v1/walks: ステータス {status}、期待値 201、本文 {body}"
        print(f"ケース{case_number}：POST /v1/walks で前週の散歩を送るとき、最終確定の前なら 201 を返すことを確認する")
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


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((MOCK_HOST, 0))
        return sock.getsockname()[1]


def get_status(host: str, port: int) -> int:
    opener = build_opener(ProxyHandler({}))
    req = Request(f"http://{host}:{port}/v1/me", headers={"Authorization": "Bearer mock-token"})
    with opener.open(req, timeout=CURL_TIMEOUT_SECONDS) as response:
        return response.status


def startup_output(list_command: list[str], port: int, list_hosts: list[str]) -> str:
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as log_file:
        server = subprocess.Popen(
            list_command, cwd=ROOT, stdout=log_file, stderr=log_file, start_new_session=True,
        )
        try:
            for _ in range(STARTUP_POLL_LIMIT):
                if server.poll() is not None:
                    raise RuntimeError("ローカルモックが起動直後に終了しました。")
                try:
                    with socket.create_connection((list_hosts[0], port), timeout=STARTUP_POLL_SECONDS):
                        break
                except OSError:
                    time.sleep(STARTUP_POLL_SECONDS)
            else:
                raise RuntimeError("ローカルモックが起動しませんでした。")
            # HTTP の応答は起動メッセージの出力後に返る
            for host in list_hosts:
                assert get_status(host, port) == HTTP_OK, f"{host}:{port} から応答がありません"
        except BaseException:
            log_file.seek(0)
            print(log_file.read(), file=sys.stderr)
            raise
        finally:
            # npm から起動した場合も子プロセスごと停止する
            with contextlib.suppress(ProcessLookupError):
                os.killpg(server.pid, signal.SIGTERM)
            server.wait()
        log_file.seek(0)
        return log_file.read()


def captured_startup(list_args: list[str]):
    captured = io.StringIO()
    with patch.object(mock_server, "ThreadingHTTPServer") as server_class, \
            patch.object(sys, "argv", ["mock_server.py"] + list_args), \
            contextlib.redirect_stdout(captured):
        mock_server.main()
    return server_class.call_args.args[0], captured.getvalue()


def check_startup_arguments():
    python_command = [sys.executable, str(ROOT / "scripts" / "mock_server.py")]
    list_ips = mock_server.list_lan_ips()

    input_data1 = []
    address, output = captured_startup(input_data1)
    assert address == (MOCK_HOST, MOCK_PORT), address
    assert output == f"ローカルモック: http://localhost:{MOCK_PORT}\n", output
    print("ケース23：起動引数がないとき、127.0.0.1 のポート 4010 で待ち受けることを確認する")

    port = free_port()
    input_data2 = python_command + ["--port", str(port)]
    output = startup_output(input_data2, port, [MOCK_HOST])
    assert output.splitlines()[0] == f"ローカルモック: http://localhost:{port}", output
    assert "注意：" not in output and "iPhoneからの接続先" not in output, output
    print("ケース24：--port だけを指定したとき、指定ポートで応答し注意を表示しないことを確認する")

    port = free_port()
    input_data3 = ["npm", "run", "mock", "--silent", "--", "--host", MOCK_ALL_HOSTS, "--port", str(port)]
    output = startup_output(input_data3, port, [MOCK_HOST] + list_ips)
    for ip in list_ips:
        assert f"http://{ip}:{port}" in output, output
    hostname = mock_server.get_local_hostname()
    if hostname:
        assert f"http://{hostname}.local:{port}" in output, output
    assert sum(line.startswith("注意：") for line in output.splitlines()) == 1, output
    print("ケース25：npm から --host 0.0.0.0 を指定したとき、LANから応答し接続先と注意を表示することを確認する")

    if list_ips:
        port = free_port()
        input_data4 = python_command + ["--host", list_ips[0], "--port", str(port)]
        output = startup_output(input_data4, port, [list_ips[0]])
        assert f"ローカルモック: http://{list_ips[0]}:{port}" in output, output
        assert "注意：" in output, output
    else:
        input_data4 = ["--host", "192.168.1.20"]
        address, output = captured_startup(input_data4)
        assert address == ("192.168.1.20", MOCK_PORT), address
    print("ケース26：LANのIPアドレスを --host に指定したとき、そのアドレスで待ち受けることを確認する")

    input_data5 = str(MIN_PORT - 1)
    input_data6 = str(MAX_PORT + 1)
    input_data7 = "abc"
    for case_number, input_data in enumerate([input_data5, input_data6, input_data7], start=27):
        completed = subprocess.run(
            python_command + ["--port", input_data],
            capture_output=True, text=True, timeout=CURL_TIMEOUT_SECONDS,
        )
        assert completed.returncode == ARGUMENT_ERROR_CODE, completed.stderr
        print(f"ケース{case_number}：--port が {input_data} のとき、起動せずにエラーで終了することを確認する")

    for input_data in (str(MIN_PORT), str(MAX_PORT)):
        address, _ = captured_startup(["--port", input_data])
        assert address == (MOCK_HOST, int(input_data)), address
    print(f"ケース30：--port が {MIN_PORT} または {MAX_PORT} のとき、そのポートで待ち受けることを確認する")

    input_data8 = ["--host", MOCK_ALL_HOSTS]
    with patch.object(mock_server, "list_lan_ips", return_value=[]), \
            patch.object(mock_server, "get_local_hostname", return_value=None):
        _, output = captured_startup(input_data8)
    assert "iPhoneからの接続先" not in output, output
    assert sum(line.startswith("注意：") for line in output.splitlines()) == 1, output
    print("ケース31：接続先のアドレスを取得できないとき、接続先を省いて注意だけを表示することを確認する")

    input_data9 = """lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
\tinet 127.0.0.1 netmask 0xff000000
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tinet6 fe80::1%en0 prefixlen 64 secured scopeid 0x4
\tinet 192.168.1.20 netmask 0xffffff00 broadcast 192.168.1.255
utun0: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1380
\tinet 10.8.0.2 --> 10.8.0.2 netmask 0xffffffff
"""
    map_mac_commands = {
        "/sbin/ifconfig": input_data9,
        "/usr/sbin/scutil": "My-Mac\n",
    }
    with patch.object(sys, "platform", "darwin"):
        with patch.object(mock_server, "run_command", side_effect=lambda command: map_mac_commands[command[0]]):
            assert mock_server.list_lan_ips() == ["192.168.1.20"]
            assert mock_server.get_local_hostname() == "My-Mac"
        print("ケース32：macOS で Wi-Fi と VPN に接続しているとき、Wi-Fi のアドレスとローカルホスト名を取得することを確認する")
        with patch.object(mock_server, "run_command", side_effect=FileNotFoundError), \
                patch.object(mock_server.socket, "socket", side_effect=OSError):
            assert mock_server.list_lan_ips() == []
            assert mock_server.get_local_hostname() is None
        print("ケース33：macOS でネットワーク情報を取得できないとき、アドレスとホスト名を取得しないことを確認する")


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
    check_startup_arguments()


if __name__ == "__main__":
    main()
