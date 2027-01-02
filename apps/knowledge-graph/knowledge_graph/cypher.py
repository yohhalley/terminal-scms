"""Parameterized Cypher queries and input validators for Neo4j KG v1 (D-133).

All queries use Cypher parameters ($param) exclusively — never string interpolation
of user input or event payloads — and always scope by $reset_epoch.
"""
from __future__ import annotations

import base64
import binascii
import json
import re

RESET_EPOCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")

DEFAULT_MAX_NODES = 500
HARD_MAX_NODES = 2000
DEFAULT_MAX_EDGES = 1000
HARD_MAX_EDGES = 5000

SEARCH_MAX_MATCHES = 20
SEARCH_MAX_INPUT = 128
SEARCH_PARAMS = frozenset({"container_number", "reset_epoch"})
CONTAINER_NUMBER_RE = re.compile(r"[A-Z]{4}[0-9]{7}")


class InvalidContainerNumberError(ValueError):
    pass


def normalize_container_number(text: str) -> str:
    return "".join(ch for ch in text.upper() if not ch.isspace())


def validate_container_search_number(raw: str | None) -> str:
    message = "container_number must be 4 letters followed by 7 digits, at most 128 characters before normalising"
    if raw is None or len(raw) > SEARCH_MAX_INPUT:
        raise InvalidContainerNumberError(message)
    value = normalize_container_number(raw)
    if not CONTAINER_NUMBER_RE.fullmatch(value):
        raise InvalidContainerNumberError(message)
    return value


