from pathlib import Path


QUERY_SOURCE = (Path(__file__).parents[1] / "app" / "routers" / "query.py").read_text(
    encoding="utf-8"
)
ORCHESTRATOR_SOURCE = (
    Path(__file__).parents[1] / "app" / "orchestrator" / "orchestrator.py"
).read_text(encoding="utf-8")


def test_query_stream_forwards_user_visible_token_events():
    assert "async def token_stream" in QUERY_SOURCE
    assert '"type": "token"' in QUERY_SOURCE
    assert "stream_callback=token_stream" in QUERY_SOURCE
    assert "stream_callback" in ORCHESTRATOR_SOURCE


def test_query_stream_forwards_confirmation_metadata_to_orchestrator():
    """SSE 二次确认必须把预览请求 ID 传入编排层。"""
    assert "confirm=confirm" in QUERY_SOURCE
    assert "confirmation_request_id=request_id" in QUERY_SOURCE
    assert 'result.setdefault("capability"' in ORCHESTRATOR_SOURCE
    assert 'result.setdefault("trace_id"' in ORCHESTRATOR_SOURCE
