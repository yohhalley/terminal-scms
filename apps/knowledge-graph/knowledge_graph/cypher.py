"""Parameterized Cypher queries and input validators for Neo4j KG v1 (D-133).

All queries use Cypher parameters ($param) exclusively — never string interpolation
of user input or event payloads — and always scope by $reset_epoch.
"""
from __future__ import annotations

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
