import hashlib
import json
import math
import uuid
from datetime import date, datetime
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.text import slugify

from minitos_core import models as domain
from minitos_core.services.reset_epoch import stamp as stamp_reset_epoch
from minitos_core.services.yard_geometry import PILE_FIELDS, yard_grid_geometry


DEFAULT_ENTERPRISE_CODE = 'terminal-velocity'
DEFAULT_ENTERPRISE_NAME = 'Terminal Velocity'
SNAPSHOT_SCHEMA = 'scms.site.execution-snapshot.v1'
EXECUTION_CONTEXT_SCHEMA = 'scms.site.execution-context.v1'


def _topic_root(site):
    root = getattr(settings, 'SITE_UNS_ROOT', 'scms/v2').strip('/')
    return f'{root}/{site.enterprise.code}/{site.code}'


def _event_payload(site, schema, event_id, data):
    payload = {
        'schema': schema,
        'event_id': str(event_id),
        'occurred_at': timezone.now().isoformat(),
        'enterprise': {
            'id': str(site.enterprise_id),
            'code': site.enterprise.code,
            'name': site.enterprise.name,
        },
        'site': {
            'id': str(site.pk),
            'code': site.code,
            'name': site.location.name,
            'source_location_id': site.location_id,
            'location_type': site.location.location_type,
        },
        'data': data,
    }
    # QA M2: fence the envelope to the current scenario run (no-op outside one).
    return stamp_reset_epoch(payload)


def _available_site_code(enterprise, location):
    base = slugify(location.name)[:70] or f'site-{location.pk}'
    candidate = base
    suffix = 2
    while domain.Site.objects.filter(enterprise=enterprise, code=candidate).exists():
        candidate = f'{base[:74]}-{suffix}'
        suffix += 1
    return candidate


def _emit_site_created(site):
    event_id = uuid.uuid4()
    schema = 'scms.site.created.v1'
    domain.IntegrationOutbox.objects.create(
        event_id=event_id,
        topic=f'{_topic_root(site)}/tos/site/created',
        schema=schema,
        payload=_event_payload(
            site,
            schema,
            event_id,
            {
                'lifecycle_status': site.lifecycle_status,
                'configuration_revision': site.configuration_revision,
                'simulation_enabled': site.simulation_enabled,
            },
        ),
    )


@transaction.atomic
def create_site(*, enterprise, location, code=None, simulation_enabled=True):
    if location.location_type not in {domain.Location.TL, domain.Location.ID}:
        raise ValidationError('Only terminal and inland-depot Locations can become Sites.')
    site = domain.Site.objects.create(
        enterprise=enterprise,
        location=location,
        code=code or _available_site_code(enterprise, location),
        simulation_enabled=simulation_enabled,
    )
    _emit_site_created(site)
    return site


@transaction.atomic
def ensure_site_for_location(location, *, emit_event=True):
    if location.location_type not in {domain.Location.TL, domain.Location.ID}:
        raise ValidationError('Only terminal and inland-depot Locations can become Sites.')
    enterprise, _ = domain.Enterprise.objects.get_or_create(
        code=DEFAULT_ENTERPRISE_CODE,
        defaults={'name': DEFAULT_ENTERPRISE_NAME},
    )
    site = domain.Site.objects.filter(location=location).first()
    if site:
        return site, False
    site = domain.Site.objects.create(
        enterprise=enterprise, location=location, code=_available_site_code(enterprise, location),
    )
    if emit_event:
        _emit_site_created(site)
    return site, True


def _json_value(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (Decimal, uuid.UUID)):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    return value


def _rows(queryset):
    result = []
    for instance in queryset:
        row = {}
        for field in instance._meta.concrete_fields:
            row[field.attname] = _json_value(getattr(instance, field.attname))
        result.append(row)
    return result


LIFT_SPEED_EMPTY_KEY = 'lifting_speed_empty_m_per_min'
LIFT_SPEED_LADEN_KEY = 'lifting_speed_full_load_m_per_min'


def _published_lift_speed(value):
    """A lift speed for the snapshot: metres per minute, ``0.0`` = not configured.

    Non-finite, negative, boolean, missing or unreadable values are published
    as ``0.0`` so the canonical JSON (which rejects NaN) and every consumer
    see a finite, non-negative number.
    """
    if isinstance(value, bool) or value is None:
        return 0.0
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if not math.isfinite(number) or number < 0.0:
        return 0.0
    return number


