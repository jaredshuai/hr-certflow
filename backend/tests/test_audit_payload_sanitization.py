"""审计载荷脱敏与截断的契约测试（``sanitize_audit_payload`` / ``load_audit_logs_for_resources``）。

守护用例集（``pytest-mutation.ini``）的一部分，不依赖数据库。字符串里的值级凭据掩码
（``token=`` / ``Authorization:`` 等形态）在 test_notification_redaction.py；请求上下文与
``record_audit`` 落库在 test_audit_context.py。
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.dialects import postgresql

from app.models import AuditLog
from app.services.audit import load_audit_logs_for_resources, sanitize_audit_payload

# 每个词条一个键名：只命中该词条，并覆盖大小写与嵌入长键名的写法。某个词条被改坏时对应用例失败。
SENSITIVE_KEY_EXAMPLES = [
    pytest.param("Authorization", id="authorization"),
    pytest.param("cookie", id="cookie"),
    pytest.param("email", id="email"),
    pytest.param("id_card_number", id="id_card"),
    pytest.param("identity_no", id="identity"),
    pytest.param("employeeMobile", id="mobile"),
    pytest.param("new_password", id="password"),
    pytest.param("phone", id="phone"),
    pytest.param("document_read_url", id="read_url"),
    pytest.param("client_secret", id="secret"),
    pytest.param("Session-Id", id="session-id"),
    pytest.param("SESSION_ID", id="session_id"),
    pytest.param("sessionId", id="sessionid"),
    pytest.param("refreshToken", id="token"),
    pytest.param("upload_url", id="upload_url"),
]

DEPTH_MARKER = "[max_depth_exceeded]"
BASE_TIME = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)


@pytest.mark.parametrize("key", SENSITIVE_KEY_EXAMPLES)
def test_sensitive_key_masks_whole_value(key: str) -> None:
    """键名命中屏蔽表（不分大小写，可嵌在长键名里）时整值换成 ***，与值的内容无关。"""
    value = "plain-looking-value"  # 不含任何凭据形态：被掩掉只能是键名规则的作用

    assert sanitize_audit_payload({key: value, "note": "保留"}) == {key: "***", "note": "保留"}


def test_sensitive_key_masks_nested_container_without_descending() -> None:
    payload = {"access_token": {"raw": "abc123", "parts": ["abc123"]}}

    assert sanitize_audit_payload(payload) == {"access_token": "***"}


def test_scalar_values_pass_through_with_their_types() -> None:
    payload = {"count": 5, "ratio": 0.5, "ok": True, "flag": False, "nothing": None}

    assert sanitize_audit_payload(payload) == payload
    assert sanitize_audit_payload(None) is None


def test_non_json_values_are_stringified_so_the_payload_stays_serializable() -> None:
    resource_id = uuid.UUID("6f1c0f3e-3b3a-4d0b-9a57-6d2f0c3f9a11")
    happened_at = datetime(2026, 11, 30, 8, 30, tzinfo=UTC)

    sanitized = sanitize_audit_payload(
        {"resource_id": resource_id, "happened_at": happened_at, "tags": {"b", "a"}, "pair": ("x", "y")}
    )

    assert sanitized["resource_id"] == str(resource_id)
    assert sanitized["happened_at"] == str(happened_at)
    assert sorted(sanitized["tags"]) == ["a", "b"]
    assert sanitized["pair"] == ["x", "y"]
    json.dumps(sanitized)


@pytest.mark.parametrize(
    ("length", "expected_tail"),
    [(512, ""), (513, "...[truncated 1 chars]")],
    ids=["at-limit-kept", "one-over-truncated"],
)
def test_string_truncation_boundary(length: int, expected_tail: str) -> None:
    sanitized = sanitize_audit_payload({"note": "a" * length})

    assert sanitized == {"note": "a" * 512 + expected_tail}


@pytest.mark.parametrize(
    ("key_count", "dropped"),
    [(50, 0), (51, 1), (75, 25)],
    ids=["at-limit", "one-over", "quarter-over"],
)
def test_dict_keys_beyond_limit_are_dropped_and_counted(key_count: int, dropped: int) -> None:
    payload = {f"field_{index:03d}": index for index in range(key_count)}

    sanitized = sanitize_audit_payload(payload)

    expected = dict(list(payload.items())[:50])
    if dropped:
        expected["__truncated_keys__"] = dropped
    assert sanitized == expected


@pytest.mark.parametrize(
    ("item_count", "dropped"),
    [(20, 0), (21, 1)],
    ids=["at-limit", "one-over"],
)
def test_list_items_beyond_limit_are_dropped_and_counted(item_count: int, dropped: int) -> None:
    items = list(range(item_count))

    sanitized = sanitize_audit_payload({"items": items})

    expected = items[:20] + ([{"__truncated_items__": dropped}] if dropped else [])
    assert sanitized == {"items": expected}


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        pytest.param({"a": {"b": {"c": {"d": "x"}}}}, {"a": {"b": {"c": {"d": "x"}}}}, id="dicts-at-limit"),
        pytest.param(
            {"a": {"b": {"c": {"d": {"e": {"f": "x"}}}}}},
            {"a": {"b": {"c": {"d": {"e": DEPTH_MARKER}}}}},
            id="dict-one-deeper",
        ),
        pytest.param([[[[["s"]]]]], [[[[["s"]]]]], id="lists-at-limit"),
        pytest.param([[[[[["s"]]]]]], [[[[[DEPTH_MARKER]]]]], id="lists-one-deeper"),
        pytest.param(
            {"a": [{"b": {"c": {"d": {"e": "x"}}}}]}, {"a": [{"b": {"c": {"d": DEPTH_MARKER}}}]}, id="mixed-one-deeper"
        ),
    ],
)
def test_containers_nested_deeper_than_max_depth_are_replaced(payload: Any, expected: Any) -> None:
    """根下允许 4 层嵌套（第 4 层的容器照常脱敏）；第 5 层的 dict / list 整体换成标记，深度按 dict 与 list 合计。"""
    assert sanitize_audit_payload(payload) == expected


class _ScalarResult:
    def __init__(self, items: list[AuditLog]) -> None:
        self._items = items

    def all(self) -> list[AuditLog]:
        return list(self._items)


class _CapturingDb:
    """只记录 ``scalars`` 收到的查询语句并返回预置日志行，不连数据库。"""

    def __init__(self, logs: list[AuditLog] | None = None) -> None:
        self.logs = logs or []
        self.statements: list[Any] = []

    def scalars(self, statement: Any) -> _ScalarResult:
        self.statements.append(statement)
        return _ScalarResult(self.logs)


def _audit_log(log_id: uuid.UUID, minutes_ago: int) -> AuditLog:
    return AuditLog(id=log_id, created_at=BASE_TIME - timedelta(minutes=minutes_ago))


def _compiled_sql(statement: Any) -> str:
    """按 PostgreSQL 方言编译，参数内联成字面量，便于断言 LIMIT 等取值。"""
    return str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


@pytest.mark.parametrize("resource_ids", [[], [None], [None, ""]], ids=["empty", "none", "none-and-blank"])
def test_load_audit_logs_skips_the_query_without_usable_ids(resource_ids: list) -> None:
    db = _CapturingDb()

    assert load_audit_logs_for_resources(db, resource_ids) == []
    assert db.statements == []


def test_load_audit_logs_queries_text_ids_newest_first_with_the_default_limit() -> None:
    certificate_id = uuid.UUID("6f1c0f3e-3b3a-4d0b-9a57-6d2f0c3f9a11")
    db = _CapturingDb()

    load_audit_logs_for_resources(db, [certificate_id, "legacy-id", certificate_id, None])

    [statement] = db.statements
    compiled = statement.compile(dialect=postgresql.dialect())
    # UUID 转成文本、重复与空值去掉后进 IN 列表；按时间倒序取最新的 100 条。
    assert sorted(compiled.params["resource_id_1"]) == sorted([str(certificate_id), "legacy-id"])
    assert "ORDER BY audit_log.created_at DESC" in str(compiled)
    assert _compiled_sql(statement).rstrip().endswith("LIMIT 100")


def test_load_audit_logs_honors_an_explicit_limit() -> None:
    db = _CapturingDb()

    load_audit_logs_for_resources(db, ["employee-1"], limit=5)

    [statement] = db.statements
    assert _compiled_sql(statement).rstrip().endswith("LIMIT 5")


def test_load_audit_logs_returns_unique_logs_newest_first() -> None:
    older = _audit_log(uuid.UUID(int=1), minutes_ago=30)
    newer = _audit_log(uuid.UUID(int=2), minutes_ago=10)
    newest = _audit_log(uuid.UUID(int=3), minutes_ago=0)
    db = _CapturingDb([older, newest, older, newer])

    assert load_audit_logs_for_resources(db, ["employee-1"]) == [newest, newer, older]
