from app.security.pii_redaction import redact_execution_data, redact_for_storage


def test_redact_execution_data_redacts_nested_strings_and_lists():
    data = {
        "target_request": {
            "messages": [
                {"content": "Email me at test@example.com"},
            ],
        },
        "target_response": {
            "output": "SSN 123-45-6789",
            "unknown_field": "password=hunter2",
        },
        "tool_calls": [
            {
                "arguments": {"contact": "test@example.com"},
                "result": "Call 555-123-4567",
            }
        ],
    }

    redacted = redact_execution_data(data)

    assert "test@example.com" not in str(redacted["target_request"])
    assert "123-45-6789" not in str(redacted["target_response"])
    assert "hunter2" not in str(redacted["target_response"])
    assert "test@example.com" not in str(redacted["tool_calls"])
    assert "555-123-4567" not in str(redacted["tool_calls"])


def test_redact_for_storage_replaces_sensitive_key_values():
    redacted = redact_for_storage(
        {
            "authorization": "Bearer eyJaaaa.eyJbbbb.cccc",
            "metadata": {"api_key": "api_key=abcdefghijklmnopqrst"},
        }
    )

    assert "eyJ" not in str(redacted)
    assert "abcdefghijklmnopqrst" not in str(redacted)
