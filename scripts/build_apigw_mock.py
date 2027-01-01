#!/usr/bin/env python3
"""openapi/openapi.yaml から AWS API Gateway モック用の openapi/apigw-mock.yaml を生成する。

- 各オペレーションに x-amazon-apigateway-integration（type: mock）を埋め込む
- requestTemplates で成功ステータス（200 / 201 / 204）を指定する
- responses.default.responseTemplates に example の JSON を埋め込む
- ホーム集計だけは period クエリに応じて week / month / start / last_week の JSON を返す
- 各パスに CORS 用の OPTIONS メソッドと Access-Control-Allow-* ヘッダを付ける
- docs/openapi.yaml（Swagger UI 用）へ正本をコピーする
- AWS モックでは削除用ヘッダーの apiKey 方式を外し、API キー要求にしない
"""
from __future__ import annotations

import copy
import json
import shutil
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "openapi" / "openapi.yaml"
TARGET = ROOT / "openapi" / "apigw-mock.yaml"
DOCS_COPY = ROOT / "docs" / "openapi.yaml"

METHODS = ("get", "put", "post", "delete", "patch", "head", "options")
SUCCESS_CODES = ("200", "201", "202", "204")

CORS_RESPONSE_HEADERS = {
    "Access-Control-Allow-Origin": {"schema": {"type": "string"}},
    "Access-Control-Allow-Headers": {"schema": {"type": "string"}},
    "Access-Control-Allow-Methods": {"schema": {"type": "string"}},
}
CORS_INTEGRATION_PARAMS = {
    "method.response.header.Access-Control-Allow-Origin": "'*'",
    "method.response.header.Access-Control-Allow-Headers": "'Content-Type,Authorization,Apple-Authorization-Code,Deletion-Receipt,Deletion-Request-Key,X-Amz-Date,X-Api-Key,X-Amz-Security-Token'",
    "method.response.header.Access-Control-Allow-Methods": "'GET,POST,PUT,PATCH,DELETE,OPTIONS'",
}


class NoAliasDumper(yaml.SafeDumper):
    """アンカー・エイリアスを出力しない（Swagger UI や AWS 側の解釈差を避ける）。"""

    def ignore_aliases(self, data):  # noqa: D401
        return True


def to_mock_json(example) -> str:
    """example を JSON 文字列にし、VTL が解釈する # と $ を JSON の \\u エスケープに置き換える。"""
    text = json.dumps(example, ensure_ascii=False, separators=(",", ":"))
    return text.replace("#", "\\u0023").replace("$", "\\u0024")


def success_response(operation: dict) -> tuple[str, object | None]:
    responses = operation.get("responses", {})
    for code in SUCCESS_CODES:
        if code in responses:
            resp = responses[code] or {}
            content = (resp.get("content") or {}).get("application/json") or {}
            example = content.get("example")
            if example is None and content.get("examples"):
                first = next(iter(content["examples"].values()))
                example = first.get("value")
            return code, example
    raise ValueError(f"成功レスポンス（200/201/204）がありません: {operation.get('operationId')}")


def add_cors_headers_to_responses(operation: dict) -> None:
    for resp in operation.get("responses", {}).values():
        if not isinstance(resp, dict) or "$ref" in resp:
            # $ref の共通レスポンスは components 側で CORS ヘッダを付ける
            continue
        headers = resp.setdefault("headers", {})
        for name, value in CORS_RESPONSE_HEADERS.items():
            headers.setdefault(name, copy.deepcopy(value))


def period_example_value(item):
    if isinstance(item, dict) and isinstance(item.get("value"), dict):
        return item["value"]
    return item


def home_period_examples(operation: dict) -> dict:
    """ホーム集計の week 例と、x-period-examples の month / start 例。"""
    _, week = success_response(operation)
    responses = operation.get("responses") or {}
    success = next((responses[code] for code in SUCCESS_CODES if code in responses), {}) or {}
    content = (success.get("content") or {}).get("application/json") or {}
    examples = {"week": week}
    for name, item in (content.get("x-period-examples") or {}).items():
        examples[name] = period_example_value(item)
    return examples


