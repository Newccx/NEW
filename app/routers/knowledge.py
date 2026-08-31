"""知识库管理路由（多租户）

- router（prefix="/knowledge"，以 /api/v1 注册）：文档 / FAQ / 知识库 CRUD 管理接口
- page_router（无前缀，/admin/knowledge）：独立前端管理页

权限：所有管理接口 Depends(require_knowledge_admin)，tenant_id 一律取自 JWT，
绝不接受请求体传入 tenant_id。
"""

import os
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from app.config import settings
from app.gateway.auth import require_knowledge_admin
from app.services import knowledge_service

router = APIRouter(prefix="/knowledge", tags=["知识库管理"])
page_router = APIRouter(tags=["知识库管理页面"])

# ─────────────────────── 请求模型 ───────────────────────


class BaseCreate(BaseModel):
    name: str
    description: str = ""


class BaseUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None


class BaseStatus(BaseModel):
    status: str


class DocCreate(BaseModel):
    title: str
    content: str
    category: str = ""
    tags: str = ""
    visible_roles: str = ""
    folder_id: int = 0
    file_type: str = ""
    chunk_method: str = "paragraph"


class BatchDocItem(BaseModel):
    file_name: str
    content: str
    category: str = ""
    folder_id: int = 0
    chunk_method: str = "paragraph"
    chunk_size: int = 0  # 0 = 用 settings 默认


class BatchUploadBody(BaseModel):
    files: list[BatchDocItem]


class DocUpdate(BaseModel):
    title: Optional[str] = None
    content: Optional[str] = None
    category: Optional[str] = None
    tags: Optional[str] = None
    visible_roles: Optional[str] = None
    folder_id: Optional[int] = None
    file_type: Optional[str] = None


class ChunkRecommendBody(BaseModel):
    content: str


class StatusBody(BaseModel):
    status: str


class FaqCreate(BaseModel):
    question: str
    answer: str
    category: str = ""
    visible_roles: str = ""
    aliases: Optional[list[str]] = None
    folder_id: int = 0


class FaqUpdate(BaseModel):
    question: Optional[str] = None
    answer: Optional[str] = None
    category: Optional[str] = None
    visible_roles: Optional[str] = None
    aliases: Optional[list[str]] = None
    folder_id: Optional[int] = None


class SearchBody(BaseModel):
    query: str
    kb_ids: Optional[list[int]] = None
    source_type: Optional[str] = None
    top_k: int = 5


class FolderCreate(BaseModel):
    name: str
    parent_id: int = 0


class FolderUpdate(BaseModel):
    name: str


# ─────────────────────── 知识库 ───────────────────────


@router.get("/bases")
async def list_bases(user_info: dict = Depends(require_knowledge_admin)):
    bases = await knowledge_service.list_bases(user_info["tenant_id"])
    return {"status": "ok", "bases": bases}


@router.post("/bases")
async def create_base(body: BaseCreate, user_info: dict = Depends(require_knowledge_admin)):
    try:
        result = await knowledge_service.create_base(
            user_info["tenant_id"], body.name, body.description, created_by=user_info.get("user_id")
        )
        return {"status": "ok", **result}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/bases/{kb_id}")
async def get_base(kb_id: int, user_info: dict = Depends(require_knowledge_admin)):
    base = await knowledge_service.get_base(user_info["tenant_id"], kb_id)
    if base is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    return {"status": "ok", "base": base}


@router.put("/bases/{kb_id}")
async def update_base(kb_id: int, body: BaseUpdate, user_info: dict = Depends(require_knowledge_admin)):
    base = await knowledge_service.update_base(user_info["tenant_id"], kb_id, body.name, body.description, updated_by=user_info.get("user_id"))
    if base is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    return {"status": "ok", "base": base}


@router.patch("/bases/{kb_id}/status")
async def set_base_status(kb_id: int, body: BaseStatus, user_info: dict = Depends(require_knowledge_admin)):
    try:
        ok = await knowledge_service.set_base_status(user_info["tenant_id"], kb_id, body.status)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not ok:
        raise HTTPException(status_code=404, detail="知识库不存在")
    return {"status": "ok", "message": "知识库状态已更新"}


@router.delete("/bases/{kb_id}")
async def delete_base(kb_id: int, user_info: dict = Depends(require_knowledge_admin)):
    ok = await knowledge_service.delete_base(user_info["tenant_id"], kb_id)
    if not ok:
        raise HTTPException(status_code=404, detail="知识库不存在")
    return {"status": "ok", "message": "知识库已删除"}


# ─────────────────────── 文档 ───────────────────────


@router.get("/bases/{kb_id}/docs")
async def list_documents(kb_id: int, page: int = 1, page_size: int = 20,
                         status: Optional[str] = None, category: Optional[str] = None,
                         keyword: Optional[str] = None, user_info: dict = Depends(require_knowledge_admin)):
    result = await knowledge_service.list_documents(user_info["tenant_id"], kb_id, page, page_size, status, category, keyword)
    return {"status": "ok", **result}


@router.post("/bases/{kb_id}/docs")
async def create_document(kb_id: int, body: DocCreate, user_info: dict = Depends(require_knowledge_admin)):
    try:
        result = await knowledge_service.create_document(
            user_info["tenant_id"], kb_id, body.title, body.content,
            body.category, body.tags, source_type="text", created_by=user_info.get("user_id"),
            folder_id=body.folder_id, file_type=body.file_type, chunk_method=body.chunk_method,
            visible_roles=body.visible_roles,
        )
        return {"status": "ok", **result}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/bases/{kb_id}/docs/chunk-recommend")
async def recommend_chunk(kb_id: int, body: ChunkRecommendBody, user_info: dict = Depends(require_knowledge_admin)):
    result = await knowledge_service.recommend_chunk_method(body.content)
    return {"status": "ok", **result}


@router.post("/bases/{kb_id}/docs/upload")
async def upload_document(kb_id: int, file: UploadFile = File(...),
                          category: str = Form(""), user_info: dict = Depends(require_knowledge_admin)):
    # 后缀白名单校验
    filename = os.path.basename(file.filename or "")
    ext = os.path.splitext(filename)[1].lower()
    if ext not in (".txt", ".md"):
        raise HTTPException(status_code=400, detail="仅支持 .txt / .md 文件")
    # 大小校验
    max_bytes = settings.knowledge_max_upload_mb * 1024 * 1024
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="文件内容为空")
    if len(raw) > max_bytes:
        raise HTTPException(status_code=400, detail=f"文件大小超过 {settings.knowledge_max_upload_mb}MB 上限")
    content = raw.decode("utf-8", errors="ignore")
    # 标题取文件名（去后缀）
    title = os.path.splitext(filename)[0] or "未命名文档"
    try:
        result = await knowledge_service.create_document(
            user_info["tenant_id"], kb_id, title, content,
            category, "", source_type="upload", file_name=filename, created_by=user_info.get("user_id"),
            file_type=ext.lstrip("."),
        )
        return {"status": "ok", **result}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/bases/{kb_id}/docs/upload-batch")
async def upload_documents_batch(kb_id: int, body: BatchUploadBody,
                                 user_info: dict = Depends(require_knowledge_admin)):
    # 逐条入库：单条失败记入结果，不中断其余文件
    results = []
    for item in body.files:
        # basename 去路径成分，防止 file_name 含目录导致 file_type 误判
        filename = os.path.basename(item.file_name or "")
        ext = os.path.splitext(filename)[1].lower().lstrip(".")
        title = os.path.splitext(filename)[0] or "未命名文档"
        try:
            # 服务端校验（与单文件上传对齐）：后缀白名单 + 非空 + 大小上限
            if ext not in ("txt", "md"):
                raise ValueError("仅支持 .txt / .md 文件")
            if not item.content:
                raise ValueError("文件内容为空")
            if len(item.content.encode("utf-8")) > settings.knowledge_max_upload_mb * 1024 * 1024:
                raise ValueError(f"文件大小超过 {settings.knowledge_max_upload_mb}MB 上限")
            result = await knowledge_service.create_document(
                user_info["tenant_id"], kb_id, title, item.content,
                item.category, "", source_type="upload", file_name=filename,
                created_by=user_info.get("user_id"), folder_id=item.folder_id,
                file_type=ext, chunk_method=item.chunk_method,
                chunk_size=item.chunk_size or None,
            )
            results.append({"file_name": filename, "doc_id": result.get("doc_id"), "ok": True, "error": ""})
        except ValueError as e:
            results.append({"file_name": filename, "doc_id": None, "ok": False, "error": str(e)})
    return {"status": "ok", "results": results}


