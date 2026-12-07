from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from heapq import heappop, heappush

from .models import City, Road


@dataclass(frozen=True)
class Path:
    minutes: int
    meters: int
    roads: tuple[Road, ...]


@lru_cache(maxsize=16384)
def shortest_path(city: City, closed: frozenset[str], start: str, end: str) -> Path | None:
    if start == end:
        return Path(0, 0, ())
    adjacency: dict[str, list[Road]] = defaultdict(list)
    for road in city.roads:
        if road.id not in closed:
            adjacency[road.start].append(road)
    frontier: list[tuple[int, int, tuple[str, ...], str]] = [(0, 0, (), start)]
    by_id = {road.id: road for road in city.roads}
    visited: set[str] = set()
    while frontier:
        minutes, meters, road_ids, point = heappop(frontier)
        if point in visited:
            continue
        if point == end:
            return Path(minutes, meters, tuple(by_id[road_id] for road_id in road_ids))
        visited.add(point)
        for road in adjacency[point]:
            if road.end not in visited:
                heappush(
                    frontier,
                    (minutes + road.minutes, meters + road.meters, (*road_ids, road.id), road.end),
                )
    return None


def path_for(city: City, closed: list[str], start: str, end: str) -> Path | None:
    return shortest_path(city, frozenset(closed), start, end)
