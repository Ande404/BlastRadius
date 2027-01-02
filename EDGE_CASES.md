# Edge cases: decisions

**Status: approved and implemented on 2026-12-31.** The suggested solution was chosen for every case except 5, where the choice was to leave the packages out of the ranking. Case 11 was settled later the same day, when the takeover score became *takeover impact*. The rules are in `utils/rules.py` and notebooks 01 and 03.

Each case shows the chosen solution (marked ★) and the alternatives, with pros and cons. The counts come from a test set of 900 real npm packages crawled on 2026-12-31, starting from about 50 popular ones. They show rough scale, not exact rates for the full 10k. Notes marked **First real run** use the real data for 10,000 packages, fetched the same day.

| # | Edge case | Chosen solution | Affects | Effort |
|---|---|---|---|---|
| 1 | Bots counted as people | Drop `[bot]` accounts, bot-like names and a short list | Bus factor | Small |
| 2 | Drive-by contributors | Fewest people covering 50% of activity | Bus factor | Small |
| 3 | Monorepos | Use the repo's people, flag it; fix the link parsing | Bus factor | Small |
| 4 | Finished vs abandoned | Lower the staleness signals for tiny, stable packages | Abandonment | Medium |
| 5 | Missing data scored as worst case | Leave out of the ranking, list separately, document as a blind spot | Both | Small |
| 6 | Old, fixed vulnerabilities | Check the latest version against the affected range | CVE flag | Medium |
| 7 | Malware and withdrawn records | Separate malware flag; drop withdrawn | CVE flag | Small |
| 8 | Dependencies from old versions | Use only each package's latest version | PageRank | Small |
| 9 | One account controls many packages | Add "account reach" to takeover impact | Takeover | Medium |
| 10 | Organisation and bot publishers | Label known shared accounts; scores stay the same | Takeover | Small |
| 11 | More publishers is not always safer | Stop scoring it; measure damage, not likelihood | Takeover | Small |
| 12 | Names that differ only by capitals | Stop lowercasing package names | All joins | Small |

---

## Who maintains it

### 1. Bots counted as people
Dependabot or GitHub Actions pushing to a repo counts as an extra maintainer, so an abandoned project can look alive. In two sampled hours of GitHub activity, 16% and 20% of all pushes came from `[bot]` accounts.

**★ Drop accounts ending in `[bot]`, names with "bot", "ci" or "automation" as a separate word, and a short hand-written list** that includes AI agents (e.g. `copilot`)
- Pro: simple, easy to explain, catches the large majority.
- Con: misses bots that run under ordinary-looking accounts; the list needs upkeep.

**First real run.** Bots made up 31% of the rows (one row per repo, account and day). The first version of the rule missed dozens of them, including `Copilot`, which pushed to 317 repos, and `robobun`, which pushed to Bun on 342 days. That is why the rule now also looks at words in the name.

**Alternatives**
- *Detect bots by behaviour (pushes every day, at all hours).* Pro: finds hidden bots. Con: will wrongly remove some very active people; needs tuning.
- *Ask the GitHub API for each account's type.* Pro: authoritative for registered apps. Con: tens of thousands of rate-limited calls; still misses bots on normal accounts.

### 2. Drive-by contributors
Someone who contributed once counts the same as the lead developer. Nine one-time contributors plus one real maintainer gives a bus factor of 10.

**★ Count the fewest people who together make up 50% of the activity**
- Pro: matches what "bus factor" means in the research literature; one-off contributors stop mattering. Good practice with Spark window functions.
- Con: 50% is a convention; results shift with the threshold. Commits are an uneven measure of work.

Activity is measured in *days with a commit*, so one busy day does not dominate.

**People active on only one day are left out.** This became necessary when we moved from pushes to commits: one-time contributors cannot push, but they do write commits, and about two thirds of all contributors are active on a single day. Without them, the bus factor matches the earlier push-based one for 91% of repositories over the same months; with them, 79%. If nobody was active on a second day, the bus factor is 1.

**Alternatives**
- *Require at least N active days (e.g. 3).* Pro: very easy to explain. Con: a hard cut-off is unfair to small projects with little activity.
- *Weight people by how recent and frequent their commits are.* Pro: most detailed. Con: gives fractions such as 2.7 people, which are harder to explain.

