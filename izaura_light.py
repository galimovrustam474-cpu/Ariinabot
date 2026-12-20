def forecast(prices):
    fast = sum(prices[-3:]) / 3
    slow = sum(prices[-6:]) / 6

    if fast > slow * 1.0015:
        return "UP"
    if fast < slow * 0.9985:
        return "DOWN"
    return "SIDEWAYS"


tests = [
    [100, 101, 102, 103, 104, 105],
    [105, 104, 103, 102, 101, 100],
    [100, 100, 100, 100, 100, 100],
]

for prices in tests:
    print(forecast(prices))
