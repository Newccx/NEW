-- TripContext / Trip 订单 / 幂等键 三张表的 DDL
-- 配合 app/orchestrator/trip_context.py 使用
-- 2026-08-29：阶段 1 实施（Travel Orchestrator 多阶段改造）

-- 1. TripContext 主表（一次差旅一行；context_json 存完整 TripContext）
CREATE TABLE IF NOT EXISTS trip_contexts (
    trip_id           VARCHAR(64)  NOT NULL,
    user_id           INT          NOT NULL,
    session_id        VARCHAR(128) NULL      COMMENT '最近一次绑定 session_id（OTA 草稿关联用）',
    workflow_state    VARCHAR(32)  NOT NULL DEFAULT 'START',
    context_json      JSON         NOT NULL,
    schema_version    INT          NOT NULL DEFAULT 1,
    created_at        TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at        TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (trip_id),
    INDEX idx_user_state (user_id, workflow_state),
    INDEX idx_session (session_id),
    INDEX idx_updated (updated_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='差旅 TripContext 事实源（一次差旅 = 一行）';

-- 2. Trip 订单表（每个订单一行；FK 到 trip_contexts）
CREATE TABLE IF NOT EXISTS trip_orders (
    order_id          VARCHAR(64)  NOT NULL,
    trip_id           VARCHAR(64)  NOT NULL,
    task_id           VARCHAR(64)  NULL      COMMENT '对应的 TripTask.task_id',
    capability        VARCHAR(64)  NOT NULL  COMMENT 'booking.reserve / booking.confirm / ...',
    leg               VARCHAR(16)  NULL      COMMENT 'departure / hotel / return',
    status            VARCHAR(16)  NOT NULL  COMMENT 'CREATED/RESERVED/CONFIRMED/ISSUED/CANCELLED/FAILED',
    provider_order_id VARCHAR(128) NULL      COMMENT 'TripSim 返回的订单 ID',
    amount            DECIMAL(12,2) NULL,
    detail_json       JSON         NULL      COMMENT '订单详情（订单号 / 联系人 / 票号等）',
    created_at        TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at        TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (order_id),
    INDEX idx_trip (trip_id, created_at),
    INDEX idx_status (status),
    CONSTRAINT fk_trip_orders_trip
        FOREIGN KEY (trip_id) REFERENCES trip_contexts(trip_id)
        ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='Trip 关联的订单（机票 / 酒店 / 火车等）';

-- 3. 幂等键表（同 key 重放返相同结果，防止重复下单）
CREATE TABLE IF NOT EXISTS trip_idempotency_keys (
    idempotency_key   VARCHAR(128) NOT NULL,
    trip_id           VARCHAR(64)  NOT NULL,
    task_id           VARCHAR(64)  NULL,
    action            VARCHAR(64)  NOT NULL  COMMENT 'booking.reserve / booking.confirm 等',
    result_json       JSON         NULL      COMMENT '首次执行的结果（用于重放）',
    status            VARCHAR(16)  NOT NULL DEFAULT 'completed' COMMENT 'completed / failed',
    created_at        TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at        TIMESTAMP    NOT NULL  COMMENT '过期时间（默认 24h）',
    PRIMARY KEY (idempotency_key),
    INDEX idx_trip (trip_id),
    INDEX idx_expires (expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='Trip 幂等键（同 key 重放返相同结果）';