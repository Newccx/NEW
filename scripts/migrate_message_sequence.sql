-- 为既有消息表增加单调递增的写入顺序，消除秒级时间戳并列时的排序歧义。
-- 通过 information_schema 检查字段，确保脚本可重复执行。
SET @sequence_column_exists := (
    SELECT COUNT(*)
    FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'messages'
      AND COLUMN_NAME = 'sequence_id'
);

SET @add_sequence_column_sql := IF(
    @sequence_column_exists = 0,
    'ALTER TABLE messages ADD COLUMN sequence_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT UNIQUE COMMENT ''消息写入顺序'' AFTER message_id',
    'SELECT 1'
);

PREPARE add_sequence_column_statement FROM @add_sequence_column_sql;
EXECUTE add_sequence_column_statement;
DEALLOCATE PREPARE add_sequence_column_statement;
