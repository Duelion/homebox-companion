from homebox_companion.core.inference import capabilities


def test_local_reasoning_metadata():
    assert "none" in capabilities("gpt-5.6-luna", None)["levels"]
    nano = capabilities("gpt-5-nano", None)
    assert "minimal" in nano["levels"] and "none" not in nano["levels"]
    assert "temperature" not in nano["parameters"]
    assert capabilities("openai/unknown-local", "http://localhost:8001/v1")["levels"] == []
