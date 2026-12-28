import json
import re
from types import SimpleNamespace

from packages.openjiuwen_legacy_mcp.desktop_models import challenge, endpoint


def test_real_inference_requires_correct_output():
    prompt, verify = challenge("llm")
    a, b = re.search(r"(\d+) \+ (\d+)", prompt).groups()
    assert not verify("ping")
    assert not verify("{}")
    assert verify(json.dumps({"answer":int(a) + int(b)}))


def test_visual_probe_contains_image():
    payload, verify = challenge("vlm")
    assert any(part["type"] == "image_url" and
               part["image_url"]["url"].startswith("data:image/png;base64,iVBOR") for part in payload)
    assert not verify("ping")


def test_endpoint_never_leaks_remote_key(monkeypatch):
    monkeypatch.setenv("BEEBRIDGE_LOCAL_ONLY","true")
    monkeypatch.delenv("BEEBRIDGE_LOCAL_VISION_MODEL",raising=False)
    cfg = SimpleNamespace(llm_base_url="https://remote.example/v1", llm_model_name="X")
    assert not endpoint(cfg,"secret",True)
    monkeypatch.setenv("BEEBRIDGE_LOCAL_VISION_MODEL","local-vlm")
    assert endpoint(cfg,"secret",False) == ("http://127.0.0.1:11434/v1/chat/completions","local-vlm","")
