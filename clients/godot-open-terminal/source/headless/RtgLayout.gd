extends RefCounted

## D-152 / T-RTG & S4: pure, static yard-slot parser, bay-step calculator
## (honouring storage_grid.bay_naming / initial_bay with PR #208 label-inference
## fallback), and bootstrap layout geometry reader for RTG reported position and
## worst-case timing bounds.

const SpreaderModel = preload("res://source/headless/SpreaderModel.gd")

const NAMING_NUMBERS := "1,2,3..."
const NAMING_ODD_NUMBERS := "1,3,5..."
const NAMING_LETTERS := "A,B,C..."


## Parses a yard slot code matching PR #208 rtg_oee.parse_yard_slot_code:
## "BLOCK01.5.1.01" (dot) or "BLOCK01-03-02-1" (dash).
## Strict 4 parts, block is [A-Za-z][A-Za-z0-9]*, numeric row >= 1 and
## tier >= 1. Lane ("TL"), dummy ("DUMMY") and malformed codes return {}
## so the caller treats bay/slot as unreadable.
static func parse_yard_slot_code(code: String) -> Dictionary:
	var cleaned = code.strip_edges()
	if cleaned.is_empty():
		return {}
	var parts: PackedStringArray
	if cleaned.contains(".") and not cleaned.contains("-"):
		parts = cleaned.split(".")
	elif cleaned.contains("-") and not cleaned.contains("."):
		parts = cleaned.split("-")
	else:
		return {}
	if parts.size() != 4:
		return {}
	var block = parts[0].strip_edges()
	var bay_label = parts[1].strip_edges()
	var row_text = parts[2].strip_edges()
	var tier_text = parts[3].strip_edges()
	if block.is_empty() or bay_label.is_empty():
		return {}
	if not _valid_slot_block(parts[0]):
		return {}
	var bay_upper = bay_label.to_upper()
	if bay_upper == "TL" or bay_upper == "DUMMY":
		return {}
	if not row_text.is_valid_int() or not tier_text.is_valid_int():
		return {}
	var row = int(row_text)
	var tier = int(tier_text)
	if row < 1 or tier < 1:
		return {}
	return {
		"block": block,
		"bay_label": bay_label,
		"row": row,
		"tier": tier,
	}


## OES rtg_oee.parse_yard_slot_code: [A-Za-z][A-Za-z0-9]*.
static func _valid_slot_block(block: String) -> bool:
	for i in range(block.length()):
		var c = block.unicode_at(i)
		var letter = (c >= 65 and c <= 90) or (c >= 97 and c <= 122)
		var digit = c >= 48 and c <= 57
		if not letter and not (i > 0 and digit):
			return false
	return not block.is_empty()


## Validates Command/BlockMaxTier (S4). Accepts integral numbers >= 1.
## Returns {"ok": bool, "value": int, "absent": bool}.
## Absent -> ok=true, value=3, absent=true.
## Invalid (0, negative, fractional, non-numeric, numeric strings, bool) -> ok=false, value=3.
static func parse_block_max_tier(has_key: bool, raw) -> Dictionary:
	if not has_key or raw == null:
		return {"ok": true, "value": SpreaderModel.RTG_MAX_BLOCK_TIERS, "absent": true}
	if typeof(raw) == TYPE_BOOL:
		return {"ok": false, "value": SpreaderModel.RTG_MAX_BLOCK_TIERS, "absent": false}
	if typeof(raw) == TYPE_INT:
		if int(raw) >= 1:
			return {"ok": true, "value": int(raw), "absent": false}
		return {"ok": false, "value": SpreaderModel.RTG_MAX_BLOCK_TIERS, "absent": false}
	if typeof(raw) == TYPE_FLOAT:
		var f = float(raw)
		if not is_nan(f) and not is_inf(f) and is_equal_approx(f, floor(f)) and int(round(f)) >= 1:
			return {"ok": true, "value": int(round(f)), "absent": false}
		return {"ok": false, "value": SpreaderModel.RTG_MAX_BLOCK_TIERS, "absent": false}
	return {"ok": false, "value": SpreaderModel.RTG_MAX_BLOCK_TIERS, "absent": false}


