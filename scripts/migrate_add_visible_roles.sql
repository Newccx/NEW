-- 知识库 RAG 鉴权：为文档 / FAQ 增加可见角色列
-- 存量环境增量迁移（MySQL 8.0+，ADD COLUMN IF NOT EXISTS）
-- 语义：逗号分隔 role_code（如 "sales,purchase"），空字符串 = 未标记 = 全可见

ALTER TABLE knowledge_documents
    ADD COLUMN IF NOT EXISTS visible_roles VARCHAR(500) NOT NULL DEFAULT '' COMMENT '可见角色（逗号分隔 role_code，空=全可见）';

ALTER TABLE faq_pairs
    ADD COLUMN IF NOT EXISTS visible_roles VARCHAR(500) NOT NULL DEFAULT '' COMMENT '可见角色（逗号分隔 role_code，空=全可见）';
