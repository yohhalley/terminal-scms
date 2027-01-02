"""Canonical D-133 Neo4j schema labels, relationship types, and idempotent DDL.

Scope (D-133, 21 Dec 2026):
- Current state + custody chain in Neo4j Community (TimescaleDB Historian holds temporal history).
- D-075 7-node set: Vessel, Visit, Container, CHE, Move, Delay, Process.
- SME Process model (#63): Move -[:PART_OF]-> ProcessStep -[:OF]-> Process.
- Composite node key "{reset_epoch}:{kind}:{id}" keeps scenario runs isolated
  inside a single Neo4j Community database (D-045).
"""
from __future__ import annotations

D133_CORE_LABELS: tuple[str, ...] = (
    "Vessel",
    "Visit",
    "Container",
    "CHE",
    "Move",
    "Delay",
    "Process",
)

D133_NODE_LABELS: tuple[str, ...] = D133_CORE_LABELS + ("ProcessStep",)

EDGE_TYPES: frozenset[str] = frozenset({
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
})

SCHEMA_STATEMENTS: tuple[str, ...] = (
    "CREATE CONSTRAINT vessel_key_unique IF NOT EXISTS FOR (n:Vessel) REQUIRE n.key IS UNIQUE",
    "CREATE CONSTRAINT visit_key_unique IF NOT EXISTS FOR (n:Visit) REQUIRE n.key IS UNIQUE",
    "CREATE CONSTRAINT container_key_unique IF NOT EXISTS FOR (n:Container) REQUIRE n.key IS UNIQUE",
    "CREATE CONSTRAINT che_key_unique IF NOT EXISTS FOR (n:CHE) REQUIRE n.key IS UNIQUE",
    "CREATE CONSTRAINT move_key_unique IF NOT EXISTS FOR (n:Move) REQUIRE n.key IS UNIQUE",
    "CREATE CONSTRAINT delay_key_unique IF NOT EXISTS FOR (n:Delay) REQUIRE n.key IS UNIQUE",
    "CREATE CONSTRAINT process_key_unique IF NOT EXISTS FOR (n:Process) REQUIRE n.key IS UNIQUE",
    "CREATE CONSTRAINT process_step_key_unique IF NOT EXISTS FOR (n:ProcessStep) REQUIRE n.key IS UNIQUE",
    "CREATE INDEX vessel_epoch_idx IF NOT EXISTS FOR (n:Vessel) ON (n.reset_epoch)",
    "CREATE INDEX visit_epoch_idx IF NOT EXISTS FOR (n:Visit) ON (n.reset_epoch, n.carrier_visit_id)",
    "CREATE INDEX container_epoch_idx IF NOT EXISTS FOR (n:Container) ON (n.reset_epoch, n.container_visit_id)",
    "CREATE INDEX container_epoch_number_idx IF NOT EXISTS FOR (n:Container) ON (n.reset_epoch, n.container_number)",
    "CREATE INDEX che_epoch_idx IF NOT EXISTS FOR (n:CHE) ON (n.reset_epoch, n.che_id)",
    "CREATE INDEX move_epoch_idx IF NOT EXISTS FOR (n:Move) ON (n.reset_epoch, n.container_visit_id)",
    "CREATE INDEX delay_epoch_idx IF NOT EXISTS FOR (n:Delay) ON (n.reset_epoch, n.category)",
    "CREATE INDEX process_epoch_idx IF NOT EXISTS FOR (n:Process) ON (n.reset_epoch, n.carrier_visit_id)",
    "CREATE INDEX process_step_epoch_idx IF NOT EXISTS FOR (n:ProcessStep) ON (n.reset_epoch, n.step_kind)",
)
