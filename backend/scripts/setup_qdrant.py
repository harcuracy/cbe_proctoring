"""Prepare a new course collection, verify embedding access and save private settings."""
import argparse
import asyncio
from pathlib import Path
import sys

SERVICE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVICE))

from dotenv import dotenv_values, set_key
from app.services.knowledge_config import KnowledgeSettings, endpoint
from app.services.knowledge_provider import check_collection, embed, qdrant
from app.services.vlm_provider import ProviderError


async def configure(args):
    values = dotenv_values(args.env_file, interpolate=False)
    import re
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', args.collection):
        raise ValueError('Use a simple collection name')
    url, key = (values.get('QDRANT_URL') or '').strip(), (values.get('QDRANT_API_KEY') or '').strip()
    embedding_key = (values.get('RAG_EMBEDDING_API_KEY') or values.get('OPENAI_API_KEY') or '').strip()
    if not url or not key or not embedding_key:
        raise ValueError('Set QDRANT_URL, QDRANT_API_KEY and an embedding/OpenAI key in the private env file')
    config = KnowledgeSettings(True, endpoint(url), args.collection, args.model, args.dimensions,
        embedding_url=endpoint(values.get('RAG_EMBEDDING_BASE_URL') or 'https://api.openai.com/v1'),
        qdrant_key=key, embedding_key=embedding_key, pdf_upload_enabled=True, timeout_seconds=60)
    try:
        await check_collection(config)
        created = False
    except ProviderError as error:
        if error.status_code != 404:
            raise
        created = True
    # A new collection must not be created until the real embedding credential works.
    vectors = await embed(config, ['Synthetic course connection check: Python lists are ordered mutable collections.'])
    if len(vectors) != 1 or len(vectors[0]) != args.dimensions:
        raise ValueError('Embedding verification returned the wrong vector size')
    if created:
        await qdrant(config, 'PUT', body={'vectors': {'size': args.dimensions, 'distance': 'Cosine'}, 'on_disk_payload': True})
    await check_collection(config)
    # Never ingest a PDF without the tenant/course/lesson filter indexes.
    for field in ('organization_id', 'course_id', 'lesson_id'):
        await qdrant(config, 'PUT', '/index?wait=true', {'field_name': field, 'field_schema': 'keyword'})
    settings = {'QDRANT_URL': config.qdrant_url, 'QDRANT_COLLECTION': config.collection,
        'RAG_EMBEDDING_MODEL': config.embedding_model, 'RAG_EMBEDDING_DIMENSIONS': str(config.dimensions),
        'RAG_EMBEDDING_BASE_URL': config.embedding_url, 'QDRANT_VECTOR_NAME': '',
        'COURSE_KNOWLEDGE_ENABLED': 'true', 'COURSE_PDF_UPLOAD_ENABLED': 'true'}
    for name, value in settings.items():
        set_key(str(args.env_file), name, value)
    print(f'Collection {args.collection}: {"created" if created else "verified"}; Cosine/{args.dimensions}; filter indexes ready.')
    print('Real embedding access verified. Private local knowledge/PDF settings saved; no credentials printed.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file', type=Path, default=SERVICE / '.env')
    parser.add_argument('--collection', default='floor9_courses')
    parser.add_argument('--model', default='text-embedding-3-small')
    parser.add_argument('--dimensions', type=int, default=1536)
    args = parser.parse_args()
    if not 1 <= args.dimensions <= 4096:
        parser.error('Dimensions must be 1-4096')
    try:
        asyncio.run(configure(args))
    except ProviderError as error:
        raise SystemExit(f'Knowledge setup failed: {error.code}; HTTP status {error.status_code}. No credentials printed.') from None
    except ValueError as error:
        raise SystemExit(str(error)) from None


if __name__ == '__main__':
    main()
