"""Bounded Qdrant REST and OpenAI-compatible embedding transports; no SDK required."""
import asyncio
import hashlib
import json
import math
from urllib.parse import urlsplit

import httpx

from app.vlm_provider import ProviderError


async def request_json(config, method, url, headers, body=None, maximum=2097152):
    try:
        async with asyncio.timeout(config.timeout_seconds):
            async with httpx.AsyncClient(timeout=config.timeout_seconds, follow_redirects=False, trust_env=False) as client:
                async with client.stream(method, url, headers=headers, json=body) as response:
                    if response.status_code != 200:
                        raise ProviderError("knowledge_remote_rejected_request", response.status_code == 429 or response.status_code >= 500,
                                            status_code=response.status_code)
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > maximum:
                            raise ProviderError("knowledge_response_too_large")
        return json.loads(data)
    except (httpx.TimeoutException, TimeoutError):
        raise ProviderError("knowledge_timeout", True) from None
    except httpx.RequestError:
        raise ProviderError("knowledge_connection_failed", True) from None
    except (ValueError, TypeError):
        raise ProviderError("knowledge_invalid_response") from None


def embedding_signature(config):
    return hashlib.sha256(json.dumps([config.embedding_url, config.embedding_model, config.dimensions]).encode()).hexdigest()


def unit_vector(value, dimensions):
    if not isinstance(value, list) or len(value) != dimensions or any(type(v) not in (int, float) or not math.isfinite(v) for v in value):
        raise ProviderError("embedding_invalid_vector")
    norm = math.sqrt(sum(v * v for v in value))
    if not math.isfinite(norm) or norm < 1e-12:
        raise ProviderError("embedding_invalid_vector")
    return [v / norm for v in value]


async def embed(config, texts):
    if not texts or len(texts) > 200 or any(not text.strip() or len(text) > 2400 for text in texts):
        raise ValueError("Embedding inputs must be 1-200 nonempty texts of at most 2400 characters")
    vectors = []
    for start in range(0, len(texts), 16):
        batch = texts[start:start + 16]
        body = {"model": config.embedding_model, "input": batch, "encoding_format": "float"}
        if config.send_dimensions:
            body["dimensions"] = config.dimensions
        envelope = await request_json(config, "POST", config.embedding_url.rstrip("/") + "/embeddings",
            {"Authorization": "Bearer " + config.embedding_key}, body, maximum=4194304)
        try:
            items = envelope["data"]
            if not isinstance(items, list) or len(items) != len(batch):
                raise ValueError()
            # Gemini's compatibility endpoint returns embeddings in input order
            # without index fields. Keep strict index validation for other hosts
            # and reject mixed indexed/unindexed responses from every provider.
            endpoint = urlsplit(config.embedding_url)
            if (endpoint.hostname == "generativelanguage.googleapis.com"
                    and endpoint.path.rstrip("/") == "/v1beta/openai"
                    and all(isinstance(item, dict) and "index" not in item for item in items)):
                items = [dict(item, index=index) for index, item in enumerate(items)]
            if sorted(item["index"] for item in items) != list(range(len(batch))):
                raise ValueError()
            if any(type(item["index"]) is not int for item in items):
                raise ValueError()
            vectors.extend(unit_vector(item["embedding"], config.dimensions) for item in sorted(items, key=lambda item: item["index"]))
        except (KeyError, TypeError, ValueError):
            raise ProviderError("embedding_invalid_response") from None
    return vectors


async def qdrant(config, method, suffix="", body=None):
    return await request_json(config, method, config.qdrant_url.rstrip("/") + "/collections/" + config.collection + suffix,
        {"api-key": config.qdrant_key} if config.qdrant_key else {}, body)


async def check_collection(config):
    envelope = await qdrant(config, "GET")
    try:
        vector = envelope["result"]["config"]["params"]["vectors"]
        if config.vector_name or "size" not in vector:
            # Qdrant can serialize the default vector as an empty-name map.
            vector = vector[config.vector_name]
        if vector["size"] != config.dimensions or vector["distance"].lower() != "cosine":
            raise ValueError()
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ProviderError("qdrant_vector_configuration_mismatch") from None
    return {"connected": True, "dimensions": config.dimensions, "distance": "Cosine"}


async def retrieve(config, organization_id, course_id, lesson_ids, query_vector):
    # All authorization predicates are mandatory and use values from server-owned progress.
    body = {"query": query_vector, "filter": {"must": [
        {"key": config.organization_key, "match": {"value": organization_id}},
        {"key": config.course_key, "match": {"value": course_id}},
        {"key": config.lesson_key, "match": {"any": lesson_ids}},
    ]}, "limit": 5, "with_payload": True, "with_vector": False}
    if config.vector_name:
        body["using"] = config.vector_name
    envelope = await qdrant(config, "POST", "/points/query", body)
    try:
        points = envelope["result"]["points"]
        if not isinstance(points, list) or len(points) > 5:
            raise ValueError()
        chunks = []
        for point in points:
            payload = point["payload"]
            # Validate again locally. A misconfigured external filter must not expose other material.
            if payload[config.organization_key] != organization_id or payload[config.course_key] != course_id or payload[config.lesson_key] not in lesson_ids:
                raise ValueError()
            if "embedding_model" in payload and payload["embedding_model"] != config.embedding_model:
                raise ValueError()
            text, title = payload[config.text_key], payload.get(config.title_key, course_id)
            if not isinstance(text, str) or not 40 <= len(text) <= 6000 or not isinstance(title, str) or not 1 <= len(title) <= 200:
                raise ValueError()
            if not isinstance(point["id"], (int, str)) or len(str(point["id"])) > 128:
                raise ValueError()
            chunks.append({"chunk_id": str(point["id"]), "course_id": course_id, "lesson_id": payload[config.lesson_key],
                           "text": text, "title": title, "document_id": str(payload.get("document_id", ""))[:128],
                           "page": payload.get("page") if type(payload.get("page")) is int else None})
        return chunks
    except (KeyError, TypeError, ValueError):
        raise ProviderError("qdrant_invalid_or_unscoped_payload") from None
