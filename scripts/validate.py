#!/usr/bin/env python3
"""PairFit OpenAPI 仕様書と API Gateway モック定義を検証する。

検証内容:
1. openapi/openapi.yaml と openapi/apigw-mock.yaml が OpenAPI 3.0 として妥当
2. docs/openapi.yaml が正本と一致
3. openapi/apigw-mock.yaml が正本から再生成した結果と一致（生成漏れ・手編集がない）
4. 全オペレーションに成功 example があり、モックの responseTemplates が有効な JSON としてパースでき、example と一致。ホーム集計だけは period ごとの JSON を返す
5. 全オペレーションにモック統合と CORS ヘッダ、全パスに OPTIONS がある
6. ホーム・ペア連携のレスポンスに生体重（weight_kg）・BMI が含まれない
7. example がスキーマ（enum・型）に合っている
8. 全オペレーションに operationId と summary があり、operationId は重複しない camelCase
9. ホーム集計の体型ステージが GET /v1/me と GET /v1/pair に一致し、week/month/start で同じ
10. GET /v1/me の BMI と体型ステージが、身長・体重とバックエンドの境界に一致する
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import yaml
from jsonschema import Draft4Validator
from openapi_spec_validator import OpenAPIV30SpecValidator
from openapi_spec_validator.readers import read_from_filename

from build_apigw_mock import (
    HOME_PERIOD_REQUEST_TEMPLATE,
    PERIOD_REQUEST_TEMPLATE,
    home_period_examples,
    home_summary_response_template,
    operation_uses_period,
    to_mock_json,
)

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "openapi" / "openapi.yaml"
MOCK = ROOT / "openapi" / "apigw-mock.yaml"
DOCS_COPY = ROOT / "docs" / "openapi.yaml"
METHODS = ("get", "put", "post", "delete", "patch")
SUCCESS_CODES = ("200", "201", "202", "204")
PRIVACY_PATHS = ("/v1/home/summary", "/v1/pair", "/v1/pair/join")
FORBIDDEN_KEYS = {"weight_kg", "bmi", "current_weight_kg", "target_weight_kg", "latest_weight_kg"}

errors: list[str] = []
checks = 0


def ok(msg: str) -> None:
    global checks
    checks += 1
    print(f"  OK  {msg}")


def ng(msg: str) -> None:
    errors.append(msg)
    print(f"  NG  {msg}")


def validate_openapi(path: Path) -> None:
    try:
        spec, _ = read_from_filename(str(path))
        OpenAPIV30SpecValidator(spec).validate()
        ok(f"{path.relative_to(ROOT)} は OpenAPI 3.0 として妥当")
    except Exception as exc:  # noqa: BLE001
        ng(f"{path.relative_to(ROOT)} の OpenAPI 検証に失敗: {exc}")


def resolve(spec: dict, node):
    while isinstance(node, dict) and "$ref" in node:
        ref = node["$ref"]
        target = spec
        for part in ref.lstrip("#/").split("/"):
            target = target[part]
        node = target
    return node


def example_of(resp: dict):
    content = (resp.get("content") or {}).get("application/json") or {}
    if "example" in content:
        return True, content["example"]
    if content.get("examples"):
        first = next(iter(content["examples"].values()))
        return True, first.get("value")
    return False, None


def walk_keys(value):
    if isinstance(value, dict):
        for k, v in value.items():
            yield k
            yield from walk_keys(v)
    elif isinstance(value, list):
        for v in value:
            yield from walk_keys(v)


def schema_errors(spec: dict, schema: dict, example) -> list[str]:
    # OpenAPI の nullable を JSON Schema 風に扱うため、components を definitions として渡す
    root = dict(schema)
    root["components"] = spec.get("components", {})
    validator = Draft4Validator(root)
    out = []
    for err in validator.iter_errors(example):
        # nullable は Draft4 では検証できないので、None に対する type エラーは無視する
        if err.instance is None and "type" in err.validator:
            continue
        out.append(f"{'/'.join(map(str, err.path))}: {err.message}")
    return out


def validate_api_names(spec: dict) -> None:
    seen: dict[str, str] = {}
    before = len(errors)
    for path, item in spec.get("paths", {}).items():
        for method, operation in item.items():
            if method not in ("get", "put", "post", "delete", "patch", "head", "options", "trace"):
                continue
            label = f"{method.upper()} {path}"
            for field in ("operationId", "summary"):
                value = operation.get(field)
                if not isinstance(value, str) or not value.strip():
                    ng(f"{label}: {field} がない")
            op_id = operation.get("operationId")
            if not isinstance(op_id, str) or not op_id.strip():
                continue
            if not re.fullmatch(r"[a-z][a-z0-9]*(?:[A-Z][a-z0-9]*)*", op_id):
                ng(f"{label}: operationId {op_id!r} が camelCase でない（例：getHomeSummary）")
            if op_id in seen:
                ng(f"{label}: operationId {op_id} が {seen[op_id]} と重複している")
            else:
                seen[op_id] = label
    if len(errors) == before:
        ok("全オペレーションに summary と、重複しない camelCase の operationId がある")


def main() -> int:
    print("[1] OpenAPI 3.0 検証")
    validate_openapi(SOURCE)
    validate_openapi(MOCK)

    spec = yaml.safe_load(SOURCE.read_text(encoding="utf-8"))
    mock = yaml.safe_load(MOCK.read_text(encoding="utf-8"))

    print("[API名] operationId と summary")
    validate_api_names(spec)

    print("[2] 生成物の一致")
    if DOCS_COPY.exists() and DOCS_COPY.read_bytes() == SOURCE.read_bytes():
        ok("docs/openapi.yaml が正本と一致")
    else:
        ng("docs/openapi.yaml が正本と一致しない（scripts/build_apigw_mock.py を実行）")

    sys.path.insert(0, str(ROOT / "scripts"))
    import build_apigw_mock  # noqa: E402

    regenerated = build_apigw_mock.build(spec)
    if regenerated == mock:
        ok("openapi/apigw-mock.yaml が正本からの再生成結果と一致")
    else:
        ng("openapi/apigw-mock.yaml が正本からの再生成結果と一致しない（scripts/build_apigw_mock.py を実行）")

    print("[3] モック統合とモックレスポンス JSON")
    op_count = 0
    for path, item in spec["paths"].items():
        mock_item = mock["paths"].get(path, {})
        if "options" in mock_item and mock_item["options"].get("x-amazon-apigateway-integration", {}).get("type") == "mock":
            ok(f"OPTIONS {path}")
        else:
            ng(f"OPTIONS {path} がない")
        for method, operation in item.items():
            if method not in METHODS:
                continue
            op_count += 1
            label = f"{method.upper()} {path}"
            responses = operation.get("responses", {})
            code = next((c for c in SUCCESS_CODES if c in responses), None)
            if code is None:
                ng(f"{label}: 成功レスポンスがない")
                continue
            resp = resolve(spec, responses[code])
            has_example, example = example_of(resp)
            if code != "204" and not has_example:
                ng(f"{label}: {code} の example がない")
                continue

            integ = mock_item.get(method, {}).get("x-amazon-apigateway-integration")
            if not integ or integ.get("type") != "mock":
                ng(f"{label}: モック統合がない")
                continue
            request_template = integ["requestTemplates"]["application/json"]
            if operation_uses_period(operation):
                expected_period_template = (
                    HOME_PERIOD_REQUEST_TEMPLATE
                    if path == "/v1/home/summary"
                    else PERIOD_REQUEST_TEMPLATE
                )
                if request_template != expected_period_template:
                    ng(f"{label}: 不正な period を 400 にする requestTemplates がない")
                    continue
                period_error = (integ.get("responses") or {}).get("400") or {}
                if period_error.get("statusCode") != "400" or period_error.get("selectionPattern") != "400":
                    ng(f"{label}: 不正な period の統合レスポンスが 400 でない")
                    continue
            else:
                try:
                    req = json.loads(request_template)
                    if str(req.get("statusCode")) != code:
                        ng(f"{label}: requestTemplates の statusCode が {code} でない")
                        continue
                except Exception as exc:  # noqa: BLE001
                    ng(f"{label}: requestTemplates を JSON としてパースできない: {exc}")
                    continue

            default = integ["responses"]["default"]
            if default.get("statusCode") != code:
                ng(f"{label}: 統合レスポンスの statusCode が {code} でない")
                continue
            params = default.get("responseParameters", {})
            if "method.response.header.Access-Control-Allow-Origin" not in params:
                ng(f"{label}: CORS ヘッダがない")
                continue

            if code == "204":
                ok(f"{label} -> 204（本文なし）")
                continue

            template = (default.get("responseTemplates") or {}).get("application/json")
            if template is None:
                ng(f"{label}: responseTemplates がない")
                continue
            if path == "/v1/home/summary" and method == "get":
                expected_template = home_summary_response_template(operation)
                if template != expected_template:
                    ng(f"{label}: ホーム集計のモックが period ごとの example を返さない")
                    continue
                examples = home_period_examples(operation)
                branch_error = None
                for period_name in ("week", "month", "start", "last_week"):
                    period_example = examples.get(period_name)
                    try:
                        parsed_period = json.loads(to_mock_json(period_example))
                    except (TypeError, json.JSONDecodeError) as exc:
                        branch_error = f"{label}: {period_name} のモック JSON をパースできない: {exc}"
                        break
                    if parsed_period != period_example or parsed_period.get("period") != period_name:
                        branch_error = f"{label}: {period_name} のモック JSON が example と一致しない"
                        break
                if branch_error:
                    ng(branch_error)
                    continue
                ok(f"{label} -> {code} 期間ごとのモック JSON 正常")
            else:
                if "#" in template or "$" in template:
                    ng(f"{label}: responseTemplates に VTL が解釈する # または $ が残っている")
                    continue
                try:
                    parsed = json.loads(template)
                except json.JSONDecodeError as exc:
                    ng(f"{label}: モックレスポンスを JSON としてパースできない: {exc}")
                    continue
                if parsed != example:
                    ng(f"{label}: モックレスポンスが example と一致しない")
                    continue
                ok(f"{label} -> {code} モック JSON 正常")

            schema = ((resp.get("content") or {}).get("application/json") or {}).get("schema")
            if schema:
                errs = schema_errors(spec, schema, example)
                if errs:
                    ng(f"{label}: example がスキーマに合わない: {errs[:3]}")

    print("[4] エラー example")
    for path, item in spec["paths"].items():
        for method, operation in item.items():
            if method not in METHODS:
                continue
            if "401" not in operation.get("responses", {}):
                ng(f"{method.upper()} {path}: 401 の定義がない")
            for code, resp in operation.get("responses", {}).items():
                if code.startswith(("4", "5")):
                    resolved = resolve(spec, resp)
                    content = (resolved.get("content") or {}).get("application/json") or {}
                    list_examples = [ex.get("value") for ex in (content.get("examples") or {}).values()]
                    if "example" in content or not list_examples:
                        list_examples.append(content.get("example"))
                    for ex in list_examples:
                        if not isinstance(ex, dict) or "code" not in ex or "message" not in ex:
                            ng(f"{method.upper()} {path}: {code} のエラー example がない")
                            continue
                        list_errors = schema_errors(spec, content["schema"], ex)
                        if list_errors:
                            ng(f"{method.upper()} {path}: {code} のエラー example がスキーマに合わない: {list_errors[:3]}")
    ok("エラーレスポンスの example を確認")

    print("[5] 体型ステージ（今の体型。期間や API で食い違わない）")
    _, me_example = example_of(resolve(spec, spec["paths"]["/v1/me"]["get"]["responses"]["200"]))
    _, pair_example = example_of(resolve(spec, spec["paths"]["/v1/pair"]["get"]["responses"]["200"]))
    home_content = spec["paths"]["/v1/home/summary"]["get"]["responses"]["200"]["content"]["application/json"]
    home_examples = [home_content.get("example")]
    for item in (home_content.get("x-period-examples") or {}).values():
        home_examples.append(item.get("value") if isinstance(item, dict) and "value" in item else item)
    expected_me_stage = me_example.get("body_stage")
    expected_partner_stage = (pair_example.get("partner") or {}).get("body_stage")
    for home_example in home_examples:
        if not isinstance(home_example, dict):
            ng("GET /v1/home/summary: 成功 example がない")
            continue
        period = home_example.get("period")
        me_stage = (home_example.get("me") or {}).get("body_stage")
        partner_stage = (home_example.get("partner") or {}).get("body_stage")
        if me_stage != expected_me_stage:
            ng(f"GET /v1/home/summary period={period}: me.body_stage {me_stage} が GET /v1/me の {expected_me_stage} と違う")
        elif partner_stage != expected_partner_stage:
            ng(f"GET /v1/home/summary period={period}: partner.body_stage {partner_stage} が GET /v1/pair の {expected_partner_stage} と違う")
        else:
            ok(f"GET /v1/home/summary period={period}: 体型ステージがプロフィールと一致")
        schema = home_content.get("schema")
        if schema:
            list_errors = schema_errors(spec, schema, home_example)
            if list_errors:
                ng(f"GET /v1/home/summary period={period}: example がスキーマに合わない: {list_errors[:3]}")
    periods = {example.get("period") for example in home_examples if isinstance(example, dict)}
    if periods != {"week", "month", "start", "last_week"}:
        ng(f"GET /v1/home/summary: 期間 example が week/month/start/last_week ではない {sorted(periods)}")
    else:
        ok("GET /v1/home/summary: week/month/start/last_week の example がある")
    home_description = spec["paths"]["/v1/home/summary"]["get"].get("description") or ""
    home_period_description = spec["components"]["parameters"]["HomePeriod"].get("description") or ""
    if "WEEKLY_RESULT_CUTOFF" not in home_description:
        ng("GET /v1/home/summary: 最終確定の時刻が定数 WEEKLY_RESULT_CUTOFF で書かれていない")
    elif "月曜 12:00" not in home_description:
        ng("GET /v1/home/summary: 最終確定が月曜 12:00 だと書かれていない")
    elif "締めの時刻は未確定" in home_description or "締めの時刻は未確定" in home_period_description:
        ng("GET /v1/home/summary: 締め時刻が未確定のまま残っている")
    elif "ホーム集計の last_week に書いたものだけを使う" not in home_period_description:
        ng("GET /v1/home/summary: HomePeriod が確定の条件を last_week に参照していない")
    elif "ペアのふたりとも" not in home_description or "月曜の日付の距離" not in home_description:
        ng("GET /v1/home/summary: ふたりの月曜の距離で確定する記述がない")
    elif "バッチは使わない" not in home_description:
        ng("GET /v1/home/summary: バッチを使わない記述がない")
    elif "最初にホーム集計を取得したとき" not in home_description:
        ng("GET /v1/home/summary: 12:00 のあと最初の集計取得で確定して保存する記述がない")
    elif "確定のあと届いた前週分の歩数・距離は入れない" not in home_description:
        ng("GET /v1/home/summary: 確定のあと届いた前週分を入れない記述がない")
    elif "週の途中でペアになった場合" not in home_description or "週の途中で解除した場合" not in home_description or "相手がアカウント削除した場合" not in home_description:
        ng("GET /v1/home/summary: 週の途中のペア成立・解除・相手の削除で勝敗なしとする記述がない")
    elif "その週の勝敗なし" not in home_description:
        ng("GET /v1/home/summary: 勝敗なしの記述がない")
    elif "weekly_result" not in home_description or "`none`" not in home_description:
        ng("GET /v1/home/summary: 勝敗なしを weekly_result の none で返す記述がない")
    elif "同じ日の散歩距離と歩行距離の大きい方を日ごとに合計する" not in home_description:
        ng("GET /v1/home/summary: 先週の距離を日ごとの大きい方の合計とする記述がない")
    elif "Asia/Tokyo" not in home_description:
        ng("GET /v1/home/summary: last_week の判定タイムゾーンが書かれていない")
    elif "確定の前に last_week を要求したときは `weekly_result` を null" not in home_description:
        ng("GET /v1/home/summary: 確定前の未確定を weekly_result の null で返す記述がない")
    elif "iOS は `weekly_result` が null のあいだ、勝ち負けのポップアップを出さない" not in home_description:
        ng("GET /v1/home/summary: null のあいだ iOS がポップアップを出さない記述がない")
    elif "WEEKLY_RESULT_CLOSED" not in home_description or "再送しない" not in home_description:
        ng("GET /v1/home/summary: 確定後の拒否と iOS が再送しない記述がない")
    elif "どちらかが送らなかった場合" not in home_description:
        ng("GET /v1/home/summary: どちらかが送らなかった場合は 12:00 に確定すると書かれていない")
    elif "月曜に歩かず" in home_description:
        ng("GET /v1/home/summary: 12:00 の確定が、月曜に歩かなかった場合だけに狭まっている")
    elif "確定時に保存した先週の距離と勝敗だけを返す" not in home_description:
        ng("GET /v1/home/summary: last_week が確定時に保存した結果だけを返す記述がない")
    elif "記録をリセットしても" not in home_description or "散歩を削除しても" not in home_description:
        ng("GET /v1/home/summary: 確定後のリセットと散歩削除で結果が変わらない記述がない")
    elif "lead.distance.leader" not in home_description or "tie" not in home_description:
        ng("GET /v1/home/summary: none、null、tie のとき leader を null にする記述がない")
    else:
        last_week_example = (home_content.get("x-period-examples") or {}).get("last_week") or {}
        last_week_value = last_week_example.get("value") if isinstance(last_week_example, dict) else None
        no_result_example = (home_content.get("x-period-examples") or {}).get("last_week_no_result") or {}
        no_result_value = no_result_example.get("value") if isinstance(no_result_example, dict) else None
        pending_example = (home_content.get("x-period-examples") or {}).get("last_week_pending") or {}
        pending_value = pending_example.get("value") if isinstance(pending_example, dict) else None
        weekly_result_schema = spec["components"]["schemas"].get("WeeklyResult") or {}
        home_required = spec["components"]["schemas"].get("HomeSummary", {}).get("required") or []
        if not isinstance(last_week_value, dict) or last_week_value.get("weekly_result") not in {"me", "partner", "tie"}:
            ng("GET /v1/home/summary: last_week の example に勝敗がない")
        elif not isinstance(no_result_value, dict) or no_result_value.get("weekly_result") != "none":
            ng("GET /v1/home/summary: 勝敗なしの example が weekly_result none ではない")
        elif ((no_result_value.get("lead") or {}).get("distance") or {}).get("leader") is not None:
            ng("GET /v1/home/summary: 勝敗なしの example の lead.distance.leader が null ではない")
        elif not isinstance(pending_value, dict) or pending_value.get("weekly_result") is not None or pending_value.get("period") != "last_week":
            ng("GET /v1/home/summary: 確定前の example が weekly_result null ではない")
        elif ((pending_value.get("lead") or {}).get("distance") or {}).get("leader") is not None:
            ng("GET /v1/home/summary: 確定前の example の lead.distance.leader が null ではない")
        elif "none" not in (weekly_result_schema.get("enum") or []):
            ng("GET /v1/home/summary: WeeklyResult に none がない")
        elif "weekly_result" not in home_required:
            ng("GET /v1/home/summary: weekly_result が HomeSummary の必須項目ではない")
        else:
            ok("GET /v1/home/summary: 先週の確定条件が、月曜 12:00 と勝敗なしの場合を含めて書かれている")

    print("[5b] アカウント削除の receipt と Apple 取り消し失敗")
    delete_description = spec["paths"]["/v1/account"]["delete"]["description"]
    get_description = spec["paths"]["/v1/account/deletion"]["get"]["description"]
    receipt_only_once = delete_description.count("`deletion_receipt` を返すのは 202 のときだけ")
    if receipt_only_once != 1:
        ng("DELETE /v1/account: receipt を返すのは 202 だけ、という記述が1箇所ではない")
    elif "同じキーの再送は、新しいジョブを作らず、最初に受け付けたジョブと `deletion_receipt` を返す" in delete_description:
        ng("DELETE /v1/account: 取り消し失敗前でも receipt を返す記述が残っている")
    elif "再送で取り消しが再び失敗したら、また 500 `APPLE_REVOKE_FAILED` を返し、receipt は返さない" not in delete_description:
        ng("DELETE /v1/account: 取り消し再失敗で 500 を返し receipt を返さない記述がない")
    elif "形式不正と存在しない receipt は、同じ 401 と同じ本文にし、区別できないようにする" not in get_description:
        ng("GET /v1/account/deletion: 形式不正と存在しない receipt を同じ 401 にする記述がない")
    elif "開始前の `failed` なら、紐づけたキーで取り消しから再開する" not in delete_description:
        ng("DELETE /v1/account: 開始前の failed ジョブへ新しいキーを紐づけて再開する記述がない")
    elif "パートナーは削除のあとでも `GET /v1/spots` の `media[].url` で、残した写真・動画を閲覧できる" not in delete_description:
        ng("DELETE /v1/account: 残したパートナー写真の閲覧方法がない")
    elif "位置の違うパートナーのスポットへは移さない" not in delete_description:
        ng("DELETE /v1/account: 写真を同じ位置のスポットへだけ移す記述がない")
    elif "削除対象のスポットをすべて除いたあと" not in delete_description:
        ng("DELETE /v1/account: 複数の削除対象スポットを除いて写真を引き継ぐ記述がない")
    elif "この判定と削除は、残す側の参照変更と原子的に同期する" not in delete_description:
        ng("DELETE /v1/account: 残す側の参照変更と削除を原子的に同期する記述がない")
    elif "パートナーの削除が始まっているとき、またはすでに終わっているときは、パートナー名義のスポットを作らない" not in delete_description:
        ng("DELETE /v1/account: パートナーも削除中なら引き継ぎスポットを作らない記述がない")
    elif "削除の完了後に引き継ぎスポットを残さない" not in delete_description:
        ng("DELETE /v1/account: 双方の削除後に引き継ぎスポットを残さない記述がない")
    elif "`deletion_started` は false にする" not in delete_description:
        ng("DELETE /v1/account: 開始前の failed で deletion_started を false にする記述がない")
    elif "この `failed` は削除開始前なので、招待コードの無効化、本人データの書き込み拒否、発行済み PUT の拒否、データの消去は行わない" not in delete_description:
        ng("DELETE /v1/account: 開始前の failed では書き込み拒否を始めない記述がない")
    elif "`deletion_started` は true のままにする" not in delete_description:
        ng("DELETE /v1/account: 開始後の failed で deletion_started を true のままにする記述がない")
    elif "この `failed` は削除開始後の中断なので、招待コードの無効化、本人データの書き込み拒否、発行済み PUT の拒否は維持する" not in delete_description:
        ng("DELETE /v1/account: 開始後の failed では書き込み拒否を維持する記述がない")
    elif "`deletion_started` が false の `failed` は削除開始前で、書き込み拒否を始めない" not in get_description:
        ng("GET /v1/account/deletion: 開始前の failed を deletion_started で見分ける記述がない")
    elif "`deletion_started` が true の `failed` は 202 のあと中断したもので、書き込み拒否と招待コードの無効化を維持し" not in get_description:
        ng("GET /v1/account/deletion: 開始後の failed を deletion_started で見分ける記述がない")
    elif "`completed` のあと、`Deletion-Receipt` での照会は 7 日まで受け付ける" not in get_description:
        ng("GET /v1/account/deletion: completed 後の receipt 照会を 7 日まで受け付ける記述がない")
    elif "7 日を過ぎた receipt は 401 `ACCOUNT_DELETED` を返す" not in get_description:
        ng("GET /v1/account/deletion: 7 日を過ぎた receipt に ACCOUNT_DELETED を返す記述がない")
    elif "一度受け付けた receipt の照合情報は破棄しない" not in get_description:
        ng("GET /v1/account/deletion: receipt の照合情報を破棄しない記述がない")
    elif "保持上限は設けない" not in get_description:
        ng("GET /v1/account/deletion: receipt の照合情報に保持上限を設けない記述がない")
    elif "破棄して未登録の receipt と同じ 401 `UNAUTHORIZED` にしない" not in get_description:
        ng("GET /v1/account/deletion: 期限切れ receipt を UNAUTHORIZED にしない記述がない")
    elif "7 日を過ぎた receipt による 401 `ACCOUNT_DELETED`" not in get_description:
        ng("GET /v1/account/deletion: 期限切れ receipt の ACCOUNT_DELETED を削除完了として扱う記述がない")
    elif "JWT による 401 `ACCOUNT_DELETED` は、削除ジョブが `completed` になったあとだけ返す" not in get_description:
        ng("GET /v1/account/deletion: JWT の ACCOUNT_DELETED を completed のあとだけ返す記述がない")
    elif "クライアントは JWT の `ACCOUNT_DELETED` を受けたら端末データを消す" not in get_description:
        ng("GET /v1/account/deletion: JWT の ACCOUNT_DELETED を受けたら端末データを消す記述がない")
    elif "`Deletion-Receipt` を持つ端末も、JWT で `ACCOUNT_DELETED` を受けたら端末データを消す" not in get_description:
        ng("GET /v1/account/deletion: receipt を持つ端末も JWT の ACCOUNT_DELETED で端末データを消す記述がない")
    elif "JWT が使えないときは、receipt 照会で `completed`" not in get_description:
        ng("GET /v1/account/deletion: JWT が使えないとき receipt 照会で completed まで続ける記述がない")
    elif "署名を検証できた JWT で、期限切れも含む" not in spec["info"]["description"]:
        ng("認証: 期限切れでも署名を検証できた削除済み JWT に ACCOUNT_DELETED を返す記述がない")
    elif "削除済みの利用者は Cognito の `sub` で見分け、その `sub` は `completed` から 7 日まで保持する" not in spec["info"]["description"]:
        ng("認証: 削除済みの利用者を Cognito の sub で見分け、completed から 7 日保持する記述がない")
    elif "Apple ID では見分けない" not in spec["info"]["description"]:
        ng("認証: 削除済みの判定に Apple ID を使わない記述がない")
    elif "通常の JWT 検証に成功した未削除の利用者は認証を通す" not in spec["info"]["description"]:
        ng("認証: 未削除利用者の有効な JWT を通す記述がない")
    elif "削除済みの利用者 ID を保持していないときは 401 `UNAUTHORIZED`" in spec["info"]["description"]:
        ng("認証: 未削除利用者まで拒否する記述が残っている")
    elif "通常の JWT 検証に成功した未削除の利用者は認証を通す" not in spec["components"]["responses"]["Unauthorized"]["description"]:
        ng("認証: Unauthorized に未削除利用者を通す記述がない")
    elif set((spec["components"]["responses"]["Unauthorized"]["content"]["application/json"].get("examples") or {})) != {"unauthorized", "accountDeleted"}:
        ng("認証: Unauthorized に unauthorized と accountDeleted の名前付き例がない")
    elif "AccountDeleted" in spec["components"]["responses"]:
        ng("認証: 操作から参照しない AccountDeleted が残っている")
    elif "削除済みの利用者 ID を保持していない" in spec["components"]["responses"]["Unauthorized"]["description"]:
        ng("認証: Unauthorized に未削除利用者まで拒否する記述が残っている")
    elif "通常の JWT 検証に成功した未削除の利用者は、この応答にしない" not in spec["paths"]["/v1/account/deletion"]["get"]["responses"]["401"]["description"]:
        ng("GET /v1/account/deletion: 401 に未削除利用者を拒否しない記述がない")
    elif "削除済みの利用者 ID を保持していない" in spec["paths"]["/v1/account/deletion"]["get"]["responses"]["401"]["description"]:
        ng("GET /v1/account/deletion: 401 に未削除利用者まで拒否する記述が残っている")
    elif "subject 照合に成功したトークンだけを" not in delete_description or "このとき交換したトークンは破棄し" not in delete_description:
        ng("DELETE /v1/account: subject 不一致のトークンを破棄する記述がない")
    elif "削除対象のキーは永続的に記録し" not in delete_description or "ObjectCreated" not in delete_description or "CloudFront キャッシュも無効化し直す" not in delete_description:
        ng("DELETE /v1/account: 後着写真を状態に関係なく再消去し、CloudFront も無効化し直す記述がない")
    elif "記録したキーが S3 に残っていないかを確認する" not in delete_description or "到着済みの `ObjectCreated` だけを待って `completed` にしない" not in delete_description:
        ng("DELETE /v1/account: completed の前に S3 の残存を確認する記述がない")
    elif "存在確認のあとにオブジェクトが残っていれば、消し直しと再無効化が終わるまで `completed` にしない" not in delete_description:
        ng("DELETE /v1/account: 存在確認後に残った写真を消してから completed にする記述がない")
    elif "最後に発行した署名付き URL の期限から 900 秒経つまで、最終の S3 存在確認を始めない" not in delete_description:
        ng("DELETE /v1/account: 期限前に受け付けた PUT の完了を待ってから存在確認する記述がない")
    elif "存在確認のあとでも、最後に発行した URL の期限から 900 秒後か、削除開始から 1800 秒後の遅いほうまでは `completed` にしない" not in delete_description:
        ng("DELETE /v1/account: 進行中の PUT 待ちの終わりを書いて completed にしない記述がない")
    elif "発行済みの署名付き PUT URL からの PUT も、このバケットポリシーで拒否する" not in delete_description:
        ng("DELETE /v1/account: 発行済み URL からの PUT をバケットポリシーで拒否する記述がない")
    elif "キーを1件ずつ列挙しない" not in delete_description or "バケットポリシーの更新は直列化し" not in delete_description or "拒否設定は、最後に発行した URL の期限から 900 秒後か" not in delete_description:
        ng("DELETE /v1/account: バケットポリシーの上限、更新の直列化、拒否設定の回収条件がない")
    elif "再試行しても失敗したイベントは DLQ へ送る" not in delete_description or "記録したキーは定期的に見直し" not in delete_description:
        ng("DELETE /v1/account: ObjectCreated の再試行、DLQ、記録キーの定期見直しがない")
    elif "無効化が未完了であることを永続化する" not in delete_description or "S3 にオブジェクトがあるかに関係なく、無効化が終わるまで再試行する" not in delete_description:
        ng("DELETE /v1/account: 無効化の未完了を残し、S3 の有無に関係なく再試行する記述がない")
    elif "待ちのあいだに処理が止まったときも、ジョブの `status` を `failed` にし" not in delete_description or "同じキーでその待ちから再開する" not in delete_description:
        ng("DELETE /v1/account: 待ちのあいだに止まった処理を failed にして同じキーで再開する記述がない")
    elif "削除開始から 1800 秒の待ちのあとの S3 存在確認が失敗したときも、アップロード拒否設定の追加または解除が失敗したときも、ジョブの `status` を `failed` にし、`deletion_started` は true のままにする" not in delete_description:
        ng("DELETE /v1/account: S3 存在確認と拒否設定の失敗を failed にし deletion_started を true のままにする記述がない")
    elif "S3 存在確認が失敗したとき、またはアップロード拒否設定の追加や解除が失敗したときも、同じキーでその処理から再開する" not in delete_description:
        ng("DELETE /v1/account: S3 存在確認と拒否設定の失敗を同じキーで再開する記述がない")
    elif "拒否設定の追加に失敗したときは、バケットポリシーがまだ無くても、署名付き URL の発行とスポットへの登録の拒否は維持し、同じキーで追加に成功するまで後続の消去へ進まない" not in delete_description:
        ng("DELETE /v1/account: 拒否設定の追加失敗でも API 側の拒否を維持し、成功まで進まない記述がない")
    elif "削除開始から 1800 秒の待ちのあとの S3 存在確認が失敗したときも、アップロード拒否設定の追加または解除が失敗したときも、`deletion_started` が true の `failed` を返し、同じキーで再開する" not in get_description:
        ng("GET /v1/account/deletion: S3 存在確認と拒否設定の失敗を failed にして同じキーで再開する記述がない")
    elif "JWT の `ACCOUNT_DELETED` を受けたら、receipt 照会を終える" not in get_description:
        ng("GET /v1/account/deletion: JWT の ACCOUNT_DELETED を receipt 照会の終了条件にする記述がない")
    elif "Cognito の削除は `completed` の直前まで行わない" not in get_description or "receipt を持たない別端末は、JWT で照会を続ける" not in get_description:
        ng("GET /v1/account/deletion: 未完了のあいだの JWT 照会を定める記述がない")
    elif "削除済みアカウントの JWT には、削除ジョブが `completed` になったあとだけ 401 `ACCOUNT_DELETED` を返す" not in spec["info"]["description"]:
        ng("認証: JWT の ACCOUNT_DELETED を completed のあとだけ返す記述がない")
    elif spec["components"]["schemas"]["PresignedUpload"]["properties"]["expires_in_sec"].get("enum") != [900]:
        ng("POST /v1/media/presigned-upload: expires_in_sec が 900 に固定されていない")
    elif "`completed` は、署名付き URL の期限前に受け付けた PUT が完了し得る待ちを過ぎ、記録したキーが S3 に残っていないことを確認したあとに返す" not in get_description:
        ng("GET /v1/account/deletion: completed を PUT の待ちと S3 の残存確認後に返す記述がない")
    elif "保存した週ごとの結果" not in delete_description:
        ng("DELETE /v1/account: 保存した週ごとの結果を削除する記述がない")
    elif "退会した人が含まれる週ごとの結果は、パートナー側に保存されたものも削除する" not in delete_description:
        ng("DELETE /v1/account: パートナー側に保存された週ごとの結果も削除する記述がない")
    else:
        ok("アカウント削除: receipt は 202 だけ、不正 receipt は 401、取り消し再失敗は 500")
    revoke_example = (
        spec["paths"]["/v1/account"]["delete"]["responses"]["500"]["content"]["application/json"]["examples"]["appleRevokeFailed"]["value"]
    )
    if "deletion_receipt" in revoke_example:
        ng("DELETE /v1/account: APPLE_REVOKE_FAILED の example に receipt がある")
    else:
        ok("DELETE /v1/account: APPLE_REVOKE_FAILED の example に receipt がない")

    walking_distance = spec["components"]["schemas"]["WalkingDistanceInput"]["properties"]["distance_km"]
    if walking_distance.get("multipleOf") != 0.1:
        ng("PUT /v1/walking-distances/{recorded_date}: distance_km が 0.1km 単位ではない")
    else:
        ok("PUT /v1/walking-distances/{recorded_date}: distance_km は 0.1km 単位")
    walking_operation = spec["paths"]["/v1/walking-distances/{recorded_date}"]["put"]
    walking_description = walking_operation.get("description") or ""
    walking_date = next(
        parameter for parameter in walking_operation["parameters"] if parameter.get("name") == "recorded_date"
    )
    walking_date_description = walking_date.get("description") or ""
    walking_examples = walking_operation["responses"]["400"]["content"]["application/json"].get("examples") or {}
    if "日本時間の暦日" not in walking_description or "日本時間の暦日" not in walking_date_description:
        ng("PUT /v1/walking-distances/{recorded_date}: recorded_date が日本時間の暦日だと書かれていない")
    elif "WALKING_DISTANCE_MAX_PAST_DAYS" not in walking_description or "WALKING_DISTANCE_MAX_PAST_DAYS" not in walking_date_description:
        ng("PUT /v1/walking-distances/{recorded_date}: 過去日数の上限が定数で書かれていない")
    elif "iPhone と Apple Watch の重複を除いた合計" not in walking_description:
        ng("PUT /v1/walking-distances/{recorded_date}: iPhone と Apple Watch の重複除外がない")
    elif "invalidDate" not in walking_examples:
        ng("PUT /v1/walking-distances/{recorded_date}: 範囲外の記録日の 400 example がない")
    elif "ホーム集計の last_week に書いたものだけを使う" not in walking_description:
        ng("PUT /v1/walking-distances/{recorded_date}: 確定の条件をホーム集計の last_week に参照していない")
    elif "どちらかが送らなかった場合" in walking_description:
        ng("PUT /v1/walking-distances/{recorded_date}: 確定ルールの説明がホーム集計以外にもある")
    elif "WEEKLY_RESULT_CLOSED" not in walking_description or "再送しない" not in walking_description:
        ng("PUT /v1/walking-distances/{recorded_date}: 確定後の拒否と iOS が再送しない記述がない")
    elif "散歩の登録も受け付けない" not in walking_description or "オフライン" not in walking_description:
        ng("PUT /v1/walking-distances/{recorded_date}: 確定後の前週の散歩登録を拒否する記述がない")
    elif "manual" in walking_description or "手入力" in walking_description:
        ng("PUT /v1/walking-distances/{recorded_date}: 手入力の記述が残っている")
    elif "healthkit" not in walking_description or "散歩記録の距離だけで対決する" not in walking_description:
        ng("PUT /v1/walking-distances/{recorded_date}: ヘルスケアだけを受け付け、許可しない人は散歩だけで対決する記述がない")
    else:
        source_enum = spec["components"]["schemas"]["WalkingDistanceInput"]["properties"]["source"].get("enum") or []
        response_enum = spec["components"]["schemas"]["WalkingDistance"]["properties"]["source"].get("enum") or []
        if source_enum != ["healthkit"] or response_enum != ["healthkit"]:
            ng("PUT /v1/walking-distances/{recorded_date}: source が healthkit だけではない")
        else:
            ok("PUT /v1/walking-distances/{recorded_date}: 日本時間の暦日、過去日数の定数、Watch の重複除外、確定後の拒否、手入力なしがある")

    print("[6] BMI と体型ステージ（バックエンドの境界）")
    bounds = [0, 18.5, 20, 21.5, 23, 25, 27.5, 30, 32.5, 35]

    def body_stage_for(weight, height):
        bmi = weight / (height / 100) ** 2
        return bmi, max(1, sum(1 for bound in bounds if bmi >= bound))

    for label, path, method in (
        ("GET /v1/me", "/v1/me", "get"),
        ("PUT /v1/me", "/v1/me", "put"),
    ):
        _, example = example_of(resolve(spec, spec["paths"][path][method]["responses"]["200"]))
        weight = example.get("current_weight_kg")
        height = example.get("height_cm")
        bmi, stage = body_stage_for(weight, height)
        rounded = round(bmi + 1e-9, 1)
        if example.get("bmi") != rounded:
            ng(f"{label}: bmi {example.get('bmi')} が身長と体重から求めた {rounded} と違う")
        elif example.get("body_stage") != stage:
            ng(f"{label}: body_stage {example.get('body_stage')} が BMI {bmi:.2f} のステージ {stage} と違う")
        elif not (27.5 <= bmi < 30 and stage == 7):
            ng(f"{label}: まさとの例が BMI 27.5 以上 30 未満のステージ 7 ではない")
        else:
            ok(f"{label}: BMI {rounded} とステージ {stage} が境界に一致")
    _, weights = example_of(resolve(spec, spec["paths"]["/v1/weights"]["get"]["responses"]["200"]))
    if weights.get("latest_weight_kg") != me_example.get("current_weight_kg"):
        ng("GET /v1/weights: latest_weight_kg が GET /v1/me の current_weight_kg と違う")
    elif (weights.get("records") or [{}])[0].get("weight_kg") != me_example.get("current_weight_kg"):
        ng("GET /v1/weights: 最新の記録が GET /v1/me の current_weight_kg と違う")
    else:
        ok("GET /v1/weights: 最新体重が GET /v1/me と一致")
    partner = pair_example.get("partner") or {}
    if any(key in partner for key in ("height_cm", "current_weight_kg", "bmi", "weight_kg")):
        ng("GET /v1/pair: ななの身長・体重・BMI が含まれている")
    else:
        ok("GET /v1/pair: ななは体型ステージだけで、BMI と矛盾する数値はない")

    print("[7] プライバシー（ホーム・パートナーに生体重・BMI を出さない）")
    for path in PRIVACY_PATHS:
        for method, operation in spec["paths"][path].items():
            if method not in METHODS:
                continue
            for code, resp in operation.get("responses", {}).items():
                if code in SUCCESS_CODES:
                    _, ex = example_of(resolve(spec, resp))
                    bad = sorted(set(walk_keys(ex)) & FORBIDDEN_KEYS)
                    if bad:
                        ng(f"{method.upper()} {path}: 生体重・BMI のキーが含まれる {bad}")
                    else:
                        ok(f"{method.upper()} {path}: 生体重・BMI なし")
    for name in ("HomeSummary", "HomeMember", "PartnerProfile", "Pair"):
        props = set(spec["components"]["schemas"][name].get("properties", {}))
        bad = sorted(props & FORBIDDEN_KEYS)
        if bad:
            ng(f"schema {name}: 生体重・BMI のキーが含まれる {bad}")
    ok("ホーム・パートナー用スキーマを確認")

    print()
    print(f"オペレーション数: {op_count} / パス数: {len(spec['paths'])}")
    if errors:
        print(f"検証失敗: {len(errors)} 件")
        return 1
    print(f"検証成功: {checks} 項目すべて OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
