extends RefCounted

## D-157 road-following contract names and codes (design note rev 3, §4, §4.1, §5).
##
## THE ONLY PLACE that spells the D-157 metric names, the bootstrap flag keys,
## the gated scenario id, the command type and the failure reasons. The Backend
## Engineer agreed these names in writing (vault fe45c8e). To rename one,
## change it here only. Nothing else in the simulator spells these strings.

# Scenario gate (§5): bootstrap session.scenario_id, never SIMULATOR_SCENARIO_ID.
const ROAD_SCENARIO_ID := "import_2qc_v1"

# Bootstrap flag: projection.layout.truck_routing = {enabled, mode, version, allow_missing_routes}.
const BOOTSTRAP_TRUCK_ROUTING := "truck_routing"
const FLAG_ENABLED := "enabled"
const FLAG_MODE := "mode"
const FLAG_VERSION := "version"
const FLAG_MODE_ROAD := "road"
const FLAG_VERSION_SUPPORTED := 1
## ASSUMPTION to agree with Archer: staged deployment allows the computed fallback.
const FLAG_ALLOW_MISSING_ROUTES := "allow_missing_routes"

# TT execute_order_leg DCMD and the parking repositioning command.
const CMD_SOURCE_ROUTE_EDGES := "Command/SourceRouteEdges"
const CMD_DESTINATION_ROUTE_EDGES := "Command/DestinationRouteEdges"
const CMD_ROUTE_GRAPH_REVISION := "Command/RouteGraphRevision"

# Results.
const RESULT_ROUTE_SOURCE := "Command/Result/RouteSource"
const RESULT_ROUTE_FALLBACK := "Command/Result/RouteFallback"
const RESULT_ROUTE_DISTANCE_M := "Command/Result/RouteDistanceM"
## Slice 2: next node ahead on the interrupted route (cancel or D-056 skip).
const RESULT_STOP_NODE_CODE := "Command/Result/StopNodeCode"

# Parking repositioning command (agreed envelope, vault fe45c8e section 5).
const COMMAND_REPOSITION_TT := "reposition_tt"
const MOVEMENT_MODE_ROAD := "road"
const LANE_ROLE_THROUGH := "through"
const LANE_ROLE_QC_WORKING := "qc_working"
const LANE_ROLE_BLOCK_WORKING := "block_working"
const LANE_ROLE_PARKING := "parking"
const STUB_PARKING_NODES := ["PARK.01", "PARK.02", "PARK.03", "PARK.04", "PARK.05", "PARK.06"]

# Traffic and queue constants (design note rev 3, §1, §3, §8).
const FOLLOWING_DISTANCE_M := 20.0
const QC_LANE_CAPACITY := 2
const BLOCK_LANE_CAPACITY := 2
const PARKING_LANE_CAPACITY := 6
const RTG_CLEARANCE_M := 20.0
const ROAD_LOOP_M := 888.0
## Tractors with a 40 ft chassis are 16-17 m long; hold 20 m before a junction.
const JUNCTION_HOLD_M := 20.0
## Design rev 3 section 8: longest return to a QC through parking (BLOCK01 bay 9 -> QC01).
const W1_RETURN_VIA_PARKING_M := 646.1
const ROAD_WAIT_WARNING_S := 120

# Failure reasons (Command/Result/Reason on failed).
const REASON_ROUTE_INVALID := "route_invalid"
const REASON_ROUTE_MISSING := "route_missing"
const REASON_ROUTE_UNAVAILABLE := "route_unavailable"

# RouteSource / RouteFallback values.
const SOURCE_MINITOS := "minitos"
const SOURCE_GRAPH_FALLBACK := "graph_fallback"
const FALLBACK_ROUTE_MISSING := "route_missing"

const MAX_ROUTE_EDGES := 256
## A truck position or command coordinate matches a graph node within this distance.
const NODE_MATCH_TOLERANCE_M := 0.5