# The hoist profile keys behind the two lift-speed properties
# (``che_components.get_equipment_type_legacy_value``).
_HOIST_LIFT_SPEED_KEYS = {
    LIFT_SPEED_EMPTY_KEY: 'maximum_speed_empty_m_s',
    LIFT_SPEED_LADEN_KEY: 'maximum_speed_loaded_m_s',
}


def _stored_hoist_lift_speed(equipment_type, key):
    """The raw value stored in the active hoist profile, or ``None`` if absent.

    The ``EquipmentType`` property converts the stored value before the
    snapshot sees it: a stored boolean ``true`` becomes ``60.0`` m/min
    (``float(True) * 60``), and a stored list or dict raises ``TypeError``.
    Reading the raw value lets the snapshot publish ``0.0`` for those.
    """
    if not equipment_type.pk:
        return None
    profile = equipment_type.component_profiles.filter(role='hoist', is_active=True).first()
    configuration = getattr(profile, 'default_configuration', None)
    if not isinstance(configuration, dict):
        return None
    return configuration.get(_HOIST_LIFT_SPEED_KEYS[key])


def _equipment_lift_speed(equipment_type, key):
    """The sanitised lift speed shared by the snapshot and the RTG execution context."""
    stored = _stored_hoist_lift_speed(equipment_type, key)
    if isinstance(stored, (bool, list, dict)):
        return 0.0
    # Read the property only when the stored value is usable.
    return _published_lift_speed(getattr(equipment_type, key))


def _equipment_type_rows(queryset):
    """``equipment.types`` rows plus the two lift-speed properties (D-152 T-QC).

    The lift speeds are properties over the hoist component profile, so
    ``_rows`` (concrete fields only) leaves them out. Godot reads them from
    the bootstrap projection's ``equipment.types``.
    """
    rows = []
    for equipment_type in queryset:
        row = _rows([equipment_type])[0]
        for key in (LIFT_SPEED_EMPTY_KEY, LIFT_SPEED_LADEN_KEY):
            row[key] = _equipment_lift_speed(equipment_type, key)
        rows.append(row)
    return rows


def _yard_geometry_rows(grids):
    """``(piles, even_bays)`` of the snapshot (D-115).

    ``piles`` keeps every raw ``Pile`` row, in pk order, and adds the display
    label and size keys the shared geometry function produces (``bay_name``,
    ``row_name``, ``length_m``, ``width_m``). ``even_bays`` is that function's
    list for every grid. One function, so OES and the layout-assets API never
    disagree.
    """
    geometry = {}
    even_bays = []
    for grid in grids:
        built = yard_grid_geometry(grid)
        for entry in built['piles']:
            geometry[entry['id']] = entry
        even_bays.extend(built['even_bays'])
    piles = domain.Pile.objects.filter(storage_grid__in=grids).order_by('pk')
    rows = _rows(piles)
    for row in rows:
        entry = geometry.get(row['id'], {})
        for key in PILE_FIELDS:
            row[key] = entry.get(key)
    return rows, even_bays


def _canonical_json(payload):
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(',', ':'),
        ensure_ascii=True,
        allow_nan=False,
    ).encode('utf-8')


def snapshot_checksum(payload):
    return hashlib.sha256(_canonical_json(payload)).hexdigest()


