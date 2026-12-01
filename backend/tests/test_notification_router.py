"""通知渠道分派与投递契约（``NotificationRouter.send_to_hr``）。

守护用例集（``pytest-mutation.ini``）的一部分，不依赖网络与数据库：``httpx.Client`` 与
``smtplib.SMTP`` 都换成记录调用的替身。Webhook URL 脱敏、失败原因码与审计值级掩码的回归
在 test_notification_redaction.py。
"""

from __future__ import annotations

import logging
import smtplib
from email.message import EmailMessage

import httpx
import pytest

from app.core.config import Settings
from app.services import notifications as notifications_module
from app.services.notifications import NotificationMessage, NotificationRouter

MESSAGE_TITLE = "证书即将到期提醒"
MESSAGE_CONTENT = "员工：张三\n请 HR 在系统中记录处理反馈。"
MESSAGE_TEXT = f"{MESSAGE_TITLE}\n{MESSAGE_CONTENT}"

# 三家机器人 API 的文本消息体互不兼容（发错体等于静默丢消息），凭据位置也不同：
# 企微 / 钉钉在 query，飞书在 path 末段。target 是落进 ReminderEvent 与审计的脱敏地址。
WEBHOOKS = {
    "wecom": {
        "url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=wecom-key",
        "target": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send",
        "payload": {"msgtype": "text", "text": {"content": MESSAGE_TEXT}},
    },
    "feishu": {
        "url": "https://open.feishu.cn/open-apis/bot/v2/hook/feishu-token",
        "target": "https://open.feishu.cn/open-apis/bot/v2/hook/***",
        "payload": {"msg_type": "text", "content": {"text": MESSAGE_TEXT}},
    },
    "dingtalk": {
        "url": "https://oapi.dingtalk.com/robot/send?access_token=dingtalk-token",
        "target": "https://oapi.dingtalk.com/robot/send",
        "payload": {"msgtype": "text", "text": {"content": MESSAGE_TEXT}},
    },
}
WEBHOOK_CHANNELS = list(WEBHOOKS)


class _WebhookRecorder:
    """``httpx.Client`` 替身：不发包，记下每次 post 的 URL 与 JSON 体，按 ``status_code`` 回上游状态码。"""

    def __init__(self) -> None:
        self.posts: list[dict[str, object]] = []
        self.status_code = 200

    def client(self, **_kwargs: object) -> _WebhookRecorder:
        return self

    def __enter__(self) -> _WebhookRecorder:
        return self

    def __exit__(self, *_args: object) -> bool:
        return False

    def post(self, url: str, *, json: object) -> httpx.Response:
        self.posts.append({"url": url, "json": json})
        return httpx.Response(self.status_code, request=httpx.Request("POST", url))


class _FailingWebhookClient:
    """``httpx.Client`` 替身：post 直接抛出传输层异常（连接被拒、超时等，响应还没拿到）。"""

    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    def __enter__(self) -> _FailingWebhookClient:
        return self

    def __exit__(self, *_args: object) -> bool:
        return False

    def post(self, *_args: object, **_kwargs: object) -> httpx.Response:
        raise self._exc


class _RecordingSmtp:
    """``smtplib.SMTP`` 替身：不建连接，记录对话步骤与最终发出的邮件。"""

    def __init__(self, host: str, port: int, *, timeout: float | None = None) -> None:
        self.dialogue: list[object] = [("connect", host, port)]
        self.email: EmailMessage | None = None

    def __enter__(self) -> _RecordingSmtp:
        return self

    def __exit__(self, *_args: object) -> bool:
        return False

    def starttls(self) -> None:
        self.dialogue.append("starttls")

    def login(self, username: str, password: str) -> None:
        self.dialogue.append(("login", username, password))

    def send_message(self, email: EmailMessage) -> None:
        self.dialogue.append("send_message")
        self.email = email


@pytest.fixture()
def webhook(monkeypatch) -> _WebhookRecorder:
    """把 ``httpx.Client`` 换成不发包的替身（默认回 200），记录每次 post 的 URL、JSON 体与状态码。"""
    recorder = _WebhookRecorder()
    monkeypatch.setattr(notifications_module.httpx, "Client", recorder.client)
    return recorder


