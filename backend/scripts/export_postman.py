"""Export all documented operations with placeholder credentials and example bodies."""
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
SPEC = json.loads((ROOT / 'backend/openapi.json').read_text(encoding='utf-8'))
DESTINATION = ROOT / 'docs/api'


def example(schema, name='', depth=0):
    if depth > 12:
        return None
    if '$ref' in schema:
        return example(SPEC['components']['schemas'][schema['$ref'].split('/')[-1]], name, depth + 1)
    if 'default' in schema:
        return schema['default']
    if 'enum' in schema:
        return schema['enum'][0]
    if 'const' in schema:
        return schema['const']
    for choice in ('anyOf', 'oneOf', 'allOf'):
        if choice in schema:
            return example(next((s for s in schema[choice] if s.get('type') != 'null'), schema[choice][0]), name, depth + 1)
    kind = schema.get('type')
    if kind == 'object' or 'properties' in schema:
        return {key: example(value, key, depth + 1) for key, value in schema.get('properties', {}).items()
                if key in schema.get('required', []) or 'default' in value}
    if kind == 'array':
        return [example(schema.get('items', {}), name, depth + 1) for _ in range(max(1, schema.get('minItems', 1)))]
    if kind in ('integer', 'number'):
        if name == 'expected_version':
            return '{{curriculum_version}}'
        if name == 'expected_revision':
            return '{{grade_revision}}'
        return max(schema.get('minimum', 1), 1)
    if kind == 'boolean':
        return True
    if name in ('candidate_id', 'exam_id', 'attempt_id', 'client_id', 'event_id'):
        return '{{' + name + '}}'
    values = {'candidate_name': 'Synthetic test learner', 'privacy_notice_version': 'synthetic-test-v1',
        'lawful_basis_reference': 'synthetic-endpoint-check', 'reason': 'Synthetic endpoint test',
        'review_reference': 'synthetic-review-reference', 'description': 'Synthetic endpoint observation',
        'content': 'Python lists are ordered mutable collections. Indexes start at zero. The append method adds an item at the end.',
        'title': 'Synthetic Python course', 'course_id': 'synthetic-python', 'lesson_id': 'synthetic-lists'}
    values.update({'code': '{{camera_code}}', 'claim_id': '{{camera_claim_id}}',
                   'sdp': 'v=0\r\nReplace with a real browser-generated session description\r\n'})
    if name in values:
        return values[name]
    if schema.get('format') == 'binary':
        return ''
    if schema.get('format') == 'date-time':
        return '2026-12-08T12:00:00Z'
    return 'synthetic-test'.ljust(schema.get('minLength', 1), 'x')


def script(lines):
    return {'script': {'type': 'text/javascript', 'exec': lines}}


