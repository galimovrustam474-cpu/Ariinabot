
name: Ariina BTC Bot

on:
  schedule:
    - cron: "0,30 * * * *"
  workflow_dispatch:

permissions:
  contents: write

concurrency:
  group: ariina-btc-forecast
  cancel-in-progress: false

jobs:
  forecast:
    runs-on: ubuntu-latest
    timeout-minutes: 8
    steps:
      - name: Checkout main
        uses: actions/checkout@v4
        with:
          ref: main
          persist-credentials: true

      - name: Python
        uses: actions/setup-python@v5
        with:
          python-version: "3.12"

      - name: Send 60-minute forecast
        id: forecast
        continue-on-error: true
        env:
          TELEGRAM_BOT_TOKEN: ${{ secrets.TELEGRAM_BOT_TOKEN }}
          TELEGRAM_CHAT_ID: ${{ secrets.TELEGRAM_CHAT_ID }}
          BOT_DATA_DIR: .
        run: python bot.py

      - name: Persist forecast history
        if: always()
        run: |
          if [ -f forecast_history.csv ]; then
            git config user.name "github-actions[bot]"
            git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
            git add forecast_history.csv
            if ! git diff --cached --quiet; then
              git commit -m "Update BTC forecast history [skip ci]"
              git push origin HEAD:main
            fi
          fi

      - name: Report execution failure
        if: steps.forecast.outcome == 'failure'
        run: exit 1
