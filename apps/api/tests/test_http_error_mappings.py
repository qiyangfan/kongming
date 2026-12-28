"""验证各域全局 HTTP 错误映射保持原有状态码和 detail。"""

from collections.abc import Callable

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kongming.connector.http_api import register_connector_error_handlers
from kongming.connector.models import ConnectorExists, ConnectorNotFound, ConnectorValidationError
from kongming.store.http_api import register_store_error_handlers
from kongming.store.service import (
    GuardrailRejected,
    StoreForbidden,
    StoreNotFound,
    StoreValidationError,
)
from kongming.trigger.errors import (
    TargetNotFound,
    TriggerKeyTaken,
    TriggerNotFound,
    TriggerValidationError,
)
from kongming.trigger.http_api import register_trigger_error_handlers
from kongming.trigger.models import CronError


@pytest.mark.parametrize(
    ("register_handlers", "error", "status", "detail"),
    [
        (register_connector_error_handlers, ConnectorExists(), 409, "CONNECTOR_KEY_EXISTS"),
        (register_connector_error_handlers, ConnectorValidationError("invalid"), 400, "invalid"),
        (register_connector_error_handlers, ConnectorNotFound(), 404, "NOT_FOUND"),
        (register_store_error_handlers, StoreForbidden("forbidden"), 403, "forbidden"),
        (register_store_error_handlers, StoreNotFound(), 404, "NOT_FOUND"),
        (register_store_error_handlers, StoreValidationError("invalid"), 400, "invalid"),
        (register_store_error_handlers, GuardrailRejected("blocked"), 400, "blocked"),
        (register_trigger_error_handlers, CronError("invalid cron"), 400, "invalid cron"),
        (register_trigger_error_handlers, TriggerValidationError("invalid"), 400, "invalid"),
        (register_trigger_error_handlers, TargetNotFound(), 400, "TARGET_NOT_FOUND"),
        (register_trigger_error_handlers, TriggerKeyTaken(), 409, "TRIGGER_KEY_TAKEN"),
        (register_trigger_error_handlers, TriggerNotFound(), 404, "NOT_FOUND"),
    ],
)
def test_domain_errors_keep_http_status_and_detail(
    register_handlers: Callable[[FastAPI], None],
    error: Exception,
    status: int,
    detail: str,
) -> None:
    app = FastAPI()
    register_handlers(app)

    @app.get("/failure")
    def fail() -> None:
        raise error

    response = TestClient(app).get("/failure")

    assert response.status_code == status
    assert response.json() == {"detail": detail}