**A limit no option removes:** we see who *wrote* the commits. A maintainer who only reviews and merges does not show up.

### 3. Monorepos
Many packages can live in one repo: 204 of the 900 share a repo, and 47 come from Jest alone. Each gets credit for everyone in the repo, even if one person looks after it. Separately, 10 packages were treated as having no repo because their link includes `/tree/main/packages/...`.

**★ Keep repo-level people, add a `shares_repo_with` count, and fix the link parsing**
- Pro: cheap and honest. Anyone with push access to the repo can usually step in, so repo-level is a fair reading.
- Con: still overstates cover for neglected corners of big repos.

**Alternatives**
- *Count only people who changed that package's folder.* Pro: most accurate. Con: our data has no file paths; it would mean cloning thousands of repos.
- *Divide the bus factor by the number of packages in the repo.* Pro: easy. Con: arbitrary; would make well-staffed projects like Babel look fragile.

---

## Is it abandoned?

### 4. Finished vs abandoned
Some packages are tiny and complete, so silence is normal. 478 of 900 had no release in 12 months and 301 had none in 3 years. If most packages look stale, the signal says little.

**★ Reduce the staleness signals when a package looks finished:** at most 1 dependency, at most 20 KB, version 1.0 or later, not deprecated, no open vulnerability. Staleness then counts half
- Pro: removes the most obvious false alarms while keeping risky silent packages high.
- Con: "looks finished" is our own rule. It lowers only the abandonment score: a finished package can still be hijacked, so takeover impact must not change.

**Alternatives**
- *Use open, unanswered issues and pull requests.* Pro: best evidence that someone is needed but absent. Con: more data to fetch.
- *Only count silence after 2–3 years.* Pro: one-line change. Con: slow to notice recent abandonment.
- *Leave it and explain it in the report.* Pro: free. Con: the top of the list fills up with harmless packages.

### 5. Missing data scored as the worst case
A package with no usable GitHub data used to be scored as "one person, fully silent". In the first test run, 10 of the top 20 for abandonment were there with no commit data. (Commit activity was simulated in that run, with 15% of repos left empty on purpose, so the real share will differ.)

**★ Leave these packages out of the ranking** and document it as a known blind spot
- Pro: every score shown rests on real data.
- Con: hides packages that may be the riskiest.

To limit that con, the packages are saved to an `unranked` table with the reason, counted and listed in the report, and explained at the top of the README.

**What counts as missing:** no GitHub repo listed, a repo that GitHub says is deleted or private, or no npm publisher data. A repo that still exists but has no human pushes is **not** missing data. It is truly silent, so it stays in and scores high for abandonment.

**Corrected after the first real run.** We first treated a repo as missing when it never appeared in GitHub Archive, assuming it had been renamed or deleted. That caught 15% of packages. Checking 300 of those repos on GitHub showed that about 81% still existed under the same name, 15% had been renamed and 4% were gone. The rule would have hidden the most abandoned packages, so we now ask GitHub directly. With that change, 260 of 10,000 packages are left out: 194 list no repo, 42 have a deleted or private one, and 24 have no publisher data.

**How long a quiet repo has been quiet.** When no person committed during the window, we search the 100 commits before its end for the last one by a person. If those are all from bots, we use GitHub's "last push" date if it falls before the window, and otherwise claim only what we know: quiet for the whole window.

**Alternatives**
- *Score from the known signals and show a confidence level.* Pro: keeps every package visible. Con: scores based on different signals are not fully comparable.
- *Fill in the median value.* Pro: simple; all scores comparable. Con: invents data and hides the gap.
- *Keep worst case.* Pro: cautious. Con: the ranking rewards missing data, as above.

---

## Vulnerabilities

### 6. Old vulnerabilities that are already fixed
Any past advisory flags a package forever. 123 of the 900 have one, but only **1** still affects the latest version (`request`).

**★ Check whether the latest version is in the affected range; keep the history as a separate count**
- Pro: the flag becomes meaningful. We already save the ranges, so no new download.
- Con: version matching has fiddly cases (pre-releases). People on old versions are still exposed, and this does not show them.

