"""Bounded Ollama native chat over a loopback IP only."""

import ipaddress
import json
import re
from urllib.parse import urlsplit

import httpx


class ProviderUnavailable(RuntimeError):
    pass


class Ollama:
    name = "ollama-local"

    def __init__(self, url="http://127.0.0.1:11434", model="qwen3:4b-instruct", context=4096):
        parsed = urlsplit(url)
        try:
            local = ipaddress.ip_address(parsed.hostname or "").is_loopback
        except ValueError:
            local = False
        if (not local or parsed.scheme != "http" or parsed.username is not None or parsed.password is not None
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment or not parsed.port):
            raise ValueError("Ollama requires a loopback HTTP IP and explicit port")
        if (not re.fullmatch(r"[a-zA-Z0-9_.-]+:[a-zA-Z0-9_.-]+", model) or len(model) > 80
                or "cloud" in model.lower() or not 2048 <= context <= 8192):
            raise ValueError("Invalid local model tag or context")
        self.url, self.model, self.context = url.rstrip("/"), model, context

    async def _json(self, method, path, payload=None):
        try:
            # Leave cold GPU loading to the graph's end-to-end deadline. A shorter
            # transport read limit can cancel runner initialization on every retry.
            limit = httpx.Timeout(90, connect=3)
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=limit) as client:
                async with client.stream(method, self.url + path, json=payload) as response:
                    response.raise_for_status()
                    body = bytearray()
                    async for block in response.aiter_bytes(chunk_size=16384):
                        if len(body) + len(block) > 512_000:
                            raise ProviderUnavailable("Ollama response exceeded the limit")
                        body.extend(block)
            value = json.loads(body)
            if not isinstance(value, dict):
                raise ProviderUnavailable("Invalid Ollama response")
            return value
        except httpx.TimeoutException as error:
            raise TimeoutError("Ollama request timed out") from error
        except (httpx.HTTPError, ValueError) as error:
            raise ProviderUnavailable("Local Ollama is unavailable") from error

    async def check(self):
        tags = await self._json("GET", "/api/tags")
        matches = [item for item in tags.get("models", [])
                   if isinstance(item, dict) and item.get("name") == self.model]
        if len(matches) != 1 or not matches[0].get("digest") or self._remote(matches[0]):
            raise ProviderUnavailable("The configured local model is not installed")
        meta = await self._json("POST", "/api/show", {"model": self.model})
        if self._remote(meta) or "tools" not in meta.get("capabilities", []):
            raise ProviderUnavailable("A local tool-capable model is required")

    @staticmethod
    def _remote(item):
        return bool(item.get("remote_host") or item.get("remote_model") or item.get("cloud"))

    async def chat(self, messages, *, tools=None, schema=None):
        payload = {"model": self.model, "messages": messages, "stream": False, "think": False,
                   "keep_alive": "2m", "options": {"num_ctx": self.context, "num_predict": 420, "temperature": 0}}
        if tools is not None:
            payload["tools"] = tools
        if schema is not None:
            payload["format"] = schema
        result = await self._json("POST", "/api/chat", payload)
        message = result.get("message")
        if not isinstance(message, dict) or self._remote(result):
            raise ProviderUnavailable("Unexpected local chat response")
        return message
