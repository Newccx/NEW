# booking-service Dockerfile（订单编排 worker agent，独立微服务）
FROM python:3.12-slim

# 健康检查依赖
RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 共享基础包（A2A 协议层 + TripSim 客户端）
COPY shared/ /app/shared/

# booking-service 自身
COPY services/__init__.py /app/services/__init__.py
COPY services/booking_service/ /app/services/booking_service/

# 安装依赖（阿里云镜像 + 清华源回退 + 重试）
COPY services/booking_service/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --timeout 300 --retries 5 \
    -i https://mirrors.aliyun.com/pypi/simple/ \
    -r requirements.txt || pip install --no-cache-dir --timeout 300 --retries 5 \
    -i https://pypi.tuna.tsinghua.edu.cn/simple \
    -r requirements.txt

ENV AGENT_PORT=8006 \
    A2A_REGISTRY_URL=http://agent-zs:8000/api/v1/admin/agents \
    PYTHONPATH=/app \
    LOG_LEVEL=info \
    PYTHONUNBUFFERED=1

EXPOSE 8006

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -fsS http://localhost:8006/healthz || exit 1

CMD ["python", "-m", "uvicorn", "services.booking_service.main:app", "--host", "0.0.0.0", "--port", "8006"]