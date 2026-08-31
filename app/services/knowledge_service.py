"""多租户知识库管理服务

数据分层（MySQL 为事实源，Milvus/Redis 为可重建索引）：
- MySQL：knowledge_bases / knowledge_documents / knowledge_chunks / faq_pairs / faq_aliases
- Milvus（集合 knowledge_base_v2）：文档切片 + FAQ 向量，带 tenant_id/kb_id/is_active 做租户与状态过滤
- Redis：热点 FAQ 缓存 + 月度命中统计（见 faq_cache.py）

铁律：所有 CRUD 的 SQL WHERE 必须同时携带 tenant_id（租户隔离），
绝不允许只按主键 id 操作。Milvus/Redis 均 try/except 降级，绝不抛异常中断主链路。
"""

import hashlib
import json
import os
import logging
import re
import unicodedata

from sqlalchemy import text

from app.config import settings
from app.tools.embedding import get_embedding, rerank

logger = logging.getLogger(__name__)

# ─────────────────────── 数据库辅助 ───────────────────────


def _get_factory():
    from app.db.session import async_session_factory
    if async_session_factory is None:
        raise RuntimeError("数据库未初始化")
    return async_session_factory


async def _execute_read(sql: str, params: dict = None) -> list[dict]:
    factory = _get_factory()
    async with factory() as session:
        result = await session.execute(text(sql), params or {})
        rows = result.mappings().all()
        return [dict(row) for row in rows]


async def _execute_write(sql: str, params: dict = None) -> int:
    factory = _get_factory()
    async with factory() as session:
        result = await session.execute(text(sql), params or {})
        await session.commit()
        return result.rowcount


async def _insert_get_id(sql: str, params: dict) -> int:
    """执行 INSERT 并返回自增主键。"""
    factory = _get_factory()
    async with factory() as session:
        await session.execute(text(sql), params)
        row = (await session.execute(text("SELECT LAST_INSERT_ID() AS id"))).mappings().one()
        await session.commit()
        return int(row["id"])


# ─────────────────────── Milvus 辅助 ───────────────────────

_milvus_client = None
_milvus_ready = False


def _get_milvus():
    """惰性获取 MilvusClient（同步客户端）"""
    global _milvus_client
    if _milvus_client is None:
        from pymilvus import MilvusClient
        uri = f"http://{settings.milvus_host}:{settings.milvus_port}"
        _milvus_client = MilvusClient(uri=uri)
        logger.info(f"知识库 Milvus 客户端已连接: {uri}")
    return _milvus_client


def _ensure_collection() -> bool:
    """幂等创建知识库向量集合（带 tenant_id/kb_id/is_active），并确保索引与加载。

    Milvus 集合在 query/search 前必须先 create_index 再 load_collection；
    缺任一步都会报「index not found / collection not loaded」。
    失败返回 False（由调用方降级）。
    """
    global _milvus_ready
    if _milvus_ready:
        return True
    try:
        from pymilvus import DataType
        client = _get_milvus()
        name = settings.knowledge_milvus_collection

        # 1. 集合不存在则创建（仅建 schema，索引与加载单独处理）
        if not client.has_collection(name):
            schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
            schema.add_field(field_name="pk", datatype=DataType.VARCHAR, is_primary=True, max_length=128)
            schema.add_field(field_name="tenant_id", datatype=DataType.INT64)
            schema.add_field(field_name="kb_id", datatype=DataType.INT64)
            schema.add_field(field_name="source_type", datatype=DataType.VARCHAR, max_length=16)
            schema.add_field(field_name="source_id", datatype=DataType.INT64)
            schema.add_field(field_name="chunk_index", datatype=DataType.INT64)
            schema.add_field(field_name="vector", datatype=DataType.FLOAT_VECTOR, dim=settings.milvus_dim)
            schema.add_field(field_name="title", datatype=DataType.VARCHAR, max_length=512)
            schema.add_field(field_name="content", datatype=DataType.VARCHAR, max_length=8192)
            schema.add_field(field_name="answer", datatype=DataType.VARCHAR, max_length=8192)
            schema.add_field(field_name="category", datatype=DataType.VARCHAR, max_length=64)
            schema.add_field(field_name="is_active", datatype=DataType.BOOL)
            client.create_collection(collection_name=name, schema=schema)
            logger.info(f"知识库向量集合创建成功: {name}")

        # 2. 无索引则显式建 HNSW 索引（已存在集合也可能缺索引，需补齐）
        if not client.list_indexes(name):
            index_params = client.prepare_index_params()
            index_params.add_index(
                field_name="vector", index_type="HNSW", metric_type="COSINE",
                params={"M": 16, "efConstruction": 200},
            )
            client.create_index(collection_name=name, index_params=index_params)
            logger.info(f"知识库向量集合索引创建成功: {name}")

        # 3. 加载集合到内存（query/search 前必需）
        client.load_collection(name)
        logger.info(f"知识库向量集合已加载: {name}")

        _milvus_ready = True
        return True
    except Exception as e:
        logger.warning(f"知识库向量集合初始化失败: {e}")
        return False


def _safe(text_val, max_len: int) -> str:
    """截断字符串到 Milvus VARCHAR 安全长度。"""
    if not text_val:
        return ""
    return text_val[:max_len]


async def _delete_milvus_by_filter(filter_expr: str) -> None:
    """按 filter 删除 Milvus 向量（先 query 拿 pk，再按主键 delete）。失败静默降级。"""
    try:
        if not _ensure_collection():
            return
        client = _get_milvus()
        name = settings.knowledge_milvus_collection
        rows = client.query(collection_name=name, filter=filter_expr, output_fields=["pk"])
        pks = [r["pk"] for r in rows]
        if pks:
            client.delete(collection_name=name, ids=pks)
    except Exception as e:
        logger.warning(f"删除 Milvus 向量失败（filter={filter_expr}）: {e}")


# ─────────────────────── 纯函数（可单测） ───────────────────────

_SENTENCE_BOUNDARY = "。！？!?；;"


def normalize_question(text: str) -> str:
    """问题归一化：NFKC 规范化 + 首尾去空白 + 连续空白合并为单个空格 + 英文小写 + 去句末标点。"""
    if not text:
        return ""
    normalized = unicodedata.normalize("NFKC", text)
    normalized = re.sub(r"\s+", " ", normalized).strip().lower()
    normalized = normalized.rstrip("。！？!?；;，,. ")
    return normalized


def _split_long_chunk(text: str, chunk_size: int) -> list[str]:
    """超长文本按句子边界切分，仍超长则硬截断。"""
    parts = []
    start = 0
    n = len(text)
    while start < n:
        end = min(start + chunk_size, n)
        if end < n:
            pos = end
            while pos > start and text[pos - 1] not in _SENTENCE_BOUNDARY and text[pos - 1] != "\n":
                pos -= 1
            if pos > start:
                end = pos
        parts.append(text[start:end].strip())
        start = end
    return [p for p in parts if p]


_MARKDOWN_HEADING_RE = re.compile(r"^#{1,6}\s", re.MULTILINE)


def _normalize_newlines(content: str) -> str:
    """统一换行符为 \n。"""
    return content.replace("\r\n", "\n").replace("\r", "\n")


def _split_paragraphs(content: str) -> list[str]:
    """按空行分段，去除首尾空白并过滤空段。"""
    return [p.strip() for p in re.split(r"\n\s*\n", content) if p.strip()]


def _chunk_paragraph(content: str, chunk_size: int) -> list[str]:
    """段落切块：统一换行 → 按空行分段 → 短段聚合 → 超长段按句子边界切分。"""
    if not content:
        return []
    paragraphs = _split_paragraphs(_normalize_newlines(content))

    merged = []
    buf = ""
    for p in paragraphs:
        if not buf:
            buf = p
        elif len(buf) + len(p) + 1 <= chunk_size:
            buf = f"{buf}\n{p}"
        else:
            merged.append(buf)
            buf = p
    if buf:
        merged.append(buf)

    result = []
    for c in merged:
        if len(c) <= chunk_size:
            result.append(c)
        else:
            result.extend(_split_long_chunk(c, chunk_size))
    return [c for c in result if c.strip()]


def _chunk_fixed(content: str, chunk_size: int) -> list[str]:
    """固定长度切块：每 chunk_size 字切一块，切点优先回退到句子边界；不跨空行段落聚合。"""
    if not content:
        return []
    paragraphs = _split_paragraphs(_normalize_newlines(content))
    result = []
    for p in paragraphs:
        if len(p) <= chunk_size:
            result.append(p)
        else:
            result.extend(_split_long_chunk(p, chunk_size))
    return [c for c in result if c.strip()]


def _chunk_markdown(content: str, chunk_size: int) -> list[str]:
    """Markdown 切块：按 ^#{1,6} 标题行切段，标题行保留为块首行；无标题退回段落切块。"""
    if not content:
        return []
    text = _normalize_newlines(content)
    matches = list(_MARKDOWN_HEADING_RE.finditer(text))
    if not matches:
        return _chunk_paragraph(text, chunk_size)

    sections = []
    # 首个标题之前的内容作为引导段
    if matches[0].start() > 0:
        pre = text[:matches[0].start()].strip()
        if pre:
            sections.append(pre)
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        sections.append(text[m.start():end].strip())

    result = []
    for sec in sections:
        if not sec:
            continue
        if len(sec) <= chunk_size:
            result.append(sec)
        else:
            result.extend(_split_long_chunk(sec, chunk_size))
    return [c for c in result if c.strip()]


