"""A2A agent 间鉴权 + 全链路 trace 透传。

职责：
1. 从 FastAPI Request 提取 JWT (Authorization header)
2. 验证 JWT（HMAC-SHA256，与主服务一致）
3. 提取/生成 trace_id / correlation_id
4. 构造 A2AClient 所需的 headers dict

设计原则：
- 独立于 app/ 包（worker agent 部署在独立容器，仅依赖 shared/）
- JWT 密钥从 env A2A_JWT_SECRET 读取；与主服务共享同一密钥
- 不做权限校验（业务方自行基于 claims 判断）
"""

import logging
import os
from typing import Optional

import jwt as pyjwt
from fastapi import Request

from shared.a2a.errors import A2AAuthenticationFailed

logger = logging.getLogger(__name__)

# JWT 默认算法
JWT_ALGORITHM = "HS256"


# ─────────────────────────── 配置 ───────────────────────────

def get_jwt_secret() -> str:
    """从 env 读取 JWT 密钥；缺失则抛 RuntimeError（启动时检查）。"""
    secret = os.environ.get("A2A_JWT_SECRET", "").strip()
    if not secret:
        raise RuntimeError("A2A_JWT_SECRET 环境变量未配置（A2A agent 间 JWT 共享密钥）")
    return secret


# ─────────────────────────── Header 提取 ───────────────────────────

def extract_jwt(request: Request) -> Optional[str]:
    """从 Request Authorization header 提取 JWT（去除 Bearer 前缀）。"""
    auth = request.headers.get("authorization", "")
    if not auth:
        return None
    parts = auth.split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    # 兼容直接传 token（无 Bearer 前缀）
    return auth.strip() or None


def extract_trace_id(request: Request) -> Optional[str]:
    """从 Request header 提取 trace_id。"""
    return request.headers.get("x-trace-id") or request.headers.get("x-trace_id")


def extract_correlation_id(request: Request) -> Optional[str]:
    """从 Request header 提取 correlation_id。"""
    return request.headers.get("x-correlation-id") or request.headers.get("x-correlation_id")


# ─────────────────────────── JWT 验证 ───────────────────────────

def verify_jwt(token: str, secret: Optional[str] = None) -> dict:
    """验证 JWT 并返回 claims。

    抛出 A2AAuthenticationFailed：token 无效 / 过期 / 签名错。
    """
    if not token:
        raise A2AAuthenticationFailed(reason="missing token")
    try:
        claims = pyjwt.decode(
            token,
            secret or get_jwt_secret(),
            algorithms=[JWT_ALGORITHM],
        )
        return claims
    except pyjwt.ExpiredSignatureError:
        raise A2AAuthenticationFailed(reason="token expired")
    except pyjwt.InvalidTokenError as e:
        raise A2AAuthenticationFailed(reason=f"invalid token: {e}")


# ─────────────────────────── Client Headers 构造 ───────────────────────────

def build_client_headers(
    jwt: Optional[str] = None,
    trace_id: Optional[str] = None,
    correlation_id: Optional[str] = None,
    caller_agent_id: Optional[str] = None,
) -> dict[str, str]:
    """构造 A2AClient 调用远端时携带的 headers。

    caller_agent_id：调用方自己的 agent_id（写入 X-User-Agent，便于对方审计追溯）
    """
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if jwt:
        headers["Authorization"] = jwt if jwt.lower().startswith("bearer ") else f"Bearer {jwt}"
    if trace_id:
        headers["X-Trace-Id"] = trace_id
    if correlation_id:
        headers["X-Correlation-Id"] = correlation_id
    if caller_agent_id:
        headers["X-User-Agent"] = caller_agent_id
    return headers


__all__ = [
    "JWT_ALGORITHM",
    "build_client_headers",
    "extract_correlation_id",
    "extract_jwt",
    "extract_trace_id",
    "get_jwt_secret",
    "verify_jwt",
]