**Alternatives**
- *Use the advisories deps.dev lists per version.* Pro: Google has done the matching. Con: another BigQuery scan; it does not carry the malware records we need for case 7.
- *Check the versions that dependents actually use.* Pro: the true exposure. Con: a much larger query and graph; a good later project.

### 7. Malware records and withdrawn advisories
226,543 of the 235,092 records in the feed are **malicious package** reports. They carry no severity, so the most serious type is stored as "UNKNOWN", the lowest. 23 of our 900 have one, including `chalk`, `debug` and `axios`. Another 782 records were withdrawn, meaning retracted.

**★ Drop withdrawn records; keep malware in its own `was_compromised` flag with the date**
- Pro: no mixing of "has a bug" with "was hijacked". The list of past hijacks also gives us real cases to compare the scores with.
- Con: one more column to explain. Some records cover a package that was malicious from the start, not hijacked.

**Alternatives**
- *Treat malware as CRITICAL severity.* Pro: one-line change. Con: a hijack cleaned up long ago would look like an open critical bug.
- *Ignore malware records.* Pro: simplest. Con: throws away the most relevant data for a supply chain project.

We would **not** add `was_compromised` to the score, because then testing the score against those same hijacks would be circular.

---

## The graph

### 8. Dependencies from old versions
The edge query mixes every version ever published. If a package dropped `lodash` five years ago, the link is still there.

**★ Use only the edges from each package's latest version**, read from the npm records we already download, so the BigQuery query is no longer needed
- Pro: shows the ecosystem as it is now; fewer edges, faster runs.
- Con: misses people still on old versions.

**Alternatives**
- *Keep all versions, weighted by how recent they are.* Pro: reflects slow upgrades. Con: GraphFrames PageRank does not take edge weights, so we would write our own.
- *Weight by downloads per version.* Pro: closest to real use. Con: a large extra download from npm, plus the same PageRank problem.

---

## New cases found while testing

### 9. One account controls many packages
The first takeover score looked at each package alone. In the test set one account (`sindresorhus`) can publish 76 of the 900 packages, and `ljharb` 66. Stealing one such account hits all of them at once.

**★ Add an "account reach" signal:** the total importance of the other packages one publisher account controls, using the publisher with the widest reach
- Pro: captures how the largest npm attacks spread. Another good graph exercise in Spark, and strong material for the report.
- Con: raises the score of trusted, careful maintainers. The report should say it measures *impact if stolen*, not trust. How much it counts is a judgement: it can at most double the result (see case 11).

**Alternatives**
- *A separate leaderboard of accounts, leaving scores alone.* Pro: very clear, no formula change. Con: package scores still miss it. Naming individuals as risks also needs care.
- *Use the shared-maintainer (Jaccard) table we already build.* Pro: exists already. Con: compares pairs by GitHub activity, not npm publishing rights.

### 10. Organisation and bot publishers
All 25 single-publisher packages from DefinitelyTyped (`@types/...`) are published by one automated account called `types`, with many people behind it. They score as "one person".

**★ Keep a small list of known shared accounts and label those packages**
- Pro: fixes the visible cases quickly.
- Con: hand-made list. A shared account is still a single thing to steal, so we label these rather than mark them safe.

**Alternatives**
- *Use npm provenance (proof that a release came from an automated build).* Pro: a real security signal. Con: more fetching; many packages do not use it, which does not make them unsafe.
- *Leave as is.* Pro: technically one account *is* one point of failure. Con: `@types/node` near the top will look like a mistake to readers.

### 11. More publishers is not always safer
We first treated few publishers as risky, and gave that half the weight of the takeover score. But a short list also means fewer accounts to steal, and many large projects publish through service accounts or automated pipelines.

**★ Stop scoring how easy a takeover is, and measure how much damage it would do:** `takeover impact = importance × (1 + account reach) / 2`
- Pro: every part can be measured and explained. No guessing about security we cannot see.
- Con: it does not say who is likely to be attacked. `axios` was really hijacked, but falls from rank 372 to 1,030, because its publisher controls nothing else on our list. The score also follows importance closely.

**What we found.** We cannot see where credentials are kept or how often they change. Publisher lists mix people and service accounts: `typescript` lists seven accounts, at least three of them service accounts. And attackers have got in every way: a phished personal account (`chalk`), a leftover token (`axios`) and a release pipeline (AsyncAPI).