def build_execution_snapshot(site, layout, revision):
    assets = domain.LayoutAsset.objects.filter(layout_version=layout).order_by('pk')
    axes = domain.LinearAxis.objects.filter(asset__layout_version=layout).order_by('pk')
    interfaces = domain.TransferInterface.objects.filter(
        asset__layout_version=layout,
    ).order_by('pk')
    grids = domain.StorageGrid.objects.filter(
        layout_asset__layout_version=layout,
    ).order_by('pk')
    route_edges = domain.RouteEdge.objects.filter(layout_version=layout).order_by('pk')
    equipment = domain.Che.objects.filter(location=site.location).order_by('pk')
    equipment_type_ids = equipment.values_list('equipment_type_id', flat=True).distinct()
    equipment_types = domain.EquipmentType.objects.filter(pk__in=equipment_type_ids).order_by('pk')
    components = domain.CheComponent.objects.filter(che__location=site.location).order_by('pk')
    component_type_ids = set(components.values_list('component_type_id', flat=True))
    component_type_ids.update(
        domain.EquipmentTypeComponent.objects.filter(
            equipment_type_id__in=equipment_type_ids,
        ).values_list('component_type_id', flat=True)
    )
    policies = domain.AccessPolicy.objects.filter(layout_version=layout).order_by('pk')
    policy_rows = _rows(policies)
    policy_types = {
        policy.pk: list(policy.allowed_che_types.order_by('pk').values_list('pk', flat=True))
        for policy in policies
    }
    for row in policy_rows:
        row['allowed_che_type_ids'] = policy_types[row['id']]

    pile_rows, even_bay_rows = _yard_geometry_rows(grids)
    location_row = _rows(domain.Location.objects.filter(pk=site.location_id))[0]
    # POL-7: the Inventory departed window is a MiniTOS-only view setting; OES does not
    # need it, so the published snapshot (and its contract) stay as they were.
    location_row.pop('departed_window_days', None)

    from minitos_core.services.vessel_profiles import vessel_profiles_section

    return {
        'schema': SNAPSHOT_SCHEMA,
        'generated_at': timezone.now().isoformat(),
        'enterprise': {
            'id': str(site.enterprise_id),
            'code': site.enterprise.code,
            'name': site.enterprise.name,
        },
        'site': {
            'id': str(site.pk),
            'code': site.code,
            'name': site.location.name,
            'source_location_id': site.location_id,
            'lifecycle_status': domain.Site.PUBLISHED,
            'configuration_revision': revision,
            'simulation_enabled': site.simulation_enabled,
        },
        'location': location_row,
        'layout': {
            'version': _rows(domain.LayoutVersion.objects.filter(pk=layout.pk))[0],
            'access_policies': policy_rows,
            'assets': _rows(assets),
            'linear_axes': _rows(axes),
            'linear_markers': _rows(
                domain.LinearMarker.objects.filter(axis__asset__layout_version=layout).order_by('pk')
            ),
            'berth_segments': _rows(
                domain.BerthSegment.objects.filter(quay_asset__layout_version=layout).order_by('pk')
            ),
            'storage_grids': _rows(grids),
            'piles': pile_rows,
            # D-115: 40' addresses over two cells, built by the same function
            # as the layout-assets payload (additive; OES draws them).
            'even_bays': even_bay_rows,
            'positions': _rows(
                domain.Position.objects.filter(
                    pile__storage_grid__layout_asset__layout_version=layout,
                ).order_by('pk')
            ),
            'transfer_interfaces': _rows(interfaces),
            'interface_positions': _rows(
                domain.InterfacePosition.objects.filter(
                    transfer_interface__asset__layout_version=layout,
                ).order_by('pk')
            ),
            'operational_positions': _rows(
                domain.OperationalPosition.objects.filter(layout_version=layout).order_by('pk')
            ),
            'route_nodes': _rows(
                domain.RouteNode.objects.filter(layout_version=layout).order_by('pk')
            ),
            'route_edges': _rows(route_edges),
            'route_edge_requirements': _rows(
                domain.RouteEdgeRequirement.objects.filter(
                    route_edge__layout_version=layout,
                ).order_by('pk')
            ),
        },
        'equipment': {
            'types': _equipment_type_rows(equipment_types),
            'component_types': _rows(
                domain.ComponentType.objects.filter(pk__in=component_type_ids).order_by('pk')
            ),
            'type_components': _rows(
                domain.EquipmentTypeComponent.objects.filter(
                    equipment_type_id__in=equipment_type_ids,
                ).order_by('pk')
            ),
            'ches': _rows(equipment),
            'operating_scopes': _rows(
                domain.CheOperatingScope.objects.filter(
                    Q(che__location=site.location) | Q(equipment_type_id__in=equipment_type_ids)
                ).order_by('pk')
            ),
            'components': _rows(components),
            'engines': _rows(domain.Engine.objects.filter(component__che__location=site.location).order_by('pk')),
            'batteries': _rows(domain.Battery.objects.filter(component__che__location=site.location).order_by('pk')),
            'energy_tanks': _rows(
                domain.EnergyTank.objects.filter(component__che__location=site.location).order_by('pk')
            ),
            'motion_axes': _rows(
                domain.MotionAxis.objects.filter(component__che__location=site.location).order_by('pk')
            ),
            'spreaders': _rows(domain.Spreader.objects.filter(component__che__location=site.location).order_by('pk')),
            'signal_bindings': _rows(
                domain.SignalBinding.objects.filter(component__che__location=site.location).order_by('pk')
            ),
        },
        # S1b: additive vessel profile, quay and visit berthing section.
        'vessel_profiles': vessel_profiles_section(site),
    }