static func _ascii_letters_index(text: String) -> int:
	var cleaned = text.strip_edges().to_upper()
	if cleaned.is_empty():
		return -1
	var index = 0
	for i in range(cleaned.length()):
		var c = cleaned.unicode_at(i)
		if c < 65 or c > 90:
			return -1
		index = index * 26 + (c - 64)
	return index


static func _positive_int(text: String) -> int:
	var cleaned = text.strip_edges()
	if cleaned.is_empty() or not cleaned.is_valid_int():
		return -1
	var val = int(cleaned)
	return val if val >= 1 else -1


## Physical bay position along the block for a label under explicit bay_naming,
## honouring initial_bay (MiniTOS Pile.get_bay_name). Returns -1.0 if unreadable.
## On ODD_NUMBERS, an even 40 ft label sits halfway between its two odd
## neighbours (D-115, yard_geometry.py), giving a half-integer position (x.5).
static func bay_position_for_naming(label: String, bay_naming: String, initial_bay: String = "1") -> float:
	var naming = bay_naming.strip_edges()
	var init_text = initial_bay.strip_edges()
	if init_text.is_empty():
		init_text = "1"
	if naming == NAMING_LETTERS:
		var idx = _ascii_letters_index(label)
		if idx < 1:
			return -1.0
		var init_idx = _ascii_letters_index(init_text)
		if init_idx < 1:
			init_idx = 1
		return float(idx - init_idx + 1)
	if naming == NAMING_NUMBERS:
		var val = _positive_int(label)
		if val < 1:
			return -1.0
		var init_val = _positive_int(init_text)
		if init_val < 1:
			init_val = 1
		return float(val - init_val + 1)
	if naming == NAMING_ODD_NUMBERS:
		var val = _positive_int(label)
		if val < 1:
			return -1.0
		var init_val = _positive_int(init_text)
		if init_val < 1:
			init_val = 1
		return float(val - init_val) / 2.0 + 1.0
	return -1.0


## Bay steps between prev_label and curr_label.
## Uses grid.bay_naming + grid.initial_bay when present; falls back to PR #208
## label inference when bay_naming is missing or unrecognised.
## Returns >= 0.0 (may be 0.5, 1.5, ... for even 40 ft bays on ODD_NUMBERS),
## or -1.0 when unknown.
static func bay_steps(prev_label: String, curr_label: String, grid: Dictionary = {}) -> float:
	var a_text = prev_label.strip_edges()
	var b_text = curr_label.strip_edges()
	if a_text.is_empty() or b_text.is_empty():
		return -1.0
	var naming = str(grid.get("bay_naming", "")).strip_edges()
	if naming == NAMING_NUMBERS or naming == NAMING_ODD_NUMBERS or naming == NAMING_LETTERS:
		var initial_bay = str(grid.get("initial_bay", "1")).strip_edges()
		var pos_a = bay_position_for_naming(a_text, naming, initial_bay)
		var pos_b = bay_position_for_naming(b_text, naming, initial_bay)
		if pos_a < 0.0 or pos_b < 0.0:
			return -1.0
		return absf(pos_a - pos_b)
	# Fallback: PR #208 label inference (rtg_oee.bay_steps).
	var a_int = _positive_int(a_text)
	var b_int = _positive_int(b_text)
	if a_int >= 1 and b_int >= 1:
		if a_int % 2 == 0 or b_int % 2 == 0:
			return float(abs(a_int - b_int))
		return float(abs((a_int + 1) / 2 - (b_int + 1) / 2))
	var a_let = _ascii_letters_index(a_text)
	var b_let = _ascii_letters_index(b_text)
	if a_let >= 1 and b_let >= 1:
		return float(abs(a_let - b_let))
	return -1.0