def chunk_text(content: str, chunk_size: int = 500, chunk_method: str = "paragraph") -> list[str]:
    """文档切块入口：按 chunk_method 选择分割策略。

    - paragraph：段落聚合切块（默认，兼容历史行为）
    - fixed：固定长度切块，不跨空行段落聚合
    - markdown：按 Markdown 标题切段
    其它值抛 ValueError。
    """
    if chunk_method == "paragraph":
        return _chunk_paragraph(content, chunk_size)
    if chunk_method == "fixed":
        return _chunk_fixed(content, chunk_size)
    if chunk_method == "markdown":
        return _chunk_markdown(content, chunk_size)
    raise ValueError("不支持的分块方式")


def chunk_parent_child(content: str, parent_size: int = 1000, child_size: int = 300) -> list[dict]:
    """父子分块：先按段落聚合出父块（目标 parent_size），再把每个父块按 child_size 切子块。

    返回 list[dict]，每项含 chunk_index / parent_chunk_index / content / to_index 四键：
    - 父块：chunk_index 0..P-1，parent_chunk_index=-1，to_index=False
    - 子块：chunk_index P..P+N-1（接在父块后全局递增），parent_chunk_index=对应父块 chunk_index，to_index=True
    """
    parents = _chunk_paragraph(content, parent_size)
    result = []
    for p_idx, parent in enumerate(parents):
        result.append({
            "chunk_index": p_idx,
            "parent_chunk_index": -1,
            "content": parent,
            "to_index": False,
        })

    next_index = len(parents)
    for p_idx, parent in enumerate(parents):
        if len(parent) <= child_size:
            children = [parent]
        else:
            children = _split_long_chunk(parent, child_size)
        for child in children:
            result.append({
                "chunk_index": next_index,
                "parent_chunk_index": p_idx,
                "content": child,
                "to_index": True,
            })
            next_index += 1
    return result


