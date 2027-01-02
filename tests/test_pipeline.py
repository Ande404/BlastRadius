"""The table-building rules, on tiny made-up data."""
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pipeline import enrich, ingest


def npm(name, dependencies=(), optional=(), repo='https://github.com/a/b', publishers=('ann',)):
    return ingest.parse_npm(name, {
        'dist-tags': {'latest': '2.0.0'},
        'maintainers': [{'name': p} for p in publishers],
        'time': {'1.0.0': '2020-01-01T00:00:00Z', '2.0.0': '2024-05-06T00:00:00Z', 'modified': '2026-01-01T00:00:00Z'},
        'versions': {'1.0.0': {'dependencies': {'dropped': '1'}},
                     '2.0.0': {'dependencies': {d: '1' for d in dependencies}, 'repository': {'url': repo},
                               'optionalDependencies': {d: '1' for d in optional}, 'dist': {'unpackedSize': 10}}}})


def test_npm_record_uses_only_the_latest_version():
    record = npm('x', ['b', 'a'], ['c'])
    assert record['dependencies'] == ['a', 'b', 'c'] and record['optional'] == ['c']
    assert record['last_publish'] == '2024-05-06T00:00:00Z'          # not 'modified'


def test_packages_count_dependents_on_the_list_and_keep_capitals():
    records = [npm('a', ['b', 'not-listed']), npm('b', ['b']), npm('B', ['b'])]
    packages = ingest.package_table(records, ingest.publisher_table(records)).set_index('name')
    assert packages['dependent_count'].to_dict() == {'a': 0, 'b': 2, 'B': 0}
    links = ingest.dependency_table(records)
    assert set(zip(links.src_package, links.dst_package)) == {('a', 'b'), ('B', 'b')}


def test_renamed_and_missing_repos():
    records = [npm('a', repo='https://github.com/old/name'), npm('b', repo='https://github.com/old/name/tree/main/b'),
               npm('c', repo='https://github.com/gone/gone'), npm('d', repo=None)]
    packages = ingest.package_table(records, ingest.publisher_table(records))
    repos = pd.DataFrame({'listed_slug': ['gone/gone', 'old/name'], 'repo_status': ['gone', 'found'],
                          'current': [None, 'new/name'], 'repo_pushed_at': pd.NaT, 'is_archived': [False, True],
                          'stars': pd.array([None, 5], dtype='Int64')})
    packages = ingest.add_repos(packages, repos).set_index('name')
    assert packages.loc['a', 'github_slug'] == 'new/name' and packages.loc['a', 'shares_repo_with'] == 1
    assert packages.loc['c', 'repo_status'] == 'gone' and pd.isna(packages.loc['c', 'github_slug'])
    assert pd.isna(packages.loc['d', 'repo_status']) and packages.loc['d', 'shares_repo_with'] == 0


def test_a_cut_off_line_is_skipped(tmp_path):
    path = tmp_path / 'x.jsonl'
    assert ingest.read_lines(path, 'name') == {}
    path.write_text('{"name": "a", "n": 1}\n{"name": "a", "n": 2}\n{"name": "b", "n')
    assert ingest.read_lines(path, 'name') == {'a': {'name': 'a', 'n': 2}}


def test_blast_radius_follows_dependents_not_dependencies():
    edges = pd.DataFrame([('a', 'core', 'DEPENDS_ON'), ('b', 'a', 'DEPENDS_ON'), ('c', 'b', 'DEPENDS_ON'),
                          ('d', 'c', 'DEPENDS_ON'), ('core', 'low', 'DEPENDS_ON'), ('user:x', 'core', 'MAINTAINS')],
                         columns=['src', 'dst', 'edge_type'])
    graph = enrich.dependency_graph(edges)
    assert enrich.blast_radius(graph, 'core') == {'a': 1, 'b': 2, 'c': 3}        # d is a 4th step away
    assert enrich.blast_radius(graph, 'unknown') == {}


@pytest.fixture(scope='module')
def spark():
    from utils.config import get_spark
    session = get_spark('tests', memory='1g')
    yield session
    session.stop()


def test_bus_factor(spark):
    from pipeline import score
    days = {'solo/one': {'ann': 9, 'drive-by-1': 1, 'drive-by-2': 1},     # one-time people do not count
            'shared/two': {'ann': 5, 'bob': 4, 'cat': 3},                  # 5 of 12 is not half, 9 is
            'only/drive-bys': {'ann': 1, 'bob': 1, 'cat': 1}}
    commits = spark.createDataFrame(
        [(repo, who, f'2026-03-{d + 1:02}', 2) for repo, people in days.items() for who, n in people.items() for d in range(n)],
        ['github_slug', 'author_login', 'commit_date', 'commit_count'])
    packages = spark.createDataFrame([(r.split('/')[1], r) for r in days], ['name', 'github_slug'])
    result = score.bus_factor(commits, packages, '2026-03-31').toPandas().set_index('package_name')
    assert result['bus_factor'].to_dict() == {'one': 1, 'two': 2, 'drive-bys': 1}
    assert result['active_people'].to_dict() == {'one': 3, 'two': 3, 'drive-bys': 3}
    assert result.loc['one', 'days_since_last_commit'] == 22 and result.loc['one', 'total_commits_12mo'] == 22


def test_quiet_days(spark):
    from pipeline import score
    rows = [('active', 12, '2026-12-19', '2026-12-30'), ('quiet', None, '2020-10-29', '2026-02-01'),
            ('bots, old push', None, None, '2025-12-01'), ('bots, new push', None, None, '2026-12-30')]
    table = spark.createDataFrame(rows, 'name string, days_since_last_commit int, last_human_commit string, repo_pushed_at string')
    result = {r.name: r.q for r in table.select('name', score.quiet_days('2026-01-01', '2026-12-31').alias('q')).collect()}
    assert result == {'active': 12, 'quiet': 2254, 'bots, old push': 395, 'bots, new push': 365}
