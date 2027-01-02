"""Check the results and hand them to the website: python -m pipeline.publish

Writes published/ only if every check passes. --accept allows big differences from the live
data, for a change you have looked at and know to be real, such as a newer package list.
"""
import argparse
import sys

import pandas as pd

from pipeline import check, export
from utils.config import DATA, ROOT, stage_path

PUBLISHED = ROOT / 'published'        # the website reads its data from here


def read_live(folder):
    """The files the site uses now, or None before the first publish."""
    paths = {name: folder / name for name in ('packages.json', 'links.bin', 'meta.json')}
    if not any(path.exists() for path in paths.values()):
        return None
    return {name: path.read_bytes() for name, path in paths.items()}


def publish(folder=PUBLISHED, accept=False, say=print):
    """True if the new data was written."""
    live = read_live(folder)
    before = None
    if live:
        old, _ = check.readable(live)
        before = dict(zip(old.index, zip(old['x'], old['y'])))      # packages keep their place on the map
    files = export.build(before)
    checks = check.run(files, pd.read_parquet(stage_path('gh_commits')), live)
    text = check.summary(files, checks, live)
    (DATA / 'summary.md').write_text(text)
    say(text)

    if not all(c.passed or (accept and c.can_accept) for c in checks):
        say('Not published: a check failed. The live data is unchanged.')
        return False
    folder.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (folder / name).write_bytes(content)
    say(f'Written to {folder}: {sum(map(len, files.values())) / 1e6:.1f} MB')
    return True


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--accept', action='store_true', help='allow big differences from the live data')
    sys.exit(0 if publish(accept=parser.parse_args().accept) else 1)
