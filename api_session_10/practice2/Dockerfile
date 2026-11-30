FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .

RUN useradd --create-home appuser
USER appuser

EXPOSE 8000
# 1 worker + nhiều thread: metrics nằm trong 1 process nên /metrics đếm đủ.
# Muốn nhiều worker phải dùng GunicornPrometheusMetrics + PROMETHEUS_MULTIPROC_DIR.
CMD ["gunicorn", "--workers", "1", "--threads", "8", "--bind", "0.0.0.0:8000", "app:app"]
