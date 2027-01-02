"""Stage 4: add vulnerabilities to the scores, and count what sits downstream of risky packages."""
import networkx as nx
import pandas as pd

from utils.config import stage_path

MAX_HOPS = 3        # covers most of the meaningful exposure


def add_vulnerabilities(scores, vulnerabilities):
    table = scores.drop(columns='was_compromised').merge(
        vulnerabilities, on='name', how='left', validate='one_to_one')
    table['has_cve'] = table['cve_count'] > 0
    # An open vulnerability AND in the top 10% by Sentinel Score: look at these first
    table['is_critical'] = table['has_cve'] & (table['sentinel_score'] >= table['sentinel_score'].quantile(0.9))
    return table


def dependency_graph(edges):
    """Package -> package it needs, as a NetworkX graph."""
    links = edges[edges['edge_type'] == 'DEPENDS_ON']
    graph = nx.DiGraph()
    graph.add_edges_from(zip(links['src'], links['dst']))
    return graph


def blast_radius(graph, package_id, max_hops=MAX_HOPS):
    """{package: number of steps} for everything that needs this package, directly or not."""
    if package_id not in graph:
        return {}
    # Links point at the package being needed, so walk them backwards
    steps = nx.single_source_shortest_path_length(graph.reverse(copy=False), package_id, cutoff=max_hops)
    return {name: step for name, step in steps.items() if name != package_id}


def blast_table(table, graph):
    """Blast radius of the top 100 packages by Sentinel Score and of every package with an open CVE."""
    sources = sorted(set(table.nlargest(100, 'sentinel_score')['name']) | set(table.loc[table['has_cve'], 'name']))
    rows = []
    for name in sources:
        steps = list(blast_radius(graph, f'pkg:{name}').values())
        rows.append({'source_package': name, 'source_id': f'pkg:{name}', 'blast_radius_count': len(steps),
                     'direct_dependents': steps.count(1), 'two_hop_dependents': steps.count(2),
                     'three_hop_dependents': steps.count(3)})
    return pd.DataFrame(rows).merge(
        table[['name', 'abandonment_score', 'takeover_impact', 'sentinel_score', 'bus_factor',
               'cve_count', 'max_severity']],
        left_on='source_package', right_on='name', how='left',
    ).drop(columns='name').sort_values('blast_radius_count', ascending=False)


def run(say=print):
    table = add_vulnerabilities(pd.read_parquet(stage_path('sentinel_scores')),
                                pd.read_parquet(stage_path('vuln_status')))
    table.to_parquet(stage_path('sentinel_enriched'), index=False)
    blast = blast_table(table, dependency_graph(pd.read_parquet(stage_path('graph_edges'))))
    blast.to_parquet(stage_path('blast_radius'), index=False)
    say(f'Vulnerabilities: {table["has_cve"].sum():,} ranked packages have an open one')
    say(f'Widest blast radius: {blast.iloc[0]["source_package"]}, '
        f'{blast.iloc[0]["blast_radius_count"]:,} packages within {MAX_HOPS} steps')
