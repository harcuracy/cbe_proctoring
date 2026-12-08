"""Run isolated regressions and report which HTTP/WebSocket routes they exercise."""
import argparse
from collections import defaultdict
import json
import os
import re
from pathlib import Path
import sys
import unittest
from urllib.parse import urlsplit
from unittest.mock import patch

SERVICE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(SERVICE), str(SERVICE / 'tests'), str(SERVICE / 'scripts')]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    # Test helpers configure a fresh temporary database and block hosted inference.
    import test_helpers
    from check_readiness import AuditResult
    from fastapi.testclient import TestClient
    from app.main import app
    documented = [(method.upper(), path) for path, methods in app.openapi()['paths'].items()
                  for method in methods if method in {'get', 'post', 'put', 'patch', 'delete'}]
    routes = [(method, path, re.compile('^' + re.sub(r'\{[^}]+\}', '[^/]+', path) + '$'))
              for method, path in sorted(documented, key=lambda item: item[1].count('{'))]

    statuses = defaultdict(set)
    websocket_routes = set()
    request = TestClient.request
    connect = TestClient.websocket_connect

    def record_request(client, method, url, *values, **options):
        response = request(client, method, url, *values, **options)
        path = urlsplit(str(response.request.url)).path
        for route_method, route_path, pattern in routes:
            if method.upper() == route_method and pattern.fullmatch(path):
                statuses[(method.upper(), route_path)].add(response.status_code)
                break
        return response

    def record_websocket(client, url, *values, **options):
        for path, pattern in [('/ws/sessions/{session_id}', r'/ws/sessions/[^/]+'), ('/ws/proctor', r'/ws/proctor')]:
            if re.fullmatch(pattern, urlsplit(str(url)).path):
                websocket_routes.add(path)
                break
        return connect(client, url, *values, **options)

    previous = Path.cwd()
    try:
        os.chdir(SERVICE)
        suite = unittest.defaultTestLoader.discover(str(SERVICE / 'tests'))
        with patch.object(TestClient, 'request', record_request), patch.object(TestClient, 'websocket_connect', record_websocket):
            result = unittest.TextTestRunner(verbosity=1, resultclass=AuditResult).run(suite)
    finally:
        os.chdir(previous)
    operations = []
    for method, path in documented:
        observed = sorted(statuses[(method, path)])
        operations.append({'method': method, 'path': path, 'exercised': bool(observed),
            'success_response_observed': any(200 <= code < 300 for code in observed), 'statuses': observed})
    report = {'tests_passed': result.wasSuccessful(), 'tests': result.testsRun,
        'failed_tests': len(result.failures) + len(result.errors), 'scope': 'Isolated SQLite; hosted AI and Qdrant mocked by tests',
        'http_operations': len(operations), 'http_exercised': sum(item['exercised'] for item in operations),
        'http_success_observed': sum(item['success_response_observed'] for item in operations),
        'websockets_exercised': sorted(websocket_routes), 'operations': operations,
        'test_results': result.checks}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({key: value for key, value in report.items() if key not in ('operations', 'test_results')}, indent=2))
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    raise SystemExit(main())