@pytest.fixture()
def smtp_clients(monkeypatch) -> list[_RecordingSmtp]:
    """把 ``smtplib.SMTP`` 换成替身；返回值是本用例里创建过的客户端（空列表 = 从未连接）。"""
    clients: list[_RecordingSmtp] = []

    def create(*args: object, **kwargs: object) -> _RecordingSmtp:
        clients.append(_RecordingSmtp(*args, **kwargs))
        return clients[-1]

    monkeypatch.setattr(smtplib, "SMTP", create)
    return clients


def _message(recipients: list[str] | None = None) -> NotificationMessage:
    recipients = ["hr@example.test"] if recipients is None else recipients
    return NotificationMessage(title=MESSAGE_TITLE, content=MESSAGE_CONTENT, recipients=recipients)


def _settings_with_webhooks(*configured: str) -> Settings:
    return Settings(**{f"{channel}_webhook_url": WEBHOOKS[channel]["url"] for channel in configured})


# --- Webhook 渠道分派 ---------------------------------------------------------


@pytest.mark.parametrize("channel", WEBHOOK_CHANNELS)
def test_send_to_hr_delivers_each_webhook_channel_to_its_own_url_with_its_payload(
    webhook: _WebhookRecorder, channel: str
) -> None:
    settings = _settings_with_webhooks(*WEBHOOK_CHANNELS)

    results = NotificationRouter(settings).send_to_hr(_message(), [channel])

    assert results == [{"channel": channel, "status": "sent", "target": WEBHOOKS[channel]["target"]}]
    assert webhook.posts == [{"url": WEBHOOKS[channel]["url"], "json": WEBHOOKS[channel]["payload"]}]


@pytest.mark.parametrize("channel", WEBHOOK_CHANNELS)
def test_send_to_hr_skips_webhook_channel_without_configured_url(webhook: _WebhookRecorder, channel: str) -> None:
    # 别的渠道都配好了：未配置的渠道不能借用别家的地址发出去，也不发起任何请求。
    settings = _settings_with_webhooks(*(name for name in WEBHOOK_CHANNELS if name != channel))

    results = NotificationRouter(settings).send_to_hr(_message(), [channel])

    assert results == [{"channel": channel, "status": "skipped"}]
    assert webhook.posts == []


def test_send_to_hr_reports_unknown_channel_as_skipped(webhook: _WebhookRecorder) -> None:
    settings = _settings_with_webhooks(*WEBHOOK_CHANNELS)

    results = NotificationRouter(settings).send_to_hr(_message(), ["sms"])

    assert results == [{"channel": "sms", "status": "skipped"}]
    assert webhook.posts == []


@pytest.mark.parametrize("status_code", [404, 503], ids=["404", "503"])
def test_send_to_hr_reports_non_2xx_webhook_response_as_http_status_code(
    webhook: _WebhookRecorder, status_code: int
) -> None:
    # 上游回 4xx/5xx：raise_for_status() 抛出的异常文本带完整 URL（含凭据），结果里只能有状态码原因码与脱敏 target。
    webhook.status_code = status_code
    settings = _settings_with_webhooks("wecom")

    results = NotificationRouter(settings).send_to_hr(_message(), ["wecom"])

    expected_error = f"WEBHOOK_HTTP_{status_code}"
    assert results == [
        {"channel": "wecom", "status": "failed", "error": expected_error, "target": WEBHOOKS["wecom"]["target"]}
    ]


# --- 邮件渠道 ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("settings_kwargs", "recipients"),
    [
        pytest.param({"mail_from": "hr@example.test"}, ["hr@example.test"], id="smtp-host-missing"),
        pytest.param({"smtp_host": "smtp.example.test"}, ["hr@example.test"], id="mail-from-missing"),
        pytest.param({"smtp_host": "smtp.example.test", "mail_from": "hr@example.test"}, [], id="no-recipients"),
    ],
)
def test_send_to_hr_skips_email_when_a_delivery_precondition_is_missing(
    smtp_clients: list[_RecordingSmtp], settings_kwargs: dict[str, str], recipients: list[str]
) -> None:
    results = NotificationRouter(Settings(**settings_kwargs)).send_to_hr(_message(recipients), ["email"])

    assert results == [{"channel": "email", "status": "skipped", "reason": "smtp_missing_or_no_recipients"}]
    assert smtp_clients == []


