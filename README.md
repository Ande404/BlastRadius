# BlastRadius

**Which npm packages would do the most damage if they were abandoned or hijacked?**

A modern JavaScript app pulls in hundreds of packages, many looked after by one person. BlastRadius maps the most used npm packages as a graph and scores each one on two separate risks:

- **Abandonment:** if something breaks, would nobody be there to fix it?
- **Takeover:** could one stolen account push malware to everyone downstream?

They are kept apart because they point at different packages. A very active solo maintainer is a low abandonment risk but a high takeover risk.

## Known blind spot: some packages are not ranked

**A package is left out of the ranking when we cannot find its GitHub repository or its npm publishers.** Being absent from the ranking does not mean being safe.

This happens when a package:

- lists no GitHub repository (it may be hosted on GitLab, or have no public source at all),
- links to a GitHub repository that has been deleted or made private, or
- has no usable publisher or release date on npm.

We chose this over guessing. Filling the gap with a worst case would push packages to the top just for missing data, and filling it with an average would hide the gap. The cost is that **some of the riskiest packages may be among those left out**, since hiding the source is itself a warning sign.

In the first real run (10,000 packages, December 2026) this left out 260: 194 list no GitHub repository, 42 point to a deleted or private one, and 24 have no publisher data.

To keep the gap visible, every run saves these packages with the reason to an `unranked` table, and section 1 of the report counts them and lists the most important ones for checking by hand.

A repository that still exists but had no human activity is **not** left out. That silence is evidence, and it raises the abandonment score.

## How it works

```
npm-high-impact ─── which ~23,000 packages to study ────────┐
npm registry ─── publishers, releases, dependencies ────────┤
GitHub API ─── current repo name, last push, stars ─────────┤
GitHub Archive (BigQuery) ── who pushed, and when ──────────┼─► 01 ingest
OSV ─── vulnerabilities and malware reports ────────────────┘
                                                               │
02 build the graph (Spark GraphFrames)  ◄──────────────────────┘
03 PageRank, bus factor, account reach → two sub-scores
04 what sits downstream of the riskiest packages
05 load the riskiest part into Neo4j to explore
06 report
```

Each score is `importance × fragility`, from 0 to 1.

- **Importance** is PageRank on a log scale: how much of the ecosystem leans on this package.
- **Fragility** is a weighted average:

| Signal | Abandonment | Takeover |
|---|---|---|
| Time since the last human push | 0.50 | |
| Time since the last npm release | 0.25 | |
| How few people do half the work (bus factor) | 0.25 | 0.20 |
| How few people can publish | | 0.50 |
| How much else one publisher account controls | | 0.30 |

**How long has a repository been quiet?** We count from the last push by a person. If nobody pushed during the 12 months, we use GitHub's own "last push" date when it is older than that. If GitHub shows a push after the 12 months, we count the repository as quiet for the full year.

Bots do not count as people. Packages that look finished (tiny, stable, no open vulnerability) get half the staleness penalty. The reasoning and the alternatives considered are in [EDGE_CASES.md](EDGE_CASES.md); the rules are in [utils/rules.py](utils/rules.py).

## Running it

You need Python 3.11+, Java 17, 21 or 25, a GitHub login (`gh auth login`, or `GITHUB_TOKEN` in `.env`), a Google Cloud project (for BigQuery) and a Neo4j database (only for notebook 05). It runs on a laptop; no GPU is needed.

```bash
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env        # fill in your project ID and Neo4j login
.venv/bin/jupyter lab       # run notebooks 00 to 06 in order
```

- **Size:** runs cover 10,000 packages by default. Set `USE_SAMPLE=false` in `.env` for the whole list of about 23,000.
- **Cost:** BigQuery's first 1 TB each month is free. Every query prints its size first and is refused above `MAX_SCAN_GB` (200 by default). The one query in use reads about 82 GB. Results are saved, so a rerun is not billed again.
- **Fresh data:** npm and GitHub answers are saved too. To fetch them again, delete `npm_records.jsonl` and `github_repos.jsonl` in `data/raw/`. The 12-month window is set in `utils/config.py`.
- **Warning:** notebook 05 erases the Neo4j database it connects to before loading.

Tests for the rules: `.venv/bin/python -m pytest tests`

## Other limitations

- **Only widely used packages are included.** The graph covers the [npm-high-impact](https://github.com/wooorm/npm-high-impact) list: over 1 million downloads a week, or at least 500 dependents. Dependents and importance are counted within that list, and download counts are inflated by automated builds.
- **The weights are a judgement.** They have not been tested against past attacks. A backtest on data from before known incidents is the main next step.
- **GitHub activity stops at July 2026.** Since mid-August 2026, GitHub Archive is missing most push events on many days, so activity is measured from August 2025 to July 2026. October 9 to 14, 2025 also has very little data.
- **GitHub Archive misses some pushes on normal days too.** For 211 of the 10,000 packages, GitHub reports a push inside the window that the archive does not have; we use GitHub's date for those. Another 740 show no pushes in the window but were pushed to after it. They count as quiet for a year, which may be too harsh for some.
- **Some bots will slip through.** Bots on ordinary accounts are found by name or from a hand-made list. Notebook 01 prints the accounts that push to the most repositories, to help spot new ones.
- **Pushes are not the whole story.** Whoever merges a pull request gets the credit, not its author. In a repository with many packages, each package gets the people of the whole repository.
- **More publishers is not always safer.** We treat extra publishers as good, but each is also one more account to phish.
- **"Looks finished" is our own rule**, and so is the hand-made list of shared company accounts.
- **Account reach measures damage, not trust.** A high value means a stolen account would hurt, not that its owner is careless.
- **Only the latest version is checked for vulnerabilities.** Anyone still installing an older version may be exposed.
- **npm only.**
