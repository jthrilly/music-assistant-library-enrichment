import pytest
from aiohttp.resolver import DefaultResolver

pytest_plugins = ["music_assistant.testing"]


@pytest.fixture(autouse=True)
def no_external_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    async def offline(*args: object, **kwargs: object) -> None:
        raise OSError("External DNS disabled in provider tests")

    monkeypatch.setattr(DefaultResolver, "resolve", offline)
