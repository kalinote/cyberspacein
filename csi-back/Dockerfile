FROM python:3.13-slim

ENV TZ=Asia/Shanghai
ENV TIKTOKEN_CACHE_DIR=/opt/tiktoken-cache

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml ./
COPY app ./app
COPY scripts/action_exit_audit.py scripts/analysis_migration.py scripts/file_catalog.py ./scripts/
RUN pip install --no-cache-dir .
RUN python -m venv --system-site-packages --without-pip /opt/csi-files/.venv
RUN python -c "import runpy; runpy.run_path('app/service/nanobot/utils/tokenizer.py')['get_token_encoder']()"

EXPOSE 8080

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
