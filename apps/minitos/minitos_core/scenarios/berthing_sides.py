"""Scenario-defined berthing side (follow-up to PR #242).

The scenarios are Python modules, so the narrowest additive place for a
per-visit berthing side is an optional module attribute::

    BERTHING_SIDES = {'V001': 'starboard'}   # visit name -> 'port' | 'starboard'

A visit that is not listed keeps the default, port. reset_scenario may also
pass berthing_sides (scenario_reset --side-alongside), which overrides the
scenario definition for the visits it names. The resolved sides are validated
before anything is wiped and are visible to the seed through a context
variable, so the seed functions keep their signature.
"""

import contextvars
from collections.abc import Mapping

SIDES = ('port', 'starboard')
DEFAULT_SIDE = 'port'

_active = contextvars.ContextVar('scenario_berthing_sides', default=None)


def _check(sides, source, visit_names):
    if sides is None:
        return {}
    if not isinstance(sides, Mapping):
        raise ValueError(f'{source} must map visit names to "port" or "starboard" (got {sides!r}).')
    checked = {}
    for name, side in sides.items():
        if not isinstance(side, str) or side not in SIDES:
            raise ValueError(
                f'{source}: berthing side of visit {name!r} must be "port" or "starboard" (got {side!r}).'
            )
        if name not in visit_names:
            known = ', '.join(sorted(visit_names))
            raise ValueError(f'{source}: unknown visit {name!r}. Visits of this scenario: {known}.')
        checked[name] = side
    return checked


def resolve_berthing_sides(scenario, override=None):
    """Return {visit name: side} for the scenario: its BERTHING_SIDES, with
    override taking precedence per visit. Raises ValueError on bad input."""
    visit_names = {scenario.VISIT_NAME}
    sides = dict.fromkeys(visit_names, DEFAULT_SIDE)
    sides.update(_check(
        getattr(scenario, 'BERTHING_SIDES', None), f'{scenario.NAME} BERTHING_SIDES', visit_names,
    ))
    sides.update(_check(override, 'berthing_sides', visit_names))
    return sides


def activate(sides):
    return _active.set(dict(sides))


def deactivate(token):
    _active.reset(token)


def seeded_side(visit_name):
    """Side the running scenario reset seeds for visit_name (port outside a reset)."""
    sides = _active.get()
    if not sides:
        return DEFAULT_SIDE
    return sides.get(visit_name, DEFAULT_SIDE)
