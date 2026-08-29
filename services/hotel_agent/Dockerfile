# hotel-agent Dockerfile
FROM python:3.12-slim

# 健康检查依赖
RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY shared/ /app/shared/

COPY services/__init__.py /app/services/__init__.py
COPY services/hotel_agent/ /app/services/hotel_agent/

# 安装依赖（阿里云镜像 + 清华回退 + 重试）
COPY services/hotel_agent/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --timeout 300 --retries 5 \
    -i https://mirrors.aliyun.com/pypi/simple/ \
    -r requirements.txt || pip install --no-cache-dir --timeout 300 --retries 5 \
    -i https://pypi.tuna.tsinghua.edu.cn/simple \
    -r requirements.txt

ENV AGENT_PORT=8004 \
    A2A_REGISTRY_URL=http://ota-coordinator:8000/api/v1/admin/agents \
    PYTHONPATH=/app \
    LOG_LEVEL=info \
    PYTHONUNBUFFERED=1

EXPOSE 8004

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fsS http://localhost:8004/healthz || exit 1

CMD ["python", "-m", "uvicorn", "services.hotel_agent.main:app", "--host", "0.0.0.0", "--port", "8004"]