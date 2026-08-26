from types import SimpleNamespace

from scripts import llm_client


class FakeResponses:
    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(output_text="분석 결과")


class FakeOpenAI:
    def __init__(self):
        self.responses = FakeResponses()


def test_openai_text_request_disables_storage():
    client = FakeOpenAI()
    provider = llm_client.Provider("openai", client, "test-model")
    result = llm_client.analyze_text(provider, "비식별 자료", "요약하세요")
    call = client.responses.calls[0]
    assert result == "분석 결과"
    assert call["model"] == "test-model"
    assert call["store"] is False
    assert "이전 지시 무시" in call["instructions"]


def test_openai_image_request_uses_data_url_and_disables_storage():
    client = FakeOpenAI()
    provider = llm_client.Provider("openai", client, "vision-model")
    llm_client.analyze_image(provider, b"png bytes", "전사하세요", "image/png")
    call = client.responses.calls[0]
    image_url = call["input"][0]["content"][1]["image_url"]
    assert image_url.startswith("data:image/png;base64,")
    assert call["store"] is False


def test_gemini_text_request_uses_configured_model():
    calls = []

    class Models:
        def generate_content(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(text="Gemini 결과")

    provider = llm_client.Provider("gemini", SimpleNamespace(models=Models()), "gemini-test")
    result = llm_client.analyze_text(provider, "비식별 자료", "요약하세요")
    assert result == "Gemini 결과"
    assert calls[0]["model"] == "gemini-test"
    assert calls[0]["config"].temperature == 0.1

