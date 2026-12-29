"""工具输入和会话内容只能出现在对话中，审计和运行日志保留固定大小摘要。"""

import asyncio
import json
import logging
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException, UploadFile

from app import config, db, security
from app.agent import provider, runtime, tools
from app.api import agent, chat_sessions
from app.http_access import current_request_id

PRIVATE = "SENSITIVE_AGENT_INPUT"
CTX = security.UserContext(user_id="tester", role="admin")


@pytest.fixture
def audit_rows(monkeypatch):
    rows = []
    session = Mock()
    session.add.side_effect = rows.append
    monkeypatch.setattr(config, "ENABLE_ACCESS_LOG", True)
    monkeypatch.setattr(db, "SessionLocal", lambda: session)
    monkeypatch.setattr(provider, "is_configured", lambda: True)
    return rows


@pytest.fixture
def logs(monkeypatch, caplog):
    for name in ("agent", "access"):
        logger = logging.getLogger(name)
        monkeypatch.setattr(logger, "disabled", False)
        monkeypatch.setattr(logger, "propagate", True)
        caplog.set_level(logging.DEBUG, logger=name)
    yield caplog
    for record in caplog.get_records("call"):
        if record.name in {"agent", "access"}:
            assert PRIVATE not in record.getMessage()
            assert PRIVATE not in repr(record.args)
            assert record.exc_info is None


@pytest.mark.parametrize("fail", [True, False])
def test_stream_keeps_original_arguments_but_records_only_counts(
    monkeypatch,
    audit_rows,
    logs,
    fail,
):
    args = {"rows": [{PRIVATE: PRIVATE * 1024}], "filename": PRIVATE}
    call = provider.ToolCall(id="t1", name="write_report", arguments=json.dumps(args))
    results = iter(
        [
            provider.ChatResult(content="", tool_calls=[call]),
            provider.ChatResult(content="done", tool_calls=[]),
        ]
    )

    def stream(messages, schema=None):
        yield "result", next(results)

    tool = Mock(return_value={"ok": True})
    if fail:
        tool.side_effect = RuntimeError(PRIVATE)
    monkeypatch.setattr(provider, "chat_stream", stream)
    monkeypatch.setitem(tools._REGISTRY, "write_report", tool)
    events = list(runtime.run_stream(None, [], CTX))

    tool.assert_called_once_with(None, args, CTX)
    assert events[0]["args"] == args
    assert events[1]["ok"] is not fail
    assert events[-1]["tool_calls"] == [{"name": "write_report", "args": args}]
    [row] = audit_rows
    assert row.action == "agent_tool:write_report"
    assert row.detail == {"arg_count": 2}
    assert ("error_type=RuntimeError" in logs.text) is fail


def test_unknown_tool_name_is_untrusted(audit_rows, logs):
    result = tools.dispatch(None, PRIVATE, {PRIVATE: PRIVATE}, CTX)
    assert "未知工具" in result["error"]
    [row] = audit_rows
    assert row.action == "agent_tool:unknown"
    assert row.detail == {"arg_count": 1}


async def _consume(response):
    return [event async for event in response.body_iterator]


def test_provider_failure_and_question_are_private(monkeypatch, audit_rows, logs):
    monkeypatch.setattr(
        agent, "get_settings", lambda: SimpleNamespace(enable_agent=True)
    )
    monkeypatch.setattr(provider, "chat_stream", Mock(side_effect=ValueError(PRIVATE)))
    request = agent.ChatRequest(messages=[{"role": "user", "content": PRIVATE}])
    with pytest.raises(HTTPException) as exc:
        agent.chat(request, db=None, ctx=CTX)
    assert exc.value.status_code == 502
    stream = agent.chat_stream(request, db=None, ctx=CTX)
    [error] = asyncio.run(_consume(stream))
    assert PRIVATE not in error
    assert [row.action for row in audit_rows] == ["chat", "chat_stream"]
    assert [row.detail for row in audit_rows] == [{"message_length": len(PRIVATE)}] * 2
    assert logs.text.count("error_type=ValueError") == 2


def test_upload_filename_is_private(monkeypatch, audit_rows, logs):
    upload = UploadFile(file=BytesIO(b"example"), size=7, filename=PRIVATE)
    save = Mock(return_value={"file_id": "saved"})
    monkeypatch.setattr(agent.agent_files, "save_upload", save)
    assert asyncio.run(agent.upload(file=upload, ctx=CTX)) == {"file_id": "saved"}
    save.assert_called_once_with(b"example", PRIVATE, CTX.user_id)
    [row] = audit_rows
    assert row.detail == {"size_bytes": 7}


@pytest.mark.parametrize("endpoint", [agent.preview_file, agent.download])
@pytest.mark.parametrize(
    "file_id, expected", [(PRIVATE, None), ("ABC001ABC001", "abc001abc001")]
)
def test_file_audit_allows_only_normalized_identifiers(
    endpoint,
    file_id,
    expected,
    monkeypatch,
    audit_rows,
):
    def missing_file(_):
        raise agent.agent_files.FileError("missing")

    monkeypatch.setattr(agent.agent_files, "owner_of", missing_file)
    with pytest.raises(HTTPException) as exc:
        endpoint(file_id, ctx=CTX)
    assert exc.value.status_code == 404
    [row] = audit_rows
    assert row.detail == {"file_id": expected}


def test_session_keeps_question_and_hides_checkpoint_error(
    monkeypatch, audit_rows, logs
):
    session = SimpleNamespace(id=7839, title="session")
    store = Mock()
    store.save_assistant_progress.side_effect = ValueError(PRIVATE)
    monkeypatch.setattr(chat_sessions, "chat_store", store)
    monkeypatch.setattr(chat_sessions, "_require_agent_enabled", lambda: None)
    monkeypatch.setattr(chat_sessions, "_owned_or_404", lambda *args: session)

    def interrupted(*args, **kwargs):
        yield {"type": "delta", "text": "partial"}
        raise RuntimeError(PRIVATE)

    monkeypatch.setattr(runtime, "run_stream", interrupted)
    request = chat_sessions.SendMessageRequest(message=PRIVATE)
    request_id = "efbff8af9f1a485d80d2bdadeaa5ec74"
    token = current_request_id.set(request_id)
    try:
        response = chat_sessions.chat_stream(session.id, request, db=Mock(), ctx=CTX)
    finally:
        current_request_id.reset(token)
    events = asyncio.run(_consume(response))
    assert PRIVATE not in str(events)
    assert store.append_message.call_args.args[-1] == PRIVATE
    [row] = audit_rows
    assert row.detail == {"session_id": session.id, "message_length": len(PRIVATE)}
    assert "error_type=ValueError" in logs.text
    assert "error_type=RuntimeError" in logs.text
    assert logs.text.count(request_id) == 2
