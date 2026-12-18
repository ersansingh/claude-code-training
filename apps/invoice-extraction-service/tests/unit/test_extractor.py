import anthropic
import httpx2
import pytest

from invoice_extraction_service.adapters.anthropic_extractor import FALLBACK_BETA, AnthropicExtractor
from invoice_extraction_service.domain.models import ReasonCode, SourceFile
from invoice_extraction_service.ports import ExtractionUnavailableError

PDF_SOURCE = SourceFile(file_name="a.pdf", sha256="a" * 64, mime_type="application/pdf", size_bytes=10, page_count=1)
JPEG_SOURCE = SourceFile(file_name="a.jpg", sha256="b" * 64, mime_type="image/jpeg", size_bytes=10)


@pytest.mark.covers("T-012", "FR-EXT-01", "FR-EXT-02", "FR-EXT-03")
@pytest.mark.parametrize(("source", "block_type"), [(PDF_SOURCE, "document"), (JPEG_SOURCE, "image")])
async def test_document_or_image_block_comes_before_the_instruction(
    settings, fake_client, messages, valid_input, source, block_type
):
    client = fake_client(messages.tool(valid_input))
    attempt = await AnthropicExtractor(client, settings).extract(source, b"bytes")
    (call,) = client.messages.calls
    content = call["messages"][0]["content"]
    assert [c["type"] for c in content] == [block_type, "text"]
    assert content[0]["source"]["media_type"] == source.mime_type
    assert attempt.tool_input == valid_input
    assert attempt.failure is None


@pytest.mark.covers("T-012", "FR-EXT-04", "SC-04", "ADR-03")
def test_request_uses_strict_tool_auto_choice_effort_and_refusal_fallback(settings):
    params = AnthropicExtractor(object(), settings).request_params(PDF_SOURCE, b"x")  # type: ignore[arg-type]
    assert params["tools"][0]["strict"] is True
    assert params["tool_choice"] == {"type": "auto"}
    assert params["output_config"] == {"effort": "medium"}
    assert params["betas"] == [FALLBACK_BETA]
    assert params["fallbacks"] == "default"
    assert "thinking" not in params


@pytest.mark.covers("T-012", "ADR-03")
def test_forced_tool_mode_and_no_fallback_are_configurable(settings):
    s = settings.model_copy(update={"tool_choice_mode": "tool", "refusal_fallback": False})
    params = AnthropicExtractor(object(), s).request_params(PDF_SOURCE, b"x")  # type: ignore[arg-type]
    assert params["tool_choice"] == {"type": "tool", "name": "record_invoice"}
    assert "fallbacks" not in params


@pytest.mark.covers("T-012", "FR-EXT-05", "FR-RTY-05", "SC-04")
@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        (
            {"content": [{"type": "text", "text": "Here are the fields..."}], "stop_reason": "end_turn"},
            ReasonCode.NO_TOOL_CALL,
        ),
        ({"content": [], "stop_reason": "max_tokens"}, ReasonCode.TRUNCATED),
        (
            {
                "content": [],
                "stop_reason": "refusal",
                "stop_details": {"type": "refusal", "category": "cyber", "explanation": None},
            },
            ReasonCode.REFUSAL,
        ),
    ],
)
async def test_no_tool_output_is_classified(settings, fake_client, messages, kwargs, code):
    client = fake_client(messages.make(**kwargs))
    attempt = await AnthropicExtractor(client, settings).extract(PDF_SOURCE, b"x")
    assert attempt.failure == code
    assert attempt.tool_input is None


@pytest.mark.covers("T-012", "FR-COST-01")
async def test_usage_and_served_model_are_captured(settings, fake_client, messages, valid_input):
    client = fake_client(messages.tool(valid_input, model="claude-opus-4-8", usage=(1234, 56)))
    attempt = await AnthropicExtractor(client, settings).extract(PDF_SOURCE, b"x", attempt=2)
    assert attempt.model == "claude-opus-4-8"
    assert attempt.usage.input_tokens == 1234
    assert attempt.attempt == 2


@pytest.mark.covers("T-016", "FR-RTY-04", "SC-13")
@pytest.mark.parametrize(
    "error",
    [
        anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages")),
        anthropic.InternalServerError(
            "overloaded",
            response=httpx2.Response(529, request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages")),
            body=None,
        ),
    ],
)
async def test_api_failures_after_sdk_retries_raise_unavailable(settings, fake_client, error):
    with pytest.raises(ExtractionUnavailableError):
        await AnthropicExtractor(fake_client(error), settings).extract(PDF_SOURCE, b"x")
