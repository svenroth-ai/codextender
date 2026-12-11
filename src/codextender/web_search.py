"""Preserve Codex search constraints and source links across the Messages bridge."""

from collections.abc import Mapping
from urllib.parse import urlsplit


def has_domain_filter(tools: object) -> bool:
    if not isinstance(tools, (list, tuple)):
        return False
    return any(
        isinstance(tool, Mapping)
        and (str(tool.get("type", "")).startswith("web_search") or tool.get("name") == "web_search")
        and any(tool.get(key) is not None for key in ("allowed_domains", "blocked_domains"))
        for tool in tools
    )


def _field(event, key, default=None):
    return event.get(key, default) if isinstance(event, Mapping) else getattr(event, key, default)


def _sequence(value):
    return value if isinstance(value, (list, tuple)) else ()


def _source_url(annotation) -> str | None:
    url = _field(annotation, "url")
    if _field(annotation, "type") != "url_citation" or not isinstance(url, str):
        return None
    if any(char.isspace() or ord(char) < 33 or char in "<>\\" for char in url):
        return None
    try:
        parts = urlsplit(url)
        if parts.scheme in {"http", "https"} and parts.hostname and parts.username is None:
            return url
    except ValueError:
        pass  # Malformed annotations must not break the answer stream.
    return None


class SearchSourceStream:
    """Expose URLs as text deltas before LiteLLM closes the corresponding text block."""

    def __init__(self, upstream):
        self._upstream = upstream
        self._events = self._with_sources()

    def __getattr__(self, name):
        return getattr(self._upstream, name)

    # LiteLLM checks these methods through runtime protocols, which cannot
    # rely on __getattr__ to discover delegated methods.
    async def aclose(self):
        try:
            await self._events.aclose()
        finally:
            if close := getattr(self._upstream, "aclose", None):
                await close()
            elif close := getattr(self._upstream, "close", None):
                close()

    def partial_response_on_disconnect(self):
        if partial := getattr(self._upstream, "partial_response_on_disconnect", None):
            return partial()
        return None

    def record_relayed_tool_arguments(self, arguments: str) -> None:
        if record := getattr(self._upstream, "record_relayed_tool_arguments", None):
            record(arguments)

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await anext(self._events)

    async def _with_sources(self):
        sources: dict[str, dict[str, None]] = {}
        text: dict[str, list[str]] = {}
        async for event in self._upstream:
            kind = _field(event, "type")
            item_id = _field(event, "item_id")
            if kind == "response.output_text.delta" and isinstance(item_id, str):
                delta = _field(event, "delta")
                if isinstance(delta, str):
                    text.setdefault(item_id, []).append(delta)
            elif kind == "response.output_text.annotation.added" and isinstance(item_id, str):
                if url := _source_url(_field(event, "annotation")):
                    sources.setdefault(item_id, {})[url] = None
            elif kind == "response.output_item.done":
                item = _field(event, "item")
                item_id = _field(item, "id")
                if _field(item, "type") == "message" and isinstance(item_id, str):
                    urls = sources.pop(item_id, {})
                    for part in _sequence(_field(item, "content")):
                        for annotation in _sequence(_field(part, "annotations")):
                            if url := _source_url(annotation):
                                urls[url] = None
                    shown = "".join(text.pop(item_id, ()))
                    missing = [url for url in urls if url not in shown]
                    if missing:
                        yield {
                            "type": "response.output_text.delta",
                            "item_id": item_id,
                            "delta": "\n\nSources:\n" + "\n".join(f"- <{url}>" for url in missing),
                        }
            yield event
