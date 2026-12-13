FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 YOLO_CONFIG_DIR=/tmp/ultralytics
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /service
COPY requirements-linux-cpu.lock ./requirements.lock
RUN pip install --no-cache-dir --require-hashes --extra-index-url https://download.pytorch.org/whl/cpu -r requirements.lock
RUN groupadd --gid 10001 proctor && useradd --uid 10001 --gid proctor --no-create-home proctor && mkdir /evidence && chown proctor:proctor /evidence
COPY app ./app
COPY alembic ./alembic
COPY alembic.ini ./
COPY scripts ./scripts
COPY yolo26n.pt ./
COPY glasses-shufflenet-v1.pth ./
COPY licenses ./licenses
COPY models.sha256 ./
RUN sha256sum --check models.sha256
USER proctor
VOLUME ["/tmp"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=3)"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--ws-max-size", "1024", "--limit-concurrency", "128", "--no-access-log"]
