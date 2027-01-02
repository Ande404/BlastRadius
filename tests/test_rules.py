import io
import json
import sys
import tarfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from utils.rules import (github_slug, in_range, is_affected, is_bot, looks_finished,
                         only_shared_accounts, semver_key, unpacked_size, vulnerability_status)


def test_bots():
    for bot in ('dependabot[bot]', 'Renovate-Bot', 'facebook-github-bot', 'k8s-ci-robot',
                'svc-cli-bot-jsforce', 'aws-cdk-automation', 'Copilot', 'AgGitDeployment', 'actions-user',
                'cursor-agent', 'corvid-agent'):
        assert is_bot(bot), bot
    for person in ('talbot', 'abbott', 'jordan-bott', 'carbonrobot', 'clauderic', 'lucia', 'cindy-ci1', 'agentnocorp'):
        assert not is_bot(person), person
    assert not is_bot(None) and not is_bot(float('nan'))


@pytest.mark.parametrize('url, slug', [
    ('https://github.com/lodash/lodash', 'lodash/lodash'),
    ('git+https://github.com/babel/babel.git', 'babel/babel'),
    ('https://github.com/Babel/babel/tree/main/packages/babel-core', 'babel/babel'),
    ('https://github.com/a/b#readme', 'a/b'),
    ('git@github.com:a/b.git', 'a/b'),
    ('https://github.com/socketio/socket.io', 'socketio/socket.io'),
    ('https://github.com/a/b.github.io', 'a/b.github.io'),
    ('github:moment/moment', 'moment/moment'),
    ('vercel/next.js', 'vercel/next.js'),
    ('gitlab:a/b', None),
    ('https://gitlab.com/a/b', None),
    ('https://github.com/sponsors', None),
    (None, None),
    (float('nan'), None),
])
def test_github_slug(url, slug):
    assert github_slug(url) == slug


def test_semver_order():
    ordered = ['0', '0.9.9', '1.0.0-alpha', '1.0.0-alpha.1', '1.0.0-beta.2', '1.0.0-beta.11',
               '1.0.0-rc.1', '1.0.0', '1.0.1', '1.2.0', '1.10.0', '2.0.0']
    assert sorted(ordered[::-1], key=semver_key) == ordered
    assert semver_key('1.0.0+build5') == semver_key('1.0.0')


def test_in_range():
    two_windows = [{'introduced': '1.0.0'}, {'fixed': '1.2.3'}, {'introduced': '2.0.0'}, {'fixed': '2.1.0'}]
    hits = {v: in_range(v, two_windows) for v in ('0.9.0', '1.0.0', '1.2.2', '1.2.3', '2.0.5', '2.1.0')}
    assert hits == {'0.9.0': False, '1.0.0': True, '1.2.2': True, '1.2.3': False, '2.0.5': True, '2.1.0': False}
    assert in_range('99.0.0', [{'introduced': '0'}])                       # never fixed
    assert in_range('1.5.0', [{'introduced': '0'}, {'last_affected': '1.5.0'}])
    assert not in_range('1.5.1', [{'introduced': '0'}, {'last_affected': '1.5.0'}])


def test_is_affected_uses_explicit_versions_and_skips_git():
    assert is_affected('5.6.1', [], ['5.6.1']) and not is_affected('5.6.2', [], ['5.6.1'])
    assert not is_affected('1.0.0', [{'type': 'GIT', 'events': [{'introduced': '0'}]}], [])


def advisory(id, severity, events, malware=False):
    return {'vuln_id': id, 'severity': severity, 'is_malware': malware, 'published': '2025-01-01',
            'affected_ranges': json.dumps([{'type': 'SEMVER', 'events': events}]), 'affected_versions': '[]'}


def test_vulnerability_status():
    fixed = advisory('A', 'CRITICAL', [{'introduced': '0'}, {'fixed': '2.0.0'}])
    still_open = advisory('B', 'HIGH', [{'introduced': '0'}])
    malware = advisory('MAL-1', 'UNKNOWN', [{'introduced': '0'}], malware=True)
    s = vulnerability_status('p', '2.0.0', [fixed, still_open, malware])
    assert (s['cve_count'], s['past_cve_count'], s['max_severity']) == (1, 2, 'HIGH')
    assert s['was_compromised'] and json.loads(s['cve_ids']) == ['B']
    clean = vulnerability_status('p', '2.0.0', [])
    assert (clean['cve_count'], clean['max_severity'], clean['was_compromised']) == (0, 'NONE', False)


def test_looks_finished():
    assert looks_finished('2.3.8', 0, 5_000, False, False)
    for change in [('0.9.0', 0, 5_000, False, False), ('2.0.0', 5, 5_000, False, False),
                   ('2.0.0', 0, 900_000, False, False), ('2.0.0', 0, None, False, False),
                   ('2.0.0', 0, 5_000, True, False), ('2.0.0', 0, 5_000, False, True)]:
        assert not looks_finished(*change), change


def test_shared_accounts():
    assert only_shared_accounts(['types'])
    assert not only_shared_accounts(['types', 'someone']) and not only_shared_accounts([])


def test_unpacked_size():
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w:gz') as archive:
        for name, size in [('package/index.js', 700), ('package/package.json', 300)]:
            info = tarfile.TarInfo(name)
            info.size = size
            archive.addfile(info, io.BytesIO(b'x' * size))
    assert unpacked_size(buffer.getvalue()) == 1000
    assert unpacked_size(buffer.getvalue(), stop_after=500) > 500