PERIOD_REQUEST_TEMPLATE = (
    "#set($period = $input.params('period'))\n"
    "#if($period == '' || $period == 'week' || $period == 'month' || $period == 'start')\n"
    '{"statusCode":200}\n'
    "#else\n"
    '{"statusCode":400}\n'
    "#end\n"
)

HOME_PERIOD_REQUEST_TEMPLATE = (
    "#set($period = $input.params('period'))\n"
    "#if($period == '' || $period == 'week' || $period == 'month' || $period == 'start' || $period == 'last_week')\n"
    '{"statusCode":200}\n'
    "#else\n"
    '{"statusCode":400}\n'
    "#end\n"
)


def operation_uses_period(operation: dict) -> bool:
    for parameter in operation.get("parameters") or []:
        ref = parameter.get("$ref", "")
        if ref.endswith("/Period") or ref.endswith("/HomePeriod") or parameter.get("name") == "period":
            return True
    return False


def operation_uses_home_period(operation: dict) -> bool:
    for parameter in operation.get("parameters") or []:
        ref = parameter.get("$ref", "")
        if ref.endswith("/HomePeriod"):
            return True
    return False


def invalid_period_response(operation: dict) -> dict | None:
    response = (operation.get("responses") or {}).get("400") or {}
    content = (response.get("content") or {}).get("application/json") or {}
    example = content.get("example")
    if example is None:
        return None
    return {
        "statusCode": "400",
        "selectionPattern": "400",
        "responseParameters": dict(CORS_INTEGRATION_PARAMS),
        "responseTemplates": {"application/json": to_mock_json(example)},
    }


def home_summary_response_template(operation: dict) -> str:
    examples = home_period_examples(operation)
    week = to_mock_json(examples["week"])
    month = to_mock_json(examples["month"])
    start = to_mock_json(examples["start"])
    last_week = to_mock_json(examples["last_week"])
    return (
        "#set($period = $input.params('period'))\n"
        "#if($period == 'month')\n"
        f"{month}\n"
        "#elseif($period == 'start')\n"
        f"{start}\n"
        "#elseif($period == 'last_week')\n"
        f"{last_week}\n"
        "#elseif($period == 'week' || $period == '')\n"
        f"{week}\n"
        "#end\n"
    )


def mock_integration(
    code: str,
    example,
    response_template: str | None = None,
    request_template: str | None = None,
    error_responses: dict | None = None,
) -> dict:
    request_template = request_template or json.dumps({"statusCode": int(code)}, separators=(",", ":"))
    integration_response: dict = {
        "statusCode": code,
        "responseParameters": dict(CORS_INTEGRATION_PARAMS),
    }
    if code != "204" and response_template is not None:
        integration_response["responseTemplates"] = {"application/json": response_template}
    elif code != "204" and example is not None:
        integration_response["responseTemplates"] = {"application/json": to_mock_json(example)}
    responses = {"default": integration_response}
    if error_responses:
        responses.update(error_responses)
    return {
        "type": "mock",
        "passthroughBehavior": "when_no_templates",
        "requestTemplates": {
            "application/json": request_template,
            # 本文なし（GET / DELETE など Content-Type なし）のリクエストにも同じステータスを返す
            "application/x-www-form-urlencoded": request_template,
        },
        "responses": responses,
    }


def options_method(path_item: dict) -> dict:
    methods = [m.upper() for m in path_item if m in METHODS and m != "options"]
    allow = ",".join(methods + ["OPTIONS"])
    options: dict = {
        "tags": ["CORS"],
        "summary": "CORS プリフライト",
        "security": [],
        "responses": {
            "204": {
                "description": "CORS プリフライト応答",
                "headers": copy.deepcopy(CORS_RESPONSE_HEADERS),
            }
        },
        "x-amazon-apigateway-integration": {
            "type": "mock",
            "passthroughBehavior": "when_no_templates",
            "requestTemplates": {
                "application/json": '{"statusCode":204}',
                "application/x-www-form-urlencoded": '{"statusCode":204}',
            },
            "responses": {
                "default": {
                    "statusCode": "204",
                    "responseParameters": {
                        **CORS_INTEGRATION_PARAMS,
                        "method.response.header.Access-Control-Allow-Methods": f"'{allow}'",
                    },
                }
            },
        },
    }
    # パスパラメータがある場合、OPTIONS にも宣言が必要（OpenAPI の必須要件）
    params = []
    for method, op in path_item.items():
        if method in METHODS and isinstance(op, dict):
            for prm in op.get("parameters", []) or []:
                if prm not in params:
                    params.append(copy.deepcopy(prm))
    path_params = [prm for prm in params if "$ref" in prm or prm.get("in") == "path"]
    if path_params:
        options["parameters"] = path_params
    return options


