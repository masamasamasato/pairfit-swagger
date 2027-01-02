#!/usr/bin/env python3
"""openapi/openapi.yaml の example を返すローカルモックサーバー。"""
import argparse
import ipaddress
import json
import re
import socket
import subprocess
import sys
import threading
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import yaml

from build_apigw_mock import METHODS, SOURCE, success_response
from mock_constants import (
    COMMAND_TIMEOUT_SECONDS,
    DAYS_PER_WEEK,
    HTTP_BAD_REQUEST,
    HTTP_CONFLICT,
    HTTP_NOT_FOUND,
    HTTP_NO_CONTENT,
    HTTP_UNAUTHORIZED,
    JAPAN_TIMEZONE,
    LOOPBACK_NAME,
    MACOS_LAN_INTERFACES,
    MAX_PORT,
    MIN_PORT,
    MOCK_ALL_HOSTS,
    MOCK_HOST,
    MOCK_PORT,
    ROUTE_PROBE_ADDRESS,
    WALKING_DATE_PATTERN,
    WALKING_DISTANCE_MAX_PAST_DAYS,
    WALKING_SOURCE_HEALTHKIT,
    WEEKLY_RESULT_CUTOFF_HOUR,
    WEEKLY_RESULT_CUTOFF_MINUTE,
)

spec = yaml.safe_load(SOURCE.read_text(encoding="utf-8"))
MAP_CORS_BY_HEADER = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Headers": "Content-Type,Authorization,Prefer,Apple-Authorization-Code,Deletion-Receipt,Deletion-Request-Key",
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
UNAUTHORIZED = spec["components"]["responses"]["Unauthorized"]["content"]["application/json"]["examples"]["unauthorized"]["value"]
ACCOUNT_DELETED = spec["components"]["responses"]["Unauthorized"]["content"]["application/json"]["examples"]["accountDeleted"]["value"]
DELETED_ACCOUNT_TOKEN = "deleted-account"


def authorization_is_deleted_account(header: str) -> bool:
    parts = header.strip().split(None, 1)
    return len(parts) == 2 and parts[0].lower() == "bearer" and parts[1] == DELETED_ACCOUNT_TOKEN


VALID_PERIODS = {"week", "month", "start"}
VALID_HOME_PERIODS = {"week", "month", "start", "last_week"}
DELETION_SECRET_PATTERN = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
INVALID_REQUEST = {"code": "INVALID_REQUEST", "message": "入力内容を確認してください。"}
KNOWN_DELETION_RECEIPT = (
    spec["paths"]["/v1/account"]["delete"]["responses"]["202"]["content"]["application/json"]["example"]["deletion_receipt"]
)
KNOWN_DELETION_REQUEST_KEY = "req_7f3c9a1e5b8d2f4a6c0e9b1d3f5a7c9e"
ACCEPTED_DELETION_REQUEST_KEYS = {KNOWN_DELETION_REQUEST_KEY}
ACCEPTED_DELETION_REQUEST_KEYS_LOCK = threading.Lock()


def deletion_secret_is_valid(value: str) -> bool:
    return bool(DELETION_SECRET_PATTERN.fullmatch(value))


def request_is_authorized(operation: dict, headers) -> bool:
    list_security = operation.get("security", spec.get("security", []))
    if not list_security:
        return True
    operation_id = operation.get("operationId")
    if operation_id == "getAccountDeletion" and "Deletion-Receipt" in headers:
        receipt = (headers.get("Deletion-Receipt") or "").strip()
        return deletion_secret_is_valid(receipt) and receipt == KNOWN_DELETION_RECEIPT
    if "Authorization" in headers:
        return True
    if operation_id == "deleteAccount":
        request_key = (headers.get("Deletion-Request-Key") or "").strip()
        with ACCEPTED_DELETION_REQUEST_KEYS_LOCK:
            return deletion_secret_is_valid(request_key) and request_key in ACCEPTED_DELETION_REQUEST_KEYS
    return False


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


