

import os
import json
import urllib.request
import urllib.parse
import urllib.error

token = os.getenv("TELEGRAM_BOT_TOKEN")
chat_id = os.getenv("TELEGRAM_CHAT_ID")

if not token or not chat_id:
    raise SystemExit(
        "Ошибка: проверь TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID"
    )

url = f"https://api.telegram.org/bot{token}/sendMessage"

data = urllib.parse.urlencode({
    "chat_id": chat_id,
    "text": "Привет! Это Ариинa. Проверка связи с BTC-ботом прошла успешно!"
}).encode("utf-8")

try:
    req = urllib.request.Request(url, data=data, method="POST")
    with urllib.request.urlopen(req, timeout=20) as response:
        result = json.load(response)
    print("Telegram:", "Успех" if result.get("ok") else "Ошибка")
except urllib.error.HTTPError as error:
    print("Telegram HTTP:", error.code)
    raise SystemExit(1)