## Extracts RTG block metadata and bay-axis geometry from bootstrap
## projection.layout (storage_grids, piles, even_bays, assets).
## Returns {"blocks": {block_code: {...}}}.
static func from_projection(projection: Dictionary) -> Dictionary:
	var layout: Dictionary = projection.get("layout", {})
	if layout.is_empty():
		return {"blocks": {}}
	var asset_code_by_id := {}
	for asset in layout.get("assets", []):
		if asset is Dictionary:
			var aid = int(asset.get("id", 0))
			var code = str(asset.get("code", "")).strip_edges()
			if aid > 0 and not code.is_empty():
				asset_code_by_id[aid] = code

	var blocks := {}
	var block_by_grid_id := {}
	for grid in layout.get("storage_grids", []):
		if not grid is Dictionary:
			continue
		var gid = int(grid.get("id", 0))
		var code = str(grid.get("name", "")).strip_edges()
		if code.is_empty():
			code = str(asset_code_by_id.get(int(grid.get("layout_asset_id", 0)), "")).strip_edges()
		if code.is_empty():
			continue
		var entry := {
			"id": gid,
			"code": code,
			"max_bays": maxi(1, int(grid.get("max_bays", 1))),
			"max_rows": maxi(1, int(grid.get("max_rows", 1))),
			"max_tier": maxi(1, int(SpreaderModel.RTG_MAX_BLOCK_TIERS if grid.get("max_tier") == null else grid["max_tier"])),
			"bay_naming": str(grid.get("bay_naming", "")).strip_edges(),
			"initial_bay": str(grid.get("initial_bay", "1")).strip_edges(),
			"bay_order": str(grid.get("bay_order", "forward")).strip_edges(),
			"bays": {},
			"axis_ready": false,
			"axis_ux": 1.0,
			"axis_uy": 0.0,
			"axis_cos_lat": 1.0,
		}
		blocks[code] = entry
		if gid > 0:
			block_by_grid_id[gid] = code

	# Accumulate pile centres per (block, bay_name).
	var accum := {}  # block -> bay_label -> {"lat": sum, "lon": sum, "n": count, "phys": bay}
	for pile in layout.get("piles", []):
		if not pile is Dictionary:
			continue
		var gid = int(pile.get("storage_grid_id", 0))
		if not block_by_grid_id.has(gid):
			continue
		if pile.get("latitude") == null or pile.get("longitude") == null:
			continue
		var code = str(block_by_grid_id[gid])
		var bay_name = str(pile.get("bay_name", "")).strip_edges()
		if bay_name.is_empty():
			bay_name = str(pile.get("bay", "")).strip_edges()
		if bay_name.is_empty():
			continue
		if not accum.has(code):
			accum[code] = {}
		var by_bay: Dictionary = accum[code]
		if not by_bay.has(bay_name):
			by_bay[bay_name] = {"lat": 0.0, "lon": 0.0, "n": 0, "phys": int(pile.get("bay", 0))}
		var bucket: Dictionary = by_bay[bay_name]
		bucket["lat"] = float(bucket["lat"]) + float(pile["latitude"])
		bucket["lon"] = float(bucket["lon"]) + float(pile["longitude"])
		bucket["n"] = int(bucket["n"]) + 1

	# Accumulate even_bays (D-115 40 ft addresses) per (block, bay_name).
	var even_accum := {}
	for eb in layout.get("even_bays", []):
		if not eb is Dictionary:
			continue
		var gid = int(eb.get("storage_grid_id", 0))
		if not block_by_grid_id.has(gid):
			continue
		if eb.get("latitude") == null or eb.get("longitude") == null:
			continue
		var code = str(block_by_grid_id[gid])
		var bay_name = str(eb.get("bay_name", eb.get("label", ""))).strip_edges()
		if bay_name.is_empty():
			continue
		if not even_accum.has(code):
			even_accum[code] = {}
		var by_bay: Dictionary = even_accum[code]
		if not by_bay.has(bay_name):
			by_bay[bay_name] = {"lat": 0.0, "lon": 0.0, "n": 0}
		var bucket: Dictionary = by_bay[bay_name]
		bucket["lat"] = float(bucket["lat"]) + float(eb["latitude"])
		bucket["lon"] = float(bucket["lon"]) + float(eb["longitude"])
		bucket["n"] = int(bucket["n"]) + 1

	for code in blocks.keys():
		var block: Dictionary = blocks[code]
		var bays := {}
		var min_phys = 2147483647
		var max_phys = -2147483648
		var min_pt := {}
		var max_pt := {}
		var by_bay: Dictionary = accum.get(code, {})
		for bay_name in by_bay.keys():
			var b: Dictionary = by_bay[bay_name]
			var n = int(b["n"])
			if n <= 0:
				continue
			var pt := {
				"latitude": float(b["lat"]) / float(n),
				"longitude": float(b["lon"]) / float(n),
			}
			bays[bay_name] = pt
			var phys = int(b["phys"])
			if phys < min_phys:
				min_phys = phys
				min_pt = pt
			if phys > max_phys:
				max_phys = phys
				max_pt = pt
		var even_by_bay: Dictionary = even_accum.get(code, {})
		for bay_name in even_by_bay.keys():
			if bays.has(bay_name):
				continue
			var b: Dictionary = even_by_bay[bay_name]
			var n = int(b["n"])
			if n <= 0:
				continue
			bays[bay_name] = {
				"latitude": float(b["lat"]) / float(n),
				"longitude": float(b["lon"]) / float(n),
			}
		block["bays"] = bays
		if not min_pt.is_empty() and not max_pt.is_empty() and min_phys != max_phys:
			var mid_lat = (float(min_pt.latitude) + float(max_pt.latitude)) * 0.5
			var cos_lat = maxf(cos(deg_to_rad(mid_lat)), 0.01)
			var dx = (float(max_pt.longitude) - float(min_pt.longitude)) * cos_lat
			var dy = float(max_pt.latitude) - float(min_pt.latitude)
			var length = sqrt(dx * dx + dy * dy)
			if length > 1e-12:
				block["axis_ready"] = true
				block["axis_ux"] = dx / length
				block["axis_uy"] = dy / length
				block["axis_cos_lat"] = cos_lat
		blocks[code] = block

	return {"blocks": blocks}