@router.get("/bases/{kb_id}/docs/{doc_id}")
async def get_document(kb_id: int, doc_id: int, user_info: dict = Depends(require_knowledge_admin)):
    doc = await knowledge_service.get_document(user_info["tenant_id"], kb_id, doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    return {"status": "ok", "doc": doc}


@router.put("/bases/{kb_id}/docs/{doc_id}")
async def update_document(kb_id: int, doc_id: int, body: DocUpdate, user_info: dict = Depends(require_knowledge_admin)):
    try:
        doc = await knowledge_service.update_document(
            user_info["tenant_id"], kb_id, doc_id, body.title, body.content, body.category, body.tags,
            body.folder_id, body.file_type, user_info.get("user_id"),
            visible_roles=body.visible_roles,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if doc is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    return {"status": "ok", "doc": doc}


@router.patch("/bases/{kb_id}/docs/{doc_id}/status")
async def set_document_status(kb_id: int, doc_id: int, body: StatusBody, user_info: dict = Depends(require_knowledge_admin)):
    try:
        ok = await knowledge_service.set_document_status(user_info["tenant_id"], kb_id, doc_id, body.status)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not ok:
        raise HTTPException(status_code=404, detail="文档不存在")
    return {"status": "ok", "message": "文档状态已更新"}


@router.post("/bases/{kb_id}/docs/{doc_id}/reindex")
async def reindex_document(kb_id: int, doc_id: int, user_info: dict = Depends(require_knowledge_admin)):
    ok = await knowledge_service.reindex_document(user_info["tenant_id"], kb_id, doc_id)
    if not ok:
        raise HTTPException(status_code=404, detail="文档不存在")
    return {"status": "ok", "message": "文档已重新索引"}


@router.delete("/bases/{kb_id}/docs/{doc_id}")
async def delete_document(kb_id: int, doc_id: int, user_info: dict = Depends(require_knowledge_admin)):
    ok = await knowledge_service.delete_document(user_info["tenant_id"], kb_id, doc_id)
    if not ok:
        raise HTTPException(status_code=404, detail="文档不存在")
    return {"status": "ok", "message": "文档已删除"}


# ─────────────────────── FAQ ───────────────────────


@router.get("/bases/{kb_id}/faqs")
async def list_faqs(kb_id: int, page: int = 1, page_size: int = 20,
                    status: Optional[str] = None, keyword: Optional[str] = None,
                    user_info: dict = Depends(require_knowledge_admin)):
    result = await knowledge_service.list_faqs(user_info["tenant_id"], kb_id, page, page_size, status, keyword)
    return {"status": "ok", **result}


@router.post("/bases/{kb_id}/faqs")
async def create_faq(kb_id: int, body: FaqCreate, user_info: dict = Depends(require_knowledge_admin)):
    try:
        result = await knowledge_service.create_faq(
            user_info["tenant_id"], kb_id, body.question, body.answer,
            body.category, body.aliases, created_by=user_info.get("user_id"),
            folder_id=body.folder_id, visible_roles=body.visible_roles,
        )
        return {"status": "ok", **result}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/bases/{kb_id}/faqs/{faq_id}")
async def get_faq(kb_id: int, faq_id: int, user_info: dict = Depends(require_knowledge_admin)):
    faq = await knowledge_service.get_faq(user_info["tenant_id"], kb_id, faq_id)
    if faq is None:
        raise HTTPException(status_code=404, detail="FAQ 不存在")
    return {"status": "ok", "faq": faq}


@router.put("/bases/{kb_id}/faqs/{faq_id}")
async def update_faq(kb_id: int, faq_id: int, body: FaqUpdate, user_info: dict = Depends(require_knowledge_admin)):
    try:
        faq = await knowledge_service.update_faq(
            user_info["tenant_id"], kb_id, faq_id, body.question, body.answer, body.category, body.aliases, body.folder_id,
            updated_by=user_info.get("user_id"), visible_roles=body.visible_roles,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if faq is None:
        raise HTTPException(status_code=404, detail="FAQ 不存在")
    return {"status": "ok", "faq": faq}


@router.patch("/bases/{kb_id}/faqs/{faq_id}/status")
async def set_faq_status(kb_id: int, faq_id: int, body: StatusBody, user_info: dict = Depends(require_knowledge_admin)):
    try:
        ok = await knowledge_service.set_faq_status(user_info["tenant_id"], kb_id, faq_id, body.status)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not ok:
        raise HTTPException(status_code=404, detail="FAQ 不存在")
    return {"status": "ok", "message": "FAQ 状态已更新"}


@router.post("/bases/{kb_id}/faqs/{faq_id}/reindex")
async def reindex_faq(kb_id: int, faq_id: int, user_info: dict = Depends(require_knowledge_admin)):
    ok = await knowledge_service.reindex_faq(user_info["tenant_id"], kb_id, faq_id)
    if not ok:
        raise HTTPException(status_code=404, detail="FAQ 不存在")
    return {"status": "ok", "message": "FAQ 已重新索引"}


@router.delete("/bases/{kb_id}/faqs/{faq_id}")
async def delete_faq(kb_id: int, faq_id: int, user_info: dict = Depends(require_knowledge_admin)):
    ok = await knowledge_service.delete_faq(user_info["tenant_id"], kb_id, faq_id)
    if not ok:
        raise HTTPException(status_code=404, detail="FAQ 不存在")
    return {"status": "ok", "message": "FAQ 已删除"}


# ─────────────────────── 文件夹 ───────────────────────


@router.get("/bases/{kb_id}/folders")
async def list_folders(kb_id: int, user_info: dict = Depends(require_knowledge_admin)):
    folders = await knowledge_service.list_folders(user_info["tenant_id"], kb_id)
    return {"status": "ok", "folders": folders}


@router.post("/bases/{kb_id}/folders")
async def create_folder(kb_id: int, body: FolderCreate, user_info: dict = Depends(require_knowledge_admin)):
    try:
        result = await knowledge_service.create_folder(
            user_info["tenant_id"], kb_id, body.name, body.parent_id, created_by=user_info.get("user_id")
        )
        return {"status": "ok", **result}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.put("/bases/{kb_id}/folders/{folder_id}")
async def update_folder(kb_id: int, folder_id: int, body: FolderUpdate,
                        user_info: dict = Depends(require_knowledge_admin)):
    try:
        ok = await knowledge_service.update_folder(user_info["tenant_id"], kb_id, folder_id, body.name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not ok:
        raise HTTPException(status_code=404, detail="文件夹不存在")
    return {"status": "ok", "message": "文件夹已更新"}


@router.delete("/bases/{kb_id}/folders/{folder_id}")
async def delete_folder(kb_id: int, folder_id: int, user_info: dict = Depends(require_knowledge_admin)):
    result = await knowledge_service.delete_folder(user_info["tenant_id"], kb_id, folder_id)
    if not result["deleted"]:
        if not result["reason"]:
            raise HTTPException(status_code=404, detail="文件夹不存在")
        raise HTTPException(status_code=400, detail=result["reason"])
    return {"status": "ok", "message": "文件夹已删除"}


# ─────────────────────── 图片 ───────────────────────

_IMAGE_MIME_WHITELIST = {"image/jpeg", "image/png", "image/webp", "image/gif"}


@router.get("/bases/{kb_id}/images")
async def list_images(kb_id: int, page: int = 1, page_size: int = 50,
                      folder_id: Optional[int] = None, keyword: Optional[str] = None,
                      user_info: dict = Depends(require_knowledge_admin)):
    result = await knowledge_service.list_images(user_info["tenant_id"], kb_id, page, page_size, folder_id, keyword)
    return {"status": "ok", **result}


@router.delete("/bases/{kb_id}/images/{image_id}")
async def delete_image(kb_id: int, image_id: int, user_info: dict = Depends(require_knowledge_admin)):
    ok = await knowledge_service.delete_image(user_info["tenant_id"], kb_id, image_id)
    if not ok:
        raise HTTPException(status_code=404, detail="图片不存在")
    return {"status": "ok", "message": "图片已删除"}


@router.post("/bases/{kb_id}/images")
async def upload_image(kb_id: int, file: UploadFile = File(...), caption: str = Form(""),
                       folder_id: int = Form(0), user_info: dict = Depends(require_knowledge_admin)):
    if (file.content_type or "") not in _IMAGE_MIME_WHITELIST:
        raise HTTPException(status_code=400, detail="仅支持 jpg/png/webp/gif 图片")
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="图片内容为空")
    max_bytes = settings.knowledge_max_upload_mb * 1024 * 1024
    if len(data) > max_bytes:
        raise HTTPException(status_code=400, detail=f"图片大小超过 {settings.knowledge_max_upload_mb}MB 上限")
    result = await knowledge_service.create_image(
        user_info["tenant_id"], kb_id, data, mime_type=file.content_type,
        caption=caption, folder_id=folder_id, created_by=user_info.get("user_id"),
    )
    return {"status": "ok", **result}


@router.post("/images/search")
async def search_images(mode: str = Form("text_to_image"), query: str = Form(""),
                        image: UploadFile = File(None), kb_ids: str = Form(""),
                        top_k: int = Form(5), user_info: dict = Depends(require_knowledge_admin)):
    import base64
    image_base64 = ""
    image_mime = "image/jpeg"
    if image is not None:
        image_mime = image.content_type or "image/jpeg"
        image_base64 = base64.b64encode(await image.read()).decode()
    kb_id_list = [int(x) for x in kb_ids.split(",") if x.strip().isdigit()] or None
    result = await knowledge_service.search_images(
        user_info["tenant_id"], kb_id_list, query=query,
        image_base64=image_base64, image_mime=image_mime, mode=mode, top_k=top_k,
    )
    return result


# ─────────────────────── 分类 / 检索 ───────────────────────


@router.get("/bases/{kb_id}/categories")
async def list_categories(kb_id: int, user_info: dict = Depends(require_knowledge_admin)):
    cats = await knowledge_service.list_categories(user_info["tenant_id"], kb_id)
    return {"status": "ok", "categories": cats}


@router.post("/search")
async def search(body: SearchBody, user_info: dict = Depends(require_knowledge_admin)):
    result = await knowledge_service.search(
        body.query, user_info["tenant_id"], body.kb_ids, body.source_type, body.top_k
    )
    return result


# ─────────────────────── 前端管理页 ───────────────────────


@page_router.get("/admin/knowledge", response_class=HTMLResponse)
async def knowledge_page():
    return r"""
<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>知识库管理 - Agent-Zs</title>
<style>
    :root {
        --navy: #0b1e3d;
        --navy-2: #12315e;
        --brand: #1677ff;
        --brand-hover: #4096ff;
        --brand-active: #0958d9;
        --brand-bg: #e6f4ff;
        --success: #52c41a; --success-bg: #f6ffed;
        --warning: #faad14; --warning-bg: #fffbe6;
        --danger: #ff4d4f; --danger-bg: #fff1f0;
        --text: rgba(0,0,0,.88);
        --text-2: rgba(0,0,0,.65);
        --text-3: rgba(0,0,0,.45);
        --border: #f0f0f0;
        --border-2: #e5e6eb;
        --bg: #f3f6fa;
        --surface: #fff;
        --surface-muted: #f8fafc;
        --space-1: 4px; --space-2: 8px; --space-3: 12px; --space-4: 16px; --space-5: 20px;
        --radius: 8px;
        --radius-lg: 12px;
        --shadow-sm: 0 1px 2px rgba(0,0,0,.03), 0 1px 6px rgba(0,0,0,.04);
        --shadow: 0 6px 16px rgba(0,0,0,.08), 0 3px 6px rgba(0,0,0,.04);
    }
    * { margin: 0; padding: 0; box-sizing: border-box; }
    body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', sans-serif; background: var(--bg); color: var(--text); font-size: 13px; line-height: 1.5; }
    a { color: inherit; text-decoration: none; }

    .header { background: linear-gradient(120deg, var(--navy) 0%, var(--navy-2) 55%, #1b4f9c 100%); color: #fff; height: 56px; display: flex; align-items: center; justify-content: space-between; padding: 0 var(--space-5); position: sticky; top: 0; z-index: 100; box-shadow: 0 2px 8px rgba(11,30,61,.22); }
    .header .logo { display: flex; align-items: center; gap: var(--space-2); font-size: 16px; font-weight: 600; }
    .header .logo .dot { width: 26px; height: 26px; border-radius: 7px; background: linear-gradient(135deg,#4096ff,#1677ff); display: flex; align-items: center; justify-content: center; font-size: 14px; }
    .header .right { display: flex; align-items: center; gap: var(--space-4); }
    .header .right a { opacity: .85; font-size: 13px; }
    .header .right a:hover { opacity: 1; }
    .kb-switch { position: relative; }
    .kb-switch select { appearance: none; background: rgba(255,255,255,.12); color: #fff; border: 1px solid rgba(255,255,255,.25); border-radius: 8px; height: 32px; padding: 0 30px 0 12px; font-size: 13px; cursor: pointer; outline: none; }
    .kb-switch select option { color: #333; }
    .kb-switch::after { content: '▾'; position: absolute; right: 10px; top: 6px; pointer-events: none; font-size: 12px; color: #fff; }

    .layout { display: flex; min-height: calc(100vh - 56px); }
    .sidebar { width: 236px; background: var(--surface); border-right: 1px solid var(--border-2); padding: var(--space-4) var(--space-2); flex-shrink: 0; box-shadow: 2px 0 8px rgba(15,35,65,.03); }
    .sidebar .side-title { font-size: 12px; color: var(--text-3); padding: 0 var(--space-2) var(--space-2); letter-spacing: .5px; }
    .main { flex: 1; padding: var(--space-4) var(--space-5) 28px; min-width: 0; }

    .tree { list-style: none; }
    .tree-item { display: flex; align-items: center; gap: 6px; height: 34px; padding: 0 8px; border-radius: 7px; cursor: pointer; color: var(--text-2); font-size: 13px; user-select: none; transition: background .15s, color .15s; }
    .tree-item:hover { background: #f5f5f5; }
    .tree-item.active { background: var(--brand-bg); color: var(--brand); font-weight: 500; }
    .tree-item .arrow { width: 14px; font-size: 10px; color: var(--text-3); transition: transform .15s; flex-shrink: 0; }
    .tree-item.open .arrow { transform: rotate(90deg); }
    .tree-item .ico { width: 16px; text-align: center; flex-shrink: 0; }
    .tree-item .name { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .tree-item .cnt { font-size: 11px; color: var(--text-3); }
    .tree-item.root { font-weight: 500; color: var(--text); }
    .tree-item .fa { opacity: 0; color: var(--text-3); font-size: 12px; flex-shrink: 0; }
    .tree-item:hover .fa { opacity: 1; }
    .tree-item .fa:hover { color: var(--danger); }
    .tree-children { list-style: none; padding-left: 18px; display: none; }
    .tree-children.show { display: block; }
    .side-add { display: flex; align-items: center; gap: 6px; margin: 12px 8px 0; height: 34px; border: 1px dashed var(--border-2); border-radius: 7px; color: var(--text-3); cursor: pointer; justify-content: center; font-size: 13px; transition: all .15s; }
    .side-add:hover { color: var(--brand); border-color: var(--brand); }

    .tabs { display: flex; gap: 24px; border-bottom: 1px solid var(--border-2); margin-bottom: 14px; }
    .tab { padding: 10px 2px; cursor: pointer; color: var(--text-2); font-weight: 500; border-bottom: 2px solid transparent; position: relative; bottom: -1px; transition: color .15s; }
    .tab:hover { color: var(--brand); }
    .tab.active { color: var(--brand); border-bottom-color: var(--brand); }

    .toolbar, .console-toolbar { display: flex; align-items: center; gap: var(--space-2); margin-bottom: var(--space-3); flex-wrap: wrap; min-height: 34px; }
    .toolbar .spacer { flex: 1; }
    .docs-filter-group { display: flex; align-items: center; gap: var(--space-2); padding: 4px 6px; border: 1px solid var(--border); border-radius: 7px; background: var(--surface-muted); flex-wrap: wrap; }
    .docs-filter-group select { height: 30px; padding: 0 26px 0 9px; border: 1px solid var(--border-2); border-radius: 5px; background: var(--surface); color: var(--text-2); font-size: 12px; outline: none; }
    .docs-filter-group select:focus { border-color: var(--brand); box-shadow: 0 0 0 2px rgba(22,119,255,.12); }
    .search { position: relative; }
    .search input { height: 32px; padding: 0 12px 0 32px; border: 1px solid var(--border-2); border-radius: 6px; width: 220px; outline: none; font-size: 13px; transition: border .15s, box-shadow .15s; background: var(--surface); }
    .search input:focus { border-color: var(--brand); box-shadow: 0 0 0 2px rgba(22,119,255,.12); }
    .search::before { content: '🔍'; position: absolute; left: 10px; top: 7px; font-size: 13px; opacity: .5; }

    .btn { height: 32px; padding: 0 var(--space-4); border: 0; border-radius: 6px; background: var(--brand); color: #fff; font-size: 13px; font-weight: 500; cursor: pointer; display: inline-flex; align-items: center; gap: var(--space-1); transition: background .15s, box-shadow .15s; }
    .btn:hover { background: var(--brand-hover); }
    .btn:active { background: var(--brand-active); }
    .btn.ghost { background: #fff; color: var(--text-2); border: 1px solid var(--border-2); }
    .btn.ghost:hover { color: var(--brand); border-color: var(--brand); background: #fff; }
    .btn.text { background: transparent; color: var(--brand); padding: 0 8px; }
    .btn.text:hover { color: var(--brand-hover); background: var(--brand-bg); }
    .btn.danger { background: #fff; color: var(--danger); border: 1px solid var(--border-2); }
    .btn.danger:hover { color: #fff; background: var(--danger); border-color: var(--danger); }
    .btn.sm { height: 26px; padding: 0 10px; font-size: 12px; border-radius: 6px; }
    .btn:disabled { opacity: .5; cursor: not-allowed; }

    .card { background: var(--surface); border: 1px solid var(--border-2); border-radius: 8px; box-shadow: var(--shadow-sm); overflow: hidden; }
    .card-head { padding: var(--space-3) var(--space-4); border-bottom: 1px solid var(--border); display: flex; align-items: center; justify-content: space-between; }
    .card-head .t { font-weight: 600; font-size: 14px; }
    .card-head .sub { color: var(--text-3); font-size: 12px; font-weight: 400; margin-left: 8px; }
    .table-shell { width: 100%; overflow-x: auto; border: 1px solid var(--border-2); border-radius: 7px; background: var(--surface); }
    table { width: 100%; border-collapse: collapse; min-width: 760px; }
    th, td { padding: 9px 12px; text-align: left; border-bottom: 1px solid var(--border); font-size: 12px; }
    th { background: var(--surface-muted); color: var(--text-2); font-weight: 600; white-space: nowrap; letter-spacing: .15px; }
    tbody tr { transition: background .12s; }
    tbody tr:hover { background: #fafcff; }
    tr:last-child td { border-bottom: 0; }
    .cell-title { font-weight: 500; color: var(--text); }
    .cell-sub { font-size: 12px; color: var(--text-3); }
    .empty, .loading-state, .empty-state, .error-state { padding: 48px; text-align: center; color: var(--text-3); }
    .loading-state { color: var(--brand); }
    .error-state { color: var(--danger); }
    .state-action { margin-left: 8px; }

    .tag, .status-chip { display: inline-flex; align-items: center; gap: 4px; padding: 2px 8px; border-radius: 999px; font-size: 11px; line-height: 1.4; font-weight: 500; white-space: nowrap; }
    .tag.active { color: var(--success); background: var(--success-bg); }
    .tag.disabled { color: var(--text-3); background: #f5f5f5; }
    .tag.indexed { color: var(--success); background: var(--success-bg); }
    .tag.indexing { color: var(--brand); background: var(--brand-bg); }
    .tag.pending { color: var(--warning); background: var(--warning-bg); }
    .tag.failed { color: var(--danger); background: var(--danger-bg); }
    .tag.stale { color: var(--text-3); background: #f5f5f5; }
    .dot { width: 6px; height: 6px; border-radius: 50%; display: inline-block; }
    .tag.indexed .dot { background: var(--success); }
    .tag.pending .dot { background: var(--warning); }
    .tag.indexing .dot { background: var(--brand); }
    .tag.failed .dot { background: var(--danger); }

    .row-actions { display: flex; gap: 2px; align-items: center; }

    .mask { display: none; position: fixed; inset: 0; background: rgba(0,0,0,.45); z-index: 200; align-items: center; justify-content: center; padding: 20px; }
    .mask.show { display: flex; }
    .modal { background: #fff; border-radius: var(--radius-lg); box-shadow: var(--shadow); width: 620px; max-width: 100%; max-height: 88vh; display: flex; flex-direction: column; animation: pop .18s ease; }
    .modal.lg { width: 820px; }
    @keyframes pop { from { transform: scale(.96); opacity: .6; } to { transform: scale(1); opacity: 1; } }
    .modal-head { padding: 16px 20px; border-bottom: 1px solid var(--border); display: flex; align-items: center; justify-content: space-between; }
    .modal-head .t { font-size: 15px; font-weight: 600; }
    .modal-head .x { cursor: pointer; color: var(--text-3); font-size: 18px; line-height: 1; }
    .modal-head .x:hover { color: var(--text); }
    .modal-body { padding: 20px; overflow-y: auto; }
    .modal-foot { padding: 14px 20px; border-top: 1px solid var(--border); display: flex; justify-content: flex-end; gap: 10px; }
    .field { margin-bottom: 16px; }
    .field label { display: block; margin-bottom: 6px; color: var(--text-2); font-size: 13px; }
    .field input, .field textarea, .field select { width: 100%; padding: 8px 12px; border: 1px solid var(--border-2); border-radius: 8px; font: inherit; outline: none; transition: border .15s; }
    .field textarea { min-height: 100px; resize: vertical; }
    .field input:focus, .field textarea:focus, .field select:focus { border-color: var(--brand); }
    .field .hint { font-size: 12px; color: var(--text-3); margin-top: 4px; }

    .dropzone { border: 1.5px dashed var(--border-2); border-radius: var(--radius-lg); padding: 28px; text-align: center; color: var(--text-3); transition: all .18s; cursor: pointer; }
    .dropzone:hover, .dropzone.drag { border-color: var(--brand); background: var(--brand-bg); color: var(--brand); }
    .dropzone .big { font-size: 32px; margin-bottom: 8px; }
    .dropzone .tip { font-size: 13px; }
    .dropzone .sub { font-size: 12px; margin-top: 4px; color: var(--text-3); }

    .file-list { margin-top: 16px; display: flex; flex-direction: column; gap: 10px; }
    .file-item { border: 1px solid var(--border); border-radius: 10px; padding: 12px 14px; }
    .file-item .row { display: flex; align-items: center; gap: 10px; }
    .file-item .fico { width: 34px; height: 34px; border-radius: 8px; background: var(--brand-bg); display: flex; align-items: center; justify-content: center; font-size: 16px; flex-shrink: 0; }
    .file-item .finfo { flex: 1; min-width: 0; }
    .file-item .fname { font-size: 13px; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .file-item .fmeta { font-size: 12px; color: var(--text-3); }
    .file-item .fstatus { font-size: 12px; flex-shrink: 0; }
    .file-item .fstatus.analyzing { color: var(--brand); animation: pulse 1s infinite; }
    .file-item .fstatus.done { color: var(--success); }
    .file-item .fstatus.success { color: var(--success); }
    .file-item .fstatus.failed { color: var(--danger); }
    .batch-result-summary { margin-bottom: 10px; padding: 9px 12px; border-radius: 7px; background: var(--surface-muted); color: var(--text-2); display: flex; align-items: center; justify-content: space-between; gap: 10px; }
    .batch-error { margin-top: 8px; color: var(--danger); font-size: 12px; overflow-wrap: anywhere; }
    @keyframes pulse { 0%,100%{opacity:.5;} 50%{opacity:1;} }
    .reco { margin-top: 12px; padding-top: 12px; border-top: 1px dashed var(--border); display: flex; gap: 14px; align-items: flex-end; flex-wrap: wrap; }
    .reco .grp { flex: 1; min-width: 160px; }
    .reco .grp label { display: block; font-size: 12px; color: var(--text-3); margin-bottom: 4px; }
    .reco .grp select, .reco .grp input { width: 100%; height: 32px; border: 1px solid var(--border-2); border-radius: 7px; padding: 0 8px; font-size: 13px; outline: none; }
    .reco .reason { flex-basis: 100%; font-size: 12px; color: var(--text-2); background: #fafafa; border-radius: 7px; padding: 8px 10px; }
    .reco .reason b { color: var(--brand); }
    .method-badge { display: inline-block; padding: 1px 8px; border-radius: 4px; background: var(--brand-bg); color: var(--brand); font-size: 12px; font-weight: 500; }

    .img-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(160px, 1fr)); gap: 14px; padding: 16px; }
    .image-grid { grid-template-columns: repeat(auto-fill, minmax(190px, 1fr)); gap: 12px; padding: 14px; }
    .img-card { border: 1px solid var(--border); border-radius: 10px; overflow: hidden; background: #fff; transition: box-shadow .15s, transform .15s; }
    .img-card:hover { box-shadow: var(--shadow); transform: translateY(-2px); }
    .img-thumb { height: 110px; position: relative; display: flex; align-items: center; justify-content: center; overflow: hidden; }
    .img-thumb .ph { width: 100%; height: 100%; display: flex; align-items: center; justify-content: center; font-size: 40px; }
    .img-thumb .badge { position: absolute; top: 6px; left: 6px; }
    .img-card .img-meta { padding: 8px 10px; }
    .img-card .img-cap { font-size: 12px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; margin-bottom: 6px; }
    .img-card .img-foot { display: flex; align-items: center; justify-content: space-between; }
    .img-card .img-foot .btn { height: 24px; padding: 0 8px; font-size: 12px; }
    .ph-1 { background: linear-gradient(135deg,#e6f4ff,#bae0ff); } .ph-2 { background: linear-gradient(135deg,#fff7e6,#ffe7ba); }
    .ph-3 { background: linear-gradient(135deg,#f6ffed,#d9f7be); } .ph-4 { background: linear-gradient(135deg,#fff0f6,#ffd6e7); }
    .ph-5 { background: linear-gradient(135deg,#f9f0ff,#efdbff); } .ph-6 { background: linear-gradient(135deg,#e6fffb,#b5f5ec); }

    .preview-body { display: flex; align-items: center; justify-content: center; background: #1a1a1a; min-height: 300px; border-radius: 8px; font-size: 64px; position: relative; overflow: hidden; }
    .preview-meta { padding: 14px 0 0; display: flex; gap: 20px; color: var(--text-2); font-size: 13px; flex-wrap: wrap; }
    .preview-meta b { color: var(--text); font-weight: 500; }

    .desc-list { display: flex; flex-direction: column; }
    .desc-row { display: flex; padding: 12px 0; border-bottom: 1px solid var(--border); font-size: 13px; }
    .desc-row:last-child { border-bottom: 0; }
    .desc-row .k { width: 120px; color: var(--text-3); flex-shrink: 0; }
    .desc-row .v { flex: 1; color: var(--text); }
    .stat-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 16px; }
    .stat { background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 16px; }
    .stat .n { font-size: 24px; font-weight: 600; }
    .stat .l { font-size: 12px; color: var(--text-3); margin-top: 2px; }
    .faq-answer-summary { max-width: 360px; color: var(--text-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .settings-section { margin-bottom: 16px; }
    .settings-section:last-child { margin-bottom: 0; }
    .settings-section-title { margin: 0 0 8px; color: var(--text-2); font-size: 13px; font-weight: 600; }
    .settings-danger { border-color: #ffccc7; }
    .settings-danger .card-head { background: var(--danger-bg); }

    .toast { position: fixed; right: 20px; bottom: 20px; z-index: 400; padding: 10px 16px; border-radius: 8px; background: #fff; border: 1px solid var(--border); box-shadow: var(--shadow); display: none; font-size: 13px; }
    .toast.show { display: block; }

    @media (max-width: 900px) {
        .header { height: auto; min-height: 56px; padding: 10px var(--space-4); flex-wrap: wrap; gap: var(--space-2); }
        .header .right { flex-wrap: wrap; }
        .layout { display: block; min-height: auto; }
        .sidebar { width: 100%; max-height: 40vh; padding: var(--space-2); border-right: 0; border-bottom: 1px solid var(--border-2); overflow: auto; white-space: nowrap; }
        .sidebar .side-title { display: inline-block; padding-bottom: 0; }
        .tree { display: inline-flex; vertical-align: top; gap: var(--space-1); min-width: max-content; }
        .tree > li { display: inline-block; vertical-align: top; }
        .tree-children { display: none; }
        .tree-children.show { display: block; }
        .tree-item { display: flex; }
        .side-add { display: inline-flex; margin: 0 0 0 var(--space-2); vertical-align: middle; }
        .main { padding: var(--space-3); }
        .tabs { gap: var(--space-4); overflow-x: auto; }
        .tab { white-space: nowrap; }
        .toolbar .spacer { display: none; }
        .search, .search input { width: 100%; }
        .docs-filter-group { width: 100%; }
        .stat-grid { grid-template-columns: repeat(2, 1fr); }
        .image-grid { grid-template-columns: repeat(auto-fill, minmax(140px, 1fr)); }
        .table-shell { overflow-x: auto; }
        .docs-table .col-doc-secondary,
        .faq-table .col-faq-secondary { display: none; }
    }
    @media (max-width: 520px) {
        .stat-grid { grid-template-columns: 1fr; }
    }

    /* ── 企业知识库控制台 v2：与旧卡片式后台分离的屏幕骨架 ── */
    body { background: #fff; color: #172033; }
    .console-topbar { height: 68px; padding: 0 32px; background: #071a38; border-bottom: 1px solid rgba(255,255,255,.12); box-shadow: none; }
    .console-topbar .logo { gap: 12px; font-size: 19px; letter-spacing: -.2px; }
    .console-topbar .logo .dot { width: 32px; height: 32px; border-radius: 9px; background: #176bff; font-size: 16px; }
    .console-topbar .logo::after { content: '企业知识资产管理中心'; margin-left: 10px; padding-left: 16px; border-left: 1px solid rgba(255,255,255,.22); color: rgba(255,255,255,.67); font-size: 13px; font-weight: 400; letter-spacing: 0; }
    .console-topbar .right { gap: 12px; }
    .console-topbar .right a { padding: 7px 9px; border-radius: 6px; }
    .console-topbar .right a:hover { background: rgba(255,255,255,.1); }
    .console-topbar .kb-switch select { min-width: 270px; height: 38px; border-radius: 7px; background: rgba(255,255,255,.10); }
    .console-topbar .btn.sm { height: 38px; border-radius: 7px; font-size: 13px; }
    .console-nav { height: 56px; display: flex; align-items: stretch; gap: 0; padding: 0 34px; background: #09234b; color: rgba(255,255,255,.72); box-shadow: 0 3px 10px rgba(5,22,52,.12); position: relative; z-index: 90; }
    .console-nav .tab { display: inline-flex; align-items: center; height: 56px; padding: 0 28px; bottom: 0; border: 0; border-bottom: 3px solid transparent; color: rgba(255,255,255,.73); font-size: 15px; font-weight: 500; }
    .console-nav .tab:hover { color: #fff; background: rgba(255,255,255,.045); }
    .console-nav .tab.active { color: #fff; border-bottom-color: #3f8cff; background: rgba(255,255,255,.06); }
    .workspace-shell { min-height: calc(100vh - 124px); background: #fff; }
    .directory-rail { width: 318px; padding: 24px 18px; border-right: 1px solid #e6ebf3; box-shadow: none; background: #fff; }
    .directory-rail .side-title { padding: 0 8px 14px; color: #172033; font-size: 17px; font-weight: 700; letter-spacing: -.2px; }
    .directory-rail .side-title::after { content: '目录'; margin-left: 8px; color: #8490a2; font-size: 12px; font-weight: 400; letter-spacing: 0; }
    .directory-rail .tree { border-top: 1px solid #edf0f5; padding-top: 10px; }
    .directory-rail .tree-item { height: 36px; padding: 0 10px; border-radius: 6px; color: #526177; font-size: 13px; }
    .directory-rail .tree-item:hover { background: #f3f7ff; color: #176bff; }
    .directory-rail .tree-item.active { background: #eaf2ff; color: #176bff; font-weight: 600; }
    .directory-rail .tree-item .ico { color: #176bff; }
    .directory-rail .tree-item .cnt { color: #8995a7; }
    .directory-rail .side-add { height: 38px; margin: 18px 0 0; border-radius: 6px; border-color: #cfd8e6; color: #5e6c80; }
    .directory-rail .side-add:hover { background: #f5f9ff; }
    .data-canvas { padding: 28px 30px 40px; background: #fff; }
    .command-bar { min-height: 54px; gap: 12px; margin-bottom: 20px; padding: 0; border-bottom: 1px solid #edf0f5; }
    .command-bar .btn { height: 40px; padding: 0 18px; border-radius: 6px; font-size: 14px; box-shadow: none; }
    .command-bar .btn.ghost { background: #fff; color: #354156; }
    .command-bar .docs-filter-group { gap: 10px; padding: 0; border: 0; background: transparent; }
    .command-bar .docs-filter-group select { height: 38px; min-width: 124px; padding-left: 12px; border-color: #dce3ed; border-radius: 6px; font-size: 13px; background: #fff; }
    .command-bar .search input { width: 250px; height: 38px; border-radius: 6px; border-color: #dce3ed; }
    .command-bar .search::before { top: 10px; }
    .data-grid-shell { border: 1px solid #e3e9f2; border-radius: 5px; box-shadow: none; overflow: visible; }
    .data-grid-shell .card-head { min-height: 60px; padding: 0 20px; background: #fff; border-bottom: 1px solid #e3e9f2; }
    .data-grid-shell .card-head .t { font-size: 16px; color: #172033; }
    .data-grid-shell .card-head .sub { color: #7d899a; }
    .data-grid-shell .table-shell { border: 0; border-radius: 0; }
    .data-grid-shell table { min-width: 900px; }
    .data-grid-shell th, .data-grid-shell td { padding: 15px 16px; font-size: 13px; }
    .data-grid-shell th { background: #f7f9fc; color: #58667a; font-weight: 600; border-bottom-color: #dfe6f0; }
    .data-grid-shell tbody tr:hover { background: #f8fbff; }
    .data-grid-shell .cell-title { color: #176bff; font-weight: 600; }
    .data-grid-shell .row-actions { gap: 6px; }
    .data-grid-shell .btn.text { color: #176bff; }
    .data-grid-shell .status-chip, .data-grid-shell .tag { border-radius: 4px; padding: 3px 8px; }
    #tab-faqs .card, #tab-images .card, #tab-settings .card { border-radius: 5px; box-shadow: none; }
    #tab-faqs .toolbar, #tab-images .toolbar { min-height: 54px; border-bottom: 1px solid #edf0f5; margin-bottom: 20px; }
    #tab-faqs .toolbar .btn, #tab-images .toolbar .btn { height: 40px; border-radius: 6px; }
    #tab-faqs .search input, #tab-images .search input { height: 38px; }
    #tab-faqs .search::before, #tab-images .search::before { top: 10px; }
    @media (max-width: 900px) {
        .console-topbar { height: auto; min-height: 62px; padding: 10px 16px; }
        .console-topbar .logo::after { display: none; }
        .console-topbar .kb-switch select { min-width: 180px; }
        .console-nav { height: 48px; padding: 0 8px; overflow-x: auto; }
        .console-nav .tab { height: 48px; padding: 0 17px; font-size: 14px; white-space: nowrap; }
        .workspace-shell { min-height: auto; }
        .directory-rail { width: 100%; max-height: 36vh; padding: 14px 16px; }
        .data-canvas { padding: 20px 16px 30px; }
        .command-bar { padding-bottom: 14px; }
        .command-bar .docs-filter-group { width: 100%; }
        .command-bar .docs-filter-group select { flex: 1; min-width: 120px; }
        .command-bar .search, .command-bar .search input { width: 100%; }
        .data-grid-shell { overflow: hidden; }
    }
</style>
</head>
<body>

<div class="kb-console">

<div class="header console-topbar">
    <div class="logo"><span class="dot">📚</span> 知识库管理</div>
    <div class="right">
        <div class="kb-switch">
            <select id="kbSelect"><option value="">加载中...</option></select>
        </div>
        <button class="btn sm" style="height:32px;background:rgba(255,255,255,.14);border:1px solid rgba(255,255,255,.3);color:#fff" onclick="openBaseModal(0)">＋ 新建知识库</button>
        <a href="/">↩ 返回聊天</a>
    </div>
</div>

<nav class="console-nav" aria-label="知识库管理页签">
    <div class="tab active" data-tab="docs" onclick="switchTab('docs')">文档管理</div>
    <div class="tab" data-tab="faqs" onclick="switchTab('faqs')">FAQ 管理</div>
    <div class="tab" data-tab="images" onclick="switchTab('images')">图片管理</div>
    <div class="tab" data-tab="settings" onclick="switchTab('settings')">知识库设置</div>
</nav>

<div class="layout workspace-shell">
    <aside class="sidebar directory-rail">
        <div class="side-title">文件夹</div>
        <ul class="tree" id="folderTree"></ul>
        <div class="side-add" onclick="openFolderModal(0)">＋ 新建文件夹</div>
    </aside>

    <main class="main data-canvas">
        <div id="tab-docs">
            <div class="toolbar console-toolbar command-bar" id="docsToolbar">
                <button class="btn" onclick="openBatchUpload()">⬆ 批量上传</button>
                <button class="btn ghost" onclick="openDocModal(0)">＋ 新增文档</button>
                <div class="spacer"></div>
                <div class="docs-filter-group" id="docs-filter-group">
                    <select id="docStatusFilter" aria-label="文档状态筛选" onchange="renderDocs()">
                        <option value="">全部状态</option><option value="active">已启用</option><option value="disabled">已停用</option>
                    </select>
                    <select id="docChunkFilter" aria-label="分块方式筛选" onchange="renderDocs()">
                        <option value="">全部分块方式</option><option value="paragraph">按段落</option><option value="fixed">固定长度</option><option value="markdown">Markdown 标题</option><option value="parent_child">父子分块</option>
                    </select>
                    <select id="docIndexFilter" aria-label="索引状态筛选" onchange="renderDocs()">
                        <option value="">全部索引状态</option><option value="indexed">已索引</option><option value="indexing">索引中</option><option value="pending">待索引</option><option value="failed">索引失败</option>
                    </select>
                    <div class="search"><input id="docSearch" placeholder="搜索标题 / 内容关键字" oninput="renderDocs()"></div>
                </div>
            </div>
            <div class="card data-grid-shell">
                <div class="card-head"><div><span class="t">文档列表</span><span class="sub" id="docFolderLabel">当前文件夹：全部文件</span></div></div>
                <div id="docsPanel"></div>
            </div>
        </div>

        <div id="tab-faqs" style="display:none">
            <div class="toolbar console-toolbar" id="faqToolbar">
                <button class="btn ghost" onclick="openFaqModal(0)">＋ 新增 FAQ</button>
                <div class="spacer"></div>
                <div class="search"><input id="faqSearch" placeholder="搜索标准问 / 答案" oninput="renderFaqs()"></div>
            </div>
            <div class="card">
                <div class="card-head"><div><span class="t">FAQ 列表</span><span class="sub" id="faqFolderLabel">当前文件夹：全部文件</span></div></div>
                <div id="faqsPanel"></div>
            </div>
        </div>

        <div id="tab-images" style="display:none">
            <div class="toolbar console-toolbar" id="imagesToolbar">
                <button class="btn" onclick="openImageUpload()">⬆ 上传图片</button>
                <div class="spacer"></div>
                <div class="search"><input id="imgSearch" placeholder="搜索图片描述" oninput="renderImages()"></div>
            </div>
            <div class="card">
                <div class="img-grid image-grid" id="imgGrid"></div>
            </div>
        </div>

        <div id="tab-settings" style="display:none">
            <div id="settingsPanel" data-panel="settings" aria-label="知识库设置">
            <section class="settings-section" aria-labelledby="settings-overview-title">
            <h3 class="settings-section-title" id="settings-overview-title">概览统计</h3>
            <div class="stat-grid">
                <div class="stat"><div class="n" id="statDocs">0</div><div class="l">文档总数</div></div>
                <div class="stat"><div class="n" id="statChunks">0</div><div class="l">分块总数</div></div>
                <div class="stat"><div class="n" id="statFaqs">0</div><div class="l">FAQ 问答对</div></div>
                <div class="stat"><div class="n" id="statImages">0</div><div class="l">图片素材</div></div>
            </div>
            </section>
            <section class="settings-section" aria-labelledby="settings-basic-title">
            <div class="card">
                <div class="card-head">
                    <div><span class="t" id="settings-basic-title">基本信息</span></div>
                    <div class="row-actions">
                        <button class="btn text sm" onclick="openBaseModal(kbId)">编辑</button>
                    </div>
                </div>
                <div style="padding:6px 20px 16px">
                    <div class="desc-list">
                        <div class="desc-row"><span class="k">知识库名称</span><span class="v" id="baseName">-</span></div>
                        <div class="desc-row"><span class="k">描述</span><span class="v" id="baseDesc">-</span></div>
                        <div class="desc-row"><span class="k">向量模型</span><span class="v" id="baseModel">-</span></div>
                        <div class="desc-row"><span class="k">创建人</span><span class="v" id="baseCreator">-</span></div>
                        <div class="desc-row"><span class="k">最后更新人</span><span class="v" id="baseUpdater">-</span></div>
                        <div class="desc-row"><span class="k">创建时间</span><span class="v" id="baseCreatedAt">-</span></div>
                        <div class="desc-row"><span class="k">更新时间</span><span class="v" id="baseUpdatedAt">-</span></div>
                    </div>
                </div>
            </div>
            </section>
            <section class="settings-section" aria-labelledby="settings-management-title">
                <h3 class="settings-section-title" id="settings-management-title">状态与管理</h3>
                <div class="card"><div class="card-head">
                    <div><span class="t">知识库状态</span><span class="sub">启停会影响知识库的可用性</span></div>
                    <button class="btn ghost sm" id="baseToggleBtn" onclick="toggleBase()">停用</button>
                </div><div style="padding:6px 20px 16px"><div class="desc-list">
                    <div class="desc-row"><span class="k">当前状态</span><span class="v" id="baseStatus">-</span></div>
                </div></div></div>
            </section>
            <section class="settings-section" aria-labelledby="settings-danger-title">
                <h3 class="settings-section-title" id="settings-danger-title">危险操作</h3>
                <div class="card settings-danger"><div class="card-head">
                    <div><span class="t">删除知识库</span><span class="sub">此操作需确认，且不可恢复</span></div>
                    <button class="btn danger sm" onclick="deleteBase()">删除</button>
                </div></div>
            </section>
            </div>
        </div>
    </main>
</div>

<!-- 批量上传弹窗（含 LLM 分割建议） -->
<div class="mask" id="batchMask">
    <div class="modal lg">
        <div class="modal-head"><div class="t">批量上传文档</div><div class="x" onclick="closeModal('batchMask')">×</div></div>
        <div class="modal-body">
            <div class="dropzone" id="dropzone" onclick="pickFiles()">
                <div class="big">📂</div>
                <div class="tip">点击选择 或 拖拽文件到此处</div>
                <div class="sub">支持 .txt / .md，可多选</div>
            </div>
            <input type="file" id="batchFileInput" multiple accept=".txt,.md" style="display:none">
            <div class="file-list" id="batchFileList"></div>
        </div>
        <div class="modal-foot">
            <button class="btn ghost" onclick="closeModal('batchMask')">取消</button>
            <button class="btn" id="batchConfirmBtn" onclick="confirmBatch()" disabled>确认入库</button>
        </div>
    </div>
</div>

<!-- 新增/编辑文档弹窗 -->
<div class="mask" id="docMask">
    <div class="modal">
        <div class="modal-head"><div class="t" id="docMaskTitle">新增文档</div><div class="x" onclick="closeModal('docMask')">×</div></div>
        <div class="modal-body">
            <div class="field"><label>标题</label><input id="docTitle" placeholder="请输入文档标题"></div>
            <div class="field"><label>分类</label><input id="docCategory" placeholder="如：产品 / 采购 / 财务"></div>
            <div class="field"><label>标签（逗号分隔）</label><input id="docTags" placeholder="如：手册, 操作, v3"></div>
            <div class="field"><label>分块方式</label><select id="docChunkMethod"></select><div class="hint" id="docChunkMethodHint" style="display:none">分块方式在创建时确定，编辑不可修改</div></div>
            <div class="field"><label>所属文件夹</label><select id="docFolder"></select></div>
            <div class="field"><label>正文</label><textarea id="docContent" placeholder="粘贴文档正文…" style="min-height:160px"></textarea></div>
        </div>
        <div class="modal-foot">
            <button class="btn ghost" onclick="closeModal('docMask')">取消</button>
            <button class="btn" onclick="saveDoc()">保存</button>
        </div>
    </div>
</div>

<!-- 新增/编辑 FAQ 弹窗 -->
<div class="mask" id="faqMask">
    <div class="modal">
        <div class="modal-head"><div class="t" id="faqMaskTitle">新增 FAQ</div><div class="x" onclick="closeModal('faqMask')">×</div></div>
        <div class="modal-body">
            <div class="field"><label>标准问</label><input id="faqQuestion" placeholder="请输入标准问"></div>
            <div class="field"><label>答案</label><textarea id="faqAnswer" placeholder="请输入答案" style="min-height:120px"></textarea></div>
            <div class="field"><label>分类</label><input id="faqCategory" placeholder="如：采购 / 财务"></div>
            <div class="field"><label>别名（逗号分隔）</label><input id="faqAliases" placeholder="如：改供应商, 更换供应商"></div>
            <div class="field"><label>所属文件夹</label><select id="faqFolder"></select></div>
        </div>
        <div class="modal-foot">
            <button class="btn ghost" onclick="closeModal('faqMask')">取消</button>
            <button class="btn" onclick="saveFaq()">保存</button>
        </div>
    </div>
</div>

<!-- 新建/重命名文件夹弹窗 -->
<div class="mask" id="folderMask">
    <div class="modal" style="width:420px">
        <div class="modal-head"><div class="t" id="folderMaskTitle">新建文件夹</div><div class="x" onclick="closeModal('folderMask')">×</div></div>
        <div class="modal-body">
            <div class="field"><label>文件夹名称</label><input id="folderName" placeholder="请输入文件夹名称"></div>
            <div class="field" id="folderParentField"><label>上级文件夹</label><select id="folderParent"></select></div>
        </div>
        <div class="modal-foot">
            <button class="btn ghost" onclick="closeModal('folderMask')">取消</button>
            <button class="btn" onclick="saveFolder()">保存</button>
        </div>
    </div>
</div>

<!-- 新建/编辑知识库弹窗 -->
<div class="mask" id="baseMask">
    <div class="modal" style="width:480px">
        <div class="modal-head"><div class="t" id="baseMaskTitle">新建知识库</div><div class="x" onclick="closeModal('baseMask')">×</div></div>
        <div class="modal-body">
            <div class="field"><label>知识库名称</label><input id="baseNameInput" placeholder="请输入知识库名称"></div>
            <div class="field"><label>描述</label><textarea id="baseDescInput" placeholder="请输入描述（可选）" style="min-height:100px"></textarea></div>
        </div>
        <div class="modal-foot">
            <button class="btn ghost" onclick="closeModal('baseMask')">取消</button>
            <button class="btn" onclick="saveBase()">保存</button>
        </div>
    </div>
</div>

<!-- 上传图片弹窗 -->
<div class="mask" id="imgUploadMask">
    <div class="modal">
        <div class="modal-head"><div class="t">上传图片</div><div class="x" onclick="closeModal('imgUploadMask')">×</div></div>
        <div class="modal-body">
            <div class="dropzone" onclick="document.getElementById('imgFileInput').click()"><div class="big">🖼</div><div class="tip">点击选择图片</div><div class="sub">支持 jpg / png / webp / gif</div></div>
            <input type="file" id="imgFileInput" accept="image/jpeg,image/png,image/webp,image/gif" style="display:none">
            <div class="field" style="margin-top:16px"><label>图片描述（检索锚点）</label><input id="imgCaption" placeholder="如：采购订单审批流程截图"></div>
            <div class="field"><label>所属文件夹</label><select id="imgFolder"></select></div>
        </div>
        <div class="modal-foot">
            <button class="btn ghost" onclick="closeModal('imgUploadMask')">取消</button>
            <button class="btn" onclick="uploadImage()">上传</button>
        </div>
    </div>
</div>

<!-- 图片预览弹窗 -->
<div class="mask" id="previewMask">
    <div class="modal lg">
        <div class="modal-head"><div class="t">图片预览</div><div class="x" onclick="closeModal('previewMask')">×</div></div>
        <div class="modal-body">
            <div class="preview-body">
                <div style="font-size:64px">🖼</div>
                <img id="previewImg" alt="" style="position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);max-width:96%;max-height:96%;object-fit:contain" onerror="this.style.display='none'">
            </div>
            <div class="preview-meta">
                <span>描述：<b id="previewCap"></b></span>
                <span>所属：<b id="previewFolder"></b></span>
                <span>上传时间：<b id="previewTime"></b></span>
            </div>
        </div>
        <div class="modal-foot">
            <button class="btn ghost" onclick="closeModal('previewMask')">关闭</button>
        </div>
    </div>
</div>

<!-- 文档原文预览弹窗 -->
<div class="mask" id="docPreviewMask">
    <div class="modal lg">
        <div class="modal-head"><div class="t" id="docPreviewTitle">文档预览</div><div class="x" onclick="closeModal('docPreviewMask')">×</div></div>
        <div class="modal-body">
            <div class="field"><label>正文</label><pre id="docPreviewContent" style="white-space:pre-wrap;background:#fafafa;border:1px solid var(--border);border-radius:8px;padding:12px;max-height:60vh;overflow:auto;font-size:13px"></pre></div>
        </div>
        <div class="modal-foot">
            <button class="btn ghost" onclick="closeModal('docPreviewMask')">关闭</button>
        </div>
    </div>
</div>

<div class="toast" id="toast"></div>

<script>
    const token = localStorage.getItem('agent_zs_token');
    if (!token) window.location.href = '/login';
    const API = '/api/v1/knowledge';

    let currentTab = 'docs';
    let kbId = null;
    let bases = [];
    let folders = [];
    let currentFolderId = 0;
    let collapsedSet = new Set();
    let docsCache = null, faqsCache = null, imagesCache = null;
    let batchFiles = [];
    let editingDocId = 0, editingFaqId = 0, editingFolderId = 0, editingBaseId = 0;

    const METHOD_LABELS = { paragraph: '按段落', fixed: '固定长度', markdown: 'Markdown 标题', parent_child: '父子分块' };
    const FILETYPE_LABELS = { md: 'Markdown', markdown: 'Markdown', txt: '文本', pdf: 'PDF', docx: 'Word', doc: 'Word', html: 'HTML' };
    const INDEX_LABELS = { indexed: '已索引', pending: '待索引', indexing: '索引中', failed: '失败', stale: '待更新' };

    function authHeaders(extra) { return Object.assign({ Authorization: 'Bearer ' + token }, extra || {}); }
    function escapeHtml(v) { const d = document.createElement('div'); d.textContent = v == null ? '' : String(v); return d.innerHTML; }
    function esc(v) { return escapeHtml(v); }
    function toast(msg) { const t = document.getElementById('toast'); t.textContent = msg; t.classList.add('show'); clearTimeout(t._t); t._t = setTimeout(() => t.classList.remove('show'), 2500); }
    function renderPanelState(panelId, state, message, retryFn) {
        const panel = document.getElementById(panelId);
        if (!panel) return;
        const retry = retryFn ? '<button class="btn ghost sm state-action" onclick="' + retryFn + '()">重试</button>' : '';
        panel.innerHTML = '<div class="' + state + '">' + esc(message) + retry + '</div>';
    }
    function renderSettingsState(state, message, retryFn) {
        const panel = document.getElementById('settingsPanel');
        if (!panel) return;
        let el = document.getElementById('settingsState');
        if (!el) { el = document.createElement('div'); el.id = 'settingsState'; panel.prepend(el); }
        if (!state) { el.innerHTML = ''; return; }
        const retry = retryFn ? '<button class="btn ghost sm state-action" onclick="' + retryFn + '()">重试</button>' : '';
        el.innerHTML = '<div class="' + state + '">' + esc(message) + retry + '</div>';
    }
    function statusTag(s) { return '<span class="tag status-chip ' + esc(s) + '">' + esc(s === 'active' ? '启用' : '停用') + '</span>'; }
    function indexTag(s) { return '<span class="tag status-chip ' + esc(s) + '">' + esc(INDEX_LABELS[s] || s) + '</span>'; }

    async function api(path, options) {
        const res = await fetch(API + path, options ? Object.assign({}, options, { headers: authHeaders(options.headers) }) : { headers: authHeaders() });
        const data = await res.json().catch(() => ({}));
        if (res.status === 401) { localStorage.removeItem('agent_zs_token'); window.location.href = '/login'; throw new Error('登录已过期，请重新登录'); }
        if (res.status === 403) { alert('无知识库管理权限'); throw new Error('forbidden'); }
        if (!res.ok) {
            const msg = (data.detail && typeof data.detail === 'object') ? (data.detail.message || JSON.stringify(data.detail)) : (data.message || data.detail);
            throw new Error(msg || ('请求失败 ' + res.status));
        }
        return data;
    }

    function openModal(id) { document.getElementById(id).classList.add('show'); }
    function closeModal(id) { document.getElementById(id).classList.remove('show'); }
    document.querySelectorAll('.mask').forEach(m => m.addEventListener('click', e => { if (e.target === m) m.classList.remove('show'); }));

    function fmtTime(s) { return s ? String(s).slice(0, 16).replace('T', ' ') : '-'; }
    function fmtSize(b) { if (b == null) return ''; if (b < 1024) return b + ' B'; if (b < 1024 * 1024) return (b / 1024).toFixed(1) + ' KB'; return (b / 1024 / 1024).toFixed(1) + ' MB'; }
    function methodLabel(m) { return METHOD_LABELS[m] || esc(m || '-'); }
    function fileTypeLabel(t) { return FILETYPE_LABELS[(t || '').toLowerCase()] || (t ? esc(t) : '-'); }
    function folderName(id) { const f = folders.find(x => Number(x.id) === Number(id)); return f ? f.name : '-'; }
    function folderPath(id) {
        if (!id) return '';
        const parts = []; let fid = Number(id); const seen = new Set();
        while (fid && !seen.has(fid)) { seen.add(fid); const f = folders.find(x => Number(x.id) === fid); if (!f) break; parts.unshift(f.name); fid = Number(f.parent_id) || 0; }
        return parts.join(' / ');
    }
    function chunkMethodOptions(sel) {
        return [['paragraph', '按段落'], ['fixed', '固定长度'], ['markdown', 'Markdown 标题'], ['parent_child', '父子分块']]
            .map(o => '<option value="' + o[0] + '"' + (sel === o[0] ? ' selected' : '') + '>' + o[1] + '</option>').join('');
    }
    function folderOptions(sel) {
        const byParent = {};
        folders.forEach(f => { const p = Number(f.parent_id) || 0; (byParent[p] = byParent[p] || []).push(f); });
        let opts = '<option value="0"' + (Number(sel) === 0 || sel == null ? ' selected' : '') + '>全部文件</option>';
        function walk(pid, depth) {
            (byParent[pid] || []).forEach(f => {
                opts += '<option value="' + f.id + '"' + (Number(sel) === Number(f.id) ? ' selected' : '') + '>' + '　'.repeat(depth) + esc(f.name) + '</option>';
                walk(Number(f.id), depth + 1);
            });
        }
        walk(0, 0);
        return opts;
    }

    // ── 知识库切换 ──
    async function loadBases() {
        const data = await api('/bases');
        bases = data.bases || [];
        const sel = document.getElementById('kbSelect');
        if (!bases.length) { sel.innerHTML = '<option value="">暂无知识库，请新建</option>'; kbId = null; return; }
        sel.innerHTML = bases.map(b => '<option value="' + b.id + '">' + esc(b.name) + '（文档 ' + (b.doc_count || 0) + ' · 分块 ' + (b.chunk_count || 0) + ' · FAQ ' + (b.faq_count || 0) + '）</option>').join('');
        if (!kbId || !bases.find(b => Number(b.id) === Number(kbId))) kbId = bases[0].id;
        sel.value = kbId;
    }
    document.getElementById('kbSelect').addEventListener('change', async e => {
        kbId = Number(e.target.value) || null;
        currentFolderId = 0; docsCache = faqsCache = imagesCache = null;
        if (!kbId) return;
        try { await loadFolders(); } catch (err) { toast('加载文件夹失败：' + err.message); }
        refresh();
    });

    // ── 知识库管理 ──
    function openBaseModal(id) {
        editingBaseId = id || 0;
        const b = id ? (bases.find(x => Number(x.id) === Number(id)) || {}) : {};
        document.getElementById('baseMaskTitle').textContent = id ? '编辑知识库' : '新建知识库';
        document.getElementById('baseNameInput').value = b.name || '';
        document.getElementById('baseDescInput').value = b.description || '';
        openModal('baseMask');
    }
    async function saveBase() {
        const name = document.getElementById('baseNameInput').value.trim();
        const description = document.getElementById('baseDescInput').value.trim();
        if (!name) return toast('知识库名称不能为空');
        const body = { name: name, description: description };
        if (editingBaseId) {
            await api('/bases/' + editingBaseId, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
        } else {
            const r = await api('/bases', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
            const newId = r.kb_id || null;
            if (newId != null) kbId = newId;
        }
        closeModal('baseMask');
        toast(editingBaseId ? '知识库已更新' : '知识库已创建');
        await loadBases();
        if (!editingBaseId) {
            currentFolderId = 0; docsCache = faqsCache = imagesCache = null;
            try { await loadFolders(); } catch (e) { toast('加载文件夹失败：' + e.message); }
            refresh();
        } else if (currentTab === 'settings') {
            loadSettings();
        }
        editingBaseId = 0;
    }
    async function toggleBase() {
        if (!kbId) return;
        const b = bases.find(x => Number(x.id) === Number(kbId)) || {};
        const next = b.status === 'active' ? 'disabled' : 'active';
        await api('/bases/' + kbId + '/status', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ status: next }) });
        toast('知识库状态已更新');
        await loadBases();
        refresh();
    }
    async function deleteBase() {
        if (!kbId) return;
        if (!confirm('确定删除该知识库？此操作不可恢复。')) return;
        await api('/bases/' + kbId, { method: 'DELETE' });
        toast('知识库已删除');
        kbId = null;
        folders = []; currentFolderId = 0;
        docsCache = faqsCache = imagesCache = null;
        await loadBases();
        if (kbId) {
            try { await loadFolders(); } catch (e) { toast('加载文件夹失败：' + e.message); }
            refresh();
        } else {
            renderFolderTree();
            updateFolderLabel();
            document.getElementById('docsPanel').innerHTML = '<div class="empty">暂无文档</div>';
            document.getElementById('faqsPanel').innerHTML = '<div class="empty">暂无 FAQ</div>';
            document.getElementById('imgGrid').innerHTML = '<div class="empty">暂无图片</div>';
            document.getElementById('statDocs').textContent = 0;
            document.getElementById('statChunks').textContent = 0;
            document.getElementById('statFaqs').textContent = 0;
            document.getElementById('statImages').textContent = 0;
        }
    }
    async function toggleDoc(id, status) {
        await api('/bases/' + kbId + '/docs/' + id + '/status', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ status: status === 'active' ? 'disabled' : 'active' }) });
        toast('文档状态已更新');
        docsCache = null;
        loadDocs();
    }

    // ── Tab ──
    function switchTab(tab) {
        currentTab = tab;
        document.querySelectorAll('.tab').forEach(t => t.classList.toggle('active', t.dataset.tab === tab));
        ['docs', 'faqs', 'images', 'settings'].forEach(k => {
            document.getElementById('tab-' + k).style.display = k === tab ? '' : 'none';
        });
        refresh();
    }

    function refresh() {
        if (!kbId) return;
        if (currentTab === 'docs') loadDocs();
        else if (currentTab === 'faqs') loadFaqs();
        else if (currentTab === 'images') loadImages();
        else loadSettings();
    }

    // ── 文件夹树 ──
    async function loadFolders() {
        const data = await api('/bases/' + kbId + '/folders');
        folders = data.folders || [];
        renderFolderTree();
        updateFolderLabel();
    }
    function renderFolderTree() {
        const byParent = {};
        folders.forEach(f => { const p = Number(f.parent_id) || 0; (byParent[p] = byParent[p] || []).push(f); });
        function liHtml(f) {
            const hasChild = !!(byParent[Number(f.id)] && byParent[Number(f.id)].length);
            const open = hasChild && !collapsedSet.has(Number(f.id));
            return '<li>' +
                '<div class="tree-item ' + (open ? 'open' : '') + ' ' + (Number(currentFolderId) === Number(f.id) ? 'active' : '') + '" data-fid="' + f.id + '" onclick="pickFolder(this,' + f.id + ')">' +
                (hasChild ? '<span class="arrow" onclick="event.stopPropagation();toggleFolder(this)">▶</span>' : '<span class="arrow" style="opacity:0">▶</span>') +
                '<span class="ico">' + (hasChild ? '📁' : '📄') + '</span>' +
                '<span class="name">' + esc(f.name) + '</span>' +
                '<span class="fa" title="重命名" onclick="event.stopPropagation();openFolderModal(' + f.id + ')">✎</span>' +
                '<span class="fa" title="删除" onclick="event.stopPropagation();deleteFolder(' + f.id + ')">🗑</span>' +
                '</div>' +
                (hasChild ? '<ul class="tree-children ' + (open ? 'show' : '') + '">' + (byParent[Number(f.id)] || []).map(liHtml).join('') + '</ul>' : '') +
                '</li>';
        }
        document.getElementById('folderTree').innerHTML =
            '<li><div class="tree-item root ' + (Number(currentFolderId) === 0 ? 'active' : '') + '" data-fid="0" onclick="pickFolder(this,0)"><span class="ico">📁</span><span class="name">全部文件</span></div></li>' +
            (byParent[0] || []).map(liHtml).join('');
    }
    function toggleFolder(el) {
        const fid = Number(el.parentElement.dataset.fid);
        if (collapsedSet.has(fid)) collapsedSet.delete(fid); else collapsedSet.add(fid);
        el.parentElement.classList.toggle('open');
        const ul = el.parentElement.nextElementSibling;
        if (ul) ul.classList.toggle('show');
    }
    function pickFolder(el, id) {
        currentFolderId = Number(id);
        document.querySelectorAll('#folderTree .tree-item').forEach(t => t.classList.toggle('active', Number(t.dataset.fid) === currentFolderId));
        updateFolderLabel();
        applyFolderFilter();
    }
    function updateFolderLabel() {
        const name = currentFolderId ? (folderName(currentFolderId) || '全部文件') : '全部文件';
        const d = document.getElementById('docFolderLabel'); if (d) d.textContent = '当前文件夹：' + name;
        const f = document.getElementById('faqFolderLabel'); if (f) f.textContent = '当前文件夹：' + name;
    }
    function applyFolderFilter() {
        if (currentTab === 'docs') { docsCache ? renderDocs() : loadDocs(); }
        else if (currentTab === 'faqs') { faqsCache ? renderFaqs() : loadFaqs(); }
        else if (currentTab === 'images') { imagesCache ? renderImages() : loadImages(); }
        else refresh();
    }

    // ── 文档 ──
    async function loadDocs() {
        renderPanelState('docsPanel', 'loading-state', '正在加载文档…');
        try {
            const data = await api('/bases/' + kbId + '/docs?page_size=1000');
            docsCache = data.items || [];
            renderDocs();
        } catch (e) {
            renderPanelState('docsPanel', 'error-state', '文档加载失败，请检查网络后重试。', 'loadDocs');
            toast('文档加载失败');
        }
    }
    function renderDocs() {
        const panel = document.getElementById('docsPanel');
        let items = docsCache || [];
        if (currentFolderId) items = items.filter(d => Number(d.folder_id) === currentFolderId);
        const kw = (document.getElementById('docSearch').value || '').trim().toLowerCase();
        if (kw) items = items.filter(d => (d.title || '').toLowerCase().includes(kw) || (d.file_name || '').toLowerCase().includes(kw));
        const status = document.getElementById('docStatusFilter').value;
        const chunkMethod = document.getElementById('docChunkFilter').value;
        const indexStatus = document.getElementById('docIndexFilter').value;
        if (status) items = items.filter(d => d.status === status);
        if (chunkMethod) items = items.filter(d => d.chunk_method === chunkMethod);
        if (indexStatus) items = items.filter(d => d.index_status === indexStatus);
        if (!items.length) {
            const hasFilter = !!(currentFolderId || kw || status || chunkMethod || indexStatus);
            renderPanelState('docsPanel', 'empty-state', hasFilter ? '没有符合筛选条件的文档' : '尚无文档');
            return;
        }
        const rows = items.map(d => '<tr>' +
            '<td class="col-title"><div class="cell-title">' + esc(d.title) + '</div><div class="cell-sub">' + esc(d.file_name || '') + '</div></td>' +
            '<td class="col-doc-secondary">' + esc(folderName(d.folder_id)) + '</td>' +
            '<td class="col-doc-secondary"><div>' + esc(d.category || '-') + '</div><div class="cell-sub">' + (d.tags ? esc(d.tags) : fileTypeLabel(d.file_type)) + '</div></td>' +
            '<td><span class="method-badge">' + methodLabel(d.chunk_method) + '</span></td>' +
            '<td class="col-doc-secondary">' + (d.chunk_count || 0) + '</td>' +
            '<td>' + indexTag(d.index_status) + '</td>' +
            '<td class="col-status">' + statusTag(d.status) + '</td>' +
            '<td class="col-doc-secondary">' + fmtTime(d.updated_at) + '</td>' +
            '<td class="col-actions"><div class="row-actions">' +
            '<button class="btn text sm" onclick="previewDoc(' + d.id + ')">预览</button>' +
            '<button class="btn text sm" onclick="openDocModal(' + d.id + ')">编辑</button>' +
            '<button class="btn text sm" onclick="toggleDoc(' + d.id + ',\'' + d.status + '\')">' + (d.status === 'active' ? '停用' : '启用') + '</button>' +
            '<button class="btn text sm" onclick="reindexDoc(' + d.id + ')">重索引</button>' +
            '<button class="btn text sm" style="color:var(--danger)" onclick="deleteDoc(' + d.id + ')">删除</button>' +
            '</div></td></tr>').join('');
        panel.innerHTML = '<div class="table-shell"><table class="docs-table"><thead><tr><th class="col-title">标题</th><th class="col-doc-secondary">文件夹</th><th class="col-doc-secondary">分类 / 标签</th><th>分块方式</th><th class="col-doc-secondary">分块数</th><th>索引状态</th><th class="col-status">状态</th><th class="col-doc-secondary">更新时间</th><th class="col-actions">操作</th></tr></thead><tbody>' + rows + '</tbody></table></div>';
    }
    async function previewDoc(id) {
        const data = await api('/bases/' + kbId + '/docs/' + id);
        const d = data.doc || {};
        document.getElementById('docPreviewTitle').textContent = '预览：' + (d.title || '未命名');
        document.getElementById('docPreviewContent').textContent = d.content || '';
        openModal('docPreviewMask');
    }
    async function openDocModal(id) {
        let d = null;
        if (id) { const data = await api('/bases/' + kbId + '/docs/' + id); d = data.doc || {}; }
        editingDocId = id || 0;
        document.getElementById('docMaskTitle').textContent = id ? '编辑文档' : '新增文档';
        document.getElementById('docTitle').value = d ? (d.title || '') : '';
        document.getElementById('docCategory').value = d ? (d.category || '') : '';
        document.getElementById('docTags').value = d ? (d.tags || '') : '';
        document.getElementById('docChunkMethod').innerHTML = chunkMethodOptions(d ? (d.chunk_method || 'paragraph') : 'paragraph');
        document.getElementById('docChunkMethod').disabled = !!id;
        document.getElementById('docChunkMethodHint').style.display = id ? '' : 'none';
        document.getElementById('docFolder').innerHTML = folderOptions(d ? d.folder_id : 0);
        document.getElementById('docContent').value = d ? (d.content || '') : '';
        openModal('docMask');
    }
    async function saveDoc() {
        const title = document.getElementById('docTitle').value.trim();
        const content = document.getElementById('docContent').value;
        if (!title || !content) return toast('标题与正文不能为空');
        const body = {
            title: title, content: content,
            category: document.getElementById('docCategory').value,
            tags: document.getElementById('docTags').value,
            folder_id: Number(document.getElementById('docFolder').value) || 0
        };
        if (editingDocId) {
            await api('/bases/' + kbId + '/docs/' + editingDocId, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
        } else {
            body.chunk_method = document.getElementById('docChunkMethod').value;
            await api('/bases/' + kbId + '/docs', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
        }
        closeModal('docMask'); toast('文档已保存'); docsCache = null; loadDocs();
    }
    async function reindexDoc(id) { await api('/bases/' + kbId + '/docs/' + id + '/reindex', { method: 'POST' }); toast('已重新索引'); docsCache = null; loadDocs(); }
    async function deleteDoc(id) { if (!confirm('确定删除该文档？')) return; await api('/bases/' + kbId + '/docs/' + id, { method: 'DELETE' }); toast('文档已删除'); docsCache = null; loadDocs(); }

    // ── FAQ ──
    async function loadFaqs() {
        renderPanelState('faqsPanel', 'loading-state', '正在加载 FAQ…');
        try {
            const data = await api('/bases/' + kbId + '/faqs?page_size=1000');
            faqsCache = data.items || [];
            renderFaqs();
        } catch (e) {
            renderPanelState('faqsPanel', 'error-state', 'FAQ 加载失败，请检查网络后重试。', 'loadFaqs');
            toast('FAQ 加载失败');
        }
    }
    function renderFaqs() {
        const panel = document.getElementById('faqsPanel');
        let items = faqsCache || [];
        if (currentFolderId) items = items.filter(f => Number(f.folder_id) === currentFolderId);
        const kw = (document.getElementById('faqSearch').value || '').trim().toLowerCase();
        if (kw) items = items.filter(f => (f.question || '').toLowerCase().includes(kw) || (f.answer || '').toLowerCase().includes(kw));
        if (!items.length) {
            renderPanelState('faqsPanel', 'empty-state', (currentFolderId || kw) ? '没有符合筛选条件的 FAQ' : '尚无 FAQ');
            return;
        }
        const rows = items.map(f => '<tr>' +
            '<td class="col-title"><div class="cell-title">' + esc(f.question) + '</div></td>' +
            '<td><div class="faq-answer-summary" title="' + esc(f.answer || '') + '">' + esc((f.answer || '').slice(0, 80) + ((f.answer || '').length > 80 ? '…' : '')) + '</div></td>' +
            '<td class="col-faq-secondary">' + esc(folderName(f.folder_id)) + '</td>' +
            '<td class="col-faq-secondary">' + esc(f.category || '-') + '</td>' +
            '<td class="col-faq-secondary">' + (f.alias_count || 0) + '</td>' +
            '<td class="col-faq-secondary">' + (f.hit_count || 0) + '</td>' +
            '<td class="col-status">' + statusTag(f.status) + '</td>' +
            '<td class="col-faq-secondary">' + esc(fmtTime(f.updated_at) || '-') + '</td>' +
            '<td class="col-actions"><div class="row-actions">' +
            '<button class="btn text sm" onclick="openFaqModal(' + f.id + ')">编辑</button>' +
            '<button class="btn text sm" onclick="toggleFaq(' + f.id + ',\'' + f.status + '\')">' + (f.status === 'active' ? '停用' : '启用') + '</button>' +
            '<button class="btn text sm" style="color:var(--danger)" onclick="deleteFaq(' + f.id + ')">删除</button>' +
            '</div></td></tr>').join('');
        panel.innerHTML = '<div class="table-shell"><table class="faq-table"><thead><tr><th class="col-title">问题</th><th>答案摘要</th><th class="col-faq-secondary">文件夹</th><th class="col-faq-secondary">分类</th><th class="col-faq-secondary">别名数</th><th class="col-faq-secondary">命中数</th><th class="col-status">状态</th><th class="col-faq-secondary">更新时间</th><th class="col-actions">操作</th></tr></thead><tbody>' + rows + '</tbody></table></div>';
    }
    async function openFaqModal(id) {
        let f = null;
        if (id) { const data = await api('/bases/' + kbId + '/faqs/' + id); f = data.faq || {}; }
        editingFaqId = id || 0;
        document.getElementById('faqMaskTitle').textContent = id ? '编辑 FAQ' : '新增 FAQ';
        document.getElementById('faqQuestion').value = f ? (f.question || '') : '';
        document.getElementById('faqAnswer').value = f ? (f.answer || '') : '';
        document.getElementById('faqCategory').value = f ? (f.category || '') : '';
        document.getElementById('faqAliases').value = f ? ((f.aliases || []).join(',')) : '';
        document.getElementById('faqFolder').innerHTML = folderOptions(f ? f.folder_id : 0);
        openModal('faqMask');
    }
    async function saveFaq() {
        const question = document.getElementById('faqQuestion').value.trim();
        const answer = document.getElementById('faqAnswer').value.trim();
        if (!question || !answer) return toast('标准问与答案不能为空');
        const aliases = document.getElementById('faqAliases').value.split(',').map(s => s.trim()).filter(Boolean);
        const body = { question: question, answer: answer, category: document.getElementById('faqCategory').value, aliases: aliases, folder_id: Number(document.getElementById('faqFolder').value) || 0 };
        if (editingFaqId) await api('/bases/' + kbId + '/faqs/' + editingFaqId, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
        else await api('/bases/' + kbId + '/faqs', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
        closeModal('faqMask'); toast('FAQ 已保存'); faqsCache = null; loadFaqs();
    }
    async function toggleFaq(id, cur) { await api('/bases/' + kbId + '/faqs/' + id + '/status', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ status: cur === 'active' ? 'disabled' : 'active' }) }); toast('状态已更新'); faqsCache = null; loadFaqs(); }
    async function deleteFaq(id) { if (!confirm('确定删除该 FAQ？')) return; await api('/bases/' + kbId + '/faqs/' + id, { method: 'DELETE' }); toast('FAQ 已删除'); faqsCache = null; loadFaqs(); }

    // ── 图片 ──
    async function loadImages() {
        renderPanelState('imgGrid', 'loading-state', '正在加载图片…');
        try {
            const data = await api('/bases/' + kbId + '/images?page_size=500');
            imagesCache = data.items || [];
            renderImages();
        } catch (e) {
            renderPanelState('imgGrid', 'error-state', '图片加载失败，请检查网络后重试。', 'loadImages');
            toast('图片加载失败');
        }
    }
    function renderImages() {
        const grid = document.getElementById('imgGrid');
        let items = imagesCache || [];
        if (currentFolderId) items = items.filter(i => Number(i.folder_id) === currentFolderId);
        const kw = (document.getElementById('imgSearch').value || '').trim().toLowerCase();
        if (kw) items = items.filter(i => (i.caption || '').toLowerCase().includes(kw));
        if (!items.length) {
            renderPanelState('imgGrid', 'empty-state', (currentFolderId || kw) ? '没有符合筛选条件的图片' : '尚无图片');
            return;
        }
        grid.innerHTML = items.map(i => {
            const src = i.file_path ? ('/uploads/' + i.file_path) : '';
            const phClass = 'ph ph-' + ((Number(i.id) % 6) + 1);
            return '<div class="img-card">' +
                '<div class="img-thumb">' +
                '<div class="ph ' + phClass + '">🖼</div>' +
                (src ? '<img src="' + esc(src) + '" alt="" style="position:absolute;inset:0;width:100%;height:100%;object-fit:cover" onerror="this.remove()">' : '') +
                '<span class="badge tag ' + esc(i.index_status) + '"><span class="dot"></span>' + esc(INDEX_LABELS[i.index_status] || i.index_status) + '</span>' +
                '</div>' +
                '<div class="img-meta">' +
                '<div class="img-cap" title="' + esc(i.caption || '') + '">' + esc(i.caption || '未命名') + '</div>' +
                '<div class="img-foot">' +
                '<span class="cell-sub">' + esc(folderName(i.folder_id)) + ' · ' + fmtTime(i.created_at).slice(0, 10) + '</span>' +
                '<div class="row-actions">' +
                '<button class="btn text sm" onclick="previewImage(' + i.id + ')">预览</button>' +
                '<button class="btn text sm" style="color:var(--danger)" onclick="deleteImage(' + i.id + ')">删除</button>' +
                '</div>' +
                '</div>' +
                '</div>' +
                '</div>';
        }).join('');
    }
    function previewImage(id) {
        const i = (imagesCache || []).find(x => Number(x.id) === Number(id));
        if (!i) return;
        document.getElementById('previewImg').style.display = '';
        document.getElementById('previewImg').src = i.file_path ? ('/uploads/' + i.file_path) : '';
        document.getElementById('previewCap').textContent = i.caption || '未命名';
        document.getElementById('previewFolder').textContent = folderPath(i.folder_id) || '全部文件';
        document.getElementById('previewTime').textContent = fmtTime(i.created_at);
        openModal('previewMask');
    }
    function openImageUpload() {
        document.getElementById('imgFileInput').value = '';
        document.getElementById('imgCaption').value = '';
        document.getElementById('imgFolder').innerHTML = folderOptions(currentFolderId || 0);
        openModal('imgUploadMask');
    }
    async function uploadImage() {
        const file = document.getElementById('imgFileInput').files[0];
        if (!file) return toast('请选择图片');
        const fd = new FormData();
        fd.append('file', file);
        fd.append('caption', document.getElementById('imgCaption').value);
        fd.append('folder_id', String(document.getElementById('imgFolder').value || 0));
        try {
            const res = await fetch(API + '/bases/' + kbId + '/images', { method: 'POST', headers: authHeaders(), body: fd });
            const data = await res.json().catch(() => ({}));
            if (res.status === 401) { localStorage.removeItem('agent_zs_token'); window.location.href = '/login'; return; }
            if (!res.ok) {
                const msg = (data.detail && typeof data.detail === 'object') ? (data.detail.message || '上传失败') : (data.message || data.detail || '上传失败');
                throw new Error(msg);
            }
            closeModal('imgUploadMask'); toast('图片上传成功'); imagesCache = null; loadImages();
        } catch (e) { alert(e.message); }
    }
    async function deleteImage(id) { if (!confirm('确定删除该图片？')) return; await api('/bases/' + kbId + '/images/' + id, { method: 'DELETE' }); toast('图片已删除'); imagesCache = null; loadImages(); }

    // ── 文件夹管理 ──
    function openFolderModal(id) {
        editingFolderId = id || 0;
        document.getElementById('folderMaskTitle').textContent = id ? '重命名文件夹' : '新建文件夹';
        document.getElementById('folderName').value = id ? (folderName(id) === '-' ? '' : folderName(id)) : '';
        document.getElementById('folderParentField').style.display = id ? 'none' : '';
        document.getElementById('folderParent').innerHTML = folderOptions(id ? 0 : (currentFolderId || 0));
        openModal('folderMask');
    }
    async function saveFolder() {
        const name = document.getElementById('folderName').value.trim();
        if (!name) return toast('请输入文件夹名称');
        if (editingFolderId) {
            await api('/bases/' + kbId + '/folders/' + editingFolderId, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: name }) });
        } else {
            const parent_id = Number(document.getElementById('folderParent').value) || 0;
            await api('/bases/' + kbId + '/folders', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: name, parent_id: parent_id }) });
        }
        closeModal('folderMask'); toast(editingFolderId ? '文件夹已重命名' : '文件夹已创建'); loadFolders();
    }
    async function deleteFolder(id) {
        if (!confirm('确定删除该文件夹？')) return;
        try { await api('/bases/' + kbId + '/folders/' + id, { method: 'DELETE' }); toast('文件夹已删除'); loadFolders(); }
        catch (e) { alert(e.message); }
    }

    // ── 批量上传 ──
    function openBatchUpload() {
        batchFiles = [];
        document.getElementById('batchFileInput').value = '';
        document.getElementById('batchFileList').innerHTML = '';
        updateBatchConfirm();
        openModal('batchMask');
    }
    function pickFiles() { document.getElementById('batchFileInput').click(); }
    document.getElementById('batchFileInput').addEventListener('change', e => handleFiles(e.target.files));
    (function () {
        const dz = document.getElementById('dropzone');
        dz.addEventListener('dragover', e => { e.preventDefault(); dz.classList.add('drag'); });
        dz.addEventListener('dragleave', () => dz.classList.remove('drag'));
        dz.addEventListener('drop', e => { e.preventDefault(); dz.classList.remove('drag'); handleFiles(e.dataTransfer.files); });
    })();
    function handleFiles(files) {
        Array.from(files || []).forEach(file => {
            const name = file.name || '';
            const ext = (name.split('.').pop() || '').toLowerCase();
            if (ext !== 'txt' && ext !== 'md') { toast('已跳过不支持的文件：' + name); return; }
            readFileText(file).then(content => addBatchFile(name, content, file.size)).catch(() => toast('读取文件失败：' + name));
        });
    }
    function readFileText(file) {
        return new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(String(reader.result || ''));
            reader.onerror = () => reject(reader.error);
            reader.readAsText(file);
        });
    }
    function addBatchFile(name, content, size) {
        const idx = batchFiles.length;
        batchFiles.push({ file_name: name, content: content, size: size, status: 'analyzing', method: 'paragraph', reason: '', chunk_size: 500, folder_id: currentFolderId || 0 });
        renderBatchFiles();
        analyzeFile(idx);
    }
    async function analyzeFile(idx) {
        const f = batchFiles[idx];
        if (!f) return;
        try {
            const r = await api('/bases/' + kbId + '/docs/chunk-recommend', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ content: f.content }) });
            f.method = r.method || 'paragraph';
            f.reason = r.reason || '';
            f.chunk_size = r.chunk_size || 500;
            f.status = 'done';
        } catch (e) {
            f.method = 'paragraph'; f.reason = '推荐失败，已回退默认段落分块'; f.chunk_size = 500; f.status = 'done';
        }
        renderBatchFiles();
    }
    function renderBatchFiles() {
        const wrap = document.getElementById('batchFileList');
        if (!batchFiles.length) { wrap.innerHTML = '<div class="empty" style="padding:20px">尚未选择文件</div>'; updateBatchConfirm(); return; }
        const successCount = batchFiles.filter(f => f.status === 'success').length;
        const failedCount = batchFiles.filter(f => f.status === 'failed').length;
        const summary = (successCount || failedCount) ? '<div class="batch-result-summary"><span>入库结果：成功 ' + successCount + ' 个，失败 ' + failedCount + ' 个</span>' +
            (failedCount ? '<button class="btn ghost sm" onclick="retryBatchFailures()">重试失败项</button>' : '') + '</div>' : '';
        wrap.innerHTML = summary + batchFiles.map((f, i) => {
            const ext = (f.file_name.split('.').pop() || '').toLowerCase();
            const meta = (ext === 'md' ? 'Markdown' : '纯文本') + ' · ' + fmtSize(f.size);
            let reco = '';
            if (f.status === 'done' || f.status === 'failed') {
                reco = '<div class="reco">' +
                    '<div class="grp"><label>分块方式</label><select id="bm_' + i + '" onchange="batchFiles[' + i + '].method=this.value">' + chunkMethodOptions(f.method) + '</select></div>' +
                    '<div class="grp"><label>目标大小（字）</label><input id="bs_' + i + '" type="number" value="' + f.chunk_size + '" onchange="batchFiles[' + i + '].chunk_size=Number(this.value)||0"></div>' +
                    '<div class="grp"><label>所属文件夹</label><select id="bf_' + i + '" onchange="batchFiles[' + i + '].folder_id=Number(this.value)||0">' + folderOptions(f.folder_id) + '</select></div>' +
                    '<div class="reason">🤖 <b>推荐理由：</b>' + esc(f.reason || '（无）') + '</div>' +
                    '</div>';
            }
            const statusText = f.status === 'analyzing' ? '⏳ 分析中…' :
                f.status === 'uploading' ? '⏳ 入库中…' :
                f.status === 'success' ? '✓ 入库成功' :
                f.status === 'failed' ? '✕ 入库失败' : '✓ 已分析';
            const errorLine = f.status === 'failed' ? '<div class="batch-error">' + esc(f.error || '入库失败，请重试') + '</div>' : '';
            return '<div class="file-item">' +
                '<div class="row">' +
                '<div class="fico">📄</div>' +
                '<div class="finfo"><div class="fname">' + esc(f.file_name) + '</div><div class="fmeta">' + meta + '</div></div>' +
                '<div class="fstatus ' + f.status + '">' + statusText + '</div>' +
                '</div>' + errorLine + reco +
                '</div>';
        }).join('');
        updateBatchConfirm();
    }
    function updateBatchConfirm() {
        const ready = batchFiles.filter(f => f.status === 'done').length;
        const btn = document.getElementById('batchConfirmBtn');
        btn.disabled = !ready;
        btn.textContent = ready ? ('确认入库（' + ready + ' 个文件）') : '确认入库';
    }
    function retryBatchFailures() {
        const failed = batchFiles.filter(f => f.status === 'failed');
        if (!failed.length) return toast('暂无失败项');
        failed.forEach(f => { f.status = 'done'; f.error = ''; });
        confirmBatch();
    }
    async function confirmBatch() {
        const ready = batchFiles.filter(f => f.status === 'done');
        if (!ready.length) return toast('暂无可入库文件');
        const files = ready.map(f => ({ file_name: f.file_name, content: f.content, category: '', folder_id: f.folder_id, chunk_method: f.method, chunk_size: f.chunk_size }));
        const btn = document.getElementById('batchConfirmBtn');
        btn.disabled = true; btn.textContent = '入库中…';
        ready.forEach(f => { f.status = 'uploading'; f.error = ''; });
        renderBatchFiles();
        try {
            const r = await api('/bases/' + kbId + '/docs/upload-batch', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ files: files }) });
            const results = r.results || [];
            ready.forEach((f, i) => {
                const result = results[i] || { ok: false, error: '服务未返回该文件的处理结果' };
                f.status = result.ok ? 'success' : 'failed';
                f.error = result.ok ? '' : String(result.error || '入库失败，请重试');
            });
            const ok = results.filter(x => x.ok).length;
            const fail = ready.length - ok;
            let msg = '已入库 ' + ok + ' 个文档';
            if (fail) msg += '，失败 ' + fail + ' 个';
            toast(msg);
            renderBatchFiles();
            if (!fail) {
                batchFiles = [];
                document.getElementById('batchFileInput').value = '';
                closeModal('batchMask');
            }
            if (ok) { docsCache = null; loadDocs(); }
        } catch (e) {
            ready.forEach(f => { f.status = 'failed'; f.error = String(e.message || '入库请求失败，请重试'); });
            renderBatchFiles();
            toast('入库请求失败，失败项可重试');
        }
        if (batchFiles.some(f => f.status === 'failed')) updateBatchConfirm();
    }

    // ── 设置 ──
    async function loadSettings() {
        renderSettingsState('loading-state', '正在加载设置…');
        try {
            await loadBases();
            const b = bases.find(x => Number(x.id) === Number(kbId)) || {};
            let imgTotal = 0;
            let imageStatFailed = false;
            try { const img = await api('/bases/' + kbId + '/images?page_size=1'); imgTotal = img.total || 0; }
            catch (e) { imageStatFailed = true; }
            document.getElementById('statDocs').textContent = b.doc_count || 0;
            document.getElementById('statChunks').textContent = b.chunk_count || 0;
            document.getElementById('statFaqs').textContent = b.faq_count || 0;
            document.getElementById('statImages').textContent = imgTotal;
            document.getElementById('baseName').textContent = b.name || '-';
            document.getElementById('baseDesc').textContent = b.description || '暂无描述';
            document.getElementById('baseModel').textContent = b.embedding_model || '-';
            document.getElementById('baseCreator').textContent = b.created_by_name || '-';
            document.getElementById('baseUpdater').textContent = b.updated_by_name || '-';
            document.getElementById('baseCreatedAt').textContent = fmtTime(b.created_at);
            document.getElementById('baseUpdatedAt').textContent = fmtTime(b.updated_at);
            document.getElementById('baseStatus').innerHTML = statusTag(b.status);
            const tbtn = document.getElementById('baseToggleBtn');
            if (tbtn) tbtn.textContent = b.status === 'active' ? '停用' : '启用';
            if (imageStatFailed) {
                renderSettingsState('error-state', '图片统计加载失败，其他设置信息仍可使用。', 'loadSettings');
                toast('图片统计加载失败');
            } else renderSettingsState('', '');
        } catch (e) {
            renderSettingsState('error-state', '设置加载失败，请检查网络后重试。', 'loadSettings');
            toast('设置加载失败');
        }
    }

    (async function init() {
        try { await loadBases(); } catch (e) { toast('加载知识库失败：' + e.message); }
        if (kbId) {
            try { await loadFolders(); } catch (e) { toast('加载文件夹失败：' + e.message); }
            refresh();
        }
    })();
</script>
</div>
</body>
</html>
    """
