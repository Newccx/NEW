-- 业务能力编排迁移：任务步骤复合主键与内部差旅申请表。
-- 执行前必须先检查 task_steps 是否存在跨任务重复 step_id；结果由迁移执行日志保留。
-- 旧单列主键通常不会返回记录；如返回记录，先备份并人工核对，不得手工覆盖。
SELECT step_id, COUNT(DISTINCT task_id) AS task_count
FROM task_steps
GROUP BY step_id
HAVING COUNT(DISTINCT task_id) > 1;

-- 仅调整约束定义，不删除或覆盖现存步骤数据。
ALTER TABLE task_steps DROP PRIMARY KEY, ADD PRIMARY KEY (task_id, step_id);

CREATE TABLE IF NOT EXISTS business_trip_requests (
    id BIGINT NOT NULL AUTO_INCREMENT,
    user_id BIGINT NOT NULL,
    destination VARCHAR(128) NOT NULL,
    departure_date DATE NOT NULL,
    return_date DATE NOT NULL,
    reason VARCHAR(1000) NOT NULL,
    status VARCHAR(32) NOT NULL,
    created_at DATETIME NOT NULL,
    confirmed_at DATETIME NULL,
    PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
