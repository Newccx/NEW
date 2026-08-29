FROM python:3.12-slim

WORKDIR /app

# 系统依赖
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Python 依赖
COPY services/ota_coordinator/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --timeout 300 --retries 5 \
    -i https://mirrors.aliyun.com/pypi/simple/ \
    -r requirements.txt || pip install --no-cache-dir --timeout 300 --retries 5 \
    -i https://pypi.tuna.tsinghua.edu.cn/simple \
    -r requirements.txt

# 共享包 + 服务代码（构建上下文为仓库根目录）
COPY shared/ /app/shared/
COPY services/ota_coordinator/ /app/services/ota_coordinator/

# Plan IR 是 ota-coordinator 与 planner-agent 之间的契约
# 单独 COPY 这一份（避免把整个 planner-agent 拉进来）
COPY services/__init__.py /app/services/__init__.py
COPY services/planner_agent/__init__.py /app/services/planner_agent/__init__.py
COPY services/planner_agent/plan_ir.py /app/services/planner_agent/plan_ir.py

# 环境变量
ENV PYTHONPATH=/app
ENV PYTHONUNBUFFERED=1

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fsS http://localhost:8000/healthz || exit 1

CMD ["uvicorn", "services.ota_coordinator.main:app", "--host", "0.0.0.0", "--port", "8000"]