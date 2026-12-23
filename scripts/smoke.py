"""Black-box smoke test for a running Compose stack. Stdlib only."""
import argparse
import json
from urllib.request import urlopen
from urllib.error import HTTPError


def run(base: str):
    def get(path):
        with urlopen(base.rstrip('/') + path, timeout=10) as response:
            assert response.status == 200, path
            return response.read()
    assert b'id="root"' in get('/')
    assert get('/healthz').strip() == b'ok'
    assert json.loads(get('/api/health/live')) == {'status': 'ok'}
    assert json.loads(get('/api/health/ready')) == {'status': 'ok', 'database': 'ok', 'schema': 'current'}
    info = json.loads(get('/api/info'))
    assert info['stage'] == 'M4' and info['trading_enabled'] is False
    try:
        get('/api/portfolio')
    except HTTPError as exc:
        assert exc.code == 401
    else:
        raise AssertionError('Private portfolio must require authentication')
    print('PASS: frontend, proxy, backend, database readiness, migration revision, trading disabled')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--url', default='http://127.0.0.1:8080')
    run(parser.parse_args().url)
