"""Create a new server-only AWS runtime secret without printing its contents."""
import argparse
import base64
import getpass
import json
from pathlib import Path
import secrets

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from knowledge_runtime import RUNTIME_DEFAULTS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--region', required=True)
    parser.add_argument('--name', default='ai-proctor-staging/runtime')
    parser.add_argument('--profile', help='AWS CLI profile, such as floor9')
    parser.add_argument('--env-file', type=Path, help='Read only OPENAI_API_KEY from a private dotenv file instead of prompting')
    args = parser.parse_args()
    session = boto3.Session(region_name=args.region, profile_name=args.profile)
    session.client('sts').get_caller_identity()  # Check login before asking for a key.
    if args.env_file:
        if not args.env_file.is_file():
            parser.error('The private environment file does not exist.')
        from dotenv import dotenv_values
        api_key = (dotenv_values(args.env_file, interpolate=False).get('OPENAI_API_KEY') or '').strip()
        if not api_key:
            parser.error('The private environment file has no OPENAI_API_KEY.')
    else:
        api_key = getpass.getpass('Private OpenAI key (blank to disable AI generation/review in staging): ').strip()
    values = {
        **RUNTIME_DEFAULTS,
        'PROCTOR_API_KEY': secrets.token_urlsafe(48),
        'DATA_ENCRYPTION_KEYS': base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
        'OPENAI_API_KEY': api_key,
        'VLM_ENABLED': 'true' if api_key else 'false',
        'EXAM_GENERATION_ENABLED': 'true' if api_key else 'false',
    }
    result = session.client('secretsmanager').create_secret(
        Name=args.name, Description='AI service private runtime configuration; preserve encryption keys for evidence access',
        SecretString=json.dumps(values),
    )
    print('Created secret ARN:', result['ARN'])
    print('Values were not printed or written to local files. This command never overwrites an existing secret.')


if __name__ == '__main__':
    try:
        main()
    except (BotoCoreError, ClientError) as error:
        code = error.response['Error']['Code'] if isinstance(error, ClientError) else type(error).__name__
        raise SystemExit('AWS secret setup failed: ' + code) from None
