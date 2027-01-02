import json
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pipeline import activity
from utils.config import commit_window


def commit(day, login=None, name=None):
    return {'committedDate': f'{day}T10:00:00Z', 'author': {'name': name, 'user': login and {'login': login}}}


def history(*commits, more=False):
    return {'totalCount': len(commits), 'nodes': list(commits),
            'pageInfo': {'hasNextPage': more, 'endCursor': 'next' if more else None}}


@pytest.fixture
def github(monkeypatch):
    """Stand-in for GitHub. Fill answers[(repo, cursor, in_window)]; missing keys are failures."""
    answers, asked = {}, []

    def ask(jobs, window, token, session):
        asked.extend(jobs)
        return {(r, c): answers[r, c, bool(window[0])] for r, c in jobs if (r, c, bool(window[0])) in answers}

    monkeypatch.setattr(activity, '_ask', ask)
    return answers, asked


def fetch(path, *repos):
    return activity.fetch(repos, '2026-01-01', '2026-12-31', path / 'commits.jsonl', 'token', say=lambda m: None)


def test_who_counts_as_a_person():
    assert activity.person({'user': {'login': 'JDalton'}, 'name': 'John'}) == 'jdalton'
    assert activity.person({'user': None, 'name': 'Jane  Doe'}) == 'name:jane-doe'
    assert activity.person(None) is None
    assert activity.is_human('jdalton') and activity.is_human('name:jane-doe')
    for bot in ('dependabot[bot]', 'name:renovate-bot', 'name:github-actions', None):
        assert not activity.is_human(bot), bot


def test_pages_are_added_up_per_person_and_day(tmp_path, github):
    answers, _ = github
    answers['a/b', None, True] = history(commit('2026-05-02', 'Ann'), commit('2026-05-02', 'ann'), more=True)
    answers['a/b', 'next', True] = history(commit('2026-03-01', 'bob'), commit('2026-06-01', 'dependabot[bot]'))
    rows = fetch(tmp_path, 'a/b')
    assert ['2026-05-02', 'ann', 2] in rows['a/b']['days']
    assert rows['a/b']['last_human'] == '2026-05-02'        # the bot's later commit does not count

    table = activity.human_commits(rows, '2026-01-01', '2026-12-31')
    assert sorted(table['author_login']) == ['ann', 'bob'] and table['commit_count'].sum() == 3
    assert len(activity.human_commits(rows, '2026-04-01', '2026-12-31')) == 1


def test_quiet_repos_are_searched_further_back(tmp_path, github):
    answers, _ = github
    answers['old/repo', None, True] = history()
    answers['old/repo', None, False] = history(commit('2022-02-02', 'renovate[bot]'), commit('2021-07-09', 'ann'))
    answers['only/bots', None, True] = history(commit('2026-02-02', 'renovate[bot]'))
    answers['only/bots', None, False] = history(commit('2026-02-02', 'renovate[bot]'))
    answers['empty/repo', None, True] = answers['empty/repo', None, False] = None
    rows = fetch(tmp_path, 'old/repo', 'only/bots', 'empty/repo')
    assert {r: rows[r]['last_human'] for r in rows} == {
        'old/repo': '2021-07-09', 'only/bots': None, 'empty/repo': None}


def test_a_repo_without_an_answer_is_reported_missing_not_silent(tmp_path, github):
    answers, _ = github
    answers['a/b', None, True] = history(commit('2026-05-02', 'ann'))
    answers['second/fails', None, True] = history()          # the look further back fails
    rows = fetch(tmp_path, 'a/b', 'no/answer', 'second/fails')
    assert set(rows) == {'a/b'}


def test_saved_answers_are_not_asked_again(tmp_path, github):
    answers, asked = github
    answers['a/b', None, True] = history(commit('2026-05-02', 'ann'))
    fetch(tmp_path, 'a/b')
    with open(tmp_path / 'commits.jsonl', 'a') as f:
        f.write('{"repo": "cut/off", "da')                   # an interrupted run
    answers['cut/off', None, True] = history(commit('2026-05-03', 'bob'))
    asked.clear()
    assert set(fetch(tmp_path, 'a/b', 'cut/off')) == {'a/b', 'cut/off'}
    assert asked == [('cut/off', None)]
    assert set(activity.load(tmp_path / 'commits.jsonl')) == {'a/b', 'cut/off'}


def test_later_page_failing_leaves_the_repo_out(tmp_path, github):
    answers, _ = github
    answers['a/b', None, True] = history(commit('2026-05-02', 'ann'), more=True)
    assert fetch(tmp_path, 'a/b') == {}


@pytest.mark.parametrize('today, window', [
    (date(2027, 1, 1), ('2026-01-01', '2026-12-31')),
    (date(2026, 8, 15), ('2025-08-01', '2026-07-31')),
    (date(2028, 3, 31), ('2027-03-01', '2028-02-29')),
])
def test_window_is_the_last_12_complete_months(today, window, monkeypatch):
    monkeypatch.delenv('COMMIT_WINDOW_LAST_MONTH', raising=False)
    assert commit_window(today) == window


def test_window_can_be_fixed(monkeypatch):
    monkeypatch.setenv('COMMIT_WINDOW_LAST_MONTH', '2026-12')
    assert commit_window(date(2030, 1, 1)) == ('2026-01-01', '2026-12-31')


class Answer:
    def __init__(self, body, status=200, **headers):
        self.status_code, self.ok, self.body, self.headers = status, status < 400, body, headers

    def json(self):
        return self.body


@pytest.mark.parametrize('refusal', [
    Answer({'errors': [{'type': 'RATE_LIMITED'}]}, **{'X-RateLimit-Remaining': '0', 'X-RateLimit-Reset': '1900'}),
    Answer({}, 403, **{'X-RateLimit-Remaining': '0', 'X-RateLimit-Reset': '1900'}),
])
def test_a_used_up_allowance_is_waited_for(monkeypatch, refusal):
    good = Answer({'data': {'r0': {'defaultBranchRef': {'target': {'history': history()}}}}})
    answers, waits = [refusal, good], []

    class Session:
        def post(self, *args, **kwargs):
            return answers.pop(0)

    monkeypatch.setattr(activity.time, 'time', lambda: 1000)
    monkeypatch.setattr(activity.time, 'sleep', waits.append)
    assert activity._ask([('a/b', None)], ('2026-01-01', '2026-12-31'), 'token', Session()) == {('a/b', None): history()}
    assert waits == [905]
