-- ============================================================
-- 知识库增强 数据层迁移脚本
-- 设计文档 §7（数据模型与元数据）
-- 全部幂等：CREATE TABLE IF NOT EXISTS / information_schema 检查 + ALTER
-- ============================================================

-- (1) 文件夹树表
CREATE TABLE IF NOT EXISTS knowledge_folders (
    id         BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY COMMENT '主键',
    tenant_id  BIGINT UNSIGNED NOT NULL COMMENT '租户ID',
    kb_id      BIGINT UNSIGNED NOT NULL COMMENT '知识库ID',
    parent_id  BIGINT UNSIGNED NOT NULL DEFAULT 0 COMMENT '父文件夹ID，0=根级',
    name       VARCHAR(100) NOT NULL COMMENT '文件夹名称',
    sort_order INT NOT NULL DEFAULT 0 COMMENT '排序权重',
    created_by BIGINT UNSIGNED NULL COMMENT '创建人ID',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
    UNIQUE KEY uq_tenant_kb_parent_name (tenant_id, kb_id, parent_id, name),
    INDEX idx_tenant_kb_parent (tenant_id, kb_id, parent_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='知识库文件夹树表';

-- (2) 用户画像表
CREATE TABLE IF NOT EXISTS user_profile (
    id         BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY COMMENT '主键',
    tenant_id  BIGINT UNSIGNED NOT NULL COMMENT '租户ID',
    user_id    BIGINT UNSIGNED NOT NULL COMMENT '用户ID',
    department VARCHAR(100) DEFAULT '' COMMENT '部门',
    role_name  VARCHAR(100) DEFAULT '' COMMENT '角色名',
    interests  JSON COMMENT '关注业务领域，如 ["采购","库存"]',
    profile    JSON COMMENT '扩展画像（灵活字段）',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
    UNIQUE KEY uq_tenant_user (tenant_id, user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='用户画像表';

-- (3) knowledge_documents 幂等加列
SET @col := (SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'knowledge_documents' AND COLUMN_NAME = 'folder_id');
SET @sql := IF(@col = 0,
    'ALTER TABLE knowledge_documents ADD COLUMN folder_id BIGINT UNSIGNED NOT NULL DEFAULT 0 COMMENT ''所属文件夹'' AFTER category',
    'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @col := (SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'knowledge_documents' AND COLUMN_NAME = 'file_type');
SET @sql := IF(@col = 0,
    'ALTER TABLE knowledge_documents ADD COLUMN file_type VARCHAR(20) DEFAULT '''' COMMENT ''文件类型：text/txt/md/docx/pdf/image'' AFTER source_type',
    'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @col := (SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'knowledge_documents' AND COLUMN_NAME = 'chunk_size');
SET @sql := IF(@col = 0,
    'ALTER TABLE knowledge_documents ADD COLUMN chunk_size INT NOT NULL DEFAULT 0 COMMENT ''分块目标大小（字）'' AFTER file_type',
    'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @col := (SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'knowledge_documents' AND COLUMN_NAME = 'chunk_method');
SET @sql := IF(@col = 0,
    'ALTER TABLE knowledge_documents ADD COLUMN chunk_method VARCHAR(20) NOT NULL DEFAULT ''paragraph'' COMMENT ''分块方式：paragraph'' AFTER chunk_size',
    'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @col := (SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'knowledge_documents' AND COLUMN_NAME = 'file_path');
SET @sql := IF(@col = 0,
    'ALTER TABLE knowledge_documents ADD COLUMN file_path VARCHAR(500) DEFAULT '''' COMMENT ''原始文件系统相对路径'' AFTER file_name',
    'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @col := (SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'knowledge_documents' AND COLUMN_NAME = 'updated_by');
SET @sql := IF(@col = 0,
    'ALTER TABLE knowledge_documents ADD COLUMN updated_by BIGINT UNSIGNED NULL COMMENT ''更新人ID'' AFTER created_by',
    'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

-- (4) faq_pairs 幂等加列
SET @col := (SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'faq_pairs' AND COLUMN_NAME = 'folder_id');
SET @sql := IF(@col = 0,
    'ALTER TABLE faq_pairs ADD COLUMN folder_id BIGINT UNSIGNED NOT NULL DEFAULT 0 COMMENT ''所属文件夹'' AFTER category',
    'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

-- (6) knowledge_chunks 幂等加列：父子分块
SET @col := (SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'knowledge_chunks' AND COLUMN_NAME = 'parent_chunk_index');
SET @sql := IF(@col = 0,
    'ALTER TABLE knowledge_chunks ADD COLUMN parent_chunk_index INT NOT NULL DEFAULT -1 COMMENT ''父块 chunk_index，-1=顶层'' AFTER chunk_index',
    'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

-- (7) knowledge_bases 幂等加列：更新人
SET @col := (SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'knowledge_bases' AND COLUMN_NAME = 'updated_by');
SET @sql := IF(@col = 0,
    'ALTER TABLE knowledge_bases ADD COLUMN updated_by BIGINT UNSIGNED NULL COMMENT ''更新人ID'' AFTER created_by',
    'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

-- (8) faq_pairs 幂等加列：更新人
SET @col := (SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'faq_pairs' AND COLUMN_NAME = 'updated_by');
SET @sql := IF(@col = 0,
    'ALTER TABLE faq_pairs ADD COLUMN updated_by BIGINT UNSIGNED NULL COMMENT ''更新人ID'' AFTER created_by',
    'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

-- (5) 知识库图片表
CREATE TABLE IF NOT EXISTS knowledge_images (
    id          BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY COMMENT '主键',
    tenant_id   BIGINT UNSIGNED NOT NULL COMMENT '租户ID',
    kb_id       BIGINT UNSIGNED NOT NULL COMMENT '知识库ID',
    folder_id   BIGINT UNSIGNED NOT NULL DEFAULT 0 COMMENT '所属文件夹',
    doc_id      BIGINT UNSIGNED NULL COMMENT '从文档抽取时关联原文档；独立上传为 NULL',
    file_path   VARCHAR(500) NOT NULL COMMENT '图片文件系统相对路径',
    caption     VARCHAR(500) DEFAULT '' COMMENT '图片描述（检索锚点与展示）',
    image_hash  CHAR(64) NOT NULL COMMENT 'SHA256 去重',
    mime_type   VARCHAR(50) DEFAULT 'image/jpeg' COMMENT 'MIME 类型',
    origin      VARCHAR(20) NOT NULL DEFAULT 'upload' COMMENT '来源：upload/doc_extract',
    index_status VARCHAR(20) NOT NULL DEFAULT 'pending' COMMENT 'pending/indexed/failed',
    index_error VARCHAR(500) DEFAULT '' COMMENT '索引错误信息',
    created_by  BIGINT UNSIGNED NULL COMMENT '创建人ID',
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
    UNIQUE KEY uq_tenant_kb_hash (tenant_id, kb_id, image_hash),
    INDEX idx_tenant_kb_folder (tenant_id, kb_id, folder_id),
    INDEX idx_doc (doc_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='知识库图片表';