# API Gateway は apiKey 方式を使用量プランの API キー要求として扱う。
# モックには使用量プランがないので、削除用ヘッダーの方式は AWS 向け生成物から外す。
AWS_MOCK_EXCLUDED_SECURITY = ("deletionReceipt", "deletionRequestKey")


def drop_aws_api_key_schemes(mock: dict) -> None:
    schemes = (mock.get("components") or {}).get("securitySchemes") or {}
    for name in AWS_MOCK_EXCLUDED_SECURITY:
        schemes.pop(name, None)
    for path_item in (mock.get("paths") or {}).values():
        if not isinstance(path_item, dict):
            continue
        for operation in path_item.values():
            if not isinstance(operation, dict) or "security" not in operation:
                continue
            operation["security"] = [
                requirement
                for requirement in operation["security"]
                if not any(name in requirement for name in AWS_MOCK_EXCLUDED_SECURITY)
            ]


def build(spec: dict) -> dict:
    mock = copy.deepcopy(spec)
    mock.setdefault("info", {})["x-pairfit-generated-from"] = "openapi/openapi.yaml"
    drop_aws_api_key_schemes(mock)

    # 共通レスポンス（$ref）にも CORS ヘッダを宣言する
    for resp in (mock.get("components", {}).get("responses", {}) or {}).values():
        headers = resp.setdefault("headers", {})
        for name, value in CORS_RESPONSE_HEADERS.items():
            headers.setdefault(name, copy.deepcopy(value))

    for path, path_item in mock["paths"].items():
        for method in list(path_item):
            if method not in METHODS or method == "options":
                continue
            operation = path_item[method]
            code, example = success_response(operation)
            add_cors_headers_to_responses(operation)
            template = home_summary_response_template(operation) if path == "/v1/home/summary" and method == "get" else None
            if operation_uses_home_period(operation):
                request_template = HOME_PERIOD_REQUEST_TEMPLATE
            elif operation_uses_period(operation):
                request_template = PERIOD_REQUEST_TEMPLATE
            else:
                request_template = None
            period_error = invalid_period_response(operation) if operation_uses_period(operation) else None
            operation["x-amazon-apigateway-integration"] = mock_integration(
                code,
                example,
                template,
                request_template,
                {"400": period_error} if period_error else None,
            )
            if operation.get("operationId") == "getAccountDeletion":
                success = operation["responses"][code]
                headers = success.setdefault("headers", {})
                headers.setdefault("Cache-Control", {"schema": {"type": "string"}})
                operation["x-amazon-apigateway-integration"]["responses"]["default"]["responseParameters"][
                    "method.response.header.Cache-Control"
                ] = "'no-store'"
        path_item["options"] = options_method(path_item)
    return mock


def main() -> int:
    spec = yaml.safe_load(SOURCE.read_text(encoding="utf-8"))
    mock = build(spec)
    header = (
        "# このファイルは scripts/build_apigw_mock.py が openapi/openapi.yaml から自動生成する。\n"
        "# 直接編集せず、openapi/openapi.yaml を直してから再生成すること。\n"
    )
    body = yaml.dump(
        mock,
        Dumper=NoAliasDumper,
        allow_unicode=True,
        sort_keys=False,
        width=4096,
        default_flow_style=False,
    )
    TARGET.write_text(header + body, encoding="utf-8")
    DOCS_COPY.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(SOURCE, DOCS_COPY)
    print(f"generated: {TARGET.relative_to(ROOT)}")
    print(f"copied:    {DOCS_COPY.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