@pytest.mark.parametrize(
    ("smtp_options", "expected_steps"),
    [
        pytest.param({"smtp_starttls": True}, ["starttls", "send_message"], id="starttls-without-auth"),
        pytest.param(
            {"smtp_starttls": False, "smtp_username": "hr-bot", "smtp_password": "app-password"},
            [("login", "hr-bot", "app-password"), "send_message"],
            id="login-without-starttls",
        ),
        pytest.param(
            {"smtp_starttls": True, "smtp_username": "hr-bot"},
            ["starttls", ("login", "hr-bot", ""), "send_message"],
            id="account-without-password",
        ),
    ],
)
def test_send_to_hr_email_is_sent_through_the_configured_smtp_dialogue(
    smtp_clients: list[_RecordingSmtp], smtp_options: dict[str, object], expected_steps: list[object]
) -> None:
    settings = Settings(smtp_host="smtp.example.test", smtp_port=2525, mail_from="hr@example.test", **smtp_options)
    recipients = ["hr@example.test", "manager@example.test"]

    results = NotificationRouter(settings).send_to_hr(_message(recipients), ["email"])

    assert results == [{"channel": "email", "status": "sent", "recipients": recipients}]
    [client] = smtp_clients
    # 对话顺序固定：连接 → STARTTLS → 登录 → 发送（登录在 STARTTLS 之后，凭据才不会明文出门）。
    assert client.dialogue == [("connect", "smtp.example.test", 2525), *expected_steps]
    sent = client.email
    assert sent is not None
    assert sent["Subject"] == MESSAGE_TITLE
    assert sent["From"] == "hr@example.test"
    assert sent["To"] == "hr@example.test, manager@example.test"
    # MIME 文本正文约定以换行结尾。
    assert sent.get_content() == MESSAGE_CONTENT + "\n"


# --- 多渠道隔离与日志 --------------------------------------------------------


def test_send_to_hr_keeps_result_order_and_dispatches_remaining_channels_after_a_failure(
    monkeypatch, smtp_clients: list[_RecordingSmtp]
) -> None:
    settings = Settings(
        wecom_webhook_url=WEBHOOKS["wecom"]["url"], smtp_host="smtp.example.test", mail_from="hr@example.test"
    )
    monkeypatch.setattr(
        notifications_module.httpx,
        "Client",
        lambda **_kwargs: _FailingWebhookClient(httpx.ConnectError("connection refused")),
    )

    results = NotificationRouter(settings).send_to_hr(_message(), ["sms", "wecom", "email"])

    # 一个渠道失败不影响其余渠道；结果与请求的渠道顺序一一对应。
    assert results == [
        {"channel": "sms", "status": "skipped"},
        {
            "channel": "wecom",
            "status": "failed",
            "error": "WEBHOOK_NETWORK_ERROR",
            "target": WEBHOOKS["wecom"]["target"],
        },
        {"channel": "email", "status": "sent", "recipients": ["hr@example.test"]},
    ]


def test_failure_log_carries_the_reason_code_but_never_the_webhook_credentials(
    webhook: _WebhookRecorder, caplog: pytest.LogCaptureFixture
) -> None:
    # 走真实的 raise_for_status()：它的异常文本带完整 URL（含 key），日志里只能留下原因码。
    webhook.status_code = 404
    settings = _settings_with_webhooks("wecom")

    with caplog.at_level(logging.WARNING, logger="app.services.notifications"):
        NotificationRouter(settings).send_to_hr(_message(), ["wecom"])

    assert "WEBHOOK_HTTP_404" in caplog.text
    assert "wecom-key" not in caplog.text
