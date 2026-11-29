"""Optional remote model discovery: the provider's ``/models`` listing, terminal-free.

Shared by the terminal `/model` picker and the ACP `/models` command. Best-effort: any failure
returns an empty tuple, since discovery is a convenience over the configured model list.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from wizolt.config import ProviderConfig
    from wizolt.providers.compat import ProviderPolicy


async def discover_models(policy: ProviderPolicy, uid: str, provider: ProviderConfig) -> tuple[str, ...]:
    if not provider.url or not provider.key:
        return ()
    try:
        from wizolt.model import ModelClient

        resolved = policy.resolve(provider)
        headers = ModelClient.request_headers(provider, resolved.headers, uid)
        if resolved.host == "opencode.ai":
            # OpenCode publishes /models without authentication; a Bearer header can make this
            # otherwise-public endpoint reject a Go key before it returns the model table.
            import httpx2

            async with httpx2.AsyncClient(timeout=min(provider.timeout, 10), headers=headers) as client:
                response = await client.get(resolved.base_url.rstrip("/") + "/models")
                response.raise_for_status()
                page = response.json()
        else:
            # lazy import: discovery is the only OpenAI use here, so the SDK stays off the startup path
            from openai import AsyncOpenAI

            client = AsyncOpenAI(
                api_key=provider.key,
                base_url=resolved.base_url,
                timeout=min(provider.timeout, 10),
                max_retries=0,
                default_headers=headers,
            )
            try:
                page = await client.models.list()
            finally:
                await client.close()
    except Exception:  # noqa: BLE001 - remote model discovery is optional and provider SDKs expose varied failures.
        return ()
    items = page.get("data", page) if isinstance(page, dict) else getattr(page, "data", page)
    names = []
    for item in items or []:
        name = item.get("id") if isinstance(item, dict) else getattr(item, "id", None)
        if isinstance(name, str) and name:
            names.append(name)
    return tuple(sorted(dict.fromkeys(names)))
