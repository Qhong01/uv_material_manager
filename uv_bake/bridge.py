"""Hard-surface UV seam bridging prototype for tubular dual-boundary face groups.

Pure Python standard-library implementation.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping, Sequence
import heapq
import math
from typing import TypeAlias

VertexIndex: TypeAlias = int
Edge: TypeAlias = tuple[int, int]
Point3D: TypeAlias = tuple[float, float, float]

__all__ = ["bridge"]


def _is_valid_index(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _edge_key(u: int, v: int) -> Edge:
    return (u, v) if u < v else (v, u)


def _extract_valid_inputs(
    faces: Iterable[Sequence[int]],
    xyz: Sequence[Sequence[float]] | Mapping[int, Sequence[float]],
) -> tuple[list[tuple[int, ...]], set[int], dict[int, Point3D]] | None:
    if faces is None or xyz is None:
        return None

    try:
        raw_faces = list(faces)
    except TypeError:
        return None

    if not raw_faces:
        return None

    is_mapping = isinstance(xyz, Mapping)
    if not is_mapping:
        try:
            xyz_len = len(xyz)
        except TypeError:
            return None
        if xyz_len == 0:
            return None
    else:
        if len(xyz) == 0:
            return None
        xyz_len = -1

    face_list: list[tuple[int, ...]] = []
    used_vertices: set[int] = set()

    for raw_face in raw_faces:
        try:
            face = tuple(raw_face)
        except TypeError:
            return None
        if len(face) < 3:
            return None
        seen_in_face: set[int] = set()
        for v in face:
            if not _is_valid_index(v):
                return None
            if v in seen_in_face:
                return None
            if is_mapping:
                if v not in xyz:
                    return None
            else:
                if v < 0 or v >= xyz_len:
                    return None
            seen_in_face.add(v)
        face_list.append(face)
        used_vertices.update(seen_in_face)

    coords: dict[int, Point3D] = {}
    for v in used_vertices:
        try:
            pt = xyz[v]
            if len(pt) != 3:
                return None
            x, y, z = pt[0], pt[1], pt[2]
        except (TypeError, KeyError, IndexError):
            return None
        if not (_is_finite_number(x) and _is_finite_number(y) and _is_finite_number(z)):
            return None
        coords[v] = (float(x), float(y), float(z))

    return face_list, used_vertices, coords


def _analyze_tubular_topology(
    face_list: list[tuple[int, ...]],
    used_vertices: set[int],
) -> tuple[dict[Edge, list[int]], set[int], set[int]] | None:
    edge_faces: dict[Edge, list[int]] = {}
    vertex_faces: dict[int, list[int]] = {v: [] for v in used_vertices}
    face_vertex_edges: list[dict[int, tuple[Edge, Edge]]] = []

    for f_idx, face in enumerate(face_list):
        n = len(face)
        v_edges: dict[int, tuple[Edge, Edge]] = {}
        for i, v in enumerate(face):
            prev_v = face[i - 1]
            next_v = face[(i + 1) % n]
            e_prev = _edge_key(prev_v, v)
            e_next = _edge_key(v, next_v)
            v_edges[v] = (e_prev, e_next)
            vertex_faces[v].append(f_idx)

            # Register each undirected edge once per face (using v -> next_v).
            flist = edge_faces.setdefault(e_next, [])
            flist.append(f_idx)
            if len(flist) > 2:
                # Non-manifold edge (shared by more than 2 faces).
                return None
        face_vertex_edges.append(v_edges)

    # 1. Verify face group is a single edge-connected component.
    visited_faces = [False] * len(face_list)
    queue: deque[int] = deque([0])
    visited_faces[0] = True
    visited_count = 1
    while queue:
        f_idx = queue.popleft()
        face = face_list[f_idx]
        n = len(face)
        for i in range(n):
            e = _edge_key(face[i], face[(i + 1) % n])
            for nbr in edge_faces[e]:
                if not visited_faces[nbr]:
                    visited_faces[nbr] = True
                    visited_count += 1
                    queue.append(nbr)
    if visited_count != len(face_list):
        return None

    # 2. Verify vertex-manifoldness: incident faces at every vertex form 1 fan/umbrella.
    for v, flist in vertex_faces.items():
        if not flist:
            return None
        local_visited: set[int] = {flist[0]}
        v_queue: deque[int] = deque([flist[0]])
        while v_queue:
            f_idx = v_queue.popleft()
            e1, e2 = face_vertex_edges[f_idx][v]
            for e in (e1, e2):
                for nbr in edge_faces[e]:
                    if nbr not in local_visited:
                        local_visited.add(nbr)
                        v_queue.append(nbr)
        if len(local_visited) != len(flist):
            return None

    # 3. Extract boundary graph and verify exactly 2 vertex-disjoint simple closed loops.
    boundary_adj: dict[int, list[int]] = {}
    for (u, v), flist in edge_faces.items():
        if len(flist) == 1:
            boundary_adj.setdefault(u, []).append(v)
            boundary_adj.setdefault(v, []).append(u)

    if not boundary_adj:
        return None

    for neighbors in boundary_adj.values():
        if len(neighbors) != 2:
            return None

    loops: list[set[int]] = []
    seen_boundary: set[int] = set()
    for start in sorted(boundary_adj):
        if start in seen_boundary:
            continue
        loop: set[int] = set()
        stack = [start]
        seen_boundary.add(start)
        while stack:
            cur = stack.pop()
            loop.add(cur)
            for nxt in boundary_adj[cur]:
                if nxt not in seen_boundary:
                    seen_boundary.add(nxt)
                    stack.append(nxt)
        if len(loop) < 3:
            return None
        loops.append(loop)

    if len(loops) != 2:
        return None

    # 4. Verify tubular genus-0 topology via Euler characteristic:
    # A compact connected 2-manifold with 2 boundary loops has chi = 0 iff it is a cylinder/annulus.
    euler_chi = len(used_vertices) - len(edge_faces) + len(face_list)
    if euler_chi != 0:
        return None

    loops.sort(key=min)
    return edge_faces, loops[0], loops[1]


def _shortest_internal_seam(
    edge_faces: dict[Edge, list[int]],
    loop_a: set[int],
    loop_b: set[int],
    coords: dict[int, Point3D],
) -> set[Edge]:
    # Build internal-edge graph, forbidding chords whose endpoints lie on the same boundary loop.
    internal_adj: dict[int, list[tuple[int, float]]] = {}
    for (u, v), flist in edge_faces.items():
        if len(flist) != 2:
            continue
        if (u in loop_a and v in loop_a) or (u in loop_b and v in loop_b):
            continue
        weight = math.dist(coords[u], coords[v])
        if not math.isfinite(weight):
            return set()
        internal_adj.setdefault(u, []).append((v, weight))
        internal_adj.setdefault(v, []).append((u, weight))

    for neighbors in internal_adj.values():
        neighbors.sort(key=lambda item: item[0])

    # Multi-source Dijkstra from loop_a to loop_b minimizing (euclidean_length, hop_count).
    dist: dict[int, tuple[float, int]] = {}
    parent: dict[int, int] = {}
    heap: list[tuple[float, int, int]] = []

    for start in sorted(loop_a):
        dist[start] = (0.0, 0)
        heapq.heappush(heap, (0.0, 0, start))

    target: int | None = None
    while heap:
        cur_dist, cur_hops, u = heapq.heappop(heap)
        best = dist.get(u)
        if best is None or (cur_dist, cur_hops) > best:
            continue
        if u in loop_b:
            target = u
            break
        for v, weight in internal_adj.get(u, ()):
            if v in loop_a:
                continue
            next_dist = cur_dist + weight
            if not math.isfinite(next_dist):
                continue
            next_cost = (next_dist, cur_hops + 1)
            prev_cost = dist.get(v)
            if prev_cost is None or next_cost < prev_cost:
                dist[v] = next_cost
                parent[v] = u
                heapq.heappush(heap, (next_cost[0], next_cost[1], v))

    if target is None:
        return set()

    seam: set[Edge] = set()
    cur = target
    while cur in parent:
        prv = parent[cur]
        seam.add(_edge_key(prv, cur))
        cur = prv

    if cur not in loop_a or not seam:
        return set()

    return seam


def bridge(
    faces: Iterable[Sequence[int]],
    xyz: Sequence[Sequence[float]] | Mapping[int, Sequence[float]],
) -> set[Edge]:
    """Identify a tubular dual-boundary face group and find a short internal UV seam.

    Args:
        faces: Sequence of polygon vertex-index tuples belonging to a connected
            hard-edge-split face group.
        xyz: Vertex 3D coordinates accessible by vertex index.

    Returns:
        A set of sorted vertex index pairs ``(min(u, v), max(u, v))`` forming
        a shortest internal-edge seam between the two boundary loops, or an
        empty set if the face group is not a valid tubular dual-boundary mesh
        or no valid internal seam exists.
    """
    validated = _extract_valid_inputs(faces, xyz)
    if validated is None:
        return set()
    face_list, used_vertices, coords = validated

    topology = _analyze_tubular_topology(face_list, used_vertices)
    if topology is None:
        return set()
    edge_faces, loop_a, loop_b = topology

    return _shortest_internal_seam(edge_faces, loop_a, loop_b, coords)
