"""Stage 1: download everything and turn it into tables. No Spark needed.

Every answer is saved under data/raw/<month> as soon as it arrives. An interrupted run
continues where it stopped, and a new month starts from fresh downloads.
"""
import asyncio
import io
import json
import re
import ssl
import tarfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor

import aiohttp
import certifi
import pandas as pd
import requests

from pipeline import activity
from utils.config import (
    NPM_HIGH_IMPACT_VERSION, RAW, SAMPLE_SIZE, SNAPSHOT_FILE, USE_SAMPLE,
    commit_window, get_github_token, month_path, shared_path, stage_path,
)
from utils.rules import FINISHED_MAX_DEPENDENCIES, github_slug, unpacked_size, vulnerability_status

NPM_REGISTRY = 'https://registry.npmjs.org'
OSV_URL = 'https://osv-vulnerabilities.storage.googleapis.com/npm/all.zip'
CONCURRENCY = 20
RETRIES = 4


def read_lines(path, key):
    """A saved .jsonl file as {record[key]: record}. Skips a line cut off by an interrupted run."""
    records = {}
    for line in path.read_text().splitlines() if path.exists() else []:
        try:
            record = json.loads(line)
            records[record[key]] = record
        except ValueError:
            pass
    return records


# ------------------------------------------------------------ 1. which packages?
def package_list():
    """Names from the pinned npm-high-impact list, most downloaded first."""
    path = RAW / f'npm-high-impact-{NPM_HIGH_IMPACT_VERSION}.tgz'
    if not path.exists():
        response = requests.get(f'{NPM_REGISTRY}/npm-high-impact/-/{path.name}', timeout=60)
        response.raise_for_status()
        path.write_bytes(response.content)
    # The list ships as a JavaScript file. Read the names as text; never run it.
    with tarfile.open(path) as archive:
        source = archive.extractfile('package/lib/top.js').read().decode('utf-8')
    names = re.findall(r"^\s*'([^']+)',?\s*$", source, re.MULTILINE)
    assert len(names) > 10_000 and len(set(names)) == len(names), 'the list format has changed'
    return names


# --------------------------------------------------------------- 2. npm registry
def parse_npm(name, data):
    """The parts of an npm record we use, for the latest version only."""
    latest = data.get('dist-tags', {}).get('latest', '')
    manifest = data.get('versions', {}).get(latest, {})
    maintainers = [m.get('name', '') for m in data.get('maintainers', [])]
    optional = set(manifest.get('optionalDependencies') or {})
    dependencies = set(manifest.get('dependencies') or {}) | optional
    repository = manifest.get('repository') or data.get('repository')
    if isinstance(repository, dict):
        repository = repository.get('url')
    return {
        'name':             name,
        'fetched_on':       str(pd.Timestamp.now('UTC').date()),
        'repo_url':         repository if isinstance(repository, str) else None,
        'npm_maintainers':  maintainers,
        'maintainer_count': len(maintainers),
        'last_publish':     data.get('time', {}).get(latest),
        'latest_version':   latest,
        'dependencies':     sorted(dependencies),
        'optional':         sorted(optional),
        'is_deprecated':    bool(manifest.get('deprecated')),
        'unpacked_bytes':   manifest.get('dist', {}).get('unpackedSize'),
        'tarball':          manifest.get('dist', {}).get('tarball'),
    }


async def _fetch_package(session, name, semaphore):
    """(record, None) or (None, reason). Failures are reported, never hidden."""
    reason = None
    async with semaphore:
        for attempt in range(RETRIES):
            try:
                async with session.get(f'{NPM_REGISTRY}/{name}') as resp:
                    if resp.status == 200:
                        record = parse_npm(name, await resp.json(content_type=None))
                        # Releases from before ~2018 have no size. Measure the small ones.
                        if (record['unpacked_bytes'] is None and record['tarball']
                                and len(record['dependencies']) <= FINISHED_MAX_DEPENDENCIES):
                            async with session.get(record['tarball']) as archive:
                                if archive.status == 200:
                                    record['unpacked_bytes'] = unpacked_size(await archive.read())
                        return record, None
                    reason = f'HTTP {resp.status}'
                    if resp.status != 429 and resp.status < 500:
                        break                       # e.g. 404: retrying will not help
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, tarfile.TarError, EOFError, OSError) as e:
                reason = type(e).__name__
            await asyncio.sleep(2 ** attempt)       # back off: 1s, 2s, 4s, 8s
    return None, (name, reason)