def _build_chunk_rows(content: str, chunk_size: int, chunk_method: str) -> list[dict]:
    """把文本切块统一归一为 list[dict]（每项含 chunk_index/parent_chunk_index/content/to_index）。

    - parent_child：走父子分块，父块 to_index=False，子块 to_index=True。
    - 其它方式：普通分块，全部 to_index=True、parent_chunk_index=-1。
    """
    if chunk_method == "parent_child":
        return chunk_parent_child(content, parent_size=chunk_size, child_size=max(200, chunk_size // 3))
    texts = chunk_text(content, chunk_size, chunk_method)
    return [{"chunk_index": i, "parent_chunk_index": -1, "content": t, "to_index": True} for i, t in enumerate(texts)]


# ─────────────────────── 分割方式推荐 ───────────────────────

_CHUNK_METHODS = {"paragraph", "fixed", "markdown", "parent_child"}

_RECOMMEND_PROMPT = """你是文档切块策略分析助手。请分析下面这份文档正文的结构特征（是否有 Markdown 标题、段落结构是否清晰、平均段落长度、是否需要大上下文父子分块），从以下 4 种分割方式中选择最合适的一种：
- paragraph：段落聚合切块（适合结构清晰、按空行分段的普通文本）
- fixed：固定长度切块（适合无明显段落结构的连续文本）
- markdown：Markdown 标题切段（适合含多级 # 标题的 Markdown 文档）
- parent_child：父子分块（适合需要大上下文、子块检索父块返回的长文档）

只输出一个 JSON 对象，不要输出任何其它文字：
{{"method": "...", "reason": "...", "chunk_size": <正整数>}}

文档正文：
{content}
"""


def _extract_json(text: str) -> dict | None:
    """从 LLM 返回文本中提取第一个 JSON 对象。容忍反引号围栏或前后缀文字。"""
    if not text:
        return None
    # 去掉 ```json ... ``` 反引号围栏
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1)
    else:
        # 提取第一个 { ... }（括号匹配，容忍嵌套），否则放弃
        start = text.find("{")
        if start == -1:
            return None
        depth = 0
        for i in range(start, len(text)):
            ch = text[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    text = text[start:i + 1]
                    break
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None


async def recommend_chunk_method(content: str) -> dict:
    """调用 LLM 推荐分割方式，返回 {"method", "reason", "chunk_size"}。失败降级 paragraph。

    确定性优先：LLM 只做推荐，实际切块由确定性代码执行；LLM 失败必须降级，绝不抛异常。
    """
    fallback = {"method": "paragraph", "reason": "", "chunk_size": settings.knowledge_chunk_size}
    try:
        snippet = (content or "")[:4000]
        prompt = _RECOMMEND_PROMPT.format(content=snippet)
        from app.agent.llm_client import llm_client
        raw = await llm_client.chat(prompt)
        data = _extract_json(raw)
        if not isinstance(data, dict):
            raise ValueError("LLM 返回无法解析为 JSON 对象")
        method = data.get("method")
        chunk_size = data.get("chunk_size")
        if method not in _CHUNK_METHODS:
            raise ValueError(f"非法分割方式: {method}")
        if not isinstance(chunk_size, int) or isinstance(chunk_size, bool) or chunk_size <= 0:
            raise ValueError(f"非法 chunk_size: {chunk_size}")
        return {
            "method": method,
            "reason": str(data.get("reason") or ""),
            "chunk_size": chunk_size,
        }
    except Exception as e:
        logger.warning(f"分割方式推荐失败，降级 paragraph: {e}")
        return fallback


# ─────────────────────── 知识库 ───────────────────────


async def list_bases(tenant_id: int) -> list[dict]:
    rows = await _execute_read(
        """
        SELECT b.id, b.name, b.description, b.status, b.embedding_model, b.created_at, b.updated_at,
               b.created_by, b.updated_by,
               COALESCE(cu.real_name, '') AS created_by_name,
               COALESCE(uu.real_name, '') AS updated_by_name,
               (SELECT COUNT(*) FROM knowledge_documents d WHERE d.kb_id = b.id AND d.tenant_id = b.tenant_id) AS doc_count,
               (SELECT COUNT(*) FROM faq_pairs f WHERE f.kb_id = b.id AND f.tenant_id = b.tenant_id) AS faq_count,
               (SELECT COUNT(*) FROM knowledge_chunks c WHERE c.kb_id = b.id AND c.tenant_id = b.tenant_id) AS chunk_count
        FROM knowledge_bases b
        LEFT JOIN sys_user cu ON cu.id = b.created_by
        LEFT JOIN sys_user uu ON uu.id = b.updated_by
        WHERE b.tenant_id = :tid
        ORDER BY b.created_at DESC, b.id DESC
        """,
        {"tid": tenant_id},
    )
    for r in rows:
        r["doc_count"] = int(r.get("doc_count") or 0)
        r["faq_count"] = int(r.get("faq_count") or 0)
        r["chunk_count"] = int(r.get("chunk_count") or 0)
    return rows


async def create_base(tenant_id: int, name: str, description: str = "", created_by=None) -> dict:
    name = (name or "").strip()
    if not name:
        raise ValueError("知识库名称不能为空")
    exists = await _execute_read(
        "SELECT id FROM knowledge_bases WHERE tenant_id = :tid AND name = :name LIMIT 1",
        {"tid": tenant_id, "name": name},
    )
    if exists:
        raise ValueError("同名知识库已存在")
    kb_id = await _insert_get_id(
        """
        INSERT INTO knowledge_bases (tenant_id, name, description, status, embedding_model, created_by, updated_by)
        VALUES (:tid, :name, :desc, 'active', :model, :created_by, :created_by)
        """,
        {"tid": tenant_id, "name": name, "desc": description or "",
         "model": settings.embedding_model, "created_by": created_by},
    )
    return {"kb_id": kb_id}


async def get_base(tenant_id: int, kb_id: int) -> dict | None:
    rows = await _execute_read(
        "SELECT * FROM knowledge_bases WHERE tenant_id = :tid AND id = :kid",
        {"tid": tenant_id, "kid": kb_id},
    )
    return rows[0] if rows else None


async def update_base(tenant_id: int, kb_id: int, name=None, description=None, updated_by=None) -> dict | None:
    base = await get_base(tenant_id, kb_id)
    if base is None:
        return None
    sets, params = [], {"tid": tenant_id, "kid": kb_id}
    if name is not None and name.strip():
        sets.append("name = :name")
        params["name"] = name.strip()
    if description is not None:
        sets.append("description = :desc")
        params["desc"] = description
    if updated_by is not None:
        sets.append("updated_by = :updated_by")
        params["updated_by"] = updated_by
    if sets:
        await _execute_write(
            f"UPDATE knowledge_bases SET {', '.join(sets)} WHERE tenant_id = :tid AND id = :kid",
            params,
        )
    return await get_base(tenant_id, kb_id)


async def set_base_status(tenant_id: int, kb_id: int, status: str) -> bool:
    if status not in ("active", "disabled"):
        raise ValueError("非法状态")
    affected = await _execute_write(
        "UPDATE knowledge_bases SET status = :status WHERE tenant_id = :tid AND id = :kid",
        {"status": status, "tid": tenant_id, "kid": kb_id},
    )
    if affected > 0:
        from app.services import faq_cache
        await faq_cache.invalidate_kb(tenant_id, kb_id)
    return affected > 0


async def delete_base(tenant_id: int, kb_id: int) -> bool:
    from app.services import faq_cache
    # 删 Milvus 该知识库全部向量
    await _delete_milvus_by_filter(f"tenant_id == {tenant_id} and kb_id == {kb_id}")
    # 级联删 MySQL 各子表
    await _execute_write("DELETE FROM faq_aliases WHERE tenant_id = :tid AND kb_id = :kid", {"tid": tenant_id, "kid": kb_id})
    await _execute_write("DELETE FROM faq_pairs WHERE tenant_id = :tid AND kb_id = :kid", {"tid": tenant_id, "kid": kb_id})
    await _execute_write("DELETE FROM knowledge_chunks WHERE tenant_id = :tid AND kb_id = :kid", {"tid": tenant_id, "kid": kb_id})
    await _execute_write("DELETE FROM knowledge_documents WHERE tenant_id = :tid AND kb_id = :kid", {"tid": tenant_id, "kid": kb_id})
    # 删图片记录前先取 file_path，随后删磁盘文件（照 delete_document 模式）
    img_rows = await _execute_read(
        "SELECT id, file_path FROM knowledge_images WHERE tenant_id = :tid AND kb_id = :kid",
        {"tid": tenant_id, "kid": kb_id},
    )
    await _execute_write("DELETE FROM knowledge_images WHERE tenant_id = :tid AND kb_id = :kid", {"tid": tenant_id, "kid": kb_id})
    for img in img_rows:
        try:
            os.remove(os.path.join(settings.knowledge_upload_dir, img["file_path"]))
        except OSError:
            pass  # 文件缺失忽略
    affected = await _execute_write("DELETE FROM knowledge_bases WHERE tenant_id = :tid AND id = :kid", {"tid": tenant_id, "kid": kb_id})
    if affected > 0:
        await faq_cache.invalidate_kb(tenant_id, kb_id)
    return affected > 0


# ─────────────────────── 文档 ───────────────────────


async def _index_doc_chunks(tenant_id: int, kb_id: int, doc_id: int, title: str, category: str, chunks: list[dict]) -> None:
    """逐块向量化 + upsert Milvus，成功标记 indexed，失败标记 failed 并记 index_error。

    chunks 为 _build_chunk_rows 的归一结果：to_index=False 的父块跳过向量化，
    直接标记 indexed；to_index=True 的块走向量化 + upsert（vector_id 用全局 chunk_index）。
    """
    failed = 0
    for c in chunks:
        ci = c["chunk_index"]
        content = c["content"]
        if c["to_index"] is False:
            # 父块不入向量库，直接标记为已索引
            await _execute_write(
                "UPDATE knowledge_chunks SET index_status = 'indexed', index_error = '' WHERE doc_id = :doc_id AND chunk_index = :ci",
                {"doc_id": doc_id, "ci": ci},
            )
            continue
        vector_id = f"doc:{tenant_id}:{doc_id}:{ci}"
        try:
            vector = await get_embedding(content, settings.milvus_dim)
            if not _ensure_collection():
                raise RuntimeError("Milvus 集合不可用")
            client = _get_milvus()
            client.upsert(
                collection_name=settings.knowledge_milvus_collection,
                data=[{
                    "pk": vector_id,
                    "tenant_id": tenant_id,
                    "kb_id": kb_id,
                    "source_type": "doc",
                    "source_id": doc_id,
                    "chunk_index": ci,
                    "vector": vector,
                    "title": _safe(title, 512),
                    "content": _safe(content, 8192),
                    "answer": "",
                    "category": _safe(category, 64),
                    "is_active": True,
                }],
            )
            await _execute_write(
                "UPDATE knowledge_chunks SET index_status = 'indexed', index_error = '', vector_id = :vid WHERE doc_id = :doc_id AND chunk_index = :ci",
                {"vid": vector_id, "doc_id": doc_id, "ci": ci},
            )
        except Exception as e:
            failed += 1
            logger.warning(f"文档切片向量化失败（doc={doc_id} chunk={ci}）: {e}")
            await _execute_write(
                "UPDATE knowledge_chunks SET index_status = 'failed', index_error = :err WHERE doc_id = :doc_id AND chunk_index = :ci",
                {"err": str(e)[:500], "doc_id": doc_id, "ci": ci},
            )

    if failed == 0:
        await _execute_write(
            "UPDATE knowledge_documents SET index_status = 'indexed', index_error = '' WHERE id = :doc_id AND tenant_id = :tid",
            {"doc_id": doc_id, "tid": tenant_id},
        )
    else:
        await _execute_write(
            "UPDATE knowledge_documents SET index_status = 'failed', index_error = :err WHERE id = :doc_id AND tenant_id = :tid",
            {"err": f"{failed} 个切片向量化失败", "doc_id": doc_id, "tid": tenant_id},
        )


async def list_documents(tenant_id: int, kb_id: int, page: int = 1, page_size: int = 20,
                         status: str | None = None, category: str | None = None, keyword: str | None = None) -> dict:
    cond = "d.tenant_id = :tid AND d.kb_id = :kid"
    params = {"tid": tenant_id, "kid": kb_id}
    if status:
        cond += " AND d.status = :status"
        params["status"] = status
    if category:
        cond += " AND d.category = :category"
        params["category"] = category
    if keyword:
        cond += " AND d.title LIKE :kw"
        params["kw"] = f"%{keyword}%"

    total = int((await _execute_read(f"SELECT COUNT(*) AS c FROM knowledge_documents d WHERE {cond}", params))[0]["c"])
    offset = (page - 1) * page_size
    items = await _execute_read(
        f"""
        SELECT d.id, d.kb_id, d.title, d.source_type, d.file_name, d.category, d.tags, d.status, d.index_status,
               d.created_at, d.updated_at, d.folder_id, d.file_type, d.chunk_method, d.chunk_size, d.updated_by,
               COALESCE(uu.real_name, '') AS updated_by_name,
               (SELECT COUNT(*) FROM knowledge_chunks c WHERE c.doc_id = d.id AND c.tenant_id = d.tenant_id) AS chunk_count
        FROM knowledge_documents d
        LEFT JOIN sys_user uu ON uu.id = d.updated_by
        WHERE {cond}
        ORDER BY d.id DESC LIMIT :limit OFFSET :offset
        """,
        {**params, "limit": page_size, "offset": offset},
    )
    for r in items:
        r["chunk_count"] = int(r.get("chunk_count") or 0)
    return {"total": total, "items": items}


async def create_document(tenant_id: int, kb_id: int, title: str, content: str, category: str = "",
                          tags: str = "", source_type: str = "text", file_name: str = "", created_by=None,
                          folder_id: int = 0, file_type: str = "", chunk_method: str = "paragraph",
                          chunk_size: int | None = None, visible_roles: str = "") -> dict:
    title = (title or "").strip()
    if not title or not content:
        raise ValueError("文档标题与正文不能为空")
    if folder_id and not await _validate_folder(tenant_id, kb_id, folder_id):
        raise ValueError("所属文件夹不存在")
    use_chunk_size = chunk_size or settings.knowledge_chunk_size
    content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
    doc_id = await _insert_get_id(
        """
        INSERT INTO knowledge_documents (tenant_id, kb_id, folder_id, title, source_type, file_type,
            file_name, content, content_hash, category, tags, visible_roles, chunk_size, chunk_method, status, index_status, created_by)
        VALUES (:tid, :kid, :folder_id, :title, :st, :file_type, :fn, :content, :chash, :category, :tags,
            :visible_roles, :chunk_size, :chunk_method, 'active', 'pending', :created_by)
        """,
        {"tid": tenant_id, "kid": kb_id, "folder_id": folder_id, "title": title, "st": source_type,
         "file_type": file_type, "fn": file_name, "content": content, "chash": content_hash,
         "category": category or "", "tags": tags or "", "visible_roles": visible_roles or "",
         "chunk_size": use_chunk_size, "chunk_method": chunk_method, "created_by": created_by},
    )

    chunks = _build_chunk_rows(content, use_chunk_size, chunk_method)
    for c in chunks:
        await _insert_get_id(
            """
            INSERT INTO knowledge_chunks (tenant_id, kb_id, doc_id, chunk_index, parent_chunk_index, content, content_hash, index_status)
            VALUES (:tid, :kid, :doc_id, :ci, :pci, :content, :chash, 'pending')
            """,
            {"tid": tenant_id, "kid": kb_id, "doc_id": doc_id, "ci": c["chunk_index"],
             "pci": c["parent_chunk_index"], "content": c["content"],
             "chash": hashlib.sha256(c["content"].encode("utf-8")).hexdigest()},
        )

    await _execute_write(
        "UPDATE knowledge_documents SET index_status = 'indexing' WHERE id = :doc_id AND tenant_id = :tid",
        {"doc_id": doc_id, "tid": tenant_id},
    )
    await _index_doc_chunks(tenant_id, kb_id, doc_id, title, category, chunks)
    return {"doc_id": doc_id}


async def get_document(tenant_id: int, kb_id: int, doc_id: int) -> dict | None:
    rows = await _execute_read(
        "SELECT * FROM knowledge_documents WHERE tenant_id = :tid AND kb_id = :kid AND id = :doc_id",
        {"tid": tenant_id, "kid": kb_id, "doc_id": doc_id},
    )
    return rows[0] if rows else None


async def update_document(tenant_id: int, kb_id: int, doc_id: int, title=None, content=None, category=None,
                          tags=None, folder_id=None, file_type=None, updated_by=None,
                          visible_roles: str | None = None) -> dict | None:
    doc = await get_document(tenant_id, kb_id, doc_id)
    if doc is None:
        return None
    sets, params = [], {"tid": tenant_id, "kid": kb_id, "doc_id": doc_id}
    if title is not None and title.strip():
        sets.append("title = :title")
        params["title"] = title.strip()
    if category is not None:
        sets.append("category = :category")
        params["category"] = category
    if tags is not None:
        sets.append("tags = :tags")
        params["tags"] = tags
    if visible_roles is not None:
        sets.append("visible_roles = :visible_roles")
        params["visible_roles"] = visible_roles
    if folder_id is not None:
        if folder_id and not await _validate_folder(tenant_id, kb_id, folder_id):
            raise ValueError("所属文件夹不存在")
        sets.append("folder_id = :folder_id")
        params["folder_id"] = folder_id
    if file_type is not None:
        sets.append("file_type = :file_type")
        params["file_type"] = file_type
    if updated_by is not None:
        sets.append("updated_by = :updated_by")
        params["updated_by"] = updated_by
    if content is not None:
        sets.append("content = :content")
        params["content"] = content
        sets.append("content_hash = :chash")
        params["chash"] = hashlib.sha256(content.encode("utf-8")).hexdigest()
        sets.append("index_status = 'pending'")
    if sets:
        await _execute_write(
            f"UPDATE knowledge_documents SET {', '.join(sets)} WHERE tenant_id = :tid AND kb_id = :kid AND id = :doc_id",
            params,
        )

    if content is not None:
        # 原文变更 → 删旧切片 + 向量，重切块重索引
        await _delete_milvus_by_filter(f"tenant_id == {tenant_id} and kb_id == {kb_id} and source_type == 'doc' and source_id == {doc_id}")
        await _execute_write("DELETE FROM knowledge_chunks WHERE tenant_id = :tid AND kb_id = :kid AND doc_id = :doc_id", params)
        chunk_method = doc.get("chunk_method") or "paragraph"
        chunk_size = doc.get("chunk_size") or settings.knowledge_chunk_size
        chunks = _build_chunk_rows(content, chunk_size, chunk_method)
        for c in chunks:
            await _insert_get_id(
                """
                INSERT INTO knowledge_chunks (tenant_id, kb_id, doc_id, chunk_index, parent_chunk_index, content, content_hash, index_status)
                VALUES (:tid, :kid, :doc_id, :ci, :pci, :content, :chash, 'pending')
                """,
                {"tid": tenant_id, "kid": kb_id, "doc_id": doc_id, "ci": c["chunk_index"],
                 "pci": c["parent_chunk_index"], "content": c["content"],
                 "chash": hashlib.sha256(c["content"].encode("utf-8")).hexdigest()},
            )
        await _execute_write(
            "UPDATE knowledge_documents SET index_status = 'indexing' WHERE id = :doc_id AND tenant_id = :tid",
            {"doc_id": doc_id, "tid": tenant_id},
        )
        await _index_doc_chunks(tenant_id, kb_id, doc_id, doc.get("title", ""), doc.get("category", ""), chunks)

    return await get_document(tenant_id, kb_id, doc_id)


async def set_document_status(tenant_id: int, kb_id: int, doc_id: int, status: str) -> bool:
    if status not in ("active", "disabled"):
        raise ValueError("非法状态")
    affected = await _execute_write(
        "UPDATE knowledge_documents SET status = :status WHERE tenant_id = :tid AND kb_id = :kid AND id = :doc_id",
        {"status": status, "tid": tenant_id, "kid": kb_id, "doc_id": doc_id},
    )
    if affected > 0:
        if status == "disabled":
            # 停用：删除该文档全部向量，检索不再命中
            await _delete_milvus_by_filter(
                f"tenant_id == {tenant_id} and kb_id == {kb_id} and source_type == 'doc' and source_id == {doc_id}"
            )
        else:
            # 启用：重新向量化（内容未变，重新入库恢复可检索）
            await reindex_document(tenant_id, kb_id, doc_id)
    return affected > 0


async def reindex_document(tenant_id: int, kb_id: int, doc_id: int) -> bool:
    doc = await get_document(tenant_id, kb_id, doc_id)
    if doc is None:
        return False
    chunk_method = doc.get("chunk_method") or "paragraph"
    chunk_size = doc.get("chunk_size") or settings.knowledge_chunk_size
    chunks = _build_chunk_rows(doc.get("content") or "", chunk_size, chunk_method)
    if not chunks:
        await _execute_write(
            "UPDATE knowledge_documents SET index_status = 'failed', index_error = '正文为空' WHERE id = :doc_id AND tenant_id = :tid",
            {"doc_id": doc_id, "tid": tenant_id},
        )
        return True
    await _delete_milvus_by_filter(f"tenant_id == {tenant_id} and kb_id == {kb_id} and source_type == 'doc' and source_id == {doc_id}")
    await _execute_write("DELETE FROM knowledge_chunks WHERE tenant_id = :tid AND kb_id = :kid AND doc_id = :doc_id", {"tid": tenant_id, "kid": kb_id, "doc_id": doc_id})
    for c in chunks:
        await _insert_get_id(
            """
            INSERT INTO knowledge_chunks (tenant_id, kb_id, doc_id, chunk_index, parent_chunk_index, content, content_hash, index_status)
            VALUES (:tid, :kid, :doc_id, :ci, :pci, :content, :chash, 'pending')
            """,
            {"tid": tenant_id, "kid": kb_id, "doc_id": doc_id, "ci": c["chunk_index"],
             "pci": c["parent_chunk_index"], "content": c["content"],
             "chash": hashlib.sha256(c["content"].encode("utf-8")).hexdigest()},
        )
    await _execute_write("UPDATE knowledge_documents SET index_status = 'indexing' WHERE id = :doc_id AND tenant_id = :tid", {"doc_id": doc_id, "tid": tenant_id})
    await _index_doc_chunks(tenant_id, kb_id, doc_id, doc.get("title", ""), doc.get("category", ""), chunks)
    return True


async def delete_document(tenant_id: int, kb_id: int, doc_id: int) -> bool:
    # 删除关联图片（向量 + 记录 + 文件）
    img_rows = await _execute_read(
        "SELECT id, file_path FROM knowledge_images WHERE tenant_id = :tid AND kb_id = :kid AND doc_id = :doc_id",
        {"tid": tenant_id, "kid": kb_id, "doc_id": doc_id},
    )
    for img in img_rows:
        await _delete_milvus_by_filter(f"tenant_id == {tenant_id} and kb_id == {kb_id} and source_type == 'image' and source_id == {img['id']}")
    if img_rows:
        await _execute_write(
            "DELETE FROM knowledge_images WHERE tenant_id = :tid AND kb_id = :kid AND doc_id = :doc_id",
            {"tid": tenant_id, "kid": kb_id, "doc_id": doc_id},
        )
    for img in img_rows:
        try:
            os.remove(os.path.join(settings.knowledge_upload_dir, img["file_path"]))
        except OSError:
            pass  # 文件缺失忽略
    await _delete_milvus_by_filter(f"tenant_id == {tenant_id} and kb_id == {kb_id} and source_type == 'doc' and source_id == {doc_id}")
    await _execute_write("DELETE FROM knowledge_chunks WHERE tenant_id = :tid AND kb_id = :kid AND doc_id = :doc_id", {"tid": tenant_id, "kid": kb_id, "doc_id": doc_id})
    affected = await _execute_write(
        "DELETE FROM knowledge_documents WHERE tenant_id = :tid AND kb_id = :kid AND id = :doc_id",
        {"tid": tenant_id, "kid": kb_id, "doc_id": doc_id},
    )
    return affected > 0


# ─────────────────────── FAQ ───────────────────────


async def _index_faq(tenant_id: int, kb_id: int, faq_id: int, question: str, answer: str, category: str) -> None:
    """FAQ 向量化 + upsert Milvus。"""
    vector_id = f"faq:{tenant_id}:{faq_id}"
    try:
        vector = await get_embedding(question, settings.milvus_dim)
        if not _ensure_collection():
            raise RuntimeError("Milvus 集合不可用")
        client = _get_milvus()
        client.upsert(
            collection_name=settings.knowledge_milvus_collection,
            data=[{
                "pk": vector_id,
                "tenant_id": tenant_id,
                "kb_id": kb_id,
                "source_type": "faq",
                "source_id": faq_id,
                "chunk_index": 0,
                "vector": vector,
                "title": _safe(question, 512),
                "content": _safe(question, 8192),
                "answer": _safe(answer, 8192),
                "category": _safe(category, 64),
                "is_active": True,
            }],
        )
        await _execute_write(
            "UPDATE faq_pairs SET index_status = 'indexed', index_error = '', vector_id = :vid WHERE id = :faq_id AND tenant_id = :tid",
            {"vid": vector_id, "faq_id": faq_id, "tid": tenant_id},
        )
    except Exception as e:
        logger.warning(f"FAQ 向量化失败（faq={faq_id}）: {e}")
        await _execute_write(
            "UPDATE faq_pairs SET index_status = 'failed', index_error = :err WHERE id = :faq_id AND tenant_id = :tid",
            {"err": str(e)[:500], "faq_id": faq_id, "tid": tenant_id},
        )


async def list_faqs(tenant_id: int, kb_id: int, page: int = 1, page_size: int = 20,
                    status: str | None = None, keyword: str | None = None) -> dict:
    cond = "f.tenant_id = :tid AND f.kb_id = :kid"
    params = {"tid": tenant_id, "kid": kb_id}
    if status:
        cond += " AND f.status = :status"
        params["status"] = status
    if keyword:
        cond += " AND f.question LIKE :kw"
        params["kw"] = f"%{keyword}%"
    total = int((await _execute_read(f"SELECT COUNT(*) AS c FROM faq_pairs f WHERE {cond}", params))[0]["c"])
    offset = (page - 1) * page_size
    items = await _execute_read(
        f"""
        SELECT f.id, f.kb_id, f.question, f.answer, f.category, f.hit_count, f.status, f.index_status, f.updated_at,
               f.folder_id, f.updated_by,
               COALESCE(uu.real_name, '') AS updated_by_name,
               (SELECT COUNT(*) FROM faq_aliases a WHERE a.faq_id = f.id) AS alias_count
        FROM faq_pairs f
        LEFT JOIN sys_user uu ON uu.id = f.updated_by
        WHERE {cond}
        ORDER BY f.id DESC LIMIT :limit OFFSET :offset
        """,
        {**params, "limit": page_size, "offset": offset},
    )
    for r in items:
        r["alias_count"] = int(r.get("alias_count") or 0)
    return {"total": total, "items": items}


async def _replace_aliases(tenant_id: int, kb_id: int, faq_id: int, aliases: list[str]) -> None:
    await _execute_write(
        "DELETE FROM faq_aliases WHERE tenant_id = :tid AND kb_id = :kid AND faq_id = :faq_id",
        {"tid": tenant_id, "kid": kb_id, "faq_id": faq_id},
    )
    for alias in aliases:
        alias = (alias or "").strip()
        if not alias:
            continue
        await _execute_write(
            """
            INSERT INTO faq_aliases (tenant_id, kb_id, faq_id, alias, normalized_alias)
            VALUES (:tid, :kid, :faq_id, :alias, :nalias)
            """,
            {"tid": tenant_id, "kid": kb_id, "faq_id": faq_id, "alias": alias,
             "nalias": normalize_question(alias)},
        )


async def create_faq(tenant_id: int, kb_id: int, question: str, answer: str, category: str = "",
                     aliases: list[str] | None = None, created_by=None, folder_id: int = 0,
                     visible_roles: str = "") -> dict:
    question = (question or "").strip()
    answer = (answer or "").strip()
    if not question or not answer:
        raise ValueError("标准问与答案不能为空")
    norm = normalize_question(question)
    if folder_id and not await _validate_folder(tenant_id, kb_id, folder_id):
        raise ValueError("所属文件夹不存在")
    faq_id = await _insert_get_id(
        """
        INSERT INTO faq_pairs (tenant_id, kb_id, folder_id, question, normalized_question, answer, category, visible_roles, hit_count, status, index_status, created_by)
        VALUES (:tid, :kid, :folder_id, :question, :norm, :answer, :category, :visible_roles, 0, 'active', 'pending', :created_by)
        """,
        {"tid": tenant_id, "kid": kb_id, "folder_id": folder_id, "question": question, "norm": norm, "answer": answer,
         "category": category or "", "visible_roles": visible_roles or "", "created_by": created_by},
    )
    if aliases:
        await _replace_aliases(tenant_id, kb_id, faq_id, aliases)
    await _index_faq(tenant_id, kb_id, faq_id, question, answer, category)
    return {"faq_id": faq_id}


async def get_faq(tenant_id: int, kb_id: int, faq_id: int) -> dict | None:
    rows = await _execute_read(
        "SELECT * FROM faq_pairs WHERE tenant_id = :tid AND kb_id = :kid AND id = :faq_id",
        {"tid": tenant_id, "kid": kb_id, "faq_id": faq_id},
    )
    if not rows:
        return None
    faq = rows[0]
    alias_rows = await _execute_read(
        "SELECT alias FROM faq_aliases WHERE tenant_id = :tid AND kb_id = :kid AND faq_id = :faq_id ORDER BY id",
        {"tid": tenant_id, "kid": kb_id, "faq_id": faq_id},
    )
    faq["aliases"] = [r["alias"] for r in alias_rows]
    return faq


async def update_faq(tenant_id: int, kb_id: int, faq_id: int, question=None, answer=None, category=None, aliases=None, folder_id=None, updated_by=None, visible_roles: str | None = None) -> dict | None:
    faq = await get_faq(tenant_id, kb_id, faq_id)
    if faq is None:
        return None
    from app.services import faq_cache
    sets, params = [], {"tid": tenant_id, "kid": kb_id, "faq_id": faq_id}
    if question is not None and question.strip():
        sets.append("question = :question")
        params["question"] = question.strip()
        sets.append("normalized_question = :norm")
        params["norm"] = normalize_question(question)
        sets.append("index_status = 'pending'")
    if answer is not None:
        sets.append("answer = :answer")
        params["answer"] = answer
    if category is not None:
        sets.append("category = :category")
        params["category"] = category
    if visible_roles is not None:
        sets.append("visible_roles = :visible_roles")
        params["visible_roles"] = visible_roles
    if folder_id is not None:
        if folder_id and not await _validate_folder(tenant_id, kb_id, folder_id):
            raise ValueError("所属文件夹不存在")
        sets.append("folder_id = :folder_id")
        params["folder_id"] = folder_id
    if updated_by is not None:
        sets.append("updated_by = :updated_by")
        params["updated_by"] = updated_by
    if sets:
        await _execute_write(
            f"UPDATE faq_pairs SET {', '.join(sets)} WHERE tenant_id = :tid AND kb_id = :kid AND id = :faq_id",
            params,
        )
    if aliases is not None:
        await _replace_aliases(tenant_id, kb_id, faq_id, aliases)

    await faq_cache.invalidate_faq(tenant_id, kb_id, faq_id)
    # 内容变更需重向量化（用最新 question/answer）
    updated = await get_faq(tenant_id, kb_id, faq_id)
    if updated is None:
        return None
    await _index_faq(tenant_id, kb_id, faq_id, updated["question"], updated["answer"], updated.get("category", ""))
    return await get_faq(tenant_id, kb_id, faq_id)


async def set_faq_status(tenant_id: int, kb_id: int, faq_id: int, status: str) -> bool:
    if status not in ("active", "disabled"):
        raise ValueError("非法状态")
    affected = await _execute_write(
        "UPDATE faq_pairs SET status = :status WHERE tenant_id = :tid AND kb_id = :kid AND id = :faq_id",
        {"status": status, "tid": tenant_id, "kid": kb_id, "faq_id": faq_id},
    )
    if affected > 0:
        from app.services import faq_cache
        await faq_cache.invalidate_faq(tenant_id, kb_id, faq_id)
        # 停用：删向量；启用：重新向量化
        if status == "disabled":
            await _delete_milvus_by_filter(f"tenant_id == {tenant_id} and kb_id == {kb_id} and source_type == 'faq' and source_id == {faq_id}")
        else:
            faq = await get_faq(tenant_id, kb_id, faq_id)
            if faq:
                await _index_faq(tenant_id, kb_id, faq_id, faq["question"], faq["answer"], faq.get("category", ""))
    return affected > 0


async def reindex_faq(tenant_id: int, kb_id: int, faq_id: int) -> bool:
    faq = await get_faq(tenant_id, kb_id, faq_id)
    if faq is None:
        return False
    await _index_faq(tenant_id, kb_id, faq_id, faq["question"], faq["answer"], faq.get("category", ""))
    return True


async def delete_faq(tenant_id: int, kb_id: int, faq_id: int) -> bool:
    from app.services import faq_cache
    await _delete_milvus_by_filter(f"tenant_id == {tenant_id} and kb_id == {kb_id} and source_type == 'faq' and source_id == {faq_id}")
    await _execute_write("DELETE FROM faq_aliases WHERE tenant_id = :tid AND kb_id = :kid AND faq_id = :faq_id", {"tid": tenant_id, "kid": kb_id, "faq_id": faq_id})
    affected = await _execute_write(
        "DELETE FROM faq_pairs WHERE tenant_id = :tid AND kb_id = :kid AND id = :faq_id",
        {"tid": tenant_id, "kid": kb_id, "faq_id": faq_id},
    )
    if affected > 0:
        await faq_cache.invalidate_faq(tenant_id, kb_id, faq_id)
    return affected > 0


# ─────────────────────── 图片 ───────────────────────

_IMAGE_EXT_MAP = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}


def _mime_ext(mime_type: str) -> str:
    """MIME 类型 → 文件扩展名（未知类型兜底 .jpg）。"""
    return _IMAGE_EXT_MAP.get(mime_type or "", ".jpg")


async def _save_image_file(tenant_id: int, kb_id: int, image_hash: str, ext: str, data: bytes) -> str:
    """保存图片到文件系统，返回相对路径（如 1/2/abc.jpg，正斜杠）。失败抛异常由调用方兜底。"""
    rel_dir = os.path.join(str(tenant_id), str(kb_id))
    abs_dir = os.path.join(settings.knowledge_upload_dir, rel_dir)
    os.makedirs(abs_dir, exist_ok=True)
    rel_path = os.path.join(rel_dir, f"{image_hash}{ext}")
    abs_path = os.path.join(settings.knowledge_upload_dir, rel_path)
    with open(abs_path, "wb") as f:
        f.write(data)
    return rel_path.replace("\\", "/")


async def _index_image(tenant_id: int, kb_id: int, image_id: int, data: bytes,
                       mime_type: str, caption: str) -> None:
    """图片向量化 + upsert Milvus（source_type='image'）。失败标记 failed 不中断。"""
    import base64
    vector_id = f"image:{tenant_id}:{image_id}"
    try:
        vector = await get_embedding(dim=settings.milvus_dim, image_base64=base64.b64encode(data).decode(),
                                     image_mime=mime_type)
        if not _ensure_collection():
            raise RuntimeError("Milvus 集合不可用")
        client = _get_milvus()
        client.upsert(
            collection_name=settings.knowledge_milvus_collection,
            data=[{
                "pk": vector_id,
                "tenant_id": tenant_id,
                "kb_id": kb_id,
                "source_type": "image",
                "source_id": image_id,
                "chunk_index": 0,
                "vector": vector,
                "title": _safe(caption, 512),
                "content": _safe(caption, 8192),
                "answer": "",
                "category": "",
                "is_active": True,
            }],
        )
        await _execute_write(
            "UPDATE knowledge_images SET index_status = 'indexed', index_error = '' WHERE id = :iid AND tenant_id = :tid",
            {"iid": image_id, "tid": tenant_id},
        )
    except Exception as e:
        logger.warning(f"图片向量化失败（image={image_id}）: {e}")
        await _execute_write(
            "UPDATE knowledge_images SET index_status = 'failed', index_error = :err WHERE id = :iid AND tenant_id = :tid",
            {"err": str(e)[:500], "iid": image_id, "tid": tenant_id},
        )


async def create_image(tenant_id: int, kb_id: int, data: bytes, mime_type: str = "image/jpeg",
                       caption: str = "", folder_id: int = 0, doc_id: int | None = None,
                       origin: str = "upload", created_by=None) -> dict:
    """图片入库 + 向量化。SHA256 去重；caption 缺省用文件名。"""
    if folder_id and not await _validate_folder(tenant_id, kb_id, folder_id):
        raise ValueError("所属文件夹不存在")
    image_hash = hashlib.sha256(data).hexdigest()
    exists = await _execute_read(
        "SELECT id FROM knowledge_images WHERE tenant_id = :tid AND kb_id = :kid AND image_hash = :h LIMIT 1",
        {"tid": tenant_id, "kid": kb_id, "h": image_hash},
    )
    if exists:
        return {"image_id": exists[0]["id"], "duplicated": True}

    ext = _mime_ext(mime_type)
    try:
        rel_path = await _save_image_file(tenant_id, kb_id, image_hash, ext, data)
    except OSError as e:
        logger.warning(f"图片写盘失败（kb={kb_id}）: {e}")
        rel_path = ""
    caption = (caption or "").strip() or f"{image_hash}{ext}"

    image_id = await _insert_get_id(
        """
        INSERT INTO knowledge_images (tenant_id, kb_id, folder_id, doc_id, file_path, caption,
            image_hash, mime_type, origin, index_status, created_by)
        VALUES (:tid, :kid, :folder_id, :doc_id, :fp, :caption, :h, :mime, :origin, 'pending', :created_by)
        """,
        {"tid": tenant_id, "kid": kb_id, "folder_id": folder_id, "doc_id": doc_id,
         "fp": rel_path, "caption": caption, "h": image_hash, "mime": mime_type,
         "origin": origin, "created_by": created_by},
    )
    await _index_image(tenant_id, kb_id, image_id, data, mime_type, caption)
    return {"image_id": image_id, "duplicated": False}


async def list_images(tenant_id: int, kb_id: int, page: int = 1, page_size: int = 50,
                      folder_id: int | None = None, keyword: str | None = None) -> dict:
    """图片列表（分页），支持按文件夹/标题过滤。"""
    cond = "tenant_id = :tid AND kb_id = :kid"
    params = {"tid": tenant_id, "kid": kb_id}
    if folder_id is not None:
        cond += " AND folder_id = :fid"
        params["fid"] = folder_id
    if keyword:
        cond += " AND caption LIKE :kw"
        params["kw"] = f"%{keyword}%"
    total = int((await _execute_read(f"SELECT COUNT(*) AS c FROM knowledge_images WHERE {cond}", params))[0]["c"])
    offset = (page - 1) * page_size
    items = await _execute_read(
        f"""
        SELECT id, kb_id, folder_id, doc_id, file_path, caption, image_hash, mime_type, origin, index_status, created_at
        FROM knowledge_images WHERE {cond}
        ORDER BY id DESC LIMIT :limit OFFSET :offset
        """,
        {**params, "limit": page_size, "offset": offset},
    )
    return {"total": total, "items": items}


async def delete_image(tenant_id: int, kb_id: int, image_id: int) -> bool:
    """删除单张图片：Milvus 向量 + MySQL 记录 + 磁盘文件。"""
    rows = await _execute_read(
        "SELECT id, file_path FROM knowledge_images WHERE tenant_id = :tid AND kb_id = :kid AND id = :iid LIMIT 1",
        {"tid": tenant_id, "kid": kb_id, "iid": image_id},
    )
    if not rows:
        return False
    file_path = rows[0]["file_path"] or ""
    await _delete_milvus_by_filter(
        f"tenant_id == {tenant_id} and kb_id == {kb_id} and source_type == 'image' and source_id == {image_id}"
    )
    await _execute_write(
        "DELETE FROM knowledge_images WHERE tenant_id = :tid AND kb_id = :kid AND id = :iid",
        {"tid": tenant_id, "kid": kb_id, "iid": image_id},
    )
    if file_path:
        try:
            os.remove(os.path.join(settings.knowledge_upload_dir, file_path))
        except OSError:
            pass  # 文件缺失忽略
    return True


# ─────────────────────── 文件夹 ───────────────────────


async def list_folders(tenant_id: int, kb_id: int) -> list[dict]:
    """返回该知识库全部文件夹（平铺列表，前端据此组装树）。"""
    rows = await _execute_read(
        "SELECT id, parent_id, name, sort_order, created_at FROM knowledge_folders "
        "WHERE tenant_id = :tid AND kb_id = :kid ORDER BY parent_id, sort_order, id",
        {"tid": tenant_id, "kid": kb_id},
    )
    return rows


async def _validate_folder(tenant_id: int, kb_id: int, folder_id: int) -> bool:
    """校验 folder_id 属于该租户该知识库；folder_id=0（根）总是合法。"""
    if not folder_id:
        return True
    rows = await _execute_read(
        "SELECT id FROM knowledge_folders WHERE tenant_id = :tid AND kb_id = :kid AND id = :fid LIMIT 1",
        {"tid": tenant_id, "kid": kb_id, "fid": folder_id},
    )
    return bool(rows)


async def create_folder(tenant_id: int, kb_id: int, name: str, parent_id: int = 0, created_by=None) -> dict:
    """创建文件夹。name 不能为空；parent_id 非 0 时父文件夹必须存在且同属该知识库。"""
    name = (name or "").strip()
    if not name:
        raise ValueError("文件夹名称不能为空")
    if parent_id:
        parent = await _execute_read(
            "SELECT id FROM knowledge_folders WHERE tenant_id = :tid AND kb_id = :kid AND id = :pid LIMIT 1",
            {"tid": tenant_id, "kid": kb_id, "pid": parent_id},
        )
        if not parent:
            raise ValueError("父文件夹不存在")
    folder_id = await _insert_get_id(
        "INSERT INTO knowledge_folders (tenant_id, kb_id, parent_id, name, created_by) "
        "VALUES (:tid, :kid, :pid, :name, :created_by)",
        {"tid": tenant_id, "kid": kb_id, "pid": parent_id, "name": name, "created_by": created_by},
    )
    return {"folder_id": folder_id}


async def update_folder(tenant_id: int, kb_id: int, folder_id: int, name=None) -> bool:
    """重命名文件夹。"""
    if not name or not name.strip():
        raise ValueError("文件夹名称不能为空")
    affected = await _execute_write(
        "UPDATE knowledge_folders SET name = :name WHERE tenant_id = :tid AND kb_id = :kid AND id = :fid",
        {"name": name.strip(), "tid": tenant_id, "kid": kb_id, "fid": folder_id},
    )
    return affected > 0


async def delete_folder(tenant_id: int, kb_id: int, folder_id: int) -> dict:
    """删除文件夹：仅当无子文件夹且无文档/FAQ 时允许。返回 {deleted, reason}。"""
    children = await _execute_read(
        "SELECT id FROM knowledge_folders WHERE tenant_id = :tid AND kb_id = :kid AND parent_id = :fid LIMIT 1",
        {"tid": tenant_id, "kid": kb_id, "fid": folder_id},
    )
    if children:
        return {"deleted": False, "reason": "存在子文件夹，请先删除子文件夹"}
    doc = await _execute_read(
        "SELECT id FROM knowledge_documents WHERE tenant_id = :tid AND kb_id = :kid AND folder_id = :fid LIMIT 1",
        {"tid": tenant_id, "kid": kb_id, "fid": folder_id},
    )
    if doc:
        return {"deleted": False, "reason": "文件夹下存在文档，请先移出"}
    faq = await _execute_read(
        "SELECT id FROM faq_pairs WHERE tenant_id = :tid AND kb_id = :kid AND folder_id = :fid LIMIT 1",
        {"tid": tenant_id, "kid": kb_id, "fid": folder_id},
    )
    if faq:
        return {"deleted": False, "reason": "文件夹下存在 FAQ，请先移出"}
    img = await _execute_read(
        "SELECT id FROM knowledge_images WHERE tenant_id = :tid AND kb_id = :kid AND folder_id = :fid LIMIT 1",
        {"tid": tenant_id, "kid": kb_id, "fid": folder_id},
    )
    if img:
        return {"deleted": False, "reason": "文件夹下存在图片，请先移出"}
    affected = await _execute_write(
        "DELETE FROM knowledge_folders WHERE tenant_id = :tid AND kb_id = :kid AND id = :fid",
        {"tid": tenant_id, "kid": kb_id, "fid": folder_id},
    )
    return {"deleted": affected > 0, "reason": ""}


# ─────────────────────── 分类 ───────────────────────


async def list_categories(tenant_id: int, kb_id: int) -> list[str]:
    doc_rows = await _execute_read(
        "SELECT DISTINCT category FROM knowledge_documents WHERE tenant_id = :tid AND kb_id = :kid AND category != ''",
        {"tid": tenant_id, "kid": kb_id},
    )
    faq_rows = await _execute_read(
        "SELECT DISTINCT category FROM faq_pairs WHERE tenant_id = :tid AND kb_id = :kid AND category != ''",
        {"tid": tenant_id, "kid": kb_id},
    )
    cats = sorted({r["category"] for r in doc_rows + faq_rows})
    return cats


# ─────────────────────── 检索（统一入口） ───────────────────────


async def _folder_path(tenant_id: int, folder_id: int) -> str:
    """递归拼接文件夹路径（如 采购/退货）。folder_id=0 返回空字符串。"""
    if not folder_id:
        return ""
    path = []
    fid = folder_id
    seen = set()
    while fid and fid not in seen:
        seen.add(fid)
        rows = await _execute_read(
            "SELECT parent_id, name FROM knowledge_folders WHERE tenant_id = :tid AND id = :fid LIMIT 1",
            {"tid": tenant_id, "fid": fid},
        )
        if not rows:
            break
        path.append(rows[0]["name"])
        fid = rows[0]["parent_id"]
    return "/".join(reversed(path))


async def _resolve_source_meta(tenant_id: int, chunk: dict) -> dict:
    """根据 source_type/source_id 反查 MySQL，补齐引用来源元信息。"""
    source_type = chunk.get("source_type")
    source_id = chunk.get("source_id")
    meta = {"file_type": "", "file_name": "", "folder_path": ""}
    if source_type == "doc":
        rows = await _execute_read(
            "SELECT file_type, file_name, folder_id FROM knowledge_documents WHERE tenant_id = :tid AND id = :sid LIMIT 1",
            {"tid": tenant_id, "sid": source_id},
        )
        if rows:
            meta["file_type"] = rows[0].get("file_type", "")
            meta["file_name"] = rows[0].get("file_name", "")
            meta["folder_path"] = await _folder_path(tenant_id, rows[0].get("folder_id", 0))
    elif source_type == "faq":
        rows = await _execute_read(
            "SELECT folder_id FROM faq_pairs WHERE tenant_id = :tid AND id = :sid LIMIT 1",
            {"tid": tenant_id, "sid": source_id},
        )
        if rows:
            meta["folder_path"] = await _folder_path(tenant_id, rows[0].get("folder_id", 0))
    return meta


async def _expand_to_parent(tenant_id: int, chunk: dict) -> dict:
    """父子分块：命中子块时用父块内容替换（子块检索、父块返回）。非 doc 或非子块原样返回。"""
    try:
        if chunk.get("source_type") != "doc":
            return chunk
        doc_id = chunk.get("source_id")
        ci = chunk.get("chunk_index")
        if doc_id is None or ci is None:
            return chunk
        rows = await _execute_read(
            "SELECT parent_chunk_index FROM knowledge_chunks "
            "WHERE tenant_id = :tid AND doc_id = :doc_id AND chunk_index = :ci LIMIT 1",
            {"tid": tenant_id, "doc_id": doc_id, "ci": ci},
        )
        if not rows:
            return chunk
        pci = rows[0].get("parent_chunk_index")
        if pci is None or pci < 0:
            return chunk
        parent_rows = await _execute_read(
            "SELECT content FROM knowledge_chunks "
            "WHERE tenant_id = :tid AND doc_id = :doc_id AND chunk_index = :pci LIMIT 1",
            {"tid": tenant_id, "doc_id": doc_id, "pci": pci},
        )
        if parent_rows:
            chunk["content"] = parent_rows[0].get("content", "")
            chunk["parent_content"] = True
    except Exception:
        logger.warning("父子块展开失败，降级为原样返回", exc_info=True)
    return chunk


def _build_filter(tenant_id: int, kb_ids: list[int] | None, source_type: str | None = None,
                  source_types: list[str] | None = None) -> str:
    """构造 Milvus filter 表达式（仅内部调用，绝不让调用方传原始 filter）。"""
    parts = [f"tenant_id == {tenant_id}", "is_active == true"]
    if kb_ids:
        ids_str = ", ".join(str(k) for k in kb_ids)
        parts.append(f"kb_id in [{ids_str}]")
    if source_types:
        types_str = ", ".join(f'"{t}"' for t in source_types)
        parts.append(f"source_type in [{types_str}]")
    elif source_type:
        parts.append(f'source_type == "{source_type}"')
    return " and ".join(parts)


async def _resolve_kb_ids(tenant_id: int, kb_ids: list[int] | None) -> list[int]:
    if kb_ids:
        return [k for k in kb_ids if k]
    rows = await _execute_read(
        "SELECT id FROM knowledge_bases WHERE tenant_id = :tid AND status = 'active'",
        {"tid": tenant_id},
    )
    return [int(r["id"]) for r in rows]


async def _faq_exact_recall(tenant_id: int, kb_id: int, norm: str) -> dict | None:
    """FAQ 三级精确召回（Redis 热点 → 标准问 → 别名）。命中返回 exact dict，否则 None。"""
    from app.services import faq_cache

    version = await faq_cache.get_kb_version(tenant_id, kb_id)
    hot = await faq_cache.get_hot_faq(tenant_id, kb_id, version, faq_cache.question_hash(norm))
    if hot:
        await faq_cache.record_hit(tenant_id, kb_id, hot.get("id"))
        return {"match_type": "faq_exact", "faq_id": hot.get("id"), "question": hot.get("question", ""),
                "answer": hot.get("answer", ""), "category": hot.get("category", ""), "kb_id": kb_id}

    # 标准问精确匹配
    rows = await _execute_read(
        "SELECT id, question, answer, category FROM faq_pairs WHERE tenant_id = :tid AND kb_id = :kid AND status = 'active' AND normalized_question = :norm LIMIT 1",
        {"tid": tenant_id, "kid": kb_id, "norm": norm},
    )
    if rows:
        faq = rows[0]
        await faq_cache.record_hit(tenant_id, kb_id, faq["id"])
        await _execute_write("UPDATE faq_pairs SET hit_count = hit_count + 1 WHERE id = :fid", {"fid": faq["id"]})
        if await faq_cache.get_monthly_hit(tenant_id, kb_id, faq["id"]) >= settings.knowledge_faq_hot_threshold:
            await faq_cache.set_hot_faq(tenant_id, kb_id, version, faq, faq_cache.question_hash(norm))
        return {"match_type": "faq_exact", "faq_id": faq["id"], "question": faq["question"],
                "answer": faq["answer"], "category": faq.get("category", ""), "kb_id": kb_id}

    # 别名精确匹配
    alias_rows = await _execute_read(
        """
        SELECT f.id, f.question, f.answer, f.category
        FROM faq_aliases a JOIN faq_pairs f ON f.id = a.faq_id AND f.kb_id = a.kb_id AND f.tenant_id = a.tenant_id
        WHERE a.tenant_id = :tid AND a.kb_id = :kid AND a.normalized_alias = :norm AND f.status = 'active'
        LIMIT 1
        """,
        {"tid": tenant_id, "kid": kb_id, "norm": norm},
    )
    if alias_rows:
        faq = alias_rows[0]
        await faq_cache.record_hit(tenant_id, kb_id, faq["id"])
        await _execute_write("UPDATE faq_pairs SET hit_count = hit_count + 1 WHERE id = :fid", {"fid": faq["id"]})
        return {"match_type": "faq_alias", "faq_id": faq["id"], "question": faq["question"],
                "answer": faq["answer"], "category": faq.get("category", ""), "kb_id": kb_id}

    return None


def _parse_roles(visible_roles: str | None) -> set[str]:
    """逗号分隔的 role_code 解析为去空 set；空/None 返回空 set。"""
    if not visible_roles:
        return set()
    return {r.strip() for r in visible_roles.split(",") if r.strip()}


def _is_visible(user_roles: list[str] | None, is_super_admin: bool,
                visible_roles: str | None) -> bool:
    """判断文档/FAQ 对当前用户是否可见。

    - user_roles 为 None 表示调用方未启用鉴权（如管理端），一律可见；
    - is_super_admin 全可见；
    - visible_roles 为空 = 未标记 = 全可见（默认策略）；
    - 否则要求 user_roles 与 visible_roles 有交集。
    """
    if user_roles is None or is_super_admin:
        return True
    allowed = _parse_roles(visible_roles)
    if not allowed:
        return True
    return bool(set(user_roles) & allowed)


async def _load_visible_roles_map(tenant_id: int, entries: list[tuple[str, int]]) -> dict:
    """批量反查 (source_type, source_id) 的可见角色，返回 {(source_type, source_id): visible_roles}。

    doc 查 knowledge_documents，faq 查 faq_pairs；其他类型无此列，视为全可见（缺省不返回）。
    """
    doc_ids = [sid for st, sid in entries if st == "doc"]
    faq_ids = [sid for st, sid in entries if st == "faq"]
    result: dict = {}
    if doc_ids:
        ids = ", ".join(str(i) for i in doc_ids)
        rows = await _execute_read(
            f"SELECT id, visible_roles FROM knowledge_documents WHERE tenant_id = :tid AND id IN ({ids})",
            {"tid": tenant_id},
        )
        for r in rows:
            result[("doc", int(r["id"]))] = r.get("visible_roles", "")
    if faq_ids:
        ids = ", ".join(str(i) for i in faq_ids)
        rows = await _execute_read(
            f"SELECT id, visible_roles FROM faq_pairs WHERE tenant_id = :tid AND id IN ({ids})",
            {"tid": tenant_id},
        )
        for r in rows:
            result[("faq", int(r["id"]))] = r.get("visible_roles", "")
    return result


async def search(query: str, tenant_id: int, kb_ids: list[int] | None = None,
                 source_type: str | None = None, top_k: int = 5,
                 roles: list[str] | None = None, is_super_admin: bool = False) -> dict:
    """统一检索：FAQ 三级精确召回 → Milvus 向量召回。全程异常兜底。"""
    if not tenant_id:
        return {"status": "error", "exact": None, "chunks": [], "message": "缺少租户上下文"}
    if not query or not query.strip():
        return {"status": "ok", "exact": None, "chunks": []}

    kb_ids = await _resolve_kb_ids(tenant_id, kb_ids)
    if not kb_ids:
        return {"status": "ok", "exact": None, "chunks": []}

    norm = normalize_question(query)

    # 1. FAQ 精确召回（仅当未限定 doc 类型时）
    if source_type in (None, "faq"):
        for kb_id in kb_ids:
            exact = await _faq_exact_recall(tenant_id, kb_id, norm)
            if not exact:
                continue
            # 角色鉴权：命中 FAQ 反查可见角色，无权则跳过该 kb 继续找下一个
            if roles is not None:
                faq_rows = await _execute_read(
                    "SELECT visible_roles FROM faq_pairs WHERE tenant_id = :tid AND id = :fid LIMIT 1",
                    {"tid": tenant_id, "fid": exact.get("faq_id")},
                )
                visible = faq_rows[0].get("visible_roles", "") if faq_rows else ""
                if not _is_visible(roles, is_super_admin, visible):
                    continue
            return {"status": "ok", "exact": exact, "chunks": []}

    # 2. Milvus 向量粗召回（扩大到 top_k * 2，供 rerank 精排）
    chunks = []
    try:
        vector = await get_embedding(query, settings.milvus_dim)
        if not _ensure_collection():
            raise RuntimeError("Milvus 集合不可用")
        client = _get_milvus()
        filter_expr = _build_filter(tenant_id, kb_ids, source_type)
        recall_k = max(top_k * 2, top_k)
        results = client.search(
            collection_name=settings.knowledge_milvus_collection,
            data=[vector],
            limit=recall_k,
            filter=filter_expr,
            output_fields=["source_type", "source_id", "kb_id", "chunk_index", "title", "content", "answer", "category"],
        )
        raw_chunks = []
        for hit in results[0]:
            entity = hit.get("entity", {})
            raw_chunks.append({
                "source_type": entity.get("source_type"),
                "source_id": entity.get("source_id"),
                "kb_id": entity.get("kb_id"),
                "chunk_index": entity.get("chunk_index"),
                "title": entity.get("title", ""),
                "content": entity.get("content", ""),
                "answer": entity.get("answer", ""),
                "category": entity.get("category", ""),
                "score": float(hit.get("distance", 0)),
            })

        # 角色鉴权：批量反查可见角色，过滤无权 chunk（未启用鉴权 roles=None 时跳过）
        if roles is not None and raw_chunks:
            vr_map = await _load_visible_roles_map(
                tenant_id,
                [(c.get("source_type"), c.get("source_id")) for c in raw_chunks],
            )
            raw_chunks = [
                c for c in raw_chunks
                if _is_visible(roles, is_super_admin, vr_map.get((c.get("source_type"), c.get("source_id")), ""))
            ]

        # 3. rerank 精排（不可用则保留 Milvus 距离排序）
        rerank_scores = await rerank(query, [c["content"] for c in raw_chunks])
        if rerank_scores is not None and len(rerank_scores) == len(raw_chunks):
            for c, s in zip(raw_chunks, rerank_scores):
                c["score"] = s
            raw_chunks.sort(key=lambda c: c["score"], reverse=True)

        # 4. 溯源组装 + 取前 top_k
        top = raw_chunks[:top_k]
        for c in top:
            await _expand_to_parent(tenant_id, c)
            c["source"] = await _resolve_source_meta(tenant_id, c)
        chunks = top
    except Exception as e:
        logger.warning(f"向量检索失败: {e}")
        chunks = []

    return {"status": "ok", "exact": None, "chunks": chunks}


async def search_images(tenant_id: int, kb_ids: list[int] | None = None, query: str = "",
                        image_base64: str = "", image_mime: str = "image/jpeg",
                        mode: str = "text_to_image", top_k: int = 5) -> dict:
    """图片检索（三种方向，图片与文本向量同集合对齐检索）。

    mode:
        text_to_image   文本向量 → 搜 source_type=image（文搜图）
        image_to_image  图片向量 → 搜 source_type=image（图搜图）
        image_to_text   图片向量 → 搜 source_type in (doc, faq)（图搜文）
    """
    if not tenant_id:
        return {"status": "error", "chunks": [], "message": "缺少租户上下文"}

    kb_ids = await _resolve_kb_ids(tenant_id, kb_ids)
    if not kb_ids:
        return {"status": "ok", "chunks": []}

    # 确定输入向量与 source_type 过滤
    if mode == "image_to_text":
        source_types = ["doc", "faq"]
        vector = await get_embedding(dim=settings.milvus_dim, image_base64=image_base64, image_mime=image_mime)
    else:
        source_types = ["image"]
        if image_base64:
            vector = await get_embedding(dim=settings.milvus_dim, image_base64=image_base64, image_mime=image_mime)
        else:
            vector = await get_embedding(query, settings.milvus_dim)

    chunks = []
    try:
        if not _ensure_collection():
            raise RuntimeError("Milvus 集合不可用")
        client = _get_milvus()
        filter_expr = _build_filter(tenant_id, kb_ids, source_types=source_types)
        results = client.search(
            collection_name=settings.knowledge_milvus_collection,
            data=[vector],
            limit=top_k,
            filter=filter_expr,
            output_fields=["source_type", "source_id", "kb_id", "chunk_index", "title", "content", "answer", "category"],
        )
        raw_chunks = []
        for hit in results[0]:
            entity = hit.get("entity", {})
            raw_chunks.append({
                "source_type": entity.get("source_type"),
                "source_id": entity.get("source_id"),
                "kb_id": entity.get("kb_id"),
                "chunk_index": entity.get("chunk_index"),
                "title": entity.get("title", ""),
                "content": entity.get("content", ""),
                "answer": entity.get("answer", ""),
                "category": entity.get("category", ""),
                "score": float(hit.get("distance", 0)),
            })

        for c in raw_chunks:
            await _expand_to_parent(tenant_id, c)
            meta = await _resolve_source_meta(tenant_id, c)
            if c["source_type"] == "image":
                rows = await _execute_read(
                    "SELECT file_path FROM knowledge_images WHERE tenant_id = :tid AND id = :sid LIMIT 1",
                    {"tid": tenant_id, "sid": c["source_id"]},
                )
                meta["file_path"] = rows[0]["file_path"] if rows else ""
            c["source"] = meta
        chunks = raw_chunks
    except Exception as e:
        logger.warning(f"图片检索失败: {e}")
        chunks = []

    return {"status": "ok", "chunks": chunks}


async def evict_cold_faqs() -> dict:
    """月度 FAQ 热点淘汰：上月命中 < 阈值的 FAQ 降级出热点缓存（MySQL 记录保留）。

    数据分层：只动 Redis 热点缓存，绝不动 MySQL 事实源。
    """
    from app.services import faq_cache
    last_month = faq_cache.previous_month()
    rows = await _execute_read(
        "SELECT tenant_id, kb_id, id FROM faq_pairs WHERE status = 'active'",
    )
    evicted = 0
    for r in rows:
        hits = await faq_cache.get_monthly_hit(r["tenant_id"], r["kb_id"], r["id"], last_month)
        if hits < settings.knowledge_faq_hot_threshold:
            await faq_cache.invalidate_faq(r["tenant_id"], r["kb_id"], r["id"])
            evicted += 1
    logger.info(f"FAQ 热点淘汰完成：检查 {len(rows)} 个，淘汰 {evicted} 个（{last_month}）")
    return {"evicted": evicted, "checked": len(rows), "month": last_month}
