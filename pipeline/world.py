"""Where each package stands on the website's map.

Packages that depend on each other tend to stand close together. The exact spot is decoration, and
distance has no precise meaning. A package that was on the map before never moves, so the map
looks familiar every month.

Spots are (x, y) within 0.93 of the middle.
"""
import hashlib
from collections import Counter

import networkx as nx
import numpy as np

PEAKS = 70          # the most important packages are kept apart, so each can have its own mountain
GROUPS = 110        # the largest communities each get their own region


def _spread_peaks(spots, importance, movable):
    """Push the biggest summits apart, moving only those marked movable."""
    k = min(PEAKS, len(spots))
    top, size = spots[:k], importance[:k]
    room = 0.153 * (size[:, None] + size[None, :])
    for _ in range(400):
        gap = top[:, None] - top[None, :]
        distance = np.hypot(gap[..., 0], gap[..., 1]) + 1e-6
        push = np.clip(room - distance, 0, None) / distance * 0.25
        np.fill_diagonal(push, 0)
        top += (gap * push[..., None]).sum(1) * movable[:k, None]
        far = np.hypot(*top.T)
        out = (far > 0.84) & movable[:k]
        top[out] *= (0.84 / far[out])[:, None]


def first_layout(importance, groups, links):
    """A fresh map. Linked communities sit next to each other, the top package in the middle.

    Packages come in order of importance. links are (from, to) positions in that order.
    """
    rng = np.random.default_rng(11)
    largest = [g for g, _ in Counter(groups.tolist()).most_common(GROUPS)]
    between = Counter()
    for a, b in zip(groups[links[:, 0]].tolist(), groups[links[:, 1]].tolist()):
        if a != b and a in largest and b in largest:
            between[tuple(sorted((a, b)))] += 1
    graph = nx.Graph()
    graph.add_nodes_from(largest)
    for (a, b), count in between.items():
        graph.add_edge(a, b, weight=count ** 0.5)
    layout = nx.spring_layout(graph, seed=4, k=0.9, iterations=120, weight='weight')

    # Keep each region's direction, but spread the regions evenly over the disc
    points = np.array([layout[g] for g in largest])
    order = np.argsort(np.argsort(np.hypot(*points.T)))
    angle = np.arctan2(points[:, 1], points[:, 0])
    radius = 0.80 * np.sqrt((order + 0.5) / len(largest))
    centre = {g: radius[i] * np.array([np.cos(angle[i]), np.sin(angle[i])]) for i, g in enumerate(largest)}

    spots, seen = np.zeros((len(importance), 2)), Counter()
    for i, group in enumerate(groups.tolist()):
        n = seen[group]
        seen[group] += 1
        if group in centre:           # a spiral around the region's centre, most important first
            turn = n * 2.4 + group % 7
            spots[i] = (centre[group] + 0.0115 * np.sqrt(n) * np.array([np.cos(turn), np.sin(turn)])
                        + rng.normal(0, 0.012, 2))
        else:
            turn = rng.uniform(0, 6.283)
            spots[i] = 0.86 * np.sqrt(rng.uniform()) * np.array([np.cos(turn), np.sin(turn)])
    spots[0] = [0.02, -0.02]
    movable = np.ones(len(spots), bool)
    movable[0] = False
    _spread_peaks(spots, importance, movable)
    return _keep_inside(spots)


def _keep_inside(spots):
    far = np.hypot(*spots.T)
    out = far > 0.93
    spots[out] *= (0.93 / far[out])[:, None]
    return spots


def place(names, importance, groups, links, before=None):
    """One (x, y) per package. Packages that were on the map before never move.

    before: {name: (x, y)} from the last published map, or None for a fresh one.
    """
    if not before:
        return first_layout(importance, groups, links).round(4)
    spots = np.array([before.get(name, (np.nan, np.nan)) for name in names], dtype=float)
    new = np.isnan(spots[:, 0])
    known = ~new
    neighbours = {i: [] for i in np.flatnonzero(new)}
    for a, b in links:
        if new[a] and known[b]:
            neighbours[a].append(b)
        if new[b] and known[a]:
            neighbours[b].append(a)
    for i, near in neighbours.items():
        # The same name always gets the same spot: next to its links, or anywhere if it has none
        u, v = np.frombuffer(hashlib.sha256(names[i].encode()).digest()[:8], '<u4') / 2 ** 32
        offset = np.sqrt(u) * np.array([np.cos(v * 2 * np.pi), np.sin(v * 2 * np.pi)])
        spots[i] = spots[near].mean(0) + 0.06 * offset if near else 0.86 * offset
    _spread_peaks(spots, importance, new)
    spots[new] = _keep_inside(spots[new])
    return spots.round(4)