async def _fetch_packages(names, path, say):
    semaphore = asyncio.Semaphore(CONCURRENCY)
    connector = aiohttp.TCPConnector(limit=CONCURRENCY,
                                     ssl=ssl.create_default_context(cafile=certifi.where()))
    # total=None: the clock would otherwise include time spent queueing
    timeout = aiohttp.ClientTimeout(total=None, sock_connect=15, sock_read=60)
    failures = []
    with open(path, 'a') as out:
        out.write('\n')               # start on a fresh line, in case the last run was cut off
        async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
            tasks = [_fetch_package(session, name, semaphore) for name in names]
            for done, task in enumerate(asyncio.as_completed(tasks), 1):
                record, failure = await task
                if record:
                    out.write(json.dumps(record) + '\n')
                else:
                    failures.append(failure)
                if done % 2500 == 0:
                    say(f'  {done:,} of {len(names):,} npm records')
    return failures


def npm_records(names, say=print):
    """One npm record per package, in list order. Packages removed from npm are left out."""
    path = month_path('npm_records.jsonl')
    saved = read_lines(path, 'name')
    todo = [name for name in names if name not in saved]
    say(f'npm: {len(names) - len(todo):,} records already saved, {len(todo):,} to fetch')
    if todo:
        # Jupyter already runs an event loop, and a thread can have only one. So use another thread.
        with ThreadPoolExecutor(1) as thread:
            failures = thread.submit(asyncio.run, _fetch_packages(todo, path, say)).result()
        if failures:
            say(f'  no record for {len(failures):,}, e.g. {failures[:3]}')
        saved = read_lines(path, 'name')
    records = [saved[name] for name in names if name in saved]
    assert len(records) > 0.99 * len(names), 'Too many npm records are missing. Run again; saved ones are kept.'
    return records


def publisher_table(records):
    """One row per package: who can publish it, last release, size."""
    table = pd.DataFrame(records)
    table['last_publish'] = pd.to_datetime(table['last_publish'], errors='coerce', utc=True, format='ISO8601')
    assert (table['maintainer_count'] > 0).mean() > 0.9, 'maintainer data looks empty'
    return table


def package_table(records, publishers):
    """One row per package, in list order, with its GitHub link and number of dependents."""
    packages = publishers[['name', 'latest_version', 'repo_url', 'last_publish']].rename(
        columns={'latest_version': 'version'})
    packages['list_rank'] = range(1, len(packages) + 1)
    # GitHub "owner/repo" from the link, as written by the package author
    packages['listed_slug'] = packages['repo_url'].map(github_slug)
    # Dependents: how many packages ON THE LIST depend directly on this one?
    listed = set(packages['name'])
    dependents = pd.Series([dep for r in records for dep in r['dependencies']
                            if dep in listed and dep != r['name']], dtype=object).value_counts()
    packages['dependent_count'] = packages['name'].map(dependents).fillna(0).astype(int)
    return packages


# --------------------------------------------------- 3. does the repo still exist?
def _ask_github(slugs, token):
    """One GraphQL request for up to 100 repos. GitHub follows renames for us."""
    fields = 'nameWithOwner pushedAt isArchived stargazerCount'
    query = '{' + ' '.join(
        f'r{i}: repository(owner: {json.dumps(s.split("/")[0])}, name: {json.dumps(s.split("/")[1])}) {{ {fields} }}'
        for i, s in enumerate(slugs)) + '}'
    for attempt in range(5):
        try:
            r = requests.post(activity.API, json={'query': query},
                              headers={'Authorization': f'Bearer {token}'}, timeout=60)
        except requests.RequestException:
            time.sleep(5 * 2 ** attempt)
            continue
        if r.status_code == 401:
            raise activity.GitHubError('GitHub rejected the login. Run "gh auth login" again.')
        if r.ok and r.json().get('data'):
            break
        time.sleep(int(r.headers.get('Retry-After', 5 * 2 ** attempt)))
    else:
        return []                     # these stay unanswered; run again to retry

    body = r.json()
    not_found = {e['path'][0] for e in body.get('errors', []) if e.get('type') == 'NOT_FOUND' and e.get('path')}
    answers = []
    for i, slug in enumerate(slugs):
        repo = body['data'].get(f'r{i}')
        if repo:
            answers.append({'asked': slug, 'status': 'found', 'current': repo['nameWithOwner'].lower(),
                            'pushed_at': repo['pushedAt'], 'is_archived': repo['isArchived'],
                            'stars': repo['stargazerCount']})
        elif f'r{i}' in not_found:
            answers.append({'asked': slug, 'status': 'gone'})     # deleted or made private
    return answers