def build_execution_context_data(site, layout, revision, checksum, snapshot_payload):
    """Build the compact data payload for scms.site.execution-context.v1 (D-152 / S1b)."""
    grids = (
        domain.StorageGrid.objects.filter(layout_asset__layout_version=layout)
        .select_related('layout_asset')
        .order_by('pk')
    )
    storage_grids = []
    for grid in grids:
        code = (grid.name or '').strip() or (grid.layout_asset.code or '').strip()
        if not code:
            continue
        storage_grids.append({
            'code': code,
            'max_block_tier': int(grid.max_tier),
            'bay_naming': grid.bay_naming,
            'initial_bay': grid.initial_bay,
        })

    rtgs = (
        domain.Che.objects.filter(
            location=site.location,
            equipment_type__equipment_type__in=(domain.EquipmentType.RTG, domain.EquipmentType.ARTG),
        )
        .select_related('equipment_type')
        .order_by('pk')
    )
    rtg_lift_speeds = [
        {
            'che_id': che.pk,
            'che_name': che.name,
            'lift_empty_m_per_min': _equipment_lift_speed(che.equipment_type, LIFT_SPEED_EMPTY_KEY),
            'lift_laden_m_per_min': _equipment_lift_speed(che.equipment_type, LIFT_SPEED_LADEN_KEY),
        }
        for che in rtgs
    ]
    vessel_profiles = (
        snapshot_payload.get('vessel_profiles')
        if isinstance(snapshot_payload, dict)
        else None
    )
    return {
        'configuration_revision': revision,
        'snapshot_checksum': checksum,
        'storage_grids': storage_grids,
        'rtg_lift_speeds': rtg_lift_speeds,
        'vessel_profiles': vessel_profiles,
    }


@transaction.atomic
def publish_site_configuration(layout):
    site, _ = ensure_site_for_location(layout.location)
    site = domain.Site.objects.select_for_update().select_related(
        'enterprise', 'location',
    ).get(pk=site.pk)
    # Serialize with changes of berthing side (CarrierVisit.save locks the
    # same rows), so the snapshot records the side the lock then protects.
    list(
        domain.CarrierVisit.objects.select_for_update(of=('self',))
        .filter(location_id=site.location_id, visit_type=domain.CarrierVisit.VESSEL)
        .order_by('pk').values_list('pk', flat=True)
    )
    revision = site.configuration_revision + 1
    payload = build_execution_snapshot(site, layout, revision)
    checksum = snapshot_checksum(payload)
    snapshot = domain.SiteConfigurationSnapshot.objects.create(
        site=site,
        revision=revision,
        layout_version=layout,
        schema=SNAPSHOT_SCHEMA,
        checksum=checksum,
        payload=payload,
    )
    site.lifecycle_status = domain.Site.PUBLISHED
    site.configuration_revision = revision
    site.published_at = timezone.now()
    site.save(update_fields=[
        'lifecycle_status', 'configuration_revision', 'published_at', 'updated_at',
    ])

    event_id = uuid.uuid4()
    schema = 'scms.site.configuration.published.v1'
    snapshot_path = (
        f'/minitos_core/sites/{site.pk}/execution-snapshot/?revision={revision}'
    )
    domain.IntegrationOutbox.objects.create(
        event_id=event_id,
        topic=f'{_topic_root(site)}/tos/configuration/published',
        schema=schema,
        payload=_event_payload(
            site,
            schema,
            event_id,
            {
                'configuration_revision': revision,
                'layout_version_id': layout.pk,
                'lifecycle_status': domain.Site.PUBLISHED,
                'simulation_enabled': site.simulation_enabled,
                'snapshot_schema': snapshot.schema,
                'snapshot_checksum': checksum,
                'snapshot_path': snapshot_path,
            },
        ),
    )
    context_event_id = uuid.uuid4()
    domain.IntegrationOutbox.objects.create(
        event_id=context_event_id,
        topic=f'{_topic_root(site)}/tos/execution-context',
        schema=EXECUTION_CONTEXT_SCHEMA,
        retain=True,
        payload=_event_payload(
            site,
            EXECUTION_CONTEXT_SCHEMA,
            context_event_id,
            build_execution_context_data(site, layout, revision, checksum, payload),
        ),
    )
    return snapshot
