"""The website files and the checks that guard them, on made-up data."""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pipeline import check, export, publish, world

START, END = '2026-01-01', '2026-12-31'


def packages(n=200):
    importance = np.linspace(1, 0.05, n)
    links = np.array([(i, i // 3) for i in range(1, n)])
    return [f'p{i}' for i in range(n)], importance, np.arange(n) % 9, links


def test_packages_never_move_and_new_ones_land_near_their_links():
    names, importance, groups, links = packages()
    first = world.place(names, importance, groups, links)
    assert np.hypot(*first.T).max() <= 0.9301
    before = {name: tuple(spot) for name, spot in zip(names, first) if name != 'p150'}
    again = world.place(names, importance, groups, links, before)
    kept = [i for i, name in enumerate(names) if name != 'p150']
    assert (again[kept] == first[kept]).all()
    near = np.mean([first[50]], axis=0)                 # p150 needs p50, and nothing needs p150
    assert np.hypot(*(again[150] - near)) <= 0.0601
    assert (world.place(names, importance, groups, links, before) == again).all()


def test_a_new_big_package_does_not_push_others_away():
    names, importance, groups, links = packages()
    first = world.place(names, importance, groups, links)
    before = {name: tuple(spot) for name, spot in zip(names, first) if name != 'p3'}
    again = world.place(names, importance, groups, links, before)
    others = [i for i in range(len(names)) if i != 3]
    assert (again[others] == first[others]).all()


def test_awake_periods_count_back_from_the_end_of_the_window():
    commits = pd.DataFrame({'github_slug': ['a', 'b', 'c', 'd'],
                            'commit_date': pd.to_datetime(['2026-10-01', '2026-09-30', '2026-06-30', '2025-12-31'])})
    bits = export.awake_bits(pd.Series(['a', 'b', 'c', 'd', None]), commits, END)
    assert bits.tolist() == [7, 3, 1, 0, 0]


def commits(repos=100):
    days = pd.date_range(START, END)
    return pd.DataFrame([(f'r{r}', day) for day in days for r in range(repos if day.day_of_week < 5 else repos // 3)],
                        columns=['github_slug', 'commit_date'])


def test_missing_days_are_found_but_weekends_and_holidays_are_fine():
    full = commits()
    assert check.check_no_days_missing(full, START, END).passed
    day = full['commit_date']
    assert check.check_no_days_missing(full[day > '2026-01-02'], START, END).passed
    assert not check.check_no_days_missing(full[~((day >= '2026-08-15') & (day.dt.day % 5 != 0))], START, END).passed
    assert not check.check_no_days_missing(full[day < '2026-12-20'], START, END).passed
    assert not check.check_no_days_missing(full[:0], START, END).passed


def files(n=100, as_of=END, **changes):
    table = pd.DataFrame({'name': [f'p{i}' for i in range(n)], 'x': 0.1, 'y': 0.1, 'importance': np.linspace(1, 0, n),
                          'unranked': None, 'awake': 7, 'abandonment': 0.2, 'takeover': np.linspace(0.9, 0.1, n),
                          'openVulnerabilities': [1] * 5 + [0] * (n - 5)}).assign(**changes)
    meta = {'asOf': as_of, 'activityFrom': START, 'packages': n, 'ranked': n, 'links': 3 * n,
            'awake': {'12': int((table['awake'] & 1).sum())}}
    return {'packages.json': json.dumps(table.to_dict('list')).encode(), 'links.bin': b'',
            'meta.json': json.dumps(meta).encode()}


def failed(new, live):
    return [c.name for c in check.run(new, commits(), live) if not c.passed]


def test_checks_against_the_live_data():
    live = files()
    assert failed(files(), live) == [] and failed(files(), None) == []
    assert failed(files(as_of='2026-11-30'), live) == ['The data is not older than the live data']
    assert failed(files(awake=[7] * 90 + [0] * 10), live) == ['Share of packages without human activity']
    assert failed(files(takeover=np.linspace(0.1, 0.9, 100)), live) == ['The top 20 is mostly the same']
    assert 'Number of packages' in failed(files(n=90), live)
    assert failed(files(openVulnerabilities=0), live) == ['Open vulnerabilities']
    assert failed(files(abandonment=1.2), live) == ['Every ranked package has scores from 0 to 1']


def test_summary_lists_only_what_changed():
    live = files()
    same = check.summary(files(), [], live)
    assert 'moved most' not in same and 'nan' not in same and '**0 went quiet' in same
    text = check.summary(files(awake=[0] + [7] * 99, abandonment=[0.5] + [0.2] * 99), [], live)
    assert '**1 went quiet: no person committed in 12 months**: `p0`' in text and '| `p0` | 0.20 | 0.50 |' in text


@pytest.fixture
def site(tmp_path, monkeypatch):
    """publish() into a temporary folder, with made-up results."""
    commits().to_parquet(tmp_path / 'commits.parquet')
    monkeypatch.setattr(publish, 'stage_path', lambda name: tmp_path / 'commits.parquet')
    monkeypatch.setattr(publish, 'DATA', tmp_path)

    def run(new, accept=False):
        monkeypatch.setattr(export, 'build', lambda before: new)
        return publish.publish(tmp_path / 'site', accept, say=lambda text: None)
    run.folder = tmp_path / 'site'
    return run


def test_nothing_is_written_when_a_check_fails(site):
    assert site(files())
    live = publish.read_live(site.folder)
    assert not site(files(n=50)) and publish.read_live(site.folder) == live
    assert site(files(n=50), accept=True) and publish.read_live(site.folder) != live


def test_broken_scores_cannot_be_accepted(site):
    assert not site(files(abandonment=None), accept=True) and not site.folder.exists()