def invalid_period_error(operation: dict, request_target: str):
    """period が許可された値以外なら、仕様どおり 400 の example を返す。"""
    if not operation_uses_period(operation):
        return None
    periods = parse_qs(urlsplit(request_target).query).get("period")
    allowed = VALID_HOME_PERIODS if operation_uses_home_period(operation) else VALID_PERIODS
    if not periods or periods[0] in allowed:
        return None
    response = (operation.get("responses") or {}).get("400")
    return response_example(response) if response else {
        "code": "INVALID_PERIOD",
        "message": "period は week、month、start のいずれかを指定してください。",
    }


def japan_today() -> date:
    return datetime.now(ZoneInfo(JAPAN_TIMEZONE)).date()


def japan_now() -> datetime:
    return datetime.now(ZoneInfo(JAPAN_TIMEZONE))


def weekly_result_closed(recorded: date, now: datetime) -> bool:
    """その日付の週の最終確定時刻（月曜 12:00）を過ぎていれば True。ペア双方の月曜の距離による早期確定は、モックでは状態を持たない。"""
    week_start = recorded - timedelta(days=recorded.weekday())
    next_monday = week_start + timedelta(days=DAYS_PER_WEEK)
    cutoff = datetime(
        next_monday.year,
        next_monday.month,
        next_monday.day,
        WEEKLY_RESULT_CUTOFF_HOUR,
        WEEKLY_RESULT_CUTOFF_MINUTE,
        tzinfo=ZoneInfo(JAPAN_TIMEZONE),
    )
    return now >= cutoff


def closed_walking_week_error(operation: dict, request_path: str):
    """最終確定のあとで前週の歩行距離なら、仕様どおり 409 の example を返す。"""
    if operation.get("operationId") != "saveWalkingDistance":
        return None
    matched = re.fullmatch(r"/v1/walking-distances/([^/]+)", request_path)
    if matched is None or re.fullmatch(WALKING_DATE_PATTERN, matched.group(1)) is None:
        return None
    try:
        recorded = date.fromisoformat(matched.group(1))
    except ValueError:
        return None
    if not weekly_result_closed(recorded, japan_now()):
        return None
    response = (operation.get("responses") or {}).get("409")
    content = ((resolve_response(response) if response else {}).get("content") or {}).get("application/json") or {}
    named = (content.get("examples") or {}).get("weeklyResultClosed") or {}
    if isinstance(named.get("value"), dict):
        return named["value"]
    return {
        "code": "WEEKLY_RESULT_CLOSED",
        "message": "先週の距離は確定のあとでは登録も上書きもできません。",
    }


def closed_walk_error(operation: dict, raw_body: bytes):
    """最終確定のあとで前週の散歩なら、仕様どおり 409 の example を返す。オフラインからの後送りも含む。"""
    if operation.get("operationId") != "createWalk" or not raw_body:
        return None
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    started_at = payload.get("started_at") if isinstance(payload, dict) else None
    if not isinstance(started_at, str):
        return None
    try:
        started = datetime.fromisoformat(started_at)
    except ValueError:
        return None
    if started.tzinfo is None:
        return None
    recorded = started.astimezone(ZoneInfo(JAPAN_TIMEZONE)).date()
    if not weekly_result_closed(recorded, japan_now()):
        return None
    response = (operation.get("responses") or {}).get("409")
    content = ((resolve_response(response) if response else {}).get("content") or {}).get("application/json") or {}
    named = (content.get("examples") or {}).get("weeklyResultClosed") or {}
    if isinstance(named.get("value"), dict):
        return named["value"]
    return {
        "code": "WEEKLY_RESULT_CLOSED",
        "message": "先週の距離は確定のあとでは登録も上書きもできません。",
    }


def invalid_walking_source_error(operation: dict, raw_body: bytes):
    """歩行距離の source が healthkit 以外なら、仕様どおり 400 の example を返す。"""
    if operation.get("operationId") != "saveWalkingDistance" or not raw_body:
        return None
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or "source" not in payload:
        return None
    if payload.get("source") == WALKING_SOURCE_HEALTHKIT:
        return None
    response = (operation.get("responses") or {}).get("400")
    content = ((response or {}).get("content") or {}).get("application/json") or {}
    named = (content.get("examples") or {}).get("invalidRequest") or {}
    if isinstance(named.get("value"), dict):
        return named["value"]
    return {
        "code": "INVALID_REQUEST",
        "message": "入力内容を確認してください。",
    }


