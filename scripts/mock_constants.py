# ローカルモックの待ち受けポート（番）
MOCK_PORT = 4010
# 同じPC（iOSシミュレータを含む）からだけ接続できる待ち受けアドレス
MOCK_HOST = "127.0.0.1"

# 本文なしの成功ステータス
HTTP_NO_CONTENT = 204
# 定義されていないレスポンスを指定されたときのステータス
HTTP_BAD_REQUEST = 400
# Authorizationヘッダーがないときのステータス
HTTP_UNAUTHORIZED = 401
# OpenAPIにないパスまたはメソッドのときのステータス
HTTP_NOT_FOUND = 404

# 起動確認の間隔（秒）
STARTUP_POLL_SECONDS = 0.2
# 起動確認の最大回数（回）
STARTUP_POLL_LIMIT = 50
# curl 1回のタイムアウト（秒）
CURL_TIMEOUT_SECONDS = 10
# 動作確認の対象となるAPIの数（件）
EXPECTED_API_COUNT = 22
