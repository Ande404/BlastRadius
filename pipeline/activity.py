"""Who works on each repo, and when: commits on the default branch, from GitHub's own API.

This replaces GitHub Archive, which has been missing most push events on many days since
mid-August 2026. The API counts who WROTE a commit; the archive counted who pushed it.

Answers are saved as they arrive, one line per repo, so an interrupted run continues where
it stopped. Commits are added up per person and day. Email addresses are never requested.
"""
import json
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import requests

from utils.rules import is_bot

API = 'https://api.github.com/graphql'
REPOS_PER_REQUEST = 20
REQUESTS_AT_ONCE = 4        # few enough for GitHub's limits
MAX_PAGES = 10              # 100 commits each. Busier repos are judged on their newest 1,000
LOOK_BACK = 100             # commits to search for the last human one in a quiet repo

HISTORY = '''{ totalCount pageInfo { hasNextPage endCursor }
               nodes { committedDate author { name user { login } } } }'''


class GitHubError(RuntimeError):
    pass


def person(author):
    """A GitHub login, or 'name:jane-doe' when the commit is not linked to an account."""
    author = author or {}
    login = (author.get('user') or {}).get('login')
    if login:
        return login.lower()
    name = '-'.join((author.get('name') or '').lower().split())
    return f'name:{name}' if name else None


def is_human(who):
    return bool(who) and not is_bot(who.removeprefix('name:'))


def seconds_to_wait(response, fallback):
    """How long GitHub wants us to wait: what it says, or else until the hourly allowance is refilled."""
    headers = response.headers
    if headers.get('Retry-After'):
        return int(headers['Retry-After'])
    if headers.get('X-RateLimit-Remaining') == '0' and headers.get('X-RateLimit-Reset'):
        wait = max(int(headers['X-RateLimit-Reset']) - time.time(), 0) + 5
        print(f'  the hourly GitHub allowance is used up, waiting {wait / 60:.0f} minutes', flush=True)
        return wait
    return fallback


def is_used_up(body):
    return any(e.get('type') == 'RATE_LIMITED' for e in body.get('errors') or [])


def _query(jobs, window):
    """jobs: [(repo, cursor)]. window: (first day, last day); first day None means no start."""
    start, end = window
    since = f'since: "{start}T00:00:00Z", ' if start else ''
    size = 100 if start else LOOK_BACK
    parts = []
    for i, (repo, cursor) in enumerate(jobs):
        owner, name = repo.split('/')
        after = f', after: {json.dumps(cursor)}' if cursor else ''
        parts.append(
            f'r{i}: repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{ defaultBranchRef '
            f'{{ target {{ ... on Commit {{ history(first: {size}, {since}until: "{end}T23:59:59Z"{after}) '
            f'{HISTORY} }} }} }} }}')
    return '{ ' + ' '.join(parts) + ' }'


def _ask(jobs, window, token, session):
    """{job: history}. None means the repo is gone or empty. Jobs GitHub failed on are left out."""
    for attempt in range(4):
        try:
            r = session.post(API, json={'query': _query(jobs, window)},
                             headers={'Authorization': f'Bearer {token}'}, timeout=60)
        except requests.RequestException:
            time.sleep(2 ** attempt)
            continue
        if r.status_code == 401:
            raise GitHubError('GitHub rejected the login. Run "gh auth login" again.')
        if r.status_code in (403, 429):                       # asked to slow down
            time.sleep(seconds_to_wait(r, 30 * (attempt + 1)))
            continue
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.ok and body.get('data'):
            break
        if is_used_up(body):
            time.sleep(seconds_to_wait(r, 60))
            continue
        if len(jobs) > 1:                                     # too heavy for one request: split it
            half = len(jobs) // 2
            return {**_ask(jobs[:half], window, token, session),
                    **_ask(jobs[half:], window, token, session)}
        time.sleep(2 ** attempt)
    else:
        return {}

    failed = {e['path'][0] for e in body.get('errors', []) if e.get('path') and e.get('type') != 'NOT_FOUND'}
    answers = {}
    for i, job in enumerate(jobs):
        if f'r{i}' in failed:
            continue
        branch = (body['data'].get(f'r{i}') or {}).get('defaultBranchRef') or {}
        answers[job] = (branch.get('target') or {}).get('history')
    return answers


def _ask_all(jobs, window, token, session, pool):
    batches = [jobs[i:i + REPOS_PER_REQUEST] for i in range(0, len(jobs), REPOS_PER_REQUEST)]
    for answers in pool.map(lambda b: _ask(b, window, token, session), batches):
        yield from answers.items()


def load(path):
    if not path.exists():
        return {}
    rows = {}
    for line in path.read_text().splitlines():
        try:
            row = json.loads(line)
            rows[row['repo']] = row
        except ValueError:
            pass                      # a line cut off by an interrupted run: fetch it again
    return rows


def fetch(repos, start, end, path, token, say=print):
    """Save one line per repo to `path`. Returns {repo: row}; repos without an answer are missing.

    row: days = [[day, person, commits], ...], total = commits in the window,
         complete = False if only the newest were read,
         last_human = day of the last human commit, also when that is before the window
    """
    saved = load(path)
    todo = [(repo, None) for repo in sorted(set(repos)) if repo not in saved]
    say(f'GitHub commits: {len(saved):,} repos already saved, {len(todo):,} to ask')
    if not todo:
        return saved

    found, quiet = {}, []
    with requests.Session() as session, ThreadPoolExecutor(REQUESTS_AT_ONCE) as pool, open(path, 'a') as out:
        out.write('\n')               # start on a fresh line, in case the last run was cut off

        def finish(repo, last_human):
            row = found.pop(repo)
            row['days'] = [[day, who, n] for (day, who), n in sorted(row['days'].items())]
            row['last_human'] = last_human
            out.write(json.dumps(row) + '\n')
            out.flush()
            saved[repo] = row

        # 1. Commits inside the window, page by page
        for page in range(1, MAX_PAGES + 1):
            more = []
            for (repo, _), history in _ask_all(todo, (start, end), token, session, pool):
                row = found.setdefault(repo, {'repo': repo, 'total': 0, 'complete': True, 'days': Counter()})
                if history:
                    row['total'] = history['totalCount']
                    for commit in history['nodes']:
                        row['days'][commit['committedDate'][:10], person(commit['author'])] += 1
                    if history['pageInfo']['hasNextPage']:
                        if page < MAX_PAGES:
                            more.append((repo, history['pageInfo']['endCursor']))
                            continue
                        row['complete'] = False
                human_days = [day for day, who in row['days'] if is_human(who)]
                if human_days:
                    finish(repo, max(human_days))
                else:
                    quiet.append((repo, None))
            say(f'  page {page}: {len(saved):,} repos done, {len(more):,} have more commits')
            todo = more
            if not todo:
                break

        # 2. Nobody in the window: when did a person last commit?
        say(f'  looking for the last human commit in {len(quiet):,} quiet repos')
        for (repo, _), history in _ask_all(quiet, (None, end), token, session, pool):
            days = [c['committedDate'][:10] for c in (history or {}).get('nodes', []) if is_human(person(c['author']))]
            finish(repo, max(days) if days else None)
    return saved


def human_commits(rows, start, end):
    """Table of github_slug, author_login, commit_date, commit_count, without bots."""
    table = pd.DataFrame(
        [(repo, who, day, n) for repo, row in rows.items() for day, who, n in row['days']
         if start <= day <= end and is_human(who)],
        columns=['github_slug', 'author_login', 'commit_date', 'commit_count'])
    table['commit_date'] = pd.to_datetime(table['commit_date'])
    return table