def repo_table(slugs, token, say=print):
    """Status, current name, last push and stars of every listed repo."""
    path = month_path('github_repos.jsonl')
    slugs = sorted(set(slugs))
    saved = read_lines(path, 'asked')
    todo = [s for s in slugs if s not in saved]
    say(f'GitHub repos: {len(slugs) - len(todo):,} already saved, {len(todo):,} to ask')
    if todo:
        batches = [todo[i:i + 100] for i in range(0, len(todo), 100)]
        with open(path, 'a') as out, ThreadPoolExecutor(activity.REQUESTS_AT_ONCE) as pool:
            for answers in pool.map(lambda b: _ask_github(b, token), batches):
                out.writelines(json.dumps(answer) + '\n' for answer in answers)
                out.flush()
        saved = read_lines(path, 'asked')

    repos = pd.DataFrame(
        [saved.get(s, {'asked': s, 'status': 'no answer'}) for s in slugs],
        columns=['asked', 'status', 'current', 'pushed_at', 'is_archived', 'stars'],
    ).rename(columns={'asked': 'listed_slug', 'status': 'repo_status', 'pushed_at': 'repo_pushed_at'})
    unanswered = (repos['repo_status'] == 'no answer').mean()
    assert unanswered < 0.01, 'GitHub left too many repos unanswered. Run again; saved answers are kept.'
    repos['repo_pushed_at'] = pd.to_datetime(repos['repo_pushed_at'], utc=True)
    repos['is_archived'] = repos['is_archived'].eq(True)
    repos['stars'] = repos['stars'].astype('Int64')
    return repos


def add_repos(packages, repos):
    """From here on, github_slug is the CURRENT name of a repo that exists."""
    packages = packages.merge(repos, on='listed_slug', how='left')
    packages['is_archived'] = packages['is_archived'].eq(True)
    packages['github_slug'] = packages.pop('current')
    # Monorepos: how many OTHER packages on the list live in the same repo?
    sizes = packages['github_slug'].value_counts()
    packages['shares_repo_with'] = packages['github_slug'].map(sizes).fillna(1).astype(int) - 1
    return packages


# -------------------------------------------------------------- 4. who is active?
def activity_tables(slugs, token, say=print):
    """(commits per repo, person and day; {repo: day of the last human commit})."""
    start, end = commit_window()
    rows = activity.fetch(slugs, start, end, month_path('github_commits.jsonl'), token, say)
    wanted = set(slugs)
    rows = {repo: row for repo, row in rows.items() if repo in wanted}
    assert len(rows) > 0.99 * len(wanted), 'GitHub left too many repos unanswered. Run again; saved answers are kept.'
    return activity.human_commits(rows, start, end), {repo: row['last_human'] for repo, row in rows.items()}


# ------------------------------------------------------------ 5. vulnerabilities
def parse_osv(data):
    """One row per package an OSV record affects."""
    severity = (data.get('database_specific', {}).get('severity') or 'UNKNOWN').upper()
    return [{
        'vuln_id':           data.get('id', ''),
        'package_name':      affected.get('package', {}).get('name', ''),
        'ecosystem':         affected.get('package', {}).get('ecosystem', ''),
        # GitHub advisories say MODERATE; the rest of the project uses the CVSS word MEDIUM
        'severity':          {'MODERATE': 'MEDIUM'}.get(severity, severity),
        'summary':           data.get('summary', ''),
        'published':         data.get('published', ''),
        'is_malware':        data.get('id', '').startswith('MAL-'),
        'affected_ranges':   json.dumps(affected.get('ranges', [])),
        'affected_versions': json.dumps(affected.get('versions', [])),
    } for affected in data.get('affected', [])]