def invalid_walking_date_error(operation: dict, request_path: str):
    """歩行距離の記録日が日本時間の範囲外なら、仕様どおり 400 の example を返す。"""
    if operation.get("operationId") != "saveWalkingDistance":
        return None
    matched = re.fullmatch(r"/v1/walking-distances/([^/]+)", request_path)
    if matched is None:
        return None
    recorded_text = matched.group(1)
    recorded = None
    if re.fullmatch(WALKING_DATE_PATTERN, recorded_text) is not None:
        try:
            recorded = date.fromisoformat(recorded_text)
        except ValueError:
            recorded = None
    today = japan_today()
    oldest = today - timedelta(days=WALKING_DISTANCE_MAX_PAST_DAYS)
    if recorded is not None and oldest <= recorded <= today:
        return None
    response = (operation.get("responses") or {}).get("400")
    content = ((response or {}).get("content") or {}).get("application/json") or {}
    named = (content.get("examples") or {}).get("invalidDate") or {}
    if isinstance(named.get("value"), dict):
        return named["value"]
    return {
        "code": "INVALID_REQUEST",
        "message": "記録日は日本時間の今日から過去7日までの暦日にしてください。",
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
        if getattr(self, "cache_control", None):
            self.send_header("Cache-Control", self.cache_control)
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

        self.cache_control = "no-store" if operation.get("operationId") == "getAccountDeletion" else None
        if operation.get("operationId") == "deleteAccount":
            request_key = (self.headers.get("Deletion-Request-Key") or "").strip()
            if not deletion_secret_is_valid(request_key):
                return self.send_json(HTTP_BAD_REQUEST, INVALID_REQUEST)

        receipt_only_status = (
            operation.get("operationId") == "getAccountDeletion" and "Deletion-Receipt" in self.headers
        )
        if (
            not receipt_only_status
            and authorization_is_deleted_account(self.headers.get("Authorization") or "")
        ):
            return self.send_json(HTTP_UNAUTHORIZED, ACCOUNT_DELETED)

        if not request_is_authorized(operation, self.headers):
            return self.send_json(HTTP_UNAUTHORIZED, UNAUTHORIZED)

        length = int(self.headers.get("Content-Length") or 0)
        raw_body = self.rfile.read(length) if length > 0 else b""
        prefer = self.headers.get("Prefer", "")
        match = re.search(r"(?:^|,)\s*code\s*=\s*(\d+)", prefer)
        if not match:
            period_error = invalid_period_error(operation, self.path)
            if period_error is not None:
                return self.send_json(HTTP_BAD_REQUEST, period_error)
            walking_date_error = invalid_walking_date_error(operation, request_path)
            if walking_date_error is not None:
                return self.send_json(HTTP_BAD_REQUEST, walking_date_error)
            walking_source_error = invalid_walking_source_error(operation, raw_body)
            if walking_source_error is not None:
                return self.send_json(HTTP_BAD_REQUEST, walking_source_error)
            closed_week_error = closed_walking_week_error(operation, request_path)
            if closed_week_error is not None:
                return self.send_json(HTTP_CONFLICT, closed_week_error)
            closed_walk = closed_walk_error(operation, raw_body)
            if closed_walk is not None:
                return self.send_json(HTTP_CONFLICT, closed_walk)
            code, example = success_response(operation)
            self.remember_accepted_deletion_key(operation, int(code), example)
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
            example = response_example(response)
            self.remember_accepted_deletion_key(operation, int(code), example)
            return self.send_json(int(code), example)
        example_name = example_match.group(1)
        content = (resolve_response(response).get("content") or {}).get("application/json") or {}
        map_examples = content.get("examples") or {}
        period_examples = content.get("x-period-examples") or {}
        chosen = map_examples.get(example_name)
        if chosen is None:
            chosen = period_examples.get(example_name)
        if not isinstance(chosen, dict) or "value" not in chosen:
            return self.send_json(
                HTTP_BAD_REQUEST,
                {"code": "INVALID_REQUEST", "message": f"このAPIの {code} には {example_name} の例が定義されていません。"},
            )
        example = chosen["value"]
        self.remember_accepted_deletion_key(operation, int(code), example)
        return self.send_json(int(code), example)

    def remember_accepted_deletion_key(self, operation, status: int, body):
        if operation.get("operationId") != "deleteAccount" or "Authorization" not in self.headers:
            return
        keeps_job = status == 202 or (
            status == 500 and isinstance(body, dict) and body.get("code") == "APPLE_REVOKE_FAILED"
        )
        if not keeps_job:
            return
        request_key = (self.headers.get("Deletion-Request-Key") or "").strip()
        if not deletion_secret_is_valid(request_key):
            return
        with ACCEPTED_DELETION_REQUEST_KEYS_LOCK:
            ACCEPTED_DELETION_REQUEST_KEYS.add(request_key)

    do_GET = handle_api
    do_POST = handle_api
    do_PUT = handle_api
    do_PATCH = handle_api
    do_DELETE = handle_api


def parse_port(value: str) -> int:
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"ポートは {MIN_PORT}〜{MAX_PORT} の整数で指定してください。")
    if not MIN_PORT <= port <= MAX_PORT:
        raise argparse.ArgumentTypeError(f"ポートは {MIN_PORT}〜{MAX_PORT} の整数で指定してください。")
    return port


