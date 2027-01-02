# BlastRadius

**Which npm packages would do the most damage if they were abandoned or hijacked?**

**[Explore the live map](https://blast-radius-wheat.vercel.app)**: every mountain is a package, and the more the others rely on it, the higher it stands.

[![The blast radius of tslib on the map: 885 packages affected, 9% of all packages here](docs/blast-radius.jpg)](https://blast-radius-wheat.vercel.app/#hijack=tslib)

*If `tslib` were hijacked, 885 of the 10,000 packages would be affected (December 2026 data).*

A modern JavaScript app pulls in hundreds of packages, many looked after by one person. BlastRadius maps the most used npm packages as a graph and scores each one on two separate questions:

- **Abandonment:** if this breaks, will anyone fix it?
- **Takeover impact:** if this is hijacked, how far does the damage spread?

They are kept apart because they point at different packages. A very active solo maintainer is a low abandonment risk, yet hijacking that package could do a lot of damage.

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
GitHub API ─── current repo name, who committed and when ───┼─► 01 ingest
OSV ─── vulnerabilities and malware reports ────────────────┘
                                                               │
02 build the graph (Spark GraphFrames)  ◄──────────────────────┘
03 PageRank, bus factor, account reach → two scores
04 what sits downstream of the riskiest packages
05 load the riskiest part into Neo4j to explore
06 report
```

Both scores run from 0 to 1 and start from **importance**: PageRank on a log scale, or how much of the ecosystem leans on this package.

```
abandonment     = importance × fragility
takeover impact = importance × (1 + account reach) / 2
```

**Fragility** is a weighted average:

| Signal | Weight |
|---|---|
| Time since the last human commit | 0.50 |
| Time since the last npm release | 0.25 |
| How few people do half the work (bus factor) | 0.25 |

**Account reach** is how much else the same publisher account controls, from 0 to 1. The `1` stands for the package itself, so reach can at most double the result.

### Why we do not score how easy a takeover is

Takeover impact measures **damage, not likelihood**. Whether an account or release pipeline is well protected (where its credentials are kept, how often they change) cannot be seen from outside. The public signals do not settle it either: attackers have come in through a phished personal account (`chalk`), a leftover token (`axios`) and a release pipeline (AsyncAPI). A short publisher list can mean good security or one overworked person, so we show the number of publishers but do not score it.

### Details

**How long has a repository been quiet?** We count from the last commit by a person on the default branch. If nobody committed during the 12 months, we look further back for the last person who did. If we find only bots, we use GitHub's own "last push" date when it is older than the 12 months, and otherwise count the repository as quiet for the full year.

Bots do not count as people. Packages that look finished (tiny, stable, no open vulnerability) get half the staleness penalty. The reasoning and the alternatives considered are in [EDGE_CASES.md](EDGE_CASES.md); the rules are in [utils/rules.py](utils/rules.py).

## Running it

You need Python 3.11+, Java 17, 21 or 25, a GitHub login (`gh auth login`, or `GITHUB_TOKEN` in `.env`) and a Neo4j database (only for notebook 05). It runs on a laptop; no GPU is needed.

```bash
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env        # fill in your Neo4j login
.venv/bin/python -m pipeline.run       # everything up to the scores, in one go
.venv/bin/python -m pipeline.publish   # check the results and write the website's files
.venv/bin/jupyter lab                  # or run notebooks 00 to 06 in order
```

The code lives in `pipeline/`, one file per stage. Notebooks 01 to 04 run those same stages, show the code and explain the choices. Notebook 05 loads Neo4j and 06 is the report.

| File | Stage |
|---|---|
| `pipeline/ingest.py`, `pipeline/activity.py` | Download from npm, GitHub and OSV, and build the tables |
| `pipeline/graph.py` | Build the graph (Spark) |
| `pipeline/score.py` | PageRank, bus factor, account reach and the two scores (Spark) |
| `pipeline/enrich.py` | Add vulnerabilities, count what sits downstream |
| `pipeline/world.py` | Where each package stands on the website's map |
| `pipeline/export.py` | Turn the results into the small files the website loads |
| `pipeline/check.py`, `pipeline/publish.py` | Compare with the live data, and publish only if it looks sane |
| `utils/rules.py` | The edge-case rules, in plain Python |

The results end up in `published/`: three small files with everything the website shows. [The website](https://blast-radius-wheat.vercel.app), an interactive mountain map, lives in a separate private repo and only reads those files.

| File | What is in it |
|---|---|
| `packages.json` | Scores, activity and place on the map, one list per column, most important package first |
| `links.bin` | Which package needs which (gzip, pairs of 16-bit positions in that list) |
| `meta.json` | Dates and totals |

- **Size:** runs cover 10,000 packages by default. Set `USE_SAMPLE=false` in `.env` for the whole list of about 23,000.
- **Cost:** nothing. npm, GitHub and OSV are free to read. Asking GitHub about 10,000 packages takes about 12 minutes and about 700 points. Your own login has 5,000 an hour, the monthly job 1,000; if they run out, the download waits for the next hour.
- **Fresh data:** npm and GitHub answers are saved, so a rerun continues where it stopped. They are kept per month, in folders such as `data/raw/2026-12/`, and a new month starts from fresh downloads. Activity always covers the last 12 complete months; set `COMMIT_WINDOW_LAST_MONTH` in `.env` to repeat an older run.
- **Warning:** notebook 05 erases the Neo4j database it connects to before loading.

Tests: `.venv/bin/python -m pytest tests`

### The monthly refresh

On the 2nd of every month, [a GitHub Actions job](.github/workflows/monthly.yml) downloads fresh data, scores it, compares it with the live data and opens a pull request with a summary of what changed. Merging it updates `published/` and [rebuilds the website](.github/workflows/rebuild-website.yml); closing it skips the month. If a check fails there is no pull request, the site keeps its data, and GitHub sends an email.

- **Run it by hand:** Actions > Monthly data > Run workflow. Tick *accept* only if a check failed and you know the change is real.
- **Permissions:** the part that runs downloaded packages can only read the repo. Opening the pull request is a separate small job. It needs *Allow GitHub Actions to create and approve pull requests* under Settings > Actions > General.
- **One secret:** `VERCEL_DEPLOY_HOOK`, the address that makes Vercel rebuild the website.

## Other limitations

- **Only widely used packages are included.** The graph covers the [npm-high-impact](https://github.com/wooorm/npm-high-impact) list: over 1 million downloads a week, or at least 500 dependents. Dependents and importance are counted within that list, and download counts are inflated by automated builds.
- **The weights are a judgement**, and so is counting account reach as much as the package itself. They have not been tested against past incidents. A backtest on older data is the main next step.
- **We see who wrote the code, not who looked after it.** A maintainer who only reviews and merges other people's work does not show up, while a one-time contributor does. Only the default branch is read.
- **Very busy repositories are sampled.** Above 1,000 commits in the year we read the newest 1,000. This affects 180 of the 5,513 repositories.
- **Some bots will slip through.** Bots on ordinary accounts are found by name or from a hand-made list. Notebook 01 prints the accounts active in the most repositories, to help spot new ones.
- **Monorepos share their people.** In a repository with many packages, each package gets the people of the whole repository.
- **Takeover impact does not say who will be attacked.** `axios` was really hijacked in 2026, yet it scores low because its publisher controls nothing else on our list. The score also follows importance closely.
- **"Looks finished" is our own rule**, and so is the hand-made list of shared company accounts.
- **Account reach says nothing about trust.** A high value means a stolen account would hurt, not that its owner is careless.
- **Only the latest version is checked for vulnerabilities.** Anyone still installing an older version may be exposed.
- **npm only.**
