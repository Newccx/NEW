"""图片检索单元测试（monkeypatch Milvus/embedding/溯源）"""

import asyncio
from app.services import knowledge_service


def test_build_filter_source_types():
    expr = knowledge_service._build_filter(1, [2, 3], source_types=["doc", "faq"])
    assert "source_type in [\"doc\", \"faq\"]" in expr


def test_search_images_text_to_image(monkeypatch):
    """文搜图：文本向量 → 搜 image"""
    async def fake_resolve(tid, kb_ids):
        return [1]
    async def fake_embedding(text="", dim=1024, image_base64="", image_mime="image/jpeg"):
        return [0.1] * dim
    async def fake_meta(tid, chunk):
        return {"file_type": "", "file_name": "", "folder_path": ""}
    def fake_ensure():
        return True

    class FakeHit:
        def __init__(self, e):
            self._e = e
        def get(self, k, d=None):
            return {"entity": self._e}.get(k, d)
    class FakeResults:
        def __getitem__(self, i):
            return [FakeHit({"source_type": "image", "source_id": 5, "kb_id": 1,
                             "chunk_index": 0, "title": "图", "content": "采购单",
                             "answer": "", "category": "", "score": 0.9})]
    class FakeClient:
        def __init__(self):
            self.kwargs = None
        def search(self, **kwargs):
            self.kwargs = kwargs
            return FakeResults()

    async def fake_img_read(sql, params=None):
        return [{"file_path": "1/1/abc.jpg", "caption": "采购单"}]

    monkeypatch.setattr(knowledge_service, "_resolve_kb_ids", fake_resolve)
    monkeypatch.setattr(knowledge_service, "get_embedding", fake_embedding)
    monkeypatch.setattr(knowledge_service, "_resolve_source_meta", fake_meta)
    monkeypatch.setattr(knowledge_service, "_ensure_collection", fake_ensure)
    fake_client = FakeClient()
    monkeypatch.setattr(knowledge_service, "_get_milvus", lambda: fake_client)
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_img_read)

    result = asyncio.run(knowledge_service.search_images(1, query="采购单", mode="text_to_image"))
    assert "source_type in [\"image\"]" in fake_client.kwargs["filter"]
    assert result["chunks"][0]["source"]["file_path"] == "1/1/abc.jpg"


def test_search_images_image_to_text(monkeypatch):
    """图搜文：图片向量 → 搜 doc/faq"""
    async def fake_resolve(tid, kb_ids):
        return [1]
    async def fake_embedding(text="", dim=1024, image_base64="", image_mime="image/jpeg"):
        return [0.2] * dim
    async def fake_meta(tid, chunk):
        return {"file_type": "docx", "file_name": "a.docx", "folder_path": "采购"}
    def fake_ensure():
        return True

    class FakeHit:
        def __init__(self, e):
            self._e = e
        def get(self, k, d=None):
            return {"entity": self._e}.get(k, d)
    class FakeResults:
        def __getitem__(self, i):
            return [FakeHit({"source_type": "doc", "source_id": 3, "kb_id": 1,
                             "chunk_index": 2, "title": "t", "content": "退货流程",
                             "answer": "", "category": "", "score": 0.7})]
    class FakeClient:
        def __init__(self):
            self.kwargs = None
        def search(self, **kwargs):
            self.kwargs = kwargs
            return FakeResults()

    monkeypatch.setattr(knowledge_service, "_resolve_kb_ids", fake_resolve)
    monkeypatch.setattr(knowledge_service, "get_embedding", fake_embedding)
    monkeypatch.setattr(knowledge_service, "_resolve_source_meta", fake_meta)
    monkeypatch.setattr(knowledge_service, "_ensure_collection", fake_ensure)
    fake_client = FakeClient()
    monkeypatch.setattr(knowledge_service, "_get_milvus", lambda: fake_client)

    result = asyncio.run(knowledge_service.search_images(1, image_base64="xx", mode="image_to_text"))
    assert "source_type in [\"doc\", \"faq\"]" in fake_client.kwargs["filter"]
    assert result["chunks"][0]["source"]["file_type"] == "docx"


def test_search_images_image_to_image(monkeypatch):
    """图搜图：图片向量 → 搜 image（image_base64 走图片向量分支）"""
    async def fake_resolve(tid, kb_ids):
        return [1]
    captured = {}
    async def fake_embedding(text="", dim=1024, image_base64="", image_mime="image/jpeg"):
        captured["image_base64"] = image_base64
        return [0.3] * dim
    async def fake_meta(tid, chunk):
        return {"file_type": "", "file_name": "", "folder_path": ""}
    def fake_ensure():
        return True

    class FakeHit:
        def __init__(self, e):
            self._e = e
        def get(self, k, d=None):
            return {"entity": self._e}.get(k, d)
    class FakeResults:
        def __getitem__(self, i):
            return [FakeHit({"source_type": "image", "source_id": 9, "kb_id": 1,
                             "chunk_index": 0, "title": "图", "content": "发票",
                             "answer": "", "category": "", "score": 0.8})]
    class FakeClient:
        def __init__(self):
            self.kwargs = None
        def search(self, **kwargs):
            self.kwargs = kwargs
            return FakeResults()

    async def fake_img_read(sql, params=None):
        return [{"file_path": "1/1/xyz.png", "caption": "发票"}]

    monkeypatch.setattr(knowledge_service, "_resolve_kb_ids", fake_resolve)
    monkeypatch.setattr(knowledge_service, "get_embedding", fake_embedding)
    monkeypatch.setattr(knowledge_service, "_resolve_source_meta", fake_meta)
    monkeypatch.setattr(knowledge_service, "_ensure_collection", fake_ensure)
    fake_client = FakeClient()
    monkeypatch.setattr(knowledge_service, "_get_milvus", lambda: fake_client)
    monkeypatch.setattr(knowledge_service, "_execute_read", fake_img_read)

    result = asyncio.run(knowledge_service.search_images(1, image_base64="aW1n", mode="image_to_image"))
    assert "source_type in [\"image\"]" in fake_client.kwargs["filter"]
    assert captured["image_base64"] == "aW1n"
    assert result["chunks"][0]["source"]["file_path"] == "1/1/xyz.png"
