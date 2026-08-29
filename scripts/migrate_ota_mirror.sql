-- OTA 5 张镜像表 DDL（与 TripSim Hub Mock OTA 后端数据结构对齐）
-- 每个表带 version 字段用于增量同步；id/订单号主键为 TripSim 业务主键
-- 幂等脚本：使用 CREATE TABLE IF NOT EXISTS，可重复执行

CREATE TABLE IF NOT EXISTS ota_flights (
    id VARCHAR(64) NOT NULL,
    flight_no VARCHAR(20) NOT NULL,
    airline_name VARCHAR(100),
    departure_airport VARCHAR(3) NOT NULL,
    arrival_airport VARCHAR(3) NOT NULL,
    depart_date DATE,
    departure_time DATETIME NOT NULL,
    arrival_time DATETIME NOT NULL,
    duration_minutes INT NOT NULL DEFAULT 0,
    stop_count INT NOT NULL DEFAULT 0,
    flight_status VARCHAR(20) NOT NULL DEFAULT 'SCHEDULED',
    min_price DECIMAL(10, 2),
    cabin_options JSON,
    version BIGINT NOT NULL DEFAULT 1,
    synced_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    INDEX idx_route_date (departure_airport, arrival_airport, depart_date),
    INDEX idx_version (version)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='TripSim 航班镜像表';

CREATE TABLE IF NOT EXISTS ota_trains (
    id VARCHAR(64) NOT NULL,
    train_no VARCHAR(20) NOT NULL,
    train_type VARCHAR(10),
    departure_station VARCHAR(100) NOT NULL,
    arrival_station VARCHAR(100) NOT NULL,
    depart_date DATE,
    departure_time DATETIME NOT NULL,
    arrival_time DATETIME NOT NULL,
    duration_minutes INT NOT NULL DEFAULT 0,
    stop_count INT NOT NULL DEFAULT 0,
    train_status VARCHAR(20) NOT NULL DEFAULT 'SCHEDULED',
    min_price DECIMAL(10, 2),
    seat_options JSON,
    version BIGINT NOT NULL DEFAULT 1,
    synced_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    INDEX idx_route_date (departure_station, arrival_station, depart_date),
    INDEX idx_version (version)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='TripSim 车次镜像表';

CREATE TABLE IF NOT EXISTS ota_hotels (
    id VARCHAR(64) NOT NULL,
    name VARCHAR(200) NOT NULL,
    brand_name VARCHAR(100),
    city VARCHAR(3) NOT NULL,
    address VARCHAR(500),
    district VARCHAR(50),
    business_area VARCHAR(50),
    star_rating TINYINT,
    rating_score DECIMAL(3, 1),
    review_count INT DEFAULT 0,
    min_price DECIMAL(10, 2),
    facilities JSON,
    version BIGINT NOT NULL DEFAULT 1,
    synced_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    INDEX idx_city (city),
    INDEX idx_version (version)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='TripSim 酒店镜像表';

CREATE TABLE IF NOT EXISTS ota_inventories (
    id BIGINT NOT NULL AUTO_INCREMENT,
    product_type VARCHAR(10) NOT NULL,
    product_id VARCHAR(64) NOT NULL,
    sku VARCHAR(50) NOT NULL,
    applicable_date DATE NOT NULL,
    available_inventory INT NOT NULL DEFAULT 0,
    total_inventory INT NOT NULL DEFAULT 0,
    sold_inventory INT NOT NULL DEFAULT 0,
    price DECIMAL(10, 2),
    original_price DECIMAL(10, 2),
    currency VARCHAR(3) DEFAULT 'CNY',
    refundable BOOLEAN DEFAULT TRUE,
    changeable BOOLEAN DEFAULT TRUE,
    version BIGINT NOT NULL DEFAULT 1,
    synced_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uk_product_sku_date (product_id, sku, applicable_date),
    INDEX idx_product (product_id),
    INDEX idx_version (version)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='TripSim 库存镜像表';

CREATE TABLE IF NOT EXISTS ota_orders (
    order_no VARCHAR(32) NOT NULL,
    product_type VARCHAR(10) NOT NULL,
    user_id BIGINT NOT NULL,
    tenant_id BIGINT NOT NULL DEFAULT 1,
    order_status VARCHAR(20) NOT NULL,
    payment_status VARCHAR(20) NOT NULL DEFAULT 'UNPAID',
    currency VARCHAR(3) NOT NULL DEFAULT 'CNY',
    original_amount DECIMAL(10, 2) NOT NULL DEFAULT 0,
    discount_amount DECIMAL(10, 2) NOT NULL DEFAULT 0,
    payable_amount DECIMAL(10, 2) NOT NULL DEFAULT 0,
    paid_amount DECIMAL(10, 2) NOT NULL DEFAULT 0,
    contact_name VARCHAR(50),
    contact_mobile VARCHAR(20),
    contact_email VARCHAR(100),
    product_snapshot JSON,
    passenger_info JSON,
    client_request_id VARCHAR(100),
    trip_ref_no VARCHAR(32),
    paid_at TIMESTAMP NULL,
    cancelled_at TIMESTAMP NULL,
    refunded_at TIMESTAMP NULL,
    completed_at TIMESTAMP NULL,
    version BIGINT NOT NULL DEFAULT 1,
    synced_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (order_no),
    INDEX idx_user (user_id),
    INDEX idx_status (order_status),
    INDEX idx_trip_ref (trip_ref_no),
    INDEX idx_version (version)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='TripSim 订单镜像表';

-- ─────────────────────────── A2A Agent Registry ───────────────────────────
-- agent_card JSON 冗余存储完整 AgentCard（description/version/capabilities/skills/metadata），
-- 避免每次拉 Registry 都要动态拼装 Pydantic 模型。
CREATE TABLE IF NOT EXISTS agent_registry (
    agent_id VARCHAR(64) NOT NULL,
    name VARCHAR(100) NOT NULL,
    description TEXT,
    version VARCHAR(20),
    url VARCHAR(255) NOT NULL,
    agent_card JSON NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'active',
    last_heartbeat_at TIMESTAMP NULL,
    registered_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (agent_id),
    INDEX idx_status (status),
    INDEX idx_heartbeat (last_heartbeat_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='A2A Agent Registry';