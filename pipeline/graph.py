"""Stage 2: turn the tables into one graph of packages and the people who work on them."""
from pyspark.sql.functions import (
    col, concat, datediff, lit, lower, max as spark_max, sum as spark_sum, to_date,
)

from utils.config import load_snapshot, stage_path

# Columns only packages have. Contributors get null, because both share one table.
PACKAGE_COLUMNS = {
    'dependent_packages': 'long', 'stars': 'long', 'last_publish': 'timestamp', 'github_slug': 'string',
    'repo_status': 'string', 'repo_pushed_at': 'timestamp', 'last_human_commit': 'date',
    'is_archived': 'boolean', 'shares_repo_with': 'long',
}


def build_vertices(packages, commits):
    """One row per package and per person. Ids look like 'pkg:react' and 'user:gaearon'."""
    package_nodes = packages.withColumnRenamed('dependent_count', 'dependent_packages').select(
        concat(lit('pkg:'), col('name')).alias('id'),
        col('name'),
        lit('package').alias('node_type'),
        *[col(name).cast(kind).alias(name) for name, kind in PACKAGE_COLUMNS.items()])
    people = (
        commits.filter(col('author_login').isNotNull()).select(lower('author_login').alias('name')).distinct()
        .select(
            concat(lit('user:'), col('name')).alias('id'),
            col('name'),
            lit('contributor').alias('node_type'),
            *[lit(None).cast(kind).alias(name) for name, kind in PACKAGE_COLUMNS.items()]))
    vertices = package_nodes.unionByName(people).cache()
    assert vertices.select('id').distinct().count() == vertices.count(), 'Two vertices share an id'
    return vertices


def dependency_edges(dependencies, vertices):
    """Package -> package it needs. Risk flows the other way."""
    known = vertices.select('id')
    return (
        dependencies.select(
            concat(lit('pkg:'), col('src_package')).alias('src'),
            concat(lit('pkg:'), col('dst_package')).alias('dst'),
            lit('DEPENDS_ON').alias('edge_type'), 'dep_kind', 'is_optional')
        # Only keep links where both ends are in the graph
        .join(known.withColumnRenamed('id', 'src'), 'src', 'left_semi')
        .join(known.withColumnRenamed('id', 'dst'), 'dst', 'left_semi')
        .withColumn('total_commits', lit(None).cast('long'))
        .withColumn('last_commit_date', lit(None).cast('date'))
        .withColumn('days_since_commit', lit(None).cast('int')))


def maintains_edges(packages, commits, window_end):
    """Person -> package whose repo they committed to."""
    per_repo = commits.groupBy('github_slug', 'author_login').agg(
        spark_sum('commit_count').alias('total_commits'),
        spark_max(to_date('commit_date')).alias('last_commit_date'))
    return (
        per_repo.join(packages.select(col('name').alias('package_name'), 'github_slug'), 'github_slug')
        .select(
            concat(lit('user:'), lower('author_login')).alias('src'),
            concat(lit('pkg:'), col('package_name')).alias('dst'),
            lit('MAINTAINS').alias('edge_type'),
            lit(None).cast('string').alias('dep_kind'),
            lit(False).alias('is_optional'),
            'total_commits', 'last_commit_date',
            # Days from the last commit to the end of the window, not to today
            datediff(to_date(lit(window_end)), col('last_commit_date')).alias('days_since_commit')))


def run(spark, say=print):
    """Build and save the graph."""
    packages, dependencies, commits = (
        spark.read.parquet(stage_path(name)) for name in ('npm_packages', 'npm_dependencies', 'gh_commits'))
    vertices = build_vertices(packages, commits)
    edges = dependency_edges(dependencies, vertices).unionByName(
        maintains_edges(packages, commits, load_snapshot()['commit_window_end']))
    # toPandas() gives one tidy file. With truly big data, use df.write.parquet() instead.
    vertices_pd, edges_pd = vertices.toPandas(), edges.toPandas()
    vertices_pd.to_parquet(stage_path('graph_vertices'), index=False)
    edges_pd.to_parquet(stage_path('graph_edges'), index=False)
    vertices.unpersist()
    say(f'Graph: {len(vertices_pd):,} nodes, {len(edges_pd):,} links')
