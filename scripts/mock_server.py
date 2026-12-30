#!/usr/bin/env python3
"""openapi/openapi.yaml の example を返すローカルモックサーバー。"""
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import yaml

from build_apigw_mock import METHODS, SOURCE, success_response
from mock_constants import (
    HTTP_BAD_REQUEST,
    HTTP_NOT_FOUND,
    HTTP_NO_CONTENT,
    HTTP_UNAUTHORIZED,
    MOCK_HOST,
    MOCK_PORT,
)

spec = yaml.safe_load(SOURCE.read_text(encoding="utf-8"))
MAP_CORS_BY_HEADER = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Headers": "Content-Type,Authorization,Prefer",
    "Access-Control-Allow-Methods": "GET,POST,PUT,PATCH,DELETE,OPTIONS",
}


def resolve_response(response: dict) -> dict:
    ref = response.get("$ref")
    if not ref:
        return response
    return spec["components"]["responses"][ref.rsplit("/", 1)[-1]]


def response_example(response: dict):
    content = (resolve_response(response).get("content") or {}).get("application/json") or {}
    if content.get("example") is not None:
        return content["example"]
    if content.get("examples"):
        return next(iter(content["examples"].values())).get("value")
    return None


list_routes = [
    (method.upper(), re.compile(re.sub(r"\{[^}]+\}", "[^/]+", path)), operation)
    for path, path_item in spec["paths"].items()
    for method, operation in path_item.items()
    if method in METHODS and method != "options"
]
UNAUTHORIZED = spec["components"]["responses"]["Unauthorized"]["content"]["application/json"]["example"]


VALID_PERIODS = {"week", "month", "start"}


def operation_uses_period(operation: dict) -> bool:
    for parameter in operation.get("parameters") or []:
        ref = parameter.get("$ref", "")
        if ref.endswith("/Period") or parameter.get("name") == "period":
            return True
    return False


def invalid_period_error(operation: dict, request_target: str):
    """period が week / month / start 以外なら、仕様どおり 400 の example を返す。"""
    if not operation_uses_period(operation):
        return None
    periods = parse_qs(urlsplit(request_target).query).get("period")
    if not periods or periods[0] in VALID_PERIODS:
        return None
    response = (operation.get("responses") or {}).get("400")
    return response_example(response) if response else {
        "code": "INVALID_PERIOD",
        "message": "period は week、month、start のいずれかを指定してください。",
    }


def period_example(operation: dict, request_target: str, default_example):
    """period クエリがあるホーム集計は、同じ期間の example を返す。体型ステージは期間で変えない。"""
    period = parse_qs(urlsplit(request_target).query).get("period", [None])[0]
    if not period or not isinstance(default_example, dict) or "period" not in default_example:
        return default_example
    if default_example.get("period") == period:
        return default_example
    responses = operation.get("responses") or {}
    success = next((responses[code] for code in ("200", "201") if code in responses), None)
    content = ((success or {}).get("content") or {}).get("application/json") or {}
    named = (content.get("x-period-examples") or {}).get(period)
    if isinstance(named, dict) and isinstance(named.get("value"), dict):
        named = named["value"]
    if isinstance(named, dict) and named.get("period") == period:
        return named
    return default_example


class MockHandler(BaseHTTPRequestHandler):
    def send_json(self, status: int, body=None):
        payload = b""
        if status != HTTP_NO_CONTENT and body is not None:
            payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        for name, header_value in MAP_CORS_BY_HEADER.items():
            self.send_header(name, header_value)
        if status != HTTP_NO_CONTENT:
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_OPTIONS(self):
        self.send_json(HTTP_NO_CONTENT)

    def handle_api(self):
        request_path = urlsplit(self.path).path
        operation = next(
            (
                route_operation
                for method, pattern, route_operation in list_routes
                if method == self.command and pattern.fullmatch(request_path)
            ),
            None,
        )
        if operation is None:
            return self.send_json(HTTP_NOT_FOUND, {"code": "NOT_FOUND", "message": "該当するAPIが見つかりません。"})

        list_security = operation.get("security", spec.get("security", []))
        if list_security and "Authorization" not in self.headers:
            return self.send_json(HTTP_UNAUTHORIZED, UNAUTHORIZED)

        prefer = self.headers.get("Prefer", "")
        match = re.search(r"(?:^|,)\s*code\s*=\s*(\d+)", prefer)
        if not match:
            period_error = invalid_period_error(operation, self.path)
            if period_error is not None:
                return self.send_json(HTTP_BAD_REQUEST, period_error)
            code, example = success_response(operation)
            return self.send_json(int(code), period_example(operation, self.path, example))

        code = match.group(1)
        response = operation["responses"].get(code)
        if response is None:
            return self.send_json(
                HTTP_BAD_REQUEST,
                {"code": "INVALID_REQUEST", "message": f"このAPIには {code} のレスポンスが定義されていません。"},
            )
        example_match = re.search(r"(?:^|,)\s*example\s*=\s*([^,\s]*)", prefer)
        if not example_match:
            return self.send_json(int(code), response_example(response))
        example_name = example_match.group(1)
        content = (resolve_response(response).get("content") or {}).get("application/json") or {}
        map_examples = content.get("examples") or {}
        if example_name not in map_examples:
            return self.send_json(
                HTTP_BAD_REQUEST,
                {"code": "INVALID_REQUEST", "message": f"このAPIの {code} には {example_name} の例が定義されていません。"},
            )
        return self.send_json(int(code), map_examples[example_name]["value"])

    do_GET = handle_api
    do_POST = handle_api
    do_PUT = handle_api
    do_PATCH = handle_api
    do_DELETE = handle_api


if __name__ == "__main__":
    server = ThreadingHTTPServer((MOCK_HOST, MOCK_PORT), MockHandler)
    print(f"ローカルモック: http://localhost:{MOCK_PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()
