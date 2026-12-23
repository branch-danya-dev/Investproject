"""Black-box smoke test for a running Compose stack. Stdlib only."""
import argparse
import json
from urllib.request import Request, urlopen
from urllib.error import HTTPError


def run(base: str):
    def get(path, headers=None):
        request = Request(base.rstrip('/') + path, headers=headers or {})
        with urlopen(request, timeout=10) as response:
            assert response.status == 200, path
            return response.read()
    assert b'id="root"' in get('/')
    assert get('/healthz').strip() == b'ok'
    assert json.loads(get('/api/health/live')) == {'status': 'ok'}
    assert json.loads(get('/api/health/ready')) == {'status': 'ok', 'database': 'ok', 'schema': 'current'}
    info = json.loads(get('/api/info'))
    assert info['stage'] == 'M10' and info['trading_enabled'] is False
    try:
        get('/api/portfolio')
    except HTTPError as exc:
        assert exc.code == 401
    else:
        raise AssertionError('Direct navigation must not expose portfolio data')
    ui = {'X-Portfolio-Request': '1', 'Sec-Fetch-Site': 'same-origin'}
    session = json.loads(get('/api/portfolio/session', ui))
    if session['access'] == 'local':
        assert session['authenticated'] is True
        assert 'datasets' in json.loads(get('/api/portfolio', ui))
        assert 'items' in json.loads(get('/api/portfolio/history', ui))
    else:
        assert session == {'access': 'password', 'authenticated': False}
    print('PASS: portfolio access mode', session['access'])
    print('PASS: frontend, proxy, backend, database readiness, migration revision, trading disabled')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--url', default='http://127.0.0.1:8080')
    run(parser.parse_args().url)
