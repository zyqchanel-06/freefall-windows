"""More model services: any OpenAI-compatible vendor with its own address and key."""
from __future__ import annotations

import pytest

from freefall.config import Config
from freefall.providers import get_provider


@pytest.mark.parametrize(
    ("spec", "vendor", "base_url"),
    [
        ("deepseek:deepseek-chat", "deepseek", "https://api.deepseek.com/v1"),
        ("dashscope:qwen-vl-max", "dashscope", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
        ("moonshot:kimi-latest", "moonshot", "https://api.moonshot.cn/v1"),
        ("zhipu:glm-4v-plus", "zhipu", "https://open.bigmodel.cn/api/paas/v4"),
        ("siliconflow:Qwen/Qwen2.5-VL-72B-Instruct", "siliconflow", "https://api.siliconflow.cn/v1"),
    ],
)
def test_vendor_uses_its_own_endpoint(spec, vendor, base_url):
    provider = get_provider(spec, Config())
    model = spec.split(":", 1)[1]
    assert provider.vendor == vendor
    assert provider.name == f"{vendor}:{model}"
    assert provider.base_url == base_url


@pytest.mark.parametrize(("alias", "canonical"), [("qwen:qwen-vl-max", "dashscope"), ("kimi:kimi-latest", "moonshot"), ("glm:glm-4v-plus", "zhipu")])
def test_aliases_resolve_to_the_canonical_vendor(alias, canonical):
    provider = get_provider(alias, Config())
    assert provider.vendor == canonical
    assert provider.name.startswith(canonical + ":")


def test_each_vendor_reads_its_own_key_env(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-deepseek")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-dashscope")
    monkeypatch.setenv("ZHIPU_API_KEY", "sk-zhipu")
    cfg = Config()
    assert get_provider("deepseek:deepseek-chat", cfg)._key == "sk-deepseek"
    assert get_provider("qwen:qwen-vl-max", cfg)._key == "sk-dashscope"
    assert get_provider("glm:glm-4v-plus", cfg)._key == "sk-zhipu"


def test_base_url_can_be_overridden_per_vendor(monkeypatch):
    monkeypatch.setenv("FREEFALL_DEEPSEEK_BASE_URL", "https://proxy.example.com/v1")
    provider = get_provider("deepseek:deepseek-chat", Config())
    assert provider.base_url == "https://proxy.example.com/v1"
