"""The edge-case rules from EDGE_CASES.md, in plain Python so they are easy to test.

Change a threshold here and rerun from the notebook that uses it.
"""
import io
import json
import re
import tarfile

# ------------------------------------------------- 1. bots are not maintainers
# GitHub Apps always end in "[bot]". Many bots run on ordinary accounts, usually with "bot",
# "ci", "automation" or "agent" as a separate word in the name (pulumi-bot, k8s-ci-robot).
BOT_WORDS = re.compile(r'(^|[-_])(bot|robot|ci|automation|agent)([-_]|$)')
# The rest, by hand. Includes AI coding agents, which commit under their own account.
BOT_ACCOUNTS = {
    'copilot', 'claude', 'codex', 'robobun',
    'workers-devprod', 'elasticmachine', 'rushbot', 'excalibot', 'astrobot-houston',
    'newrelic-node-agent-team', 'aggitdeployment', 'actions-user', 'amazon-auto', 'cursoragent',
    'deepview-autofix', 'fxdrbot', 'logdnabot', 'osssecuritybot', 'sxzzbot', 'autocodeowners',
    'chromiebot', 'codspeedbot', 'opentelemetrybot', 'openui5bot', 'huggingbot', 'speakeasybot',
    'hassiebbot', 'azandabot', 'kirobotdev', 'verifybot', 'chromatic-release', 'ampagent', 'agentsvc',
    # Names on commits that are not linked to a GitHub account
    'github-action', 'github-copilot', 'jenkins', 'release-workflow', 'atlassian',
    't3-code-service-user', 'luci-bisection@appspot.gserviceaccount.com',
    'greenkeeper', 'github-actions', 'web-flow', 'imgbot', 'allcontributors', 'dependabot-preview',
    'eslintbot', 'antfubot', 'asyncstoragebot', 'invertasebot', 'openfeaturebot', 'sassbot', 'yarnbot',
}


def is_bot(login):
    if not isinstance(login, str):      # pandas passes missing values as NaN
        return False
    login = login.lower()
    return login.endswith('[bot]') or login in BOT_ACCOUNTS or bool(BOT_WORDS.search(login))


# ------------------------------------------- 3. repo links, including monorepos
def github_slug(url):
    """'https://github.com/babel/babel/tree/main/packages/x' -> 'babel/babel'"""
    if not isinstance(url, str):
        return None
    match = re.search(r'github\.com[/:]([\w.-]+)/([\w.-]+)', url, re.IGNORECASE)
    if not match:      # npm shorthand: 'github:owner/repo' or just 'owner/repo'
        match = re.fullmatch(r'(?:github:)?([\w.-]+)/([\w.-]+)', url.strip(), re.IGNORECASE)
    if not match:
        return None
    owner, repo = match.groups()
    return f"{owner}/{re.sub(r'[.]git$', '', repo)}".lower()


# ------------------------------------------------------- 4. finished, not abandoned
FINISHED_MAX_DEPENDENCIES = 1
FINISHED_MAX_BYTES = 20_000      # unpacked
FINISHED_DISCOUNT = 0.5          # staleness counts half as much for finished packages


def unpacked_size(tarball_bytes, stop_after=FINISHED_MAX_BYTES):
    """Size of a package archive, for releases from before npm recorded it (about 2018).

    Only reads the file headers, in memory; nothing is written to disk or run.
    Stops once it is clearly too big, so the result is exact only below the limit.
    """
    total = 0
    with tarfile.open(fileobj=io.BytesIO(tarball_bytes), mode='r|gz') as archive:
        for member in archive:
            total += member.size
            if total > stop_after:
                break
    return total


def looks_finished(version, dependency_count, unpacked_bytes, is_deprecated, has_open_cve):
    """Tiny, stable (1.0 or later) and nothing known to be wrong with it."""
    return bool(
        version and semver_key(version)[0] >= 1
        and dependency_count is not None and dependency_count <= FINISHED_MAX_DEPENDENCIES
        and unpacked_bytes is not None and unpacked_bytes <= FINISHED_MAX_BYTES
        and not is_deprecated
        and not has_open_cve
    )


# ---------------------------------------- 6 + 7. does an advisory affect this version?
def semver_key(version):
    """Sortable key following semver.org: 1.0.0-beta.2 < 1.0.0-beta.11 < 1.0.0"""
    core, _, pre = str(version).strip().lstrip('v').split('+')[0].partition('-')
    numbers = [int(n) if n.isdigit() else 0 for n in core.split('.')[:3]]
    numbers += [0] * (3 - len(numbers))
    # Numeric parts sort below text parts; no pre-release at all sorts highest
    parts = tuple((0, int(p), '') if p.isdigit() else (1, 0, p) for p in pre.split('.')) if pre else ()
    return (*numbers, 0 if pre else 1, parts)


def in_range(version, events):
    """Walk an OSV range in version order, switching between affected and not."""
    v = semver_key(version)
    order = {'fixed': 0, 'last_affected': 0, 'introduced': 1}
    steps = sorted(
        ((semver_key(value), order[kind], kind) for event in events
         for kind, value in event.items() if kind in order),
        key=lambda s: (s[0], s[1]))
    affected = False
    for step_version, _, kind in steps:
        if kind == 'introduced' and v >= step_version:
            affected = True
        elif kind == 'fixed' and v >= step_version:
            affected = False
        elif kind == 'last_affected' and v > step_version:
            affected = False
    return affected


def is_affected(version, ranges, versions):
    """ranges and versions come straight from an OSV 'affected' entry."""
    if version in (versions or []):
        return True
    return any(in_range(version, r.get('events', [])) for r in ranges or [] if r.get('type') != 'GIT')


SEVERITY_ORDER = {'CRITICAL': 4, 'HIGH': 3, 'MEDIUM': 2, 'LOW': 1, 'UNKNOWN': 0, 'NONE': -1}


def vulnerability_status(name, version, advisories):
    """One summary row per package. `advisories` are its rows from the OSV table."""
    normal = [a for a in advisories if not a['is_malware']]
    malware = [a for a in advisories if a['is_malware']]
    still_open = [a for a in normal
                  if is_affected(version, json.loads(a['affected_ranges']), json.loads(a['affected_versions']))]
    return {
        'name': name,
        'cve_ids': json.dumps(sorted({a['vuln_id'] for a in still_open})),
        'cve_count': len({a['vuln_id'] for a in still_open}),
        'max_severity': max((a['severity'] for a in still_open),
                            key=lambda s: SEVERITY_ORDER.get(s, 0), default='NONE'),
        'past_cve_count': len({a['vuln_id'] for a in normal}),
        'was_compromised': bool(malware),
        'compromise_reported': max((a['published'] for a in malware), default=None),
    }


# ------------------------------------------ 10. one npm account, many people behind it
# Company or project accounts, by hand. A label only: a shared account can still be stolen.
SHARED_ACCOUNTS = {
    'types', 'microsoft1es', 'microsoft-oss-releases', 'typescript-bot', 'typescript-deploys',
    'openjs-operations', 'google-wombot', 'angular', 'fb', 'react-bot', 'babel-bot', 'eslintbot',
    'eslint-community-bot', 'prettier-bot', 'npm-cli-ops', 'vercel-release-bot', 'zeit-bot',
    'svelte-admin', 'vitebot', 'rolldownbot', 'metamaskbot', 'mozilla-npm', 'node-fetch-bot',
}


def only_shared_accounts(publishers):
    return bool(publishers) and all(p in SHARED_ACCOUNTS for p in publishers)
