from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict


def strip_non_blank(value: str, *, field_label: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field_label} must not be blank")
    return stripped


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class HealthResponse(BaseModel):
    status: str
    service: str
    environment: str
    timestamp: datetime


class MeResponse(BaseModel):
    """当前请求的可信操作人身份。

    ``authenticated=False`` 表示 dev 固定开发操作人（``source=dev-unauthenticated``），
    不是真实登录身份。未认证请求在中间件层即返回 401，不会到达此处。
    """

    name: str | None
    source: str | None
    authenticated: bool


class SessionMeResponse(MeResponse):
    """jxccs-access 模式下的当前主体（业务会话，#33 第 3 步）。

    ``name`` 为展示用姓名（``display_name``，缺失时退回 ``sub``）；``source`` 为中性标签：
    真实登录为 ``oidc``（issuer 身份在 ``issuer_key``），mock 会话为 ``mock``；旧版存量会话里
    的遗留值 ``casdoor`` 读回时同样按 ``oidc`` 返回。
    ``csrf_token`` 供前端写请求放进 ``X-CSRF-Token`` 头。
    """

    issuer_key: str
    sub: str
    display_name: str | None
    employee_id: str | None
    department_ids: list[str]
    csrf_token: str | None
