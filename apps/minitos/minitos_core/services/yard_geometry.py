"""D-115: the one place that builds the drawable geometry of a yard grid.

Both consumers of yard geometry take it from here, so neither derives a pile
centre, an even-bay centre or an extent on its own:

* the layout-assets API (``StorageGridSummarySerializer``), which the Godot
  terminal sandbox reads, and
* the Site execution snapshot (``site_sync.build_execution_snapshot``), which
  OES publishes to the equipment console map.

``yard_grid_geometry(grid)`` returns ``{'piles': [...], 'even_bays': [...]}``.

``piles`` has one entry per ``Pile`` (the 20' cells on an ``ODD_NUMBERS`` grid).
``bay`` / ``row`` stay the physical indexes; ``bay_name`` / ``row_name`` are the
display labels (unpadded strings, e.g. ``"1"``, ``"3"`` ... ``"19"``).
``latitude`` / ``longitude`` are the stored WGS-84 centre written by
``yard_grid._pile_center``; ``length_m`` runs along the bay axis.

``even_bays`` has one entry per even label per row, only on an ``ODD_NUMBERS``
grid: a 40' address centred on the join of its two odd neighbours, spanning both
cells and the gap between them (``2 * pile_length_m + bay_spacing_m``, 12.516 m
with the import_v1 constants). They are not ``Pile`` rows (no id, no physical
``bay``) and carry no occupancy; paired 40' occupancy is POL-16. Layout only.
"""

from minitos_core.models import StorageGrid

PILE_FIELDS = ('bay_name', 'row_name', 'length_m', 'width_m')


def _label_int(text):
    try:
        return int(text)
    except (TypeError, ValueError):
        return None


def yard_grid_geometry(grid):
    """The ``{'piles': [...], 'even_bays': [...]}`` payload of ``grid``."""
    length = float(grid.pile_length_m)
    width = float(grid.pile_width_m)
    piles = sorted(grid.piles.all(), key=lambda pile: (pile.bay, pile.row))
    result = {'piles': [], 'even_bays': []}
    by_key = {}
    for pile in piles:
        by_key[(pile.bay, pile.row)] = pile
        result['piles'].append({
            'id': pile.pk,
            'storage_grid_id': grid.pk,
            'bay': pile.bay,
            'bay_name': pile.get_bay_name(),
            'row': pile.row,
            'row_name': pile.get_row_name(),
            'latitude': pile.latitude,
            'longitude': pile.longitude,
            'length_m': length,
            'width_m': width,
            'allows_20': pile.allows_20,
            'allows_40': pile.allows_40,
            'allows_45': pile.allows_45,
        })
    if grid.bay_naming != StorageGrid.ODD_NUMBERS:
        return result

    even_length = 2 * length + float(grid.bay_spacing_m)
    for (bay, row), left in sorted(by_key.items()):
        right = by_key.get((bay + 1, row))
        if right is None:
            continue
        if None in (left.latitude, left.longitude, right.latitude, right.longitude):
            continue
        first, second = left.get_bay_name(), right.get_bay_name()
        numbers = (_label_int(first), _label_int(second))
        if None in numbers:
            continue
        label = str((numbers[0] + numbers[1]) // 2)
        result['even_bays'].append({
            'storage_grid_id': grid.pk,
            'bay_name': label,
            'label': label,
            'row': row,
            'row_name': left.get_row_name(),
            'latitude': (left.latitude + right.latitude) / 2,
            'longitude': (left.longitude + right.longitude) / 2,
            'length_m': even_length,
            'width_m': width,
            'spans': [first, second],
            'allows_20': False,
            'allows_40': True,
            'allows_45': True,
        })
    return result
