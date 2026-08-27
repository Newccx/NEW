"""Embedding 向量化工具

调用远程 Embedding API 将文本转为向量（模块级函数，供知识库服务复用）。
Embedding API 未配置或调用失败时返回零向量占位，绝不抛异常中断主链路。
"""

import logging

import httpx

from app.config import settings

logger = logging.getLogger(__name__)


async def get_embedding(text: str = "", dim: int = 1024, image_base64: str = "",
                        image_mime: str = "image/jpeg") -> list[float]:
    """调用 Embedding API 将文本或图片转为向量（模块级，供知识库服务复用）

    Args:
        text: 待向量化文本
        dim: 返回向量维度（未配置/失败时返回该维度零向量）
        image_base64: 图片 base64（非空时走多模态图片向量化，忽略 text）
        image_mime: 图片 MIME 类型（如 image/png）

    Returns:
        list[float]: 向量
    """
    api_url = settings.embedding_api_url
    api_key = settings.embedding_api_key
    model = settings.embedding_model

    if not api_url or not api_key:
        logger.warning("Embedding API 未配置，使用零向量占位")
        return [0.0] * dim

    # 组装输入：图片走多模态 data URL，否则用文本
    if image_base64:
        input_payload = {"type": "image_url", "image_url": {"url": f"data:{image_mime};base64,{image_base64}"}}
    else:
        input_payload = text

    try:
        import httpx
        async with httpx.AsyncClient() as client:
            response = await client.post(
                api_url,
                json={"model": model, "input": input_payload, "encoding_format": "float"},
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                timeout=30,
            )
            if response.status_code == 200:
                data = response.json()
                embedding = data.get("data", [{}])[0].get("embedding", [])
                if embedding:
                    return embedding
            logger.warning(f"Embedding API 返回异常: {response.status_code}")
    except Exception as e:
        logger.warning(f"Embedding API 调用失败: {e}")

    return [0.0] * dim


async def rerank(query: str, documents: list[str]) -> list[float] | None:
    """调用 Rerank API 对候选文档精排，返回相关性分数（0~1）。

    Args:
        query: 查询文本
        documents: 候选文本列表

    Returns:
        与 documents 等长的分数列表；未配置/调用失败返回 None（调用方据此降级为 Milvus 距离排序）。
    """
    api_url = settings.rerank_api_url
    api_key = settings.rerank_api_key
    model = settings.rerank_model

    if not api_url or not api_key or not documents:
        return None

    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                api_url,
                json={"model": model, "query": query, "documents": documents},
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                timeout=30,
            )
            if response.status_code == 200:
                data = response.json()
                results = sorted(data.get("results", []), key=lambda x: x.get("index", 0))
                scores = [float(item.get("relevance_score", 0.0)) for item in results]
                if len(scores) == len(documents):
                    return scores
            logger.warning(f"Rerank API 返回异常: {response.status_code}")
    except Exception as e:
        logger.warning(f"Rerank API 调用失败: {e}")

    return None
