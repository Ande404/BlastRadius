"""Stage 3: PageRank, communities, bus factor, account reach, and the two scores."""
from graphframes import GraphFrame
from pyspark.sql import Window
from pyspark.sql.functions import (
    coalesce, col, count as spark_count, countDistinct, datediff, exp, explode, from_json, greatest,
    lit, log1p, max as spark_max, min as spark_min, percent_rank, row_number, sum as spark_sum,
    to_date, udf, when,
)
from pyspark.sql.types import ArrayType, BooleanType, StringType

from utils.config import load_snapshot, stage_path
from utils.rules import FINISHED_DISCOUNT, looks_finished, only_shared_accounts

# How much each signal counts towards fragility. A judgement, not a measurement.
ABANDONMENT_WEIGHTS = {'silence': 0.50, 'publish_staleness': 0.25, 'thin_team': 0.25}
assert abs(sum(ABANDONMENT_WEIGHTS.values()) - 1) < 1e-9, 'weights must add up to 1'


def package_graph(vertices, edges):
    """Only packages and DEPENDS_ON links: we rank packages, not people."""
    return GraphFrame(vertices.filter(col('node_type') == 'package'),
                      edges.filter(col('edge_type') == 'DEPENDS_ON'))


def pagerank(graph):
    """PageRank per package. Scores average about 1 (NetworkX scores add up to 1 instead)."""
    ranked = graph.pageRank(resetProbability=0.15, maxIter=20).vertices
    return ranked.select(
        'id', 'name', 'pagerank', 'dependent_packages', 'stars', 'last_publish', 'github_slug', 'repo_status',
        'repo_pushed_at', 'last_human_commit', 'is_archived', 'shares_repo_with').orderBy(col('pagerank').desc())


def communities(graph):
    """A group label per package, by Label Propagation. Treat the groups as rough."""
    return graph.labelPropagation(maxIter=5).select('id', 'name', col('label').alias('community_id'))


def bus_factor(commits, packages, window_end):
    """The fewest people who together did at least half the work, measured in active days."""
    commits = commits.join(
        packages.select(col('name').alias('package_name'), 'github_slug'), 'github_slug').cache()
    by_activity = Window.partitionBy('package_name').orderBy(col('active_days').desc(), 'author_login')
    up_to_here = by_activity.rowsBetween(Window.unboundedPreceding, Window.currentRow)

    regulars = (
        commits.groupBy('package_name', 'author_login')
        .agg(countDistinct('commit_date').alias('active_days'))
        .withColumn('person_rank', row_number().over(by_activity))
        # One-time contributors are not the team. Keep people active on 2 or more days. If nobody
        # was, keep only the first one: someone is there, but it is a team of one at most.
        .filter((col('active_days') >= 2) | (col('person_rank') == 1)))
    half_the_work = (
        regulars
        .withColumn('running_days', spark_sum('active_days').over(up_to_here))
        .withColumn('total_days', spark_sum('active_days').over(Window.partitionBy('package_name')))
        .filter(col('running_days') >= 0.5 * col('total_days'))
        .groupBy('package_name').agg(spark_min('person_rank').alias('bus_factor')))
    return (
        commits.groupBy('package_name').agg(
            countDistinct('author_login').alias('active_people'),
            spark_max(to_date('commit_date')).alias('last_commit_date'),
            spark_sum('commit_count').alias('total_commits_12mo'))
        .join(half_the_work, 'package_name')
        .withColumn('days_since_last_commit', datediff(to_date(lit(window_end)), col('last_commit_date'))))


def importance(pageranks):
    """PageRank on a 0-1 log scale, for every package, ranked or not."""
    highest = pageranks.agg(spark_max('pagerank')).first()[0]
    return pageranks.select('name', (log1p('pagerank') / log1p(lit(highest))).alias('importance'))


def account_reach(publishers, importances):
    """What else could the widest-reaching publisher of this package poison? On a 0-1 log scale."""
    # explode() turns one row with a list of publishers into one row per publisher
    per_account = publishers.select(
        'name', explode(from_json('npm_maintainers', ArrayType(StringType()))).alias('account')
    ).join(importances, 'name')
    accounts = per_account.groupBy('account').agg(
        spark_sum('importance').alias('account_importance'), spark_count('*').alias('account_packages'))
    reach = (
        per_account.join(accounts, 'account')
        .withColumn('others', col('account_importance') - col('importance'))
        .groupBy('name').agg(spark_max('others').alias('reach_raw'),
                             spark_max('account_packages').alias('widest_account_packages')))
    widest = reach.agg(spark_max('reach_raw')).first()[0] or 1.0
    return reach.withColumn(
        'account_reach', log1p(greatest('reach_raw', lit(0.0))) / log1p(lit(widest))).drop('reach_raw')


def package_facts(publishers, vulnerabilities):
    """Looks finished? Only shared publisher accounts? Ever compromised?"""
    # A UDF runs our own Python on each row. Slower than built-in Spark functions, but these
    # rules are easier to write and test in Python (utils/rules.py).
    finished = udf(looks_finished, BooleanType())
    only_shared = udf(only_shared_accounts, BooleanType())
    return publishers.join(vulnerabilities.select('name', 'cve_count', 'was_compromised'), 'name').select(
        'name', 'is_deprecated',
        finished('latest_version', 'dependency_count', 'unpacked_bytes',
                 'is_deprecated', col('cve_count') > 0).alias('looks_finished'),
        only_shared(from_json('npm_maintainers', ArrayType(StringType()))).alias('shared_publisher'),
        'was_compromised')            # carried along for checking, never used in a score