def validate_container_search_params(qs: dict[str, list[str]]) -> str:
    for key, values in qs.items():
        if key not in SEARCH_PARAMS:
            raise ValueError("Only container_number and reset_epoch parameters are allowed")
        if len(values) != 1:
            raise ValueError(f"{key} must be given only once")
    number = validate_container_search_number(
        qs["container_number"][0] if "container_number" in qs else None
    )
    if "reset_epoch" in qs:
        epoch = qs["reset_epoch"][0]
        if not RESET_EPOCH_RE.fullmatch(epoch):
            raise ValueError("reset_epoch must match ^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
    return number


def validate_reset_epoch(raw: str | None) -> str:
    value = raw or ""
    if not value or not RESET_EPOCH_RE.match(value):
        raise ValueError("reset_epoch must match ^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
    return value


def validate_positive_int(raw: str | int | None, *, name: str = "id") -> int:
    if raw is None or isinstance(raw, bool):
        raise ValueError(f"{name} must be a positive integer")
    text = str(raw).strip()
    if not text or not (text.isascii() and text.isdigit()):
        raise ValueError(f"{name} must be a positive integer")
    value = int(text)
    if value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


def validate_limit(raw: str | int | None, *, default: int, maximum: int) -> int:
    if raw is None or str(raw).strip() == "":
        return default
    value = validate_positive_int(raw, name="limit")
    if value > maximum:
        raise ValueError(f"limit must be between 1 and {maximum}")
    return value


def validate_bool(raw: str | None, *, default: bool = False) -> bool:
    if raw is None or raw.strip() == "":
        return default
    lowered = raw.strip().lower()
    if lowered in {"1", "true", "yes"}:
        return True
    if lowered in {"0", "false", "no"}:
        return False
    raise ValueError("boolean parameter must be true or false")


CLEAR_EPOCH_CYPHER = """
MATCH (n {reset_epoch: $reset_epoch})
DETACH DELETE n
"""

PRUNE_STALE_NODES_CYPHER = """
MATCH (n {reset_epoch: $reset_epoch})
WHERE NOT n.key IN $keep_keys
DETACH DELETE n
"""

PRUNE_ALL_EDGES_CYPHER = """
MATCH (a {reset_epoch: $reset_epoch})-[r]->(b {reset_epoch: $reset_epoch})
DELETE r
"""

UPSERT_VESSELS_CYPHER = """
UNWIND $rows AS row
MERGE (n:Vessel {key: row.key})
SET n += row, n.reset_epoch = $reset_epoch
"""

UPSERT_VISITS_CYPHER = """
UNWIND $rows AS row
MERGE (n:Visit {key: row.key})
SET n += row, n.reset_epoch = $reset_epoch
"""

UPSERT_CONTAINERS_CYPHER = """
UNWIND $rows AS row
MERGE (n:Container {key: row.key})
SET n += row, n.reset_epoch = $reset_epoch
"""

UPSERT_CHES_CYPHER = """
UNWIND $rows AS row
MERGE (n:CHE {key: row.key})
SET n += row, n.reset_epoch = $reset_epoch
"""

UPSERT_PROCESSES_CYPHER = """
UNWIND $rows AS row
MERGE (n:Process {key: row.key})
SET n += row, n.reset_epoch = $reset_epoch
"""

UPSERT_PROCESS_STEPS_CYPHER = """
UNWIND $rows AS row
MERGE (n:ProcessStep {key: row.key})
SET n += row, n.reset_epoch = $reset_epoch
"""

UPSERT_MOVES_CYPHER = """
UNWIND $rows AS row
MERGE (n:Move {key: row.key})
SET n += row, n.reset_epoch = $reset_epoch
"""

UPSERT_DELAYS_CYPHER = """
UNWIND $rows AS row
MERGE (n:Delay {key: row.key})
SET n += row, n.reset_epoch = $reset_epoch
"""

UPSERT_EDGES_CYPHER_BY_TYPE: dict[str, str] = {
    rel: (
        f"\nUNWIND $rows AS row\n"
        f"MATCH (a {{key: row.source, reset_epoch: $reset_epoch}})\n"
        f"MATCH (b {{key: row.target, reset_epoch: $reset_epoch}})\n"
        f"MERGE (a)-[r:{rel}]->(b)\n"
        f"SET r.reset_epoch = $reset_epoch\n"
    )
    for rel in (
        "OF_VESSEL",
        "ARRIVES_ON",
        "FOR_VISIT",
        "OF",
        "PART_OF",
        "FOR_CONTAINER",
        "PERFORMED_BY",
        "FROM_CHE",
        "TO_CHE",
        "NEXT_MOVE",
        "AT_CHE",
        "HAS_DELAY",
        "ON_STEP",
        "OWNED_BY",
        "CAUSED_BY",
    )
}

SUMMARY_NODES_CYPHER = """
MATCH (n {reset_epoch: $reset_epoch})
UNWIND labels(n) AS label
RETURN label, count(n) AS cnt
ORDER BY label
"""

SUMMARY_EDGES_CYPHER = """
MATCH (a {reset_epoch: $reset_epoch})-[r]->(b {reset_epoch: $reset_epoch})
RETURN count(r) AS cnt
"""

SUMMARY_DELAYS_CYPHER = """
MATCH (d:Delay {reset_epoch: $reset_epoch})
RETURN d.category AS category,
       d.cause AS cause,
       d.wait_cause_che_id AS wait_cause_che_id,
       d.wait_cause_che_name AS wait_cause_che_name,
       count(d) AS cnt,
       coalesce(sum(d.duration_ms), 0) AS total_duration_ms
ORDER BY total_duration_ms DESC, cnt DESC
"""

SUBGRAPH_NODES_CYPHER = """
MATCH (n {reset_epoch: $reset_epoch})
WHERE ($include_excluded = true OR NOT (n:Delay AND coalesce(n.excluded, false) = true))
  AND ($carrier_visit_id IS NULL OR n.carrier_visit_id = $carrier_visit_id OR n:CHE)
  AND ($container_visit_id IS NULL OR n.container_visit_id = $container_visit_id OR n:Vessel OR n:Visit OR n:Process OR n:ProcessStep OR n:CHE)
RETURN properties(n) AS props, head(labels(n)) AS label
ORDER BY n.key
LIMIT $limit_plus_one
"""

SUBGRAPH_EDGES_CYPHER = """
MATCH (a {reset_epoch: $reset_epoch})-[r]->(b {reset_epoch: $reset_epoch})
WHERE a.key IN $node_keys AND b.key IN $node_keys
RETURN a.key AS source, type(r) AS rel_type, b.key AS target
ORDER BY source, rel_type, target
LIMIT $limit_plus_one
"""

CONTAINER_DELAYS_CYPHER = """
MATCH (c:Container {reset_epoch: $reset_epoch, container_visit_id: $container_visit_id})
OPTIONAL MATCH (c)-[:HAS_DELAY]->(d:Delay {reset_epoch: $reset_epoch})
OPTIONAL MATCH (d)-[:ON_STEP]->(ps:ProcessStep {reset_epoch: $reset_epoch})
OPTIONAL MATCH (d)-[:OWNED_BY]->(owner:CHE {reset_epoch: $reset_epoch})
OPTIONAL MATCH (d)-[:CAUSED_BY]->(cause:CHE {reset_epoch: $reset_epoch})
RETURN properties(c) AS container,
       properties(d) AS delay,
       ps.step_kind AS process_step,
       owner.che_name AS owner_che_name,
       cause.che_name AS cause_che_name
ORDER BY coalesce(d.duration_ms, 0) DESC, d.start_sim_time_ms ASC
"""

CONTAINER_CUSTODY_CYPHER = """
MATCH (c:Container {reset_epoch: $reset_epoch, container_visit_id: $container_visit_id})
OPTIONAL MATCH (c)-[:ARRIVES_ON]->(v:Visit {reset_epoch: $reset_epoch})
OPTIONAL MATCH (v)-[:OF_VESSEL]->(vs:Vessel {reset_epoch: $reset_epoch})
OPTIONAL MATCH (c)-[:AT_CHE]->(at_che:CHE {reset_epoch: $reset_epoch})
OPTIONAL MATCH (m:Move {reset_epoch: $reset_epoch, container_visit_id: $container_visit_id})
OPTIONAL MATCH (m)-[:PART_OF]->(ps:ProcessStep {reset_epoch: $reset_epoch})
OPTIONAL MATCH (ps)-[:OF]->(p:Process {reset_epoch: $reset_epoch})
OPTIONAL MATCH (m)-[:FROM_CHE]->(fc:CHE {reset_epoch: $reset_epoch})
OPTIONAL MATCH (m)-[:TO_CHE]->(tc:CHE {reset_epoch: $reset_epoch})
RETURN properties(c) AS container,
       properties(v) AS visit,
       properties(vs) AS vessel,
       properties(at_che) AS current_che,
       properties(m) AS move,
       ps.step_kind AS process_step,
       p.process_type AS process_type,
       fc.che_name AS from_che_name,
       tc.che_name AS to_che_name
ORDER BY coalesce(m.sim_time_ms, 0) ASC, m.occurred_at ASC, m.leg_id ASC
"""

CONTAINER_SEARCH_CYPHER = """
MATCH (c:Container {reset_epoch: $reset_epoch, container_number: $container_number})
RETURN c.key AS key,
       c.container_number AS container_number,
       c.container_visit_id AS container_visit_id,
       c.carrier_visit_id AS carrier_visit_id,
       c.status AS status
ORDER BY c.key ASC
LIMIT $limit_plus_one
"""


# --- Neighbourhood endpoint -------------------------------------------------

NEIGHBOURHOOD_PARAMS = frozenset({
    "node", "depth", "max_nodes", "cursor", "reset_epoch", "include_excluded",
})
NEIGHBOURHOOD_DEFAULT_DEPTH = 1
NEIGHBOURHOOD_MAX_DEPTH = 2
NEIGHBOURHOOD_DEFAULT_NODES = 50
NEIGHBOURHOOD_HARD_MAX_NODES = 150
NEIGHBOURHOOD_MAX_EDGES = 300
NEIGHBOURHOOD_MAX_CURSOR = 2048
NEIGHBOURHOOD_MAX_KEY = 512
NEIGHBOURHOOD_CURSOR_VERSION = 1
_CURSOR_FIELDS = frozenset({
    "v", "reset_epoch", "root", "depth", "include_excluded", "max_nodes", "last",
})
_CURSOR_RE = re.compile(r"[A-Za-z0-9_-]+")
_POSITIVE_INT_RE = re.compile(r"[0-9]+")


class NeighbourhoodError(ValueError):
    """A neighbourhood request error carrying its HTTP status and reason code."""

    def __init__(self, message: str, reason: str, status: int = 400) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


def _nb_error(message: str, reason: str, status: int = 400) -> NeighbourhoodError:
    return NeighbourhoodError(message, reason, status)


def check_neighbourhood_params(qs: dict[str, list[str]]) -> None:
    for key, values in qs.items():
        if key not in NEIGHBOURHOOD_PARAMS:
            raise _nb_error(
                "Only node, depth, max_nodes, cursor, reset_epoch and include_excluded parameters are allowed",
                "bad_request",
            )
        if len(values) != 1:
            raise _nb_error(f"{key} must be given only once", "bad_request")


def _nb_positive_int(raw: str, reason: str, name: str) -> int:
    if not _POSITIVE_INT_RE.fullmatch(raw) or int(raw) <= 0:
        raise _nb_error(f"{name} must be a positive integer", reason)
    return int(raw)


def parse_neighbourhood_depth(raw: str | None) -> int:
    if raw is None:
        return NEIGHBOURHOOD_DEFAULT_DEPTH
    return min(_nb_positive_int(raw, "invalid_depth", "depth"), NEIGHBOURHOOD_MAX_DEPTH)


def parse_neighbourhood_max_nodes(raw: str | None) -> int:
    if raw is None:
        return NEIGHBOURHOOD_DEFAULT_NODES
    return min(_nb_positive_int(raw, "invalid_max_nodes", "max_nodes"), NEIGHBOURHOOD_HARD_MAX_NODES)


def parse_neighbourhood_include_excluded(raw: str | None) -> bool:
    if raw is None:
        return False
    try:
        if raw.strip() == "":
            raise ValueError
        return validate_bool(raw)
    except ValueError:
        raise _nb_error("include_excluded must be true or false", "bad_request") from None


def decode_neighbourhood_cursor(raw: str) -> dict:
    message = "cursor is malformed, too long, or does not match the request"
    if not raw or len(raw) > NEIGHBOURHOOD_MAX_CURSOR or not _CURSOR_RE.fullmatch(raw):
        raise _nb_error(message, "invalid_cursor")
    try:
        data = base64.b64decode(raw + "=" * (-len(raw) % 4), altchars=b"-_", validate=True)
        obj = json.loads(data.decode("utf-8"))
    except (binascii.Error, ValueError, UnicodeDecodeError):
        raise _nb_error(message, "invalid_cursor") from None
    if not isinstance(obj, dict) or set(obj) != _CURSOR_FIELDS:
        raise _nb_error(message, "invalid_cursor")

    def is_int(value) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)

    last = obj["last"]
    if (
        not is_int(obj["v"]) or obj["v"] != NEIGHBOURHOOD_CURSOR_VERSION
        or not isinstance(obj["reset_epoch"], str) or not RESET_EPOCH_RE.fullmatch(obj["reset_epoch"])
        or not isinstance(obj["root"], str) or not obj["root"] or len(obj["root"]) > NEIGHBOURHOOD_MAX_KEY
        or not is_int(obj["depth"]) or not 1 <= obj["depth"] <= NEIGHBOURHOOD_MAX_DEPTH
        or not isinstance(obj["include_excluded"], bool)
        or not is_int(obj["max_nodes"]) or not 1 <= obj["max_nodes"] <= NEIGHBOURHOOD_HARD_MAX_NODES
        or not isinstance(last, list) or len(last) != 2
        or not is_int(last[0]) or last[0] < 0
        or not isinstance(last[1], str) or not last[1] or len(last[1]) > NEIGHBOURHOOD_MAX_KEY
    ):
        raise _nb_error(message, "invalid_cursor")
    prefix = obj["reset_epoch"] + ":"
    if not obj["root"].startswith(prefix) or not last[1].startswith(prefix):
        raise _nb_error(message, "invalid_cursor")
    return obj


def encode_neighbourhood_cursor(
    *, reset_epoch: str, root: str, depth: int, include_excluded: bool, max_nodes: int, last: tuple[int, str]
) -> str:
    obj = {
        "v": NEIGHBOURHOOD_CURSOR_VERSION,
        "reset_epoch": reset_epoch,
        "root": root,
        "depth": depth,
        "include_excluded": include_excluded,
        "max_nodes": max_nodes,
        "last": [last[0], last[1]],
    }
    raw = json.dumps(obj, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def validate_neighbourhood_node(raw: str | None, epoch: str) -> str:
    message = "node must be a key of the resolved reset_epoch, at most 512 characters"
    if raw is None or raw == "" or len(raw) > NEIGHBOURHOOD_MAX_KEY:
        raise _nb_error(message, "invalid_node")
    prefix = epoch + ":"
    if not raw.startswith(prefix):
        raise _nb_error(message, "invalid_node")
    kind, sep, ident = raw[len(prefix):].partition(":")
    if not sep or not kind or not ident:
        raise _nb_error(message, "invalid_node")
    return raw


def check_neighbourhood_cursor_binding(
    cursor: dict, *, reset_epoch: str, root: str, depth: int, include_excluded: bool, max_nodes: int
) -> tuple[int, str]:
    if (
        cursor["reset_epoch"] != reset_epoch
        or cursor["root"] != root
        or cursor["depth"] != depth
        or cursor["include_excluded"] != include_excluded
        or cursor["max_nodes"] != max_nodes
        or cursor["last"][0] > depth
    ):
        raise _nb_error("cursor is malformed, too long, or does not match the request", "invalid_cursor")
    return int(cursor["last"][0]), str(cursor["last"][1])


NEIGHBOURHOOD_ROOT_CYPHER = """
// neighbourhood_root
MATCH (root {key: $root, reset_epoch: $reset_epoch})
WHERE root.reset_epoch = $reset_epoch
RETURN properties(root) AS props, head(labels(root)) AS label
LIMIT 1
"""

NEIGHBOURHOOD_ADJACENT_CYPHER = """
// neighbourhood_adjacent
MATCH (a {reset_epoch: $reset_epoch})-[r]-(b {reset_epoch: $reset_epoch})
WHERE a.key IN $frontier
  AND a.reset_epoch = $reset_epoch
  AND b.reset_epoch = $reset_epoch
  AND r.reset_epoch = $reset_epoch
RETURN DISTINCT b.key AS key, properties(b) AS props, head(labels(b)) AS label
"""

NEIGHBOURHOOD_EDGES_CYPHER = """
// neighbourhood_edges
MATCH (a {reset_epoch: $reset_epoch})-[r]->(b {reset_epoch: $reset_epoch})
WHERE a.key IN $node_keys AND b.key IN $node_keys
  AND a.reset_epoch = $reset_epoch
  AND b.reset_epoch = $reset_epoch
  AND r.reset_epoch = $reset_epoch
RETURN a.key AS source, type(r) AS rel_type, b.key AS target
"""
