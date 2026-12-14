# Lab 3 - middleware đo calls + latency + MAU, lưu vào SQLAlchemy
import time
from datetime import datetime, timedelta, timezone

from flask import g, jsonify, request
from sqlalchemy import Column, DateTime, Float, Integer, String, func, select
from sqlalchemy.orm import Session, declarative_base

Base = declarative_base()

SKIP_PREFIXES = ("/api/v1/admin", "/health")  # không tự đếm request quản trị


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)  # lưu UTC


class ApiEvent(Base):
    __tablename__ = "api_events"
    id = Column(Integer, primary_key=True)
    ts = Column(DateTime, default=utcnow, index=True)
    customer_id = Column(String(64), index=True)
    endpoint = Column(String(128), index=True)
    status = Column(Integer, index=True)
    latency_ms = Column(Float)


def install_analytics(app, engine):
    Base.metadata.create_all(engine)

    @app.before_request
    def _t0():
        g.t0 = time.perf_counter()

    @app.after_request
    def _log(response):
        if request.path.startswith(SKIP_PREFIXES):
            return response
        try:
            with Session(engine) as db:
                db.add(ApiEvent(
                    customer_id=request.headers.get("X-Customer-Id", "anon")[:64],
                    endpoint=request.endpoint or "?",
                    status=response.status_code,
                    latency_ms=(time.perf_counter() - g.t0) * 1000,
                ))
                db.commit()  # production: đẩy vào queue (Celery / RQ)
        except Exception:  # lỗi ghi analytics không được làm hỏng request
            app.logger.exception("không ghi được analytics event")
        return response

    @app.get("/api/v1/admin/metrics")
    def _metrics():
        now = utcnow()
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        with Session(engine) as db:
            calls, latency = db.execute(
                select(func.count(ApiEvent.id), func.avg(ApiEvent.latency_ms))
                .where(ApiEvent.ts >= today)
            ).one()
            mau = db.scalar(
                select(func.count(func.distinct(ApiEvent.customer_id)))
                .where(ApiEvent.ts >= now - timedelta(days=30),
                       ApiEvent.customer_id != "anon")  # ẩn danh không tính là user
            )
        return jsonify({
            "today_calls": calls,
            "api_mau_30d": mau,
            "avg_latency_ms_today": round(latency or 0, 3),
        })
