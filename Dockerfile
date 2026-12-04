FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    TIMBER_DB_PATH=/app/data/timber_yard_vault.sqlite3 \
    TIMBER_POLICY_PATH=/app/configs/timber_policy.json \
    TIMBER_SAMPLE_DIR=/app/sample_data \
    TIMBER_HOST=0.0.0.0 \
    TIMBER_PORT=8000

WORKDIR /app

COPY configs ./configs
COPY sample_data ./sample_data
COPY src ./src
COPY tests ./tests
COPY docs ./docs
COPY README.md pyproject.toml requirements.txt ./

RUN mkdir -p /app/data

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=5s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3).read()"

CMD ["python3", "-m", "timber_lot_recall.server"]