**Also dropped**
- *Few people working on the code, as a takeover signal.* The idea was "fewer people to notice a bad release", but the signal only counts who pushes to GitHub. The malicious `chalk` and `axios` releases went straight to npm. It still counts for abandonment.
- *Orphan risk (few publishers and no release for a year).* It relied on the same publisher count, flagged 2,983 of 9,740 packages, and 51 of its top 100 look simply finished. Abandonment already covers release age and team size.

**Alternatives**
- *Score the publishing method (pipeline, service account, personal account).* Pro: npm records it. Con: we have no evidence for which is safer.
- *Importance × account reach.* Pro: simplest. Con: gives zero to any package whose publisher controls nothing else, including `axios`.
- *U-shape: 1 publisher is risky, 2–5 is best, many is risky again.* Pro: sounds plausible. Con: we would be inventing the numbers.

### 12. Names that differ only by capitals
Old npm packages can contain capitals: `JSONStream` and `jsonstream` are different packages. We lowercase everything, which would merge them.

**★ Stop lowercasing package names** (GitHub names stay lowercase, because GitHub ignores case)
- Pro: correct, and removes code.
- Con: touches joins in several notebooks, so all need a rerun.

**Alternatives**
- *Keep lowercasing and drop duplicates.* Pro: tiny change. Con: silently loses a real package.

**First real run.** GitHub logins have the opposite problem. Four people changed the capitals in their login during the year (`EFRAZER-oai` became `efrazer-oai`, for example) and were counted as two people each. Notebook 01 now lowercases logins before counting, and notebook 02 stops if two graph nodes share an id.

---

## Where activity comes from

### GitHub Archive has gaps
The first runs took activity from GitHub Archive through BigQuery. Since mid-August 2026 it has been missing most push events on many days, so a fresh run would have made healthy projects look abandoned. Even in good months it missed some pushes.

**★ Read the commits from GitHub's own API**
- Pro: complete, free, no Google account, and it says when a quiet repo was last touched by a person.
- Con: it credits whoever *wrote* a commit, while the archive credited whoever *pushed* it. Maintainers who only merge disappear; one-time contributors appear.

**What changed.** Before: archive, August 2025 to July 2026. After: GitHub's API, January to December 2026. So this shows the new source and the newer dates together.

| 9,740 ranked packages | Before | After |
|---|---|---|
| No human activity in 12 months | 2,854 | 2,309 |
| Bus factor of 1 or less | 7,894 | 6,784 |

Takeover impact did not change, and 88% of abandonment scores moved by less than 0.02. The largest drops are active projects the archive had shown as quiet, such as `lexical`. The largest rise is `node-fetch`, where no person had committed for over three years.

**Alternatives**
- *Keep the archive and end the window in July 2026.* Pro: no change. Con: the data gets older every month, so a monthly update would be pointless.
- *Credit the person who merged each pull request.* Pro: closer to who looks after the project. Con: many more requests, and it misses work committed directly.

### The next source that quietly loses data
Nothing failed when the archive lost its push events. The numbers were simply wrong, and a monthly job would have published them.

**★ Check before publishing, and keep the live data if a check fails**
- Count the active repos per day. More than 6 days with under half the usual activity for that weekday stops the update. Real 2026 data has two such days, January 1 and 2.
- Compare with the live data: packages, links, the share without human activity, the top 20 and open vulnerabilities may only move a little.

**Tried on real data**

| Simulated fault | Result |
|---|---|
| 4 of every 5 days missing since mid-August | stopped |
| One week missing | stopped |
| 80% of commits missing since mid-August | stopped |
| One repo in ten missing | stopped |
| 60% of commits missing at random since mid-August | **published** |

**Known limit.** The last row shows what still gets through: commits that disappear evenly, across all days and repos. Every change is therefore also summarised for a person to read before it goes live.

---

## Still to do

**Backtest.** Rebuild the scores from data that predates known attacks and see whether abandoned packages ranked high for abandonment. Takeover impact does not predict attacks, so past hijacks can only show how far the damage would have spread. It needs older GitHub and dependency data.
