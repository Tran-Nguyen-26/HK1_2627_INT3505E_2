FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .
USER 65532:65532
EXPOSE 8000
# 1 worker + thread: metrics nằm trong 1 process -> /metrics đếm đủ
# (nhiều worker cần GunicornPrometheusMetrics + PROMETHEUS_MULTIPROC_DIR)
CMD ["gunicorn", "--workers", "1", "--threads", "16", "--bind", "0.0.0.0:8000", "app:app"]
