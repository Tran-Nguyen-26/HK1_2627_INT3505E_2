# Multi-stage, python-slim (theo slide 4.1)

# ---- Builder: cài dependencies vào venv ----
FROM python:3.12-slim AS build
WORKDIR /app
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Runtime: cùng Python ABI, chỉ copy venv + code, chạy non-root ----
FROM python:3.12-slim
ARG GIT_SHA=dev
LABEL org.opencontainers.image.revision=$GIT_SHA \
      org.opencontainers.image.title="btvn10-bai1-books-api"
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    GIT_SHA=$GIT_SHA
COPY --from=build /opt/venv /opt/venv
WORKDIR /app
COPY app.py .
USER 65532:65532
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://localhost:8000/healthz')"]
CMD ["gunicorn", "--workers", "2", "--bind", "0.0.0.0:8000", "app:app"]
