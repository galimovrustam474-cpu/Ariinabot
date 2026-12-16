
import urllib.request
import urllib.error

sources = {
    "Binance Spot": "https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=5m&limit=100",
    "Kraken": "https://api.kraken.com/0/public/OHLC?pair=XBTUSDT&interval=5",
}

for name, url in sources.items():
    try:
        with urllib.request.urlopen(url, timeout=15) as response:
            data = response.read()
            print(name, "HTTP", response.status, "bytes", len(data))
    except Exception as error:
        print(name, type(error).__name__, str(error))

