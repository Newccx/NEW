"""在 agent-zs 容器内生成 A2A agent JWT 并写入 /opt/agent-zs/.env。

不输出 secret；只输出 token（写到 .env + stdout）。

claim:
    a2a_agent: true    ← 让 admin_config.py 的 register/heartbeat 端点接受
    sub: a2a-agent     ← 审计用
    exp: 1 年后
"""
import datetime as dt
import os
import sys

import jwt  # PyJWT, agent-zs 已安装


def _get_secret() -> str:
    """从容器环境读密钥，优先 A2A_JWT_SECRET，其次 JWT_SECRET_KEY。
    agent-zs 容器只有 JWT_SECRET_KEY（A2A_JWT_SECRET 是 worker agent 才有的）。
    """
    env_secret = os.environ.get("A2A_JWT_SECRET", "").strip()
    if env_secret:
        return env_secret
    return os.environ.get("JWT_SECRET_KEY", "").strip()


def main() -> None:
    secret = _get_secret()
    if not secret:
        print("ERROR: A2A_JWT_SECRET/JWT_SECRET_KEY 均未配置", file=sys.stderr)
        sys.exit(1)

    now = dt.datetime.now(dt.timezone.utc)
    payload = {
        "sub": "a2a-agent",
        "a2a_agent": True,
        "iat": int(now.timestamp()),
        "exp": int((now + dt.timedelta(days=365)).timestamp()),
    }
    token = jwt.encode(payload, secret, algorithm="HS256")

    env_path = os.environ.get("A2A_ENV_PATH", "/opt/agent-zs/.env")
    lines = []
    if os.path.exists(env_path):
        with open(env_path, encoding="utf-8") as f:
            lines = [ln for ln in f.readlines() if not ln.startswith("A2A_AGENT_JWT=")]
    lines.append(f"A2A_AGENT_JWT={token}\n")
    with open(env_path, "w", encoding="utf-8") as f:
        f.writelines(lines)
    # 不打印 token 到 stdout（避免进入 transcript）


if __name__ == "__main__":
    main()



