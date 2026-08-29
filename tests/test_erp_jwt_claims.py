from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi.security import HTTPAuthorizationCredentials

from app.gateway import auth


@pytest.mark.asyncio
async def test_verify_token_accepts_erp_permissions_claim(monkeypatch):
    secret = "erp-agent-zs-shared-secret-256-bit-minimum-demo"
    monkeypatch.setattr(auth, "_jwt_secret_cache", secret)

    payload = {
        "user_id": 2,
        "tenant_id": 1,
        "username": "zhangsan",
        "real_name": "张三",
        "is_super_admin": False,
        "roles": ["ROLE_SALES"],
        "permissions": ["AI_CHAT", "SALES_ORDER_VIEW"],
        "warehouse_ids": [],
        "region_ids": [],
        "customer_ids": [],
        "product_ids": [],
        "exp": datetime.now(timezone.utc) + timedelta(minutes=10),
    }
    token = jwt.encode(payload, secret, algorithm="HS256")
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)

    user_info = await auth.verify_token(credentials)

    assert user_info["user_id"] == 2
    assert user_info["tenant_id"] == 1
    assert user_info["username"] == "zhangsan"
    assert user_info["real_name"] == "张三"
    assert user_info["is_super_admin"] is False
    assert user_info["roles"] == ["ROLE_SALES"]
    assert user_info["permissions"] == ["AI_CHAT", "SALES_ORDER_VIEW"]
    assert user_info["warehouse_ids"] == []
    assert user_info["region_ids"] == []
    assert user_info["customer_ids"] == []
    assert user_info["product_ids"] == []
