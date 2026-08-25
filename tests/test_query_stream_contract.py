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
