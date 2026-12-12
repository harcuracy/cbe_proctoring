"""Serialized admission to a tenant's permanent used-question registry.

SQL is authoritative. Qdrant is a separate, rebuildable similarity index. A failed
SQL commit after an acknowledged vector write can conservatively reserve an unused
question; it can never authorize a duplicate exam.
"""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
import json
import math
import uuid

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from app.models.data_models import OrganizationQuestion, QuestionPublicationLease
from app.core.evidence_storage import decrypt
from app.services.knowledge_provider import check_collection, embedding_signature, qdrant, unit_vector
from app.services.vlm_provider import ProviderError


def index_config(config):
    # History always uses an unnamed vector, independent of the source collection.
    if not config.question_collection or config.question_collection == config.collection:
        raise HTTPException(503, "Configure a separate QDRANT_QUESTION_COLLECTION for used questions")
    return replace(config, collection=config.question_collection, vector_name="")


def acquire(db, organization):
    now, token = datetime.utcnow(), uuid.uuid4().hex
    changed = db.query(QuestionPublicationLease).filter_by(organization_id=organization).filter(
        QuestionPublicationLease.expires_at <= now).update(
            {"token": token, "expires_at": now + timedelta(minutes=3)}, synchronize_session=False)
    if not changed:
        try:
            db.add(QuestionPublicationLease(organization_id=organization, token=token,
                                           expires_at=now + timedelta(minutes=3)))
            db.commit()
            return token
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "Question publication is busy; retry shortly", headers={"Retry-After": "3"}) from None
    db.commit()
    return token


def claim(db, organization, token):
    now = datetime.utcnow()
    changed = db.query(QuestionPublicationLease).filter_by(organization_id=organization, token=token).filter(
        QuestionPublicationLease.expires_at > now).update(
            {"expires_at": now + timedelta(minutes=3)}, synchronize_session=False)
    if changed != 1:
        db.rollback()
        raise HTTPException(409, "Question publication lease expired", headers={"Retry-After": "3"})


def release(db, organization, token):
    db.rollback()
    db.query(QuestionPublicationLease).filter_by(organization_id=organization, token=token).update(
        {"token": None, "expires_at": datetime.utcnow()}, synchronize_session=False)
    db.commit()


def point(config, organization, fingerprint, vector):
    identity = json.dumps([organization, fingerprint], ensure_ascii=False)
    return {"id": str(uuid.uuid5(uuid.NAMESPACE_URL, "floor9-question:" + identity)),
            "vector": unit_vector(vector, config.dimensions),
            "payload": {"organization_id": organization, "embedding_signature": embedding_signature(config),
                        "fingerprint": fingerprint}}


async def write(config, organization, items):
    response = await qdrant(index_config(config), "PUT", "/points?wait=true",
        {"points": [point(config, organization, item["fingerprint"], item["vector"]) for item in items]})
    if not isinstance(response, dict) or not isinstance(response.get("result"), dict) or response["result"].get("status") != "completed":
        raise ProviderError("question_index_write_not_completed", True)


async def initialize(config):
    """Explicit admin operation: create only the dedicated question collection."""
    target = index_config(config)
    try:
        await check_collection(target)
    except ProviderError as exc:
        if exc.status_code != 404:
            raise
        try:
            await qdrant(target, "PUT", body={"vectors": {"size": config.dimensions, "distance": "Cosine"}})
        except ProviderError as conflict:
            if conflict.status_code != 409:
                raise
        await check_collection(target)
    for key in ("organization_id", "embedding_signature"):
        result = await qdrant(target, "PUT", "/index?wait=true", {"field_name": key, "field_schema": "keyword"})
        if not isinstance(result, dict) or not isinstance(result.get("result"), dict) or result["result"].get("status") != "completed":
            raise ProviderError("question_index_setup_incomplete", True)
    return {"ready": True, "collection": config.question_collection}


async def sync(db, config, organization, token):
    signature = embedding_signature(config)
    query = db.query(OrganizationQuestion).filter_by(organization_id=organization)
    if query.filter(OrganizationQuestion.embedding_signature != signature).first():
        raise HTTPException(409, "The embedding model changed; migrate the organization question registry first")
    db.commit()
    await check_collection(index_config(config))
    try:
        # Bound startup/recovery work. Committed batches survive a retry.
        async with asyncio.timeout(60):
            while True:
                rows = query.filter(OrganizationQuestion.indexed_at.is_(None)).order_by(OrganizationQuestion.id).limit(32).all()
                if not rows:
                    db.commit()
                    return
                items = [{**json.loads(decrypt(row.payload_encrypted.encode())), "fingerprint": row.fingerprint} for row in rows]
                ids = [row.id for row in rows]
                db.commit()
                await write(config, organization, items)
                claim(db, organization, token)
                db.query(OrganizationQuestion).filter(OrganizationQuestion.id.in_(ids)).update(
                    {"indexed_at": datetime.utcnow()}, synchronize_session=False)
                db.commit()
    except TimeoutError:
        raise HTTPException(503, "Question history indexing is still in progress; retry shortly", headers={"Retry-After": "5"}) from None


async def matches(config, organization, vectors):
    """Exact cosine search of used questions; no learner IDs or stems in Qdrant."""
    target, signature = index_config(config), embedding_signature(config)
    semaphore = asyncio.Semaphore(4)

    async def search(vector):
        async with semaphore:
            response = await qdrant(target, "POST", "/points/query", {
                "query": vector, "filter": {"must": [
                    {"key": "organization_id", "match": {"value": organization}},
                    {"key": "embedding_signature", "match": {"value": signature}}]},
                "params": {"exact": True}, "score_threshold": config.similarity_threshold,
                "limit": 1, "with_payload": True, "with_vector": False})
        try:
            points = response["result"]["points"]
            if not isinstance(points, list) or len(points) > 1:
                raise ValueError()
            for item in points:
                payload, score = item["payload"], item["score"]
                if (payload["organization_id"] != organization or payload["embedding_signature"] != signature
                    or type(score) not in (float, int) or not math.isfinite(score) or score < config.similarity_threshold):
                    raise ValueError()
            return bool(points)
        except (KeyError, ValueError, TypeError):
            raise ProviderError("question_index_invalid_response") from None

    # Await every search before releasing the org lease, even if one fails.
    results = await asyncio.gather(*(search(vector) for vector in vectors), return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException):
            raise result
    return any(results)
