"""Does the new data look sane? If not, nothing is published and the live site stays as it is.

The first two checks look at the new data alone and can't be skipped. The others compare it with
what is live now; --accept skips those, for a real change. The limits are wider than a normal
month, and far narrower than a broken source.
"""
import json
from dataclasses import dataclass

import pandas as pd

from pipeline.export import MONTHS

YEAR = MONTHS[12]
THIN_DAYS = 6


@dataclass
class Check:
    name: str
    passed: bool
    detail: str
    can_accept: bool = False


def readable(files):
    """(one row per package, totals) from the exported files."""
    return (pd.DataFrame(json.loads(files['packages.json'])).set_index('name'), json.loads(files['meta.json']))


def check_scores(packages):
    ranked = packages[packages['unranked'].isna()]
    values = ranked[['importance', 'abandonment', 'takeover']].astype(float)
    good = bool(len(ranked)) and values.notna().all(axis=None) and values.ge(0).all(axis=None) and values.le(1).all(axis=None)
    return Check('Every ranked package has scores from 0 to 1', bool(good), f'{len(ranked):,} ranked packages')


def check_no_days_missing(commits, start, end):
    """A source that loses data shows up as days with far fewer active repos than usual.

    Usual means the median of the same weekday, because weekends are always quieter. Holidays
    give a few thin days: 2026 has two, January 1 and 2.
    """
    days = pd.date_range(start, end)
    active = commits.groupby(commits['commit_date'].dt.normalize())['github_slug'].nunique().reindex(days, fill_value=0)
    usual = active.groupby(days.day_of_week).transform('median')
    thin = active[(active < 0.5 * usual) | (usual == 0)]
    detail = f'{len(thin)} of {len(days)} days have less than half the usual activity (at most {THIN_DAYS})'
    if len(thin) > THIN_DAYS:
        detail += f', from {thin.index[0]:%Y-%m-%d} to {thin.index[-1]:%Y-%m-%d}'
    return Check('No days are missing activity', len(thin) <= THIN_DAYS, detail)


def _close(name, new, old, limit):
    change = (new - old) / old if old else 1.0
    return Check(name, abs(change) <= limit, f'{old:,} → {new:,} ({change:+.1%}, limit ±{limit:.0%})', True)


def compare(new, new_meta, old, old_meta):
    """Checks against the data that is live now."""
    quiet, quiet_before = (1 - m['awake']['12'] / m['ranked'] for m in (new_meta, old_meta))
    top, top_before = (set(p['takeover'].astype(float).nlargest(20).index) for p in (new, old))
    open_now, open_before = (int((p['openVulnerabilities'] > 0).sum()) for p in (new, old))
    return [
        Check('The data is not older than the live data', new_meta['asOf'] >= old_meta['asOf'],
              f'{old_meta["asOf"]} → {new_meta["asOf"]}', True),
        _close('Number of packages', new_meta['packages'], old_meta['packages'], 0.05),
        _close('Packages we can rank', new_meta['ranked'], old_meta['ranked'], 0.05),
        _close('Dependency links', new_meta['links'], old_meta['links'], 0.10),
        Check('Share of packages without human activity', abs(quiet - quiet_before) <= 0.05,
              f'{quiet_before:.1%} → {quiet:.1%} (limit ±5 points)', True),
        Check('The top 20 is mostly the same', len(top & top_before) >= 14,
              f'{len(top & top_before)} of 20 stay (at least 14)', True),
        Check('Open vulnerabilities', open_now > 0 and open_now <= 5 * max(open_before, 10),
              f'{open_before} → {open_now} packages', True),
    ]


def run(files, commits, live=None):
    new, meta = readable(files)
    checks = [check_scores(new), check_no_days_missing(commits, meta['activityFrom'], meta['asOf'])]
    return checks + (compare(new, meta, *readable(live)) if live else [])


# ------------------------------------------------------------------ what changed?
def _names(table, limit=12):
    names = [f'`{name}`' for name in table.index[:limit]]
    return ', '.join(names) + (f' and {len(table) - limit:,} more' if len(table) > limit else '')


def summary(files, checks, live=None):
    """A short text for the pull request."""
    new, meta = readable(files)
    lines = [f'# Data as of {meta["asOf"]}', '']
    if live:
        old, old_meta = readable(live)
        both = new.join(old.add_suffix('_before'), how='inner')
        both = both[both['unranked'].isna() & both['unranked_before'].isna()]
        awake, awake_before = (both[c].astype(int) & YEAR > 0 for c in ('awake', 'awake_before'))
        vulnerable, vulnerable_before = (both[c] > 0 for c in ('openVulnerabilities', 'openVulnerabilities_before'))
        both['change'] = (both['abandonment'] - both['abandonment_before']).astype(float)
        movers = both[both['change'].abs() >= 0.05].sort_values('change', key=abs, ascending=False)
        lines += [f'Compared with {old_meta["asOf"]}. Most important packages first.', '']
        for title, table in [
            ('went quiet: no person committed in 12 months', both[awake_before & ~awake]),
            ('woke up', both[awake & ~awake_before]),
            ('have a new open vulnerability', both[vulnerable & ~vulnerable_before]),
            ('fixed their open vulnerabilities', both[vulnerable_before & ~vulnerable]),
            ('joined the list', new[~new.index.isin(old.index)]),
            ('left the list', old[~old.index.isin(new.index)]),
        ]:
            lines.append(f'- **{len(table):,} {title}**' + (f': {_names(table)}' if len(table) else ''))
        if len(movers):
            lines += ['', '**Abandonment scores that moved most**', '', '| Package | Before | After |', '|---|---|---|']
            lines += [f'| `{name}` | {row.abandonment_before:.2f} | {row.abandonment:.2f} |'
                      for name, row in movers.head(10).iterrows()]
    else:
        lines.append('This is the first version, so there is nothing to compare it with.')
    lines += ['', '**Checks**', '', '| | Check | Result |', '|---|---|---|']
    lines += [f'| {"✅" if c.passed else "❌"} | {c.name} | {c.detail} |' for c in checks]
    return '\n'.join(lines) + '\n'
