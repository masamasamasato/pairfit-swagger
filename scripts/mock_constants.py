# ローカルモックの待ち受けポート（番）
MOCK_PORT = 4010
# 既定の待ち受けアドレス。同じPC（iOSシミュレータを含む）からだけ接続できる
MOCK_HOST = "127.0.0.1"
# すべてのIPv4ネットワークで待ち受けるアドレス
MOCK_ALL_HOSTS = "0.0.0.0"
LOOPBACK_NAME = "localhost"
MIN_PORT = 1
MAX_PORT = 65535

# Mac の有線LAN・Wi-Fi（en）とインターネット共有（bridge）のインターフェース
MACOS_LAN_INTERFACES = ("en", "bridge")
# ネットワーク情報を取得するコマンドのタイムアウト（秒）
COMMAND_TIMEOUT_SECONDS = 2
# 既定の経路で使う自分のIPアドレスを調べるためのUDP宛先（文書用アドレス、送信はしない）
ROUTE_PROBE_ADDRESS = ("192.0.2.1", 9)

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
EXPECTED_API_COUNT = 25

# 起動引数が不正なときの終了コード
ARGUMENT_ERROR_CODE = 2
# 成功ステータス
HTTP_OK = 200
# 歩行距離の記録日として受け付ける、日本時間の今日から見た過去日数の上限（日）
WALKING_DISTANCE_MAX_PAST_DAYS = 7
# 歩行距離の記録日が受け付ける形式。YYYY-MM-DD 以外は 400 にする
WALKING_DATE_PATTERN = r"\d{4}-\d{2}-\d{2}"
# 記録日の暦日を決める時間帯
JAPAN_TIMEZONE = "Asia/Tokyo"
# 週の勝敗を最終確定する時刻（時）。月曜 12:00（日本時間）
WEEKLY_RESULT_CUTOFF_HOUR = 12
# 週の勝敗を最終確定する時刻（分）
WEEKLY_RESULT_CUTOFF_MINUTE = 0
# 1週間の日数（日）
DAYS_PER_WEEK = 7
# 競合のステータス
HTTP_CONFLICT = 409
# 歩行距離の取り込み元。手入力は受け付けない
WALKING_SOURCE_HEALTHKIT = "healthkit"