def main():
    folders = {}
    count = 0
    for path, operations in SPEC['paths'].items():
        for method, operation in operations.items():
            if method not in {'get', 'post', 'put', 'patch', 'delete'}:
                continue
            count += 1
            tag = operation.get('tags', ['Health and capabilities'])[0]
            folder = folders.setdefault(tag, {'name': tag, 'item': []})
            url = '{{base_url}}' + re.sub(r'\{(\w+)\}', r'{{\1}}', path)
            params = [p for p in operation.get('parameters', []) if p['in'] == 'query' and p.get('required')]
            if params:
                url += '?' + '&'.join(p['name'] + '=' + str(example(p['schema'], p['name'])) for p in params)
            schemes = {name for requirement in operation.get('security', []) for name in requirement}
            selected = next((name for name in ('CandidateSessionToken', 'PairedCameraToken', 'AdminApiKey') if name in schemes), None)
            credential = {'CandidateSessionToken': ('X-Session-Token', '{{session_token}}'),
                          'PairedCameraToken': ('X-Camera-Token', '{{camera_token}}'),
                          'AdminApiKey': ('X-API-Key', '{{api_key}}')}
            header = [] if selected is None else [{'key': credential[selected][0], 'value': credential[selected][1], 'type': 'text'}]
            if path.startswith('/second-cameras/') and path.endswith('/frame'):
                header.append({'key': 'X-Camera-Challenge', 'value': '{{camera_challenge}}', 'type': 'text'})
            if path.endswith('/analyze-frame'):
                header.append({'key': 'X-Frame-Challenge', 'value': '{{frame_challenge}}', 'type': 'text'})
            request = {'method': method.upper(), 'header': header, 'url': url,
                       'description': operation.get('description', operation.get('summary', ''))}
            content = operation.get('requestBody', {}).get('content', {})
            if 'multipart/form-data' in content:
                schema = content['multipart/form-data']['schema']
                if '$ref' in schema:
                    schema = SPEC['components']['schemas'][schema['$ref'].split('/')[-1]]
                request['body'] = {'mode': 'formdata', 'formdata': [
                    {'key': key, 'type': 'file', 'src': []} if value.get('format') == 'binary'
                    else {'key': key, 'type': 'text', 'value': str(example(value, key))}
                    for key, value in schema.get('properties', {}).items()]}
            elif 'application/json' in content:
                body = example(content['application/json']['schema'])
                if path == '/exams/generate':
                    body['question_count'] = 2
                if path.endswith('/signals'):
                    body['event_id'] = '{{$guid}}'
                if path.endswith('/second-camera/answer'):
                    body['type'] = 'answer'
                if path == '/exam-attempts' and method == 'post':
                    body = {'exam_id': '{{exam_id}}', 'candidate_name': 'Synthetic test learner',
                        'privacy_notice_version': 'synthetic-test-v1', 'lawful_basis_reference': 'synthetic-endpoint-test',
                        'default_policy_version': '{{default_policy_version}}'}
                if path == '/api-keys' and method == 'post':
                    body = {'name': 'Reporting integration', 'permissions': ['results:read']}
                if path.startswith('/api-keys/') and method == 'post':
                    body['expected_version'] = '{{key_version}}'
                raw = json.dumps(body, indent=2)
                # Postman replaces number placeholders before JSON parsing.
                raw = raw.replace('"{{default_policy_version}}"', '{{default_policy_version}}')
                raw = raw.replace('"{{curriculum_version}}"', '{{curriculum_version}}')
                raw = raw.replace('"{{grade_revision}}"', '{{grade_revision}}')
                raw = raw.replace('"{{key_version}}"', '{{key_version}}')
                if path == '/exam-attempts/default-policy' and method == 'put':
                    raw = '{{default_policy_document}}'
                if path == '/exams/validate-draft':
                    raw = '{{exam_draft}}'
                request['header'].append({'key': 'Content-Type', 'value': 'application/json', 'type': 'text'})
                request['body'] = {'mode': 'raw', 'raw': raw, 'options': {'raw': {'language': 'json'}}}
            pre = []
            if method != 'get':
                pre += ["if (pm.environment.get('allow_writes') !== 'true') pm.execution.skipRequest();"]
            if path.startswith('/api-keys') and method != 'get':
                pre += ["if (pm.environment.get('allow_key_management') !== 'true') pm.execution.skipRequest();"]
            if path.endswith('/scoring-config') or (path == '/exam-attempts/default-policy' and method == 'put'):
                if method != 'get':
                    pre += ["if (pm.environment.get('allow_settings_changes') !== 'true') pm.execution.skipRequest();"]
            if path.endswith('/curriculum') and method == 'put':
                pre += ["if (pm.environment.get('allow_settings_changes') !== 'true') pm.execution.skipRequest();"]
            if method == 'delete':
                pre += ["if (pm.environment.get('allow_delete') !== 'true') pm.execution.skipRequest();"]
            if path in ('/exams/generate', '/knowledge/generate-exam', '/knowledge/generation-jobs', '/knowledge/generation-jobs/batch') and method == 'post':
                pre += ["if (pm.environment.get('allow_ai_calls') !== 'true') pm.execution.skipRequest();"]
            if (path == '/knowledge/lessons' and method == 'put') or (path == '/knowledge/pdf' and method == 'post'):
                pre += ["if (pm.environment.get('allow_ai_calls') !== 'true') pm.execution.skipRequest();"]
            if path.startswith('/demo-exams'):
                request['description'] += '\nDevelopment-only: disabled on the AWS deployment.'
            tests = ["pm.test('Successful response', () => pm.expect(pm.response.code).to.be.within(200, 299));",
                     "if (pm.response.code >= 200 && pm.response.code < 300 && (pm.response.headers.get('Content-Type') || '').includes('application/json')) {",
                     '  const data = pm.response.json();']
            if (path in ('/sessions', '/exam-attempts') and method == 'post') or path.endswith('/rotate-token'):
                tests += ["  if (data.session_id) pm.environment.set('session_id', String(data.session_id));",
                          "  if (data.session_token) pm.environment.set('session_token', data.session_token);",
                          "  if (data.attempt_id) pm.environment.set('attempt_id', data.attempt_id);"]
            if path.endswith('/frame-challenge'):
                tests += ["  pm.environment.set('frame_challenge', data.challenge);"]
            if path.endswith('/second-camera/pair'):
                tests += ["  pm.environment.set('pair_id', data.pair_id);",
                          "  pm.environment.set('camera_code', decodeURIComponent(data.camera_path.split('&code=')[1]));"]
            if path.startswith('/second-cameras/') and path.endswith('/claim'):
                tests += ["  pm.environment.set('camera_token', data.camera_token);"]
            if path.startswith('/second-cameras/') and path.endswith('/challenge'):
                tests += ["  pm.environment.set('camera_challenge', data.challenge);"]
            if path == '/exam-attempts/default-policy' and method == 'get':
                tests += ["  pm.environment.set('default_policy_version', String(data.version));",
                          "  pm.environment.set('default_policy_document', JSON.stringify(data));"]
            if path.endswith('/curriculum'):
                tests += ["  if (data.version) pm.environment.set('curriculum_version', String(data.version));"]
            if path.endswith('/performance') or path.endswith('/grades'):
                tests += ["  if (data.grade_revision !== undefined) pm.environment.set('grade_revision', String(data.grade_revision));"]
            if path.startswith('/api-keys') and method == 'post':
                tests += ["  const metadata = data.key || data;",
                          "  if (metadata.key_id) pm.environment.set('key_id', metadata.key_id);",
                          "  if (metadata.version) pm.environment.set('key_version', String(metadata.version));",
                          "  // api_key is returned once. Store it privately; do not overwrite the manager credential."]
            if path == '/exams/generate':
                tests += ["  pm.environment.set('exam_draft', JSON.stringify(data));"]
            if path == '/sessions/{session_id}/events' and method == 'get':
                tests += ["  if (data.length) pm.environment.set('event_id', String(data[0].id));"]
            tests += ['}']
            events = [{'listen': 'test', **script(tests)}]
            if pre:
                events.insert(0, {'listen': 'prerequest', **script(pre)})
            folder['item'].append({'name': method.upper() + ' ' + path, 'request': request, 'event': events, 'response': []})
    collection = {'info': {'name': 'Floor9 — all API endpoints',
        'description': 'All documented operations, with credentials selected from the OpenAPI security requirements. Start with FRONTEND_HANDOFF.md and DATA_HANDLING.md. Admin API keys belong only on your platform server; candidate tokens come from attempt issuance and camera tokens from QR claiming. All credential values here are placeholders. Send requests individually in workflow order. Errors and default rate limits are documented per operation; honor Retry-After when supplied. Writes, AI calls, shared settings and deletion require their environment flags.',
        'schema': 'https://schema.getpostman.com/json/collection/v2.1.0/collection.json'}, 'item': list(folders.values())}
    variables = {'base_url': 'https://dewv42evtpuvi.cloudfront.net', 'api_key': '', 'session_token': '',
        'session_id': '', 'frame_challenge': '', 'candidate_id': 'synthetic-postman-learner',
        'exam_id': '', 'attempt_id': '', 'event_id': '', 'review_id': '', 'proposal_id': '', 'frame_index': '0',
        'job_id': '', 'client_id': '11111111-1111-4111-8111-111111111111', 'default_policy_version': '0',
        'pair_id': '', 'camera_token': '', 'camera_code': '', 'camera_challenge': '',
        'course_id': 'synthetic-python', 'curriculum_version': '0', 'grade_revision': '0',
        'key_id': '', 'key_version': '1', 'allow_key_management': 'false',
        'camera_claim_id': '11111111-1111-4111-8111-111111111112',
        'default_policy_document': '', 'exam_draft': '', 'allow_writes': 'false', 'allow_settings_changes': 'false',
        'allow_delete': 'false', 'allow_ai_calls': 'false'}
    environment = {'name': 'Floor9 AWS — local values', 'values': [
        {'key': key, 'value': value, 'type': 'secret' if key in ('api_key', 'session_token', 'camera_token', 'camera_code', 'camera_challenge') else 'default', 'enabled': True}
        for key, value in variables.items()], '_postman_variable_scope': 'environment'}
    DESTINATION.mkdir(parents=True, exist_ok=True)
    for name, value in [('floor9.postman_collection.json', collection), ('floor9.postman_environment.json', environment)]:
        (DESTINATION / name).write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')
    print(f'Exported {count} operations; credential values are empty.')


if __name__ == '__main__':
    main()