def unranked_reason():
    """Why a package cannot be ranked; null means it can."""
    return (
        when(col('repo_status').isNull(), 'no GitHub repo listed')
        .when(col('repo_status') == 'gone', 'GitHub repo deleted or private')
        .when(col('repo_status') != 'found', 'GitHub gave no answer')
        .when(coalesce('maintainer_count', lit(0)) == 0, 'no npm publisher data')
        .when(col('months_since_publish').isNull(), 'no npm publish date'))


def quiet_days(window_start, window_end):
    """Days without a human commit, measured at the end of the window."""
    start, end = to_date(lit(window_start)), to_date(lit(window_end))
    github_last_push = to_date('repo_pushed_at')
    return (
        when(col('days_since_last_commit').isNotNull(), col('days_since_last_commit'))
        # Quiet during the window: stage 1 looked up the last human commit before it
        .when(col('last_human_commit').isNotNull(), datediff(end, 'last_human_commit'))
        # Only bots among the latest commits, or an empty repo
        .when(github_last_push < start, datediff(end, github_last_push))
        .otherwise(datediff(end, start) + 1))


def add_scores(packages, window_start, window_end):
    """The signals, the two scores and the tiers, for packages that can be ranked."""
    def percentile(column):           # what share of packages score lower than this one?
        return percent_rank().over(Window.orderBy(column))

    staleness_counts = when(col('looks_finished'), FINISHED_DISCOUNT).otherwise(1.0)
    fragility = sum(col(signal) * weight for signal, weight in ABANDONMENT_WEIGHTS.items())
    return (
        packages
        # The repo exists but no person committed: nobody active
        .withColumn('bus_factor', coalesce('bus_factor', lit(0)))
        .withColumn('active_people', coalesce('active_people', lit(0)))
        .withColumn('total_commits_12mo', coalesce('total_commits_12mo', lit(0)))
        .withColumn('days_since_last_commit', quiet_days(window_start, window_end))
        # Signals, each 0 (fine) to 1 (worst)
        .withColumn('silence', (1 - exp(-col('days_since_last_commit') / 365.0)) * staleness_counts)
        .withColumn('publish_staleness',
                    (1 - exp(-greatest('months_since_publish', lit(0.0)) / 12.0)) * staleness_counts)
        .withColumn('thin_team', 1.0 / greatest('bus_factor', lit(1)))
        # Scores. In takeover impact, 1 = this package, account_reach = what else the account could poison
        .withColumn('abandonment_score', col('importance') * fragility)
        .withColumn('takeover_impact', col('importance') * (1 + col('account_reach')) / 2)
        .withColumn('sentinel_score', greatest('abandonment_score', 'takeover_impact'))
        .withColumn('primary_risk', when(col('abandonment_score') > col('takeover_impact'), 'ABANDONMENT')
                    .otherwise('TAKEOVER'))
        .withColumn('pagerank_pct', percentile('pagerank'))
        .withColumn('sentinel_pct', percentile('sentinel_score'))
        .withColumn('takeover_pct', percentile('takeover_impact'))
        .withColumn('risk_tier', when(col('sentinel_pct') >= 0.99, 'CRITICAL')
                    .when(col('sentinel_pct') >= 0.95, 'HIGH')
                    .when(col('sentinel_pct') >= 0.80, 'MEDIUM').otherwise('LOW'))
        .orderBy(col('sentinel_score').desc()))


def run(spark, say=print):
    """Score every package and save the tables."""
    snapshot = load_snapshot()
    start, end = snapshot['commit_window_start'], snapshot['commit_window_end']
    vertices, edges, commits, publishers, vulnerabilities = (
        spark.read.parquet(stage_path(name))
        for name in ('graph_vertices', 'graph_edges', 'gh_commits', 'npm_maintainers', 'vuln_status'))

    graph = package_graph(vertices.cache(), edges.cache())
    pageranks = pagerank(graph).cache()
    groups = communities(graph).cache()
    teams = bus_factor(commits, graph.vertices, end).cache()
    importances = importance(pageranks)
    releases = publishers.select(
        'name', 'maintainer_count',
        (datediff(to_date(lit(snapshot['ingested_on'])), 'last_publish') / 30.44).alias('months_since_publish'))

    everything = (
        pageranks.join(importances, 'name')
        .join(teams.withColumnRenamed('package_name', 'name'), 'name', 'left')
        .join(releases, 'name', 'left')
        .join(account_reach(publishers, importances), 'name', 'left')
        .join(package_facts(publishers, vulnerabilities), 'name', 'left')
        .join(groups.select('id', 'community_id'), 'id', 'left')
        .withColumn('unranked_reason', unranked_reason())
        .cache())
    ranked = add_scores(everything.filter(col('unranked_reason').isNull()).drop('unranked_reason'), start, end)
    unranked = everything.filter(col('unranked_reason').isNotNull()).select(
        'id', 'name', 'unranked_reason', 'importance', 'pagerank', 'dependent_packages', 'github_slug'
    ).orderBy(col('importance').desc())

    tables = {'pagerank': pageranks, 'communities': groups, 'bus_factor': teams,
              'sentinel_scores': ranked, 'unranked': unranked}
    tables = {name: table.toPandas() for name, table in tables.items()}
    assert len(tables['bus_factor']) > 0, 'No commits matched any package: check stage 1'
    assert len(tables['sentinel_scores']) + len(tables['unranked']) == len(tables['pagerank']), \
        'every package must be either ranked or listed as unranked'
    for name, table in tables.items():
        table.to_parquet(stage_path(name), index=False)
    say(f'Scores: {len(tables["sentinel_scores"]):,} packages ranked, {len(tables["unranked"]):,} left out')
