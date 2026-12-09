"""Merge optional knowledge settings into an existing AWS runtime secret."""
import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit

from knowledge_runtime import KNOWLEDGE_DEFAULTS, PROVIDER_DEFAULTS, RUNTIME_DEFAULTS


def merge(existing, source, include_provider=False):
    values = dict(existing)
    selected = set(KNOWLEDGE_DEFAULTS) | (set(PROVIDER_DEFAULTS) if include_provider else set())
    for name, default in RUNTIME_DEFAULTS.items():
        values[name] = source[name] if name in selected and source.get(name) is not None else values.get(name, default)
    if any(values[name] not in ('true', 'false') for name in
            ('COURSE_KNOWLEDGE_ENABLED', 'COURSE_PDF_UPLOAD_ENABLED', 'COURSE_TEXT_INGESTION_ENABLED')):
        raise ValueError('Knowledge enable flags must be true or false')
    if values['COURSE_KNOWLEDGE_ENABLED'] == 'true':
        for name in ('QDRANT_URL', 'QDRANT_API_KEY', 'QDRANT_COLLECTION', 'RAG_EMBEDDING_MODEL'):
            if not values[name].strip():
                raise ValueError('Missing knowledge setting: ' + name)
        endpoint = urlsplit(values['QDRANT_URL'])
        if endpoint.scheme != 'https' or not endpoint.hostname or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
            raise ValueError('QDRANT_URL must be an HTTPS URL without embedded credentials or query parameters')
        if not 1 <= int(values['RAG_EMBEDDING_DIMENSIONS']) <= 4096:
            raise ValueError('Invalid embedding dimensions')
        if not (values['RAG_EMBEDDING_API_KEY'] or values.get('OPENAI_API_KEY')):
            raise ValueError('No private embedding credential is configured')
    if include_provider:
        if values['VLM_PROVIDER'] not in ('openai', 'gemini'):
            raise ValueError('Hosted provider must be openai or gemini')
        key_name = 'GEMINI_API_KEY' if values['VLM_PROVIDER'] == 'gemini' else 'OPENAI_API_KEY'
        if not (values['VLM_API_KEY'] or values.get(key_name)) or not values['VLM_MODEL'].strip():
            raise ValueError('Missing hosted provider key or model')
    # Preserve encryption keys, admin credentials and any unselected settings.
    assert all(values[name] == value for name, value in existing.items() if name not in selected)
    return values


def main():
    import boto3
    from botocore.config import Config
    from dotenv import dotenv_values
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', required=True)
    parser.add_argument('--region', required=True)
    parser.add_argument('--secret-id', default='ai-proctor-staging/runtime')
    parser.add_argument('--env-file', required=True, type=Path)
    parser.add_argument('--include-provider-settings', action='store_true', help='Also select the private hosted AI provider/model from the env file')
    args = parser.parse_args()
    source = dotenv_values(args.env_file, interpolate=False)
    client = boto3.Session(profile_name=args.profile, region_name=args.region).client('secretsmanager',
        config=Config(retries={'max_attempts': 8, 'mode': 'standard'}))
    previous = client.get_secret_value(SecretId=args.secret_id)
    existing = json.loads(previous['SecretString'])
    merged = merge(existing, source, args.include_provider_settings)
    if merged == existing:
        print('Knowledge settings already match. Secret unchanged.')
        return
    # Do not overwrite a secret changed by another operator during this read/merge.
    current = client.get_secret_value(SecretId=args.secret_id)
    if current['VersionId'] != previous['VersionId']:
        raise ValueError('Runtime secret changed during preparation; retry to preserve the latest values')
    client.put_secret_value(SecretId=args.secret_id, SecretString=json.dumps(merged))
    print('Selected knowledge/provider settings merged into the runtime secret. Existing admin and encryption keys preserved. Values not printed.')


if __name__ == '__main__':
    from botocore.exceptions import BotoCoreError, ClientError
    try:
        main()
    except (BotoCoreError, ClientError) as error:
        code = error.response['Error']['Code'] if isinstance(error, ClientError) else type(error).__name__
        raise SystemExit('AWS knowledge configuration failed: ' + code) from None
    except ValueError as error:
        raise SystemExit(str(error)) from None