def osv_table(say=print):
    """Every npm record in OSV that has not been withdrawn. Always downloaded again."""
    path = RAW / 'osv_npm.zip'
    with requests.get(OSV_URL, stream=True, timeout=60) as r:
        r.raise_for_status()
        with open(path, 'wb') as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
    rows, withdrawn = [], 0
    # Read straight from the zip: unpacking would create hundreds of thousands of tiny files
    with zipfile.ZipFile(path) as z:
        for entry in z.namelist():
            record = json.loads(z.read(entry))
            if record.get('withdrawn'):
                withdrawn += 1
            else:
                rows.extend(parse_osv(record))
    table = pd.DataFrame(rows)
    table['published'] = pd.to_datetime(table['published'], errors='coerce', utc=True, format='ISO8601')
    say(f'OSV: {len(table):,} rows, {table["is_malware"].sum():,} of them malware reports; '
        f'{withdrawn:,} withdrawn records skipped')
    return table


def dependency_table(records):
    """Links between packages in this run, from each latest version."""
    names = {r['name'] for r in records}
    return pd.DataFrame(
        [(r['name'], dep, 'runtime', dep in r['optional'])
         for r in records for dep in r['dependencies'] if dep in names and dep != r['name']],
        columns=['src_package', 'dst_package', 'dep_kind', 'is_optional'])


def vulnerability_table(records, osv):
    """One row per package: what is open in the latest version, and what there was before."""
    ours = osv[osv['package_name'].isin({r['name'] for r in records})]
    advisories = {name: rows.to_dict('records') for name, rows in ours.groupby('package_name')}
    table = pd.DataFrame([
        vulnerability_status(r['name'], r['latest_version'], advisories.get(r['name'], [])) for r in records])
    table['compromise_reported'] = pd.to_datetime(table['compromise_reported'], utc=True)
    return table


# --------------------------------------------------------------------- the stage
def run(say=print):
    """Download, build and save every input table."""
    records = npm_records(package_list(), say)
    publishers = publisher_table(records)
    packages = package_table(records, publishers)
    token = get_github_token()
    packages = add_repos(packages, repo_table(packages['listed_slug'].dropna(), token, say))

    if USE_SAMPLE:        # counts above cover the whole list, so they mean the same in both sizes
        packages, records = packages.head(SAMPLE_SIZE).copy(), records[:SAMPLE_SIZE]
    publishers = publishers.head(len(records)).copy()

    commits, last_human = activity_tables(packages['github_slug'].dropna().unique(), token, say)
    packages['last_human_commit'] = pd.to_datetime(packages['github_slug'].map(last_human))
    osv = osv_table(say)
    dependencies = dependency_table(records)

    packages.to_parquet(stage_path('npm_packages'), index=False)
    dependencies.to_parquet(stage_path('npm_dependencies'), index=False)
    commits.to_parquet(stage_path('gh_commits'), index=False)
    vulnerability_table(records, osv).to_parquet(stage_path('vuln_status'), index=False)
    osv.to_parquet(shared_path('osv_npm'), index=False)
    # Parquet gets one text column per list; the scoring stage turns the publishers back into a list
    publishers.assign(
        npm_maintainers=publishers['npm_maintainers'].apply(json.dumps),
        dependency_count=publishers['dependencies'].str.len(),
        unpacked_bytes=publishers['unpacked_bytes'].astype('Int64'),
    ).drop(columns=['dependencies', 'optional', 'tarball', 'repo_url', 'fetched_on']
           ).to_parquet(stage_path('npm_maintainers'), index=False)

    start, end = commit_window()
    SNAPSHOT_FILE.write_text(json.dumps({
        'commit_window_start':     start,
        'commit_window_end':       end,
        'ingested_on':             publishers['fetched_on'].max(),
        'npm_high_impact_version': NPM_HIGH_IMPACT_VERSION,
    }, indent=2))
    say(f'Saved {len(packages):,} packages, {len(dependencies):,} dependency links, {len(commits):,} commit rows')
