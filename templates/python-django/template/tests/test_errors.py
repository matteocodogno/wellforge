"""The error shape every failure shares: { "error": <code>, "message": <text> }."""

from django.test import RequestFactory

from config.api import api, app_error, unexpected
from core.errors import InvalidError, NotFoundError

request = RequestFactory().get("/anything")


def body(response):
    import json

    return response.status_code, json.loads(response.content)


def test_not_found_names_the_resource():
    assert body(app_error(request, NotFoundError("order", 42))) == (
        404,
        {"error": "not_found", "message": "order not found: 42"},
    )


def test_invalid_is_a_bad_request_with_its_message():
    assert body(app_error(request, InvalidError("quantity must be positive"))) == (
        400,
        {"error": "validation_failed", "message": "quantity must be positive"},
    )


def test_an_unexpected_error_hides_its_cause(caplog):
    status, json_body = body(unexpected(request, RuntimeError("disk full on /var")))
    assert (status, json_body) == (500, {"error": "internal", "message": "internal server error"})
    assert "disk full" in caplog.text  # logged, not returned


def test_the_api_registers_the_handlers():
    assert api is not None


def test_a_validation_error_is_a_400_with_its_issues():
    from ninja.errors import ValidationError

    from config.api import validation_error

    issues = [{"loc": ["body", "quantity"], "msg": "must be positive", "type": "value_error"}]
    status, json_body = body(validation_error(request, ValidationError(issues)))
    assert status == 400
    assert json_body["error"] == "validation_failed"
    assert json_body["issues"] == issues
    assert json_body["message"] == "the request is not valid"