def run_command(list_command: list) -> str:
    return subprocess.run(
        list_command, check=True, capture_output=True, text=True, timeout=COMMAND_TIMEOUT_SECONDS,
    ).stdout


def list_lan_ips() -> list:
    list_ips = []
    if sys.platform == "darwin":
        # Mac では Wi-Fi・有線LANのアドレスを使う（VPN や仮想アダプターを除く）
        try:
            interface = ""
            for line in run_command(["/sbin/ifconfig"]).splitlines():
                if line and not line[0].isspace():
                    interface = line.split(":", 1)[0]
                    continue
                list_parts = line.split()
                if interface.startswith(MACOS_LAN_INTERFACES) and len(list_parts) > 1 and list_parts[0] == "inet":
                    list_ips.append(list_parts[1])
        except (OSError, subprocess.SubprocessError):
            pass

    if not list_ips:
        # UDP の接続先を設定するだけで、パケットは送信しない
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect(ROUTE_PROBE_ADDRESS)
                list_ips.append(probe.getsockname()[0])
        except OSError:
            pass

    return [
        ip for ip in dict.fromkeys(list_ips)
        if not ipaddress.ip_address(ip).is_loopback
        and not ipaddress.ip_address(ip).is_unspecified
        and not ipaddress.ip_address(ip).is_link_local
    ]


def get_local_hostname():
    try:
        if sys.platform == "darwin":
            hostname = run_command(["/usr/sbin/scutil", "--get", "LocalHostName"]).strip()
        else:
            hostname = socket.gethostname().split(".")[0]
    except (OSError, subprocess.SubprocessError):
        return None
    if not hostname or hostname.lower() == LOOPBACK_NAME:
        return None
    return hostname


def is_loopback(host: str) -> bool:
    if host == LOOPBACK_NAME:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def main():
    parser = argparse.ArgumentParser(description="ローカルモックサーバーを起動する。")
    parser.add_argument("--host", default=MOCK_HOST, help=f"待ち受けアドレス（既定値：{MOCK_HOST}）")
    parser.add_argument("--port", type=parse_port, default=MOCK_PORT, help=f"待ち受けポート（既定値：{MOCK_PORT}）")
    args = parser.parse_args()
    if not args.host.strip():
        parser.error("--host に待ち受けアドレスを指定してください。")

    server = ThreadingHTTPServer((args.host, args.port), MockHandler)
    url_host = "localhost" if args.host in (MOCK_HOST, MOCK_ALL_HOSTS) else args.host
    print(f"ローカルモック: http://{url_host}:{args.port}", flush=True)
    if not is_loopback(args.host):
        print("注意：このモックは他の端末にも公開されています。信頼できるネットワークでのみ使用してください。", flush=True)
    if args.host == MOCK_ALL_HOSTS:
        list_hosts = list_lan_ips()
        hostname = get_local_hostname()
        if hostname:
            list_hosts.append(f"{hostname}.local")
        for host in list_hosts:
            print(f"iPhoneからの接続先（候補）: http://{host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