## Looks up the bay centre for (block_code, bay_label), including an even 40 ft
## bay midpoint fallback from neighbouring odd piles when layout.even_bays is
## absent (D-115, yard_geometry.py).
static func bay_centre(rtg_layout: Dictionary, block_code: String, bay_label: String) -> Dictionary:
	var blocks: Dictionary = rtg_layout.get("blocks", {})
	if not blocks.has(block_code):
		return {}
	return _bay_centre(blocks[block_code], bay_label)


static func _bay_centre(block: Dictionary, bay_label: String) -> Dictionary:
	var bays: Dictionary = block.get("bays", {})
	var key = bay_label.strip_edges()
	if bays.has(key):
		return bays[key]
	# Unpadded numeric match (e.g. "05" -> "5")
	var val = _positive_int(key)
	if val >= 1:
		var unpadded = str(val)
		if bays.has(unpadded):
			return bays[unpadded]
		# Even 40 ft label on ODD_NUMBERS: midpoint of (val - 1) and (val + 1).
		if str(block.get("bay_naming", "")) == NAMING_ODD_NUMBERS and val >= 2:
			var left_key = str(val - 1)
			var right_key = str(val + 1)
			if bays.has(left_key) and bays.has(right_key):
				var left_pt: Dictionary = bays[left_key]
				var right_pt: Dictionary = bays[right_key]
				return {
					"latitude": (float(left_pt.latitude) + float(right_pt.latitude)) * 0.5,
					"longitude": (float(left_pt.longitude) + float(right_pt.longitude)) * 0.5,
				}
	return {}


## Computes the RTG reported (latitude, longitude) for target bay_label along
## the block's bay axis, keeping the RTG's bootstrap lateral (row) position.
## Returns {"latitude": float, "longitude": float} or {} if the bay is unknown.
static func bay_target_lat_lon(
	rtg_layout: Dictionary,
	block_code: String,
	bay_label: String,
	anchor_lat: float,
	anchor_lon: float
) -> Dictionary:
	var blocks: Dictionary = rtg_layout.get("blocks", {})
	if not blocks.has(block_code):
		return {}
	var block: Dictionary = blocks[block_code]
	var centre = _bay_centre(block, bay_label)
	if centre.is_empty():
		return {}
	if not bool(block.get("axis_ready", false)):
		return {
			"latitude": float(centre.latitude),
			"longitude": float(centre.longitude),
		}
	var cos_lat = float(block.get("axis_cos_lat", 1.0))
	var ux = float(block.get("axis_ux", 1.0))
	var uy = float(block.get("axis_uy", 0.0))
	var dx = (float(centre.longitude) - anchor_lon) * cos_lat
	var dy = float(centre.latitude) - anchor_lat
	var proj = dx * ux + dy * uy
	return {
		"latitude": anchor_lat + proj * uy,
		"longitude": anchor_lon + (proj * ux) / cos_lat,
	}
