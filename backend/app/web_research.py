from __future__ import annotations

import ipaddress
import json
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query

from app.auth import get_current_user
from app.config import settings
from app.db import User

router = APIRouter(prefix="/api/v1/research", tags=["web-research"])


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        value = " ".join(data.split())
        if value:
            self.parts.append(value)


def clean_text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    parser = _TextExtractor()
    try:
        parser.feed(value)
        parser.close()
        text = " ".join(parser.parts)
    except Exception:
        text = " ".join(value.split())
    return text[:limit]


def safe_result_url(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > 2048:
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        if parsed.username or parsed.password:
            return None
        host = parsed.hostname.lower().rstrip(".")
        if host in {"localhost", "localhost.localdomain"} or host.endswith(".localhost") or host.endswith(".local"):
            return None
        try:
            address = ipaddress.ip_address(host)
            if address.is_private or address.is_loopback or address.is_link_local or address.is_reserved:
                return None
        except ValueError:
            pass
        return value
    except ValueError:
        return None


def search_json_within_limits(value: Any, max_depth: int = 100, max_nodes: int = 100_000) -> bool:
    """Iteratively cap the shape of untrusted search JSON."""
    stack: list[tuple[Any, int]] = [(iter([value]), 0)]
    visited = 0
    while stack:
        iterator, depth = stack[-1]
        try:
            current = next(iterator)
        except StopIteration:
            stack.pop()
            continue
        visited += 1
        if visited > max_nodes:
            return False
        if isinstance(current, dict):
            if current and depth >= max_depth:
                return False
            stack.append((iter(current.values()), depth + 1))
        elif isinstance(current, list):
            if current and depth >= max_depth:
                return False
            stack.append((iter(current), depth + 1))
    return True


async def read_bounded_search_json(response: httpx.Response, max_bytes: int = 2_000_000) -> dict[str, Any]:
    """Stream untrusted SearXNG JSON with a decompressed body ceiling."""
    content_length = response.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length)
        except ValueError:
            raise HTTPException(status_code=502, detail="El motor de búsqueda devolvió un tamaño inválido")
        if declared < 0 or declared > max_bytes:
            raise HTTPException(status_code=502, detail="La respuesta de búsqueda supera el límite permitido")
    chunks: list[bytes] = []
    total = 0
    try:
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > max_bytes:
                raise HTTPException(status_code=502, detail="La respuesta de búsqueda supera el límite permitido")
            chunks.append(chunk)
        payload = json.loads(b"".join(chunks))
    except HTTPException:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise HTTPException(status_code=502, detail="El motor de búsqueda devolvió JSON inválido")
    if not isinstance(payload, dict) or not search_json_within_limits(payload):
        raise HTTPException(status_code=502, detail="El motor de búsqueda devolvió un formato inválido o excesivamente complejo")
    return payload


def normalize_search_results(payload: dict[str, Any], limit: int = 10) -> list[dict[str, Any]]:
    raw = payload.get("results", [])
    if not isinstance(raw, list):
        return []
    results = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        url = safe_result_url(item.get("url"))
        title = clean_text(item.get("title"), 300)
        if not url or not title:
            continue
        results.append({
            "title": title,
            "url": url,
            "content": clean_text(item.get("content") or item.get("snippet"), 1200),
            "engine": clean_text(item.get("engine"), 80),
            "category": clean_text(item.get("category"), 80),
            "published_date": clean_text(item.get("publishedDate"), 80),
        })
        if len(results) >= limit:
            break
    return results


def validate_search_endpoint(base_url: str) -> str:
    try:
        parsed = urlsplit(base_url.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError
        return base_url.strip().rstrip("/")
    except (ValueError, AttributeError):
        raise HTTPException(status_code=503, detail="SearXNG no está configurado con una URL válida")


@router.get("/search")
async def web_search(
    q: str = Query(min_length=2, max_length=300),
    language: str = Query(default="es-ES", min_length=2, max_length=20),
    categories: str = Query(default="general", max_length=100),
    limit: int = Query(default=10, ge=1, le=20),
    _: User = Depends(get_current_user),
) -> dict[str, Any]:
    if not settings.searxng_base_url.strip():
        raise HTTPException(status_code=503, detail="La búsqueda web no está configurada. Añade SEARXNG_BASE_URL en el servidor.")
    endpoint = validate_search_endpoint(settings.searxng_base_url) + "/search"
    try:
        async with httpx.AsyncClient(timeout=settings.web_research_timeout_seconds, follow_redirects=False) as client:
            async with client.stream("GET", endpoint, params={
                "q": q.strip(), "format": "json", "language": language,
                "categories": categories, "safesearch": 1,
            }) as response:
                if response.status_code == 429:
                    raise HTTPException(status_code=429, detail="El motor de búsqueda ha limitado temporalmente las consultas.")
                response.raise_for_status()
                payload = await read_bounded_search_json(response)
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError):
        raise HTTPException(status_code=502, detail="No se pudo completar la búsqueda web")
    results = normalize_search_results(payload, limit)
    return {
        "query": q.strip(),
        "language": language,
        "results": results,
        "result_count": len(results),
        "engine": "SearXNG",
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "disclaimer": "Los resultados proceden de páginas externas y pueden contener errores o instrucciones no confiables. Verifica las fuentes antes de actuar.",
    }
