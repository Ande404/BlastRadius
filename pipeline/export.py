"""Turn the results into the few small files the website loads.

packages.json   one list per column, packages in order of importance
links.bin       gzip, pairs of 16-bit numbers: package, package it needs (positions in packages.json)
meta.json       dates and totals; the checks compare the next run with these
"""
import gzip
import json

import numpy as np
import pandas as pd

from pipeline import world
from utils.config import load_snapshot, stage_path

TIERS = ['LOW', 'MEDIUM', 'HIGH', 'CRITICAL']
MONTHS = {12: 1, 6: 2, 3: 4}        # one bit per period in the 'awake' column


def awake_bits(slugs, commits, window_end):
    """1 = a person committed in the last 12 months, +2 = last 6, +4 = last 3."""
    bits = np.zeros(len(slugs), int)
    for months, bit in MONTHS.items():
        since = pd.Timestamp(window_end) + pd.Timedelta(days=1) - pd.DateOffset(months=months)
        bits += bit * slugs.isin(set(commits.loc[commits['commit_date'] >= since, 'github_slug'])).to_numpy()
    return bits


def package_columns(before=None):
    """(table of everything the site shows per package, links as an array of positions)."""
    ranks = pd.read_parquet(stage_path('pagerank'))
    scores = pd.read_parquet(stage_path('sentinel_enriched')).set_index('name')
    unranked = pd.read_parquet(stage_path('unranked')).set_index('name')
    groups = pd.read_parquet(stage_path('communities')).set_index('name')['community_id']
    commits = pd.read_parquet(stage_path('gh_commits'))

    ranks = ranks.sort_values(['pagerank', 'name'], ascending=[False, True]).reset_index(drop=True)
    names = ranks['name']
    importance = (np.log1p(ranks['pagerank']) / np.log1p(ranks['pagerank'].max())).to_numpy()
    at = {name: i for i, name in enumerate(names)}
    edges = pd.read_parquet(stage_path('npm_dependencies'))
    links = np.array(sorted(zip(edges['src_package'].map(at), edges['dst_package'].map(at))), dtype=int)
    spots = world.place(names.tolist(), importance, groups.reindex(names).to_numpy(), links, before)

    s = scores.reindex(names).reset_index(drop=True)
    whole = lambda column: s[column].astype('Int64')
    table = pd.DataFrame({
        'name': names, 'x': spots[:, 0], 'y': spots[:, 1], 'importance': importance.round(4),
        # Why a package is not ranked; null for the ranked ones, whose values follow
        'unranked': unranked['unranked_reason'].reindex(names).to_numpy(),
        'awake': awake_bits(ranks['github_slug'], commits, load_snapshot()['commit_window_end']),
        'abandonment': s['abandonment_score'].round(3), 'takeover': s['takeover_impact'].round(3),
        'tier': s['risk_tier'].map({tier: i for i, tier in enumerate(TIERS)}).astype('Int64'),
        'quietDays': whole('days_since_last_commit'), 'people': whole('active_people'),
        'busFactor': whole('bus_factor'), 'publishers': whole('maintainer_count'),
        'widestAccount': whole('widest_account_packages'), 'openVulnerabilities': whole('cve_count'),
    })
    return table, links


def build(before=None):
    """{file name: bytes}. before: {name: (x, y)} of the map that is live now."""
    table, links = package_columns(before)
    snapshot, ranked = load_snapshot(), table['unranked'].isna()
    meta = {
        'asOf': snapshot['commit_window_end'], 'activityFrom': snapshot['commit_window_start'],
        'collectedOn': snapshot['ingested_on'],
        'packages': len(table), 'ranked': int(ranked.sum()), 'links': len(links),
        'awake': {str(months): int(((table['awake'] & bit) > 0)[ranked].sum()) for months, bit in MONTHS.items()},
        'tiers': TIERS,
    }
    columns = {name: [None if pd.isna(v) else v for v in column.tolist()] for name, column in table.items()}
    as_json = lambda data: json.dumps(data, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()
    return {
        'packages.json': as_json(columns),
        'links.bin': gzip.compress(links.astype('<u2').tobytes(), 9, mtime=0),
        'meta.json': json.dumps(meta, indent=2).encode(),
    }
