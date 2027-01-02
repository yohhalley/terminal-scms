from django.conf import settings
from django.db import models
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db.models import Q
from django.db.models.signals import post_save
from django.utils import timezone as django_timezone
from django.core.exceptions import ValidationError
from datetime import timedelta, timezone
from decimal import Decimal, ROUND_CEILING
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import math
import uuid


def validate_iana_timezone(value):
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise ValidationError('Enter a valid IANA timezone such as Europe/Madrid.')


def calculated_operation_minutes(total_moves, equipment_split, productivity_per_unit):
    if not total_moves or not equipment_split or not productivity_per_unit:
        return None
    hourly_productivity = Decimal(equipment_split) * Decimal(productivity_per_unit)
    if hourly_productivity <= 0:
        return None
    return int(
        (Decimal(total_moves) * Decimal(60) / hourly_productivity).quantize(
            Decimal('1'), rounding=ROUND_CEILING
        )
    )


def format_duration_minutes(minutes):
    if minutes is None:
        return None
    hours, remaining_minutes = divmod(int(minutes), 60)
    return f'{hours} hours and {remaining_minutes} minutes'


class IntegerRangeField(models.IntegerField):
    def __init__(self, verbose_name=None, name=None, min_value=None, max_value=None, **kwargs):
        self.min_value, self.max_value = min_value, max_value
        models.IntegerField.__init__(self, verbose_name, name, **kwargs)

    def formfield(self, **kwargs):
        defaults = {'min_value': self.min_value, 'max_value': self.max_value}
        defaults.update(kwargs)
        return super(IntegerRangeField, self).formfield(**defaults)


###################################
class ISOType(models.Model):
    L20 = '20'
    L40 = '40'
    L45 = '45'

    HNC = 'NC'
    HHC = 'HC'

    LENGTHS = [
        (L20, '20\''),
        (L40, '40\''),
        (L45, '45\'')
    ]

    HEIGHTS = [
        (HNC, 'regular height (9\')'),
        (HHC, 'high cube (9\' 6\")')
    ]
    iso_type = models.CharField(
        validators=[RegexValidator(regex='^.{4}$', message='Length has to be 4', code='nomatch')], max_length=4,
        unique=True)
    length = models.CharField(
        max_length=3,
        choices=LENGTHS,
        default=L20,
    )

    height = models.CharField(
        max_length=3,
        choices=HEIGHTS,
        default=HNC,
    )

    is_reefer = models.BooleanField(default=0)
    is_oog = models.BooleanField(default=0)

    def __str__(self):
        return self.iso_type


###################################
class ContainerOwner(models.Model):
    name = models.CharField(max_length=30, unique=True)
    code = models.CharField(validators=[RegexValidator(regex='^.{4}$', message='Length has to be 4', code='nomatch')],
                            max_length=4, unique=True)
    is_shippingline = models.BooleanField(default=0)

    def __str__(self):
        return self.name


###################################
class ContainerUnit(models.Model):
    iso_type = models.ForeignKey(
        'ISOType',
        on_delete=models.RESTRICT, null=True
    )
    owner = models.ForeignKey(
        'ContainerOwner',
        on_delete=models.RESTRICT,
    )

    container_number = models.CharField(
        validators=[RegexValidator(regex='^.{11}$', message='Length has to be 11', code='nomatch')], max_length=11,
        primary_key=True)
    is_active = models.BooleanField(default=1)
    is_in_terminal = models.BooleanField(default=0)

    def __str__(self):
        return self.container_number


class ExceptionReason(models.TextChoices):
    """D-017: why execution ended a move by exception. Extend by adding members."""

    SIMULATOR_FAILURE = 'SIMULATOR_FAILURE', 'Simulator failure'


###################################
class ContainerVisit(models.Model):
    IMPORT = 'I'
    EXPORT = 'E'
    TRANSSHIPMENT = 'T'
    STORAGE = 'S'
    THROUGH = 'O'
    TERMINAL = 'M'

    CATEGORIES = [
        (IMPORT, 'Import'),
        (EXPORT, 'Export'),
        (TRANSSHIPMENT, 'Transshipment'),
        (STORAGE, 'Storage'),
        (THROUGH, 'Through'),
        (TERMINAL, 'Owned by Terminal')
    ]

    category = models.CharField(
        max_length=1,
        choices=CATEGORIES,
        default=STORAGE,
    )

    container_number = models.ForeignKey(
        'ContainerUnit',
        on_delete=models.RESTRICT, blank=True, null=True
    )
    ib_carrier = models.ForeignKey(
        'CarrierVisit',
        on_delete=models.RESTRICT,
        related_name='ib_carrier', blank=True, null=True
    )
    ob_carrier = models.ForeignKey(
        'CarrierVisit',
        on_delete=models.RESTRICT,
        related_name='ob_carrier', blank=True, null=True
    )

    location = models.ForeignKey(
        'Location',
        on_delete=models.RESTRICT,
    )
    eta = models.DateField(blank=True, null=True)
    etd = models.DateField(blank=True, null=True)
    weight = models.IntegerField(default=0)
    pod = models.ForeignKey(
        'POD',
        on_delete=models.RESTRICT,
        related_name='pod', blank=True, null=True,
    )
    pod2 = models.ForeignKey(
        'POD',
        on_delete=models.RESTRICT,
        related_name='pod2', blank=True, null=True,
    )
    requires_power = models.BooleanField(default=0)
    is_imdg = models.BooleanField(default=0)
    latitude = models.FloatField(blank=True, null=True)
    longitude = models.FloatField(blank=True, null=True)
    z_position = models.FloatField(blank=True, null=True)
    bill_of_lading = models.CharField(max_length=20, blank=True, null=True)
    booking = models.CharField(max_length=20, blank=True, null=True)

    # New fields for status tracking
    PREADVISED = 'Preadvised'
    ARRIVED = 'Arrived'
    AT_YARD = 'AtYard'
    AT_QC = 'AtQC'
    ON_EQUIPMENT = 'OnEquipment'
    ON_VESSEL = 'OnVessel'
    DEPARTED = 'Departed'
    COMPLETED = 'Completed'

    STATUS_CHOICES = [
        (PREADVISED, 'Preadvised'),
        (ARRIVED, 'Arrived'),
        (AT_YARD, 'At Yard'),
        (AT_QC, 'At QC'),
        (ON_EQUIPMENT, 'On Equipment'),
        (ON_VESSEL, 'On Vessel'),
        (DEPARTED, 'Departed'),
        (COMPLETED, 'Completed'),
    ]

    status = models.CharField(
        max_length=15,
        choices=STATUS_CHOICES,
        default=PREADVISED,
    )
    # TCL-003b: aggregate revision of the visit's status history; +1 per published
    # scms.visit.status_changed.v1 event (1 = the first status at creation).
    # Maintained by services/status_events.py; not edited by hand.
    status_revision = models.PositiveIntegerField(default=0, editable=False)
    current_che = models.ForeignKey(
        'Che', related_name='carried_container_visits',
        on_delete=models.RESTRICT, blank=True, null=True,
        help_text='CHE temporarily carrying this container during an active move.',
    )
    exception_reason = models.CharField(
        max_length=40, blank=True, default='', choices=ExceptionReason.choices,
        help_text=(
            'Set when execution moved the container by exception (D-013 relocation to a '
            'BLOCK01 slot), e.g. SIMULATOR_FAILURE (D-017). Blank for a normal move.'
        ),
    )
    exception_detail = models.CharField(
        max_length=200, blank=True, default='',
        help_text='Free-text detail of the exception, e.g. "no TT within 300 s".',
    )
    # D-056 BE-2 (BE N13): which path flagged the visit. A relocation
    # (D-013 / tcl-002.4) is idempotent on replay; a skip-flagged visit is not
    # "already relocated", so a late relocation for it fails loudly.
    EXCEPTION_SOURCE_RELOCATION = 'relocation'
    EXCEPTION_SOURCE_SKIP = 'skip'
    EXCEPTION_SOURCE_CHOICES = [
        (EXCEPTION_SOURCE_RELOCATION, 'Relocated by exception'),
        (EXCEPTION_SOURCE_SKIP, 'Skipped by simulator'),
    ]
    exception_source = models.CharField(
        max_length=12, blank=True, default='', choices=EXCEPTION_SOURCE_CHOICES,
        help_text='D-056: relocation (D-013) or skip (simulator skip). Blank for a normal move.',
    )
    # BL-37b / D-057: the QC-to-TT landing, in simulation time (D-050: the OES
    # event time, i.e. Event/TimeMs). Set once; a replay or a later transfer
    # never moves it. The Discharged milestone carries it as discharged_at_ms.
    discharged_at = models.DateTimeField(
        blank=True, null=True,
        help_text='Discharged milestone (QC to TT landing), simulation time. Set once.',
    )
    # D-074 E24: dwell starts when a CHE sets the box down on terminal ground.
    dwell_started_at = models.DateTimeField(
        blank=True, null=True,
        help_text='Yard dwell start (first drop by a CHE), simulation time. Set once.',
    )
    last_updated = models.DateTimeField(auto_now=True)
    # POL-7 / D-099: when the container left the terminal. Stamped by save() on the change
    # into Departed or Completed (not last_updated, which moves on every save); cleared when the
    # visit goes back to any other status. See DEPARTED_STATUSES.
    departed_at = models.DateTimeField(
        null=True, blank=True,
        help_text='Set when the status becomes Departed or Completed; blank otherwise.',
    )

    # D-100: the statuses that count as having left the terminal.
    DEPARTED_STATUSES = (DEPARTED, COMPLETED)

    class Meta:
        indexes = [
            # POL-7 inventory: per terminal, per status group, newest departure first.
            models.Index(fields=['location', 'status', 'departed_at'], name='cv_loc_status_departed_idx'),
        ]

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        if update_fields is None or 'status' in update_fields:
            self._stamp_departed_at()
            if update_fields is not None and 'departed_at' not in update_fields:
                kwargs['update_fields'] = [*update_fields, 'departed_at']
        super().save(*args, **kwargs)

    def _stamp_departed_at(self):
        """POL-7: keep ``departed_at`` in step with ``status``.

        Departed/Completed: stamp now on the change into the group; a re-save, or
        Departed -> Completed, keeps the stored time (it never drifts like
        ``last_updated``), and a time set explicitly by the caller is kept. Any
        other status: clear it, so a later return to Departed stamps afresh.
        """
        if self.status not in self.DEPARTED_STATUSES:
            self.departed_at = None
            return
        if self.departed_at is not None:
            return
        stored = None
        if not self._state.adding and self.pk is not None:
            stored = type(self).objects.filter(pk=self.pk).values_list('status', 'departed_at').first()
        if stored is not None and stored[0] in self.DEPARTED_STATUSES and stored[1] is not None:
            self.departed_at = stored[1]
        else:
            self.departed_at = django_timezone.now()

    def get_status_display(self):
        # D-032: display-label only. The stored enum value stays Preadvised
        # (no migration, no status change at vessel arrival).
        if self.status == self.PREADVISED:
            return 'advised, on inbound vessel'
        return dict(self.STATUS_CHOICES).get(self.status, self.status)

    def __str__(self):
        if self.container_number_id:
            return self.container_number.container_number
        return f"ContainerVisit #{self.pk}"


###################################
class Enterprise(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.SlugField(max_length=80, unique=True)
    name = models.CharField(max_length=120)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


###################################
class Location(models.Model):
    NA = 'NA'
    TL = 'TL'
    ID = 'ID'
    VL = 'VL'
    TK = 'TK'
    TN = 'TN'

    LOCATION_TYPES = [
        (NA, 'Unknown'),
        (TL, 'Terminal'),
        (ID, 'Inland Depot'),
        (VL, 'Vessel'),
        (TK, 'Truck'),
        (TN, 'Train'),
    ]

    name = models.CharField(max_length=30, unique=True)
    location_type = models.CharField(
        max_length=2,
        choices=LOCATION_TYPES,
        default=NA,
    )
    latitude = models.FloatField(blank=True, null=True, help_text='GPS latitude coordinate')
    longitude = models.FloatField(blank=True, null=True, help_text='GPS longitude coordinate')
    map_origin_latitude = models.FloatField(blank=True, null=True, help_text='Latitude of the local map origin')
    map_origin_longitude = models.FloatField(blank=True, null=True, help_text='Longitude of the local map origin')
    map_width_m = models.FloatField(default=1000.0, help_text='Local map width in meters')
    map_height_m = models.FloatField(default=1000.0, help_text='Local map height in meters')
    map_units_per_meter = models.FloatField(default=1.0, help_text='Godot/map units represented by one real-world meter')
    default_zoom = models.FloatField(
        blank=True,
        null=True,
        validators=[RegexValidator(regex=r'^[0-9]*\.?[0-9]+$', message='Must be a positive number')],
        help_text='Default zoom level for map view'
    )
    angle = models.FloatField(blank=True, null=True, help_text='Rotation angle in degrees (0-360)')
    timezone = models.CharField(
        max_length=64,
        default='UTC',
        validators=[validate_iana_timezone],
        help_text='IANA timezone used for local terminal operations',
    )
    # D-099: how many days back the Inventory view's Departed tab reaches. A per-terminal setting.
    departed_window_days = models.PositiveIntegerField(
        default=10,
        validators=[MinValueValidator(1), MaxValueValidator(3650)],
        help_text='Inventory view: the Departed tab shows containers that left in the last N days (1-3650).',
    )

    def __str__(self):
        return "%s" % (self.name)


###################################
class Site(models.Model):
    DRAFT = 'draft'
    PUBLISHED = 'published'
    ARCHIVED = 'archived'
    STATUS_CHOICES = [
        (DRAFT, 'Draft'),
        (PUBLISHED, 'Published'),
        (ARCHIVED, 'Archived'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    enterprise = models.ForeignKey(
        Enterprise, related_name='sites', on_delete=models.RESTRICT,
    )
    location = models.OneToOneField(
        Location, related_name='site', on_delete=models.RESTRICT,
    )
    code = models.SlugField(max_length=80)
    lifecycle_status = models.CharField(
        max_length=12, choices=STATUS_CHOICES, default=DRAFT,
    )
    configuration_revision = models.PositiveIntegerField(default=0)
    simulation_enabled = models.BooleanField(default=True)
    published_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['enterprise__name', 'location__name']
        constraints = [
            models.UniqueConstraint(
                fields=['enterprise', 'code'], name='unique_site_code_per_enterprise',
            ),
        ]

    def clean(self):
        if self.location_id and self.location.location_type not in {Location.TL, Location.ID}:
            raise ValidationError({
                'location': 'A Site must reference a terminal or inland-depot Location.'
            })

    def __str__(self):
        return f'{self.enterprise.code}/{self.code}'


###################################
class LayoutVersion(models.Model):
    DRAFT = 'draft'
    PUBLISHED = 'published'
    ARCHIVED = 'archived'
    STATUS_CHOICES = [
        (DRAFT, 'Draft'),
        (PUBLISHED, 'Published'),
        (ARCHIVED, 'Archived'),
    ]

    location = models.ForeignKey(
        'Location', related_name='layout_versions', on_delete=models.CASCADE,
    )
    version = models.PositiveIntegerField(default=1)
    name = models.CharField(max_length=100, default='Working layout')
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=DRAFT)
    is_current = models.BooleanField(default=True)
    based_on = models.ForeignKey(
        'self', related_name='derived_versions', on_delete=models.SET_NULL,
        blank=True, null=True,
    )
    notes = models.TextField(blank=True, default='')
    created_by = models.ForeignKey(
        'auth.User', related_name='created_layout_versions', on_delete=models.SET_NULL,
        blank=True, null=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    published_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ['location_id', '-version']
        constraints = [
            models.UniqueConstraint(
                fields=['location', 'version'], name='unique_layout_version_per_location',
            ),
            models.UniqueConstraint(
                fields=['location'], condition=Q(is_current=True),
                name='one_current_layout_per_location',
            ),
        ]

    def __str__(self):
        return f'{self.location.name} layout v{self.version}'


class SiteConfigurationSnapshot(models.Model):
    site = models.ForeignKey(
        Site, related_name='configuration_snapshots', on_delete=models.CASCADE,
    )
    revision = models.PositiveIntegerField()
    layout_version = models.ForeignKey(
        LayoutVersion, related_name='site_configuration_snapshots', on_delete=models.RESTRICT,
    )
    schema = models.CharField(max_length=100, default='scms.site.execution-snapshot.v1')
    checksum = models.CharField(max_length=64)
    payload = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['site_id', '-revision']
        constraints = [
            models.UniqueConstraint(
                fields=['site', 'revision'], name='unique_site_configuration_revision',
            ),
        ]

    def __str__(self):
        return f'{self.site} configuration r{self.revision}'


class LayoutAsset(models.Model):
    TERMINAL = 'terminal'
    LAND = 'land'
    WATER = 'water'
    QUAY = 'quay'
    YARD = 'yard'
    YARD_BLOCK = 'yard_block'
    TRANSFER_ZONE = 'transfer_zone'
    PARKING = 'parking'
    BUILDING = 'building'
    ROAD = 'road'
    RAIL_AREA = 'rail_area'
    GATE_AREA = 'gate_area'
    WORKSHOP = 'workshop'
    OTHER = 'other'
    ASSET_KIND_CHOICES = [
        (TERMINAL, 'Terminal boundary'),
        (LAND, 'Land'),
        (WATER, 'Water'),
        (QUAY, 'Quay'),
        (YARD, 'Yard'),
        (YARD_BLOCK, 'Yard block'),
        (TRANSFER_ZONE, 'Transfer zone'),
        (PARKING, 'Parking'),
        (BUILDING, 'Building'),
        (ROAD, 'Road corridor'),
        (RAIL_AREA, 'Rail area'),
        (GATE_AREA, 'Gate area'),
        (WORKSHOP, 'Workshop'),
        (OTHER, 'Other'),
    ]
    CHE_PLACEMENT_KINDS = (QUAY, YARD_BLOCK, PARKING, RAIL_AREA)

    layout_version = models.ForeignKey(
        LayoutVersion, related_name='assets', on_delete=models.CASCADE,
    )
    parent = models.ForeignKey(
        'self', related_name='children', on_delete=models.CASCADE,
        blank=True, null=True,
    )
    access_policy = models.ForeignKey(
        'AccessPolicy', related_name='assets', on_delete=models.SET_NULL,
        blank=True, null=True,
    )
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=100)
    asset_kind = models.CharField(max_length=24, choices=ASSET_KIND_CHOICES)
    geometry = models.JSONField(
        default=dict,
        help_text='GeoJSON geometry using WGS-84 longitude/latitude coordinates.',
    )
    heading_deg = models.FloatField(default=0.0, help_text='Heading relative to true north')
    elevation_m = models.FloatField(default=0.0)
    is_visible = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['asset_kind', 'code']
        constraints = [
            models.UniqueConstraint(
                fields=['layout_version', 'code'], name='unique_layout_asset_code',
            )
        ]

    @property
    def location(self):
        return self.layout_version.location

    def clean(self):
        if self.parent_id and self.parent.layout_version_id != self.layout_version_id:
            raise ValidationError({'parent': 'Parent assets must belong to the same layout version.'})
        if self.access_policy_id and self.access_policy.layout_version_id != self.layout_version_id:
            raise ValidationError({'access_policy': 'The policy must belong to the same layout version.'})

    def __str__(self):
        return f'{self.code} - {self.name}'


class AccessPolicy(models.Model):
    layout_version = models.ForeignKey(
        LayoutVersion, related_name='access_policies', on_delete=models.CASCADE,
    )
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=100)
    allowed_che_types = models.ManyToManyField(
        'EquipmentType', related_name='layout_access_policies', blank=True,
    )
    allow_loaded = models.BooleanField(default=True)
    allow_empty = models.BooleanField(default=True)
    max_width_m = models.FloatField(blank=True, null=True)
    max_height_m = models.FloatField(blank=True, null=True)
    max_weight_t = models.FloatField(blank=True, null=True)
    rules = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['code']
        constraints = [
            models.UniqueConstraint(
                fields=['layout_version', 'code'], name='unique_access_policy_code',
            )
        ]

    def __str__(self):
        return self.name


class LinearAxis(models.Model):
    ROAD_CENTERLINE = 'road_centerline'
    RAIL_TRACK = 'rail_track'
    CRANE_RAIL = 'crane_rail'
    QUAY_FACE = 'quay_face'
    TRANSFER_LANE = 'transfer_lane'
    FREE_DRIVE_GUIDE = 'free_drive_guide'
    AXIS_KIND_CHOICES = [
        (ROAD_CENTERLINE, 'Road centerline'),
        (RAIL_TRACK, 'Rail track'),
        (CRANE_RAIL, 'Crane rail'),
        (QUAY_FACE, 'Quay face'),
        (TRANSFER_LANE, 'Transfer lane'),
        (FREE_DRIVE_GUIDE, 'Free-drive guide'),
    ]
    FORWARD = 'forward'
    REVERSE = 'reverse'
    BOTH = 'both'
    DIRECTION_CHOICES = [
        (FORWARD, 'Start to end'),
        (REVERSE, 'End to start'),
        (BOTH, 'Both directions'),
    ]

    asset = models.ForeignKey(LayoutAsset, related_name='linear_axes', on_delete=models.CASCADE)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=100)
    axis_kind = models.CharField(max_length=24, choices=AXIS_KIND_CHOICES)
    points = models.JSONField(
        default=list,
        help_text='Ordered WGS-84 centerline points as [[longitude, latitude], ...].',
    )
    direction = models.CharField(max_length=7, choices=DIRECTION_CHOICES, default=BOTH)
    lane_count = models.PositiveSmallIntegerField(default=1)
    capacity = models.PositiveIntegerField(default=1)
    width_m = models.FloatField(blank=True, null=True)
    speed_limit_kph = models.FloatField(blank=True, null=True)
    access_policy = models.ForeignKey(
        AccessPolicy, related_name='axes', on_delete=models.SET_NULL,
        blank=True, null=True,
    )
    is_enabled = models.BooleanField(default=True)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['code']
        constraints = [
            models.UniqueConstraint(
                fields=['asset', 'code'], name='unique_linear_axis_code_per_asset',
            )
        ]

    @property
    def layout_version(self):
        return self.asset.layout_version

    def clean(self):
        if self.access_policy_id and self.access_policy.layout_version_id != self.asset.layout_version_id:
            raise ValidationError({'access_policy': 'The policy must belong to the axis layout version.'})

    def __str__(self):
        return f'{self.code} - {self.name}'


class LinearMarker(models.Model):
    BOLLARD = 'bollard'
    STOP = 'stop'
    REFERENCE = 'reference'
    LIMIT = 'limit'
    MARKER_KIND_CHOICES = [
        (BOLLARD, 'Bollard'),
        (STOP, 'Stop'),
        (REFERENCE, 'Reference'),
        (LIMIT, 'Travel limit'),
    ]

    axis = models.ForeignKey(LinearAxis, related_name='markers', on_delete=models.CASCADE)
    marker_kind = models.CharField(max_length=16, choices=MARKER_KIND_CHOICES)
    sequence = models.PositiveIntegerField()
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=100)
    chainage_m = models.FloatField(help_text='Distance from the axis start in meters')
    lateral_offset_m = models.FloatField(default=0.0)
    latitude = models.FloatField()
    longitude = models.FloatField()
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['axis_id', 'sequence']
        constraints = [
            models.UniqueConstraint(
                fields=['axis', 'sequence'], name='unique_marker_sequence_per_axis',
            ),
            models.UniqueConstraint(
                fields=['axis', 'code'], name='unique_marker_code_per_axis',
            ),
        ]

    def __str__(self):
        return f'{self.axis.code} / {self.name}'


class BerthSegment(models.Model):
    WATER_LEFT = 'left'
    WATER_RIGHT = 'right'
    WATER_SIDE_CHOICES = [(WATER_LEFT, 'Left'), (WATER_RIGHT, 'Right')]
    BOLLARDS_FORWARD = 'forward'
    BOLLARDS_REVERSE = 'reverse'
    BOLLARD_DIRECTION_CHOICES = [
        (BOLLARDS_FORWARD, 'Start to end'),
        (BOLLARDS_REVERSE, 'End to start'),
    ]

    quay_asset = models.ForeignKey(
        LayoutAsset, related_name='berth_segments', on_delete=models.CASCADE,
    )
    quay_face_axis = models.ForeignKey(
        LinearAxis, related_name='berth_segments', on_delete=models.CASCADE,
    )
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=100)
    start_chainage_m = models.FloatField(default=0.0)
    end_chainage_m = models.FloatField()
    water_side = models.CharField(max_length=5, choices=WATER_SIDE_CHOICES, default=WATER_LEFT)
    bollard_direction = models.CharField(
        max_length=7, choices=BOLLARD_DIRECTION_CHOICES, default=BOLLARDS_FORWARD,
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['quay_asset_id', 'start_chainage_m']
        constraints = [
            models.UniqueConstraint(
                fields=['quay_asset', 'code'], name='unique_berth_segment_code_per_quay',
            )
        ]

    @property
    def location(self):
        return self.quay_asset.layout_version.location

    @property
    def bollards(self):
        low = min(self.start_chainage_m, self.end_chainage_m)
        high = max(self.start_chainage_m, self.end_chainage_m)
        return self.quay_face_axis.markers.filter(
            marker_kind=LinearMarker.BOLLARD,
            chainage_m__gte=low,
            chainage_m__lte=high,
        ).order_by('sequence')

    @property
    def length_m(self):
        return abs(self.end_chainage_m - self.start_chainage_m)

    def clean(self):
        if self.quay_asset.asset_kind != LayoutAsset.QUAY:
            raise ValidationError({'quay_asset': 'A berth segment must belong to a quay asset.'})
        if self.quay_face_axis.asset_id != self.quay_asset_id:
            raise ValidationError({'quay_face_axis': 'The quay face axis must belong to the selected quay.'})
        if self.quay_face_axis.axis_kind != LinearAxis.QUAY_FACE:
            raise ValidationError({'quay_face_axis': 'Select an axis with quay-face kind.'})
        if self.start_chainage_m == self.end_chainage_m:
            raise ValidationError({'end_chainage_m': 'A berth segment must have a positive length.'})

    def __str__(self):
        return f'{self.quay_asset.code} / {self.name}'


###################################
class StorageGrid(models.Model):
    AUTOMATED = 'automated'
    MANUAL = 'manual'
    CHASSIS = 'chassis'
    HEAP = 'heap'
    GRID_KIND_CHOICES = [
        (AUTOMATED, 'Automated stacking block'),
        (MANUAL, 'Manual stacking block'),
        (CHASSIS, 'Chassis yard'),
        (HEAP, 'Heap zone'),
    ]

    layout_asset = models.OneToOneField(
        LayoutAsset, related_name='storage_grid', on_delete=models.CASCADE,
    )
    grid_kind = models.CharField(max_length=16, choices=GRID_KIND_CHOICES, default=AUTOMATED)

    name = models.CharField(max_length=30, unique=False)
    max_bays = IntegerRangeField(min_value=1, max_value=100)
    max_rows = IntegerRangeField(min_value=1, max_value=100)
    max_tier = IntegerRangeField(min_value=1, max_value=20)

    # Map anchor selected by the editor. At heading 0 the grid grows north and east.
    latitude = models.FloatField(blank=True, null=True, help_text='Latitude of the block drawing anchor')
    longitude = models.FloatField(blank=True, null=True, help_text='Longitude of the block drawing anchor')
    heading_deg = models.FloatField(blank=True, null=True, help_text='Block rotation/heading in degrees')
    slot_heading_deg = models.FloatField(default=0.0, help_text='Slot rotation relative to the block heading')

    # Default pile dimensions (meters) - 20' ISO container approx values
    pile_length_m = models.FloatField(default=6.058, help_text="Pile length in meters (default 20')")
    pile_width_m = models.FloatField(default=2.438, help_text='Pile width in meters (default 20")')
    pile_height_m = models.FloatField(default=2.591, help_text='Pile height in meters (default 20")')

    # Grid origin and ordering
    initial_bay = models.CharField(max_length=10, default='1')
    initial_row = models.CharField(max_length=10, default='1')

    FORWARD = 'forward'
    REVERSE = 'reverse'
    ORDER_CHOICES = [
        (FORWARD, 'forward'),
        (REVERSE, 'reverse'),
    ]

    bay_order = models.CharField(max_length=7, choices=ORDER_CHOICES, default=FORWARD)
    row_order = models.CharField(max_length=7, choices=ORDER_CHOICES, default=FORWARD)

    NUMBERS = '1,2,3...'
    ODD_NUMBERS = '1,3,5...'
    LETTERS = 'A,B,C...'
    NAMING_CHOICES = [
        (NUMBERS, '1,2,3...'),
        (ODD_NUMBERS, '1,3,5...'),
        (LETTERS, 'A,B,C...'),
    ]

    bay_naming = models.CharField(max_length=8, choices=NAMING_CHOICES, default=NUMBERS)
    row_naming = models.CharField(max_length=8, choices=NAMING_CHOICES, default=NUMBERS)

    # Whether bay numbering follows the block heading axis
    bay_use_heading_axis = models.BooleanField(default=False)

    # Padding around the block (meters)
    padding_top_m = models.FloatField(default=0.0, blank=True, null=True, help_text='Top padding (m) around block')
    padding_bottom_m = models.FloatField(default=0.0, blank=True, null=True, help_text='Bottom padding (m) around block')
    padding_left_m = models.FloatField(default=0.0, blank=True, null=True, help_text='Left padding (m) around block')
    padding_right_m = models.FloatField(default=0.0, blank=True, null=True, help_text='Right padding (m) around block')

    # Spacing between bays and rows (meters)
    bay_spacing_m = models.FloatField(default=0.4, help_text='Spacing between bays in meters')
    row_spacing_m = models.FloatField(default=0.4, help_text='Spacing between rows in meters')

    is_heapzone = models.BooleanField(default=0)

    objects = models.Manager() # The default manager.

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['layout_asset', 'name'], name='unique_grid_name_per_asset',
            )
        ]

    @property
    def location(self):
        return self.layout_asset.layout_version.location

    def save(self, *args, **kwargs):
        if self.latitude is None:
            self.latitude = self.location.map_origin_latitude or self.location.latitude
        if self.longitude is None:
            self.longitude = self.location.map_origin_longitude or self.location.longitude
        if self.latitude is None or self.longitude is None:
            raise ValidationError('A block requires latitude and longitude coordinates.')
        super().save(*args, **kwargs)

    def __str__(self):
        return "%s-%s" % (self.location, self.name)

###################################
class Pile(models.Model):
    storage_grid = models.ForeignKey(
        'StorageGrid', related_name='piles',
        on_delete=models.CASCADE,
    )
    bay = models.IntegerField(default=0)
    row = models.IntegerField(default=0)
    tiers = models.IntegerField(default=0)
    allows_in = models.BooleanField(default=True)
    allows_out = models.BooleanField(default=True)
    is_restricted = models.BooleanField(default=False)
    allows_20 = models.BooleanField(default=False)
    allows_40 = models.BooleanField(default=False)
    allows_45 = models.BooleanField(default=False)

    latitude = models.FloatField(blank=True, null=True)
    longitude = models.FloatField(blank=True, null=True)

    # Per-pile margin adjustments (meters) to handle special cases
    margin_top_m = models.FloatField(default=0.0, blank=True, null=True, help_text='Top margin for this pile (m)')
    margin_bottom_m = models.FloatField(default=0.0, blank=True, null=True, help_text='Bottom margin for this pile (m)')
    margin_left_m = models.FloatField(default=0.0, blank=True, null=True, help_text='Left margin for this pile (m)')
    margin_right_m = models.FloatField(default=0.0, blank=True, null=True, help_text='Right margin for this pile (m)')

    class Meta:
        unique_together = ('storage_grid', 'bay', 'row')

    def __str__(self):
        return "%s-%s-%s-%s" % (
            self.storage_grid.location.name, self.storage_grid.name, self.get_bay_name(), self.get_row_name(),
        )

    def get_bay_name(self):
        """Generate bay name/identifier based on block naming convention."""
        return self._grid_label('bay')

    def get_row_name(self):
        """Generate row name/identifier based on block naming convention."""
        return self._grid_label('row')

    def _grid_label(self, axis):
        if not self.storage_grid:
            return str(getattr(self, axis))
        physical = getattr(self, axis)
        count = getattr(self.storage_grid, f'max_{axis}s')
        order = getattr(self.storage_grid, f'{axis}_order')
        logical = count - physical + 1 if order == StorageGrid.REVERSE else physical
        naming = getattr(self.storage_grid, f'{axis}_naming')
        initial = str(getattr(self.storage_grid, f'initial_{axis}') or '1').strip()
        if naming == StorageGrid.LETTERS:
            number = 0
            for char in initial.upper():
                if not ('A' <= char <= 'Z'):
                    number = 1
                    break
                number = number * 26 + ord(char) - 64
            number = max(1, number) + logical - 1
            result = ''
            while number:
                number -= 1
                result = chr(65 + number % 26) + result
                number //= 26
            return result
        try:
            start = int(initial)
        except ValueError:
            start = 1
        step = 2 if naming == StorageGrid.ODD_NUMBERS else 1
        return str(start + (logical - 1) * step)

    def get_pile_name(self):
        """Generate full pile identifier (e.g., 'A-01' or '1-2')."""
        return f"{self.get_bay_name()}-{self.get_row_name()}"

    def save(self, *args, **kwargs):
        # Set container size restrictions based on bay number
        grid = self.storage_grid if self.storage_grid_id else None
        if grid is not None and grid.bay_naming == StorageGrid.ODD_NUMBERS:
            # D-115: on an odd-numbered grid every pile is one 20' cell (labels
            # 1, 3, 5 ...). The 40' addresses (2, 4, 6 ...) are not piles; they
            # are derived over two cells by services/yard_geometry.py.
            self.allows_20 = True
            self.allows_40 = False
            self.allows_45 = False
        elif self.bay % 2 == 1:  # Odd numbered bays
            self.allows_20 = True
            self.allows_40 = False
            self.allows_45 = False
        else:  # Even numbered bays
            self.allows_20 = False
            self.allows_40 = True
            self.allows_45 = True

        super().save(*args, **kwargs)

    def can_accept_container(self, container_visit):
        """
        Check if this pile can accept a container based on its size.
        Returns (bool, str) tuple: (can_accept, reason)
        """
        if not container_visit or not container_visit.container_number:
            return False, "No container specified"

        container = container_visit.container_number
        iso_type = container.iso_type

        if iso_type.length == '20' and not self.allows_20:
            return False, "20' containers are not allowed in this bay"
        elif iso_type.length == '40' and not self.allows_40:
            return False, "40' containers are not allowed in this bay"
        elif iso_type.length == '45' and not self.allows_45:
            return False, "45' containers are not allowed in this bay"

        return True, "Container size is compatible with this bay"


###################################
class Position(models.Model):
    container_visit = models.OneToOneField(
        'ContainerVisit',
        related_name='position',
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )
    pile = models.ForeignKey(
        'Pile',
        related_name='positions',
        on_delete=models.CASCADE
    )
    is_reserved = models.BooleanField(default=False)
    is_occupied = models.BooleanField(default=False)
    is_powered = models.BooleanField(default=False)
    tier = IntegerRangeField(min_value=1, max_value=20)

    class Meta:
        unique_together = ('pile', 'tier')

    def __str__(self):
        return "%s-%s-%s-%s" % (
            self.pile.storage_grid, self.pile.get_bay_name(), self.pile.get_row_name(), self.tier,
        )

    def validate_physical_rules(self):
        """Validate that the position follows physical rules."""
        if self.container_visit:
            # Check if there are any gaps below this position
            lower_positions = self.pile.positions.filter(tier__lt=self.tier).order_by('tier')
            for pos in lower_positions:
                if not pos.is_occupied:
                    raise ValidationError(
                        f"Cannot place container in tier {self.tier} when tier {pos.tier} is empty"
                    )
        else:
            # Check if removing this container would leave containers floating
            higher_positions = self.pile.positions.filter(tier__gt=self.tier).order_by('tier')
            if higher_positions.filter(is_occupied=True).exists():
                raise ValidationError(
                    f"Cannot remove container from tier {self.tier} when there are containers above it"
                )

    def save(self, *args, **kwargs):
        # Validate that position is not already occupied
        if self.container_visit and not self._state.adding:
            # Check if another position already has this container
            existing_position = Position.objects.filter(
                container_visit=self.container_visit
            ).exclude(pk=self.pk).first()
            if existing_position:
                raise ValidationError(
                    f"Container {self.container_visit} is already assigned to position {existing_position}"
                )

            # Validate container size restrictions
            can_accept, reason = self.pile.can_accept_container(self.container_visit)
            if not can_accept:
                raise ValidationError(reason)

            # Validate allows_in when assigning a container
            if not self.pile.allows_in:
                raise ValidationError("This pile does not allow containers to be placed in it")

            # Validate physical rules when placing a container
            self.validate_physical_rules()

        # Validate allows_out when removing a container
        if self._state.adding is False and self.container_visit is None:
            # Check if we're removing a container
            old_position = Position.objects.get(pk=self.pk)
            if old_position.container_visit is not None and not self.pile.allows_out:
                raise ValidationError("This pile does not allow containers to be removed from it")

            # Validate physical rules when removing a container
            self.validate_physical_rules()

        # Update is_occupied based on container_visit
        self.is_occupied = bool(self.container_visit)

        super().save(*args, **kwargs)


###################################
class TransferInterface(models.Model):
    DIRECT_HANDOFF = 'direct_handoff'
    VEHICLE_LANE = 'vehicle_lane'
    GROUND_BUFFER = 'ground_buffer'
    PLATFORM = 'platform'
    CHASSIS = 'chassis'
    STACK_ATTACK = 'stack_attack'
    INTERFACE_KIND_CHOICES = [
        (DIRECT_HANDOFF, 'Direct handoff'),
        (VEHICLE_LANE, 'Vehicle lane'),
        (GROUND_BUFFER, 'Ground buffer'),
        (PLATFORM, 'Platform'),
        (CHASSIS, 'Chassis position'),
        (STACK_ATTACK, 'Stack attack zone'),
    ]
    LEFT = 'left'
    RIGHT = 'right'
    START = 'start'
    END = 'end'
    INTERNAL = 'internal'
    SIDE_CHOICES = [
        (LEFT, 'Left'), (RIGHT, 'Right'), (START, 'Start'),
        (END, 'End'), (INTERNAL, 'Internal'),
    ]

    asset = models.ForeignKey(
        LayoutAsset, related_name='transfer_interfaces', on_delete=models.CASCADE,
    )
    storage_grid = models.ForeignKey(
        StorageGrid, related_name='transfer_interfaces', on_delete=models.CASCADE,
        blank=True, null=True,
    )
    axis = models.ForeignKey(
        LinearAxis, related_name='transfer_interfaces', on_delete=models.SET_NULL,
        blank=True, null=True,
    )
    road_axis = models.ForeignKey(
        LinearAxis, related_name='road_interfaces', on_delete=models.SET_NULL,
        blank=True, null=True,
        help_text='Adjacent road centerline used to enter or leave this interface.',
    )
    access_policy = models.ForeignKey(
        AccessPolicy, related_name='transfer_interfaces', on_delete=models.SET_NULL,
        blank=True, null=True,
    )
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=100)
    interface_kind = models.CharField(max_length=20, choices=INTERFACE_KIND_CHOICES)
    side = models.CharField(max_length=10, choices=SIDE_CHOICES, default=INTERNAL)
    geometry = models.JSONField(default=dict, blank=True)
    bay_start = models.PositiveIntegerField(blank=True, null=True)
    bay_end = models.PositiveIntegerField(blank=True, null=True)
    row_start = models.PositiveIntegerField(blank=True, null=True)
    row_end = models.PositiveIntegerField(blank=True, null=True)
    capacity = models.PositiveIntegerField(default=1)
    lane_count = models.PositiveSmallIntegerField(default=1)
    lane_spacing_m = models.FloatField(default=3.5)
    position_reference = models.CharField(
        max_length=10, choices=[('fixed', 'Fixed'), ('che', 'Equipment relative')], default='fixed',
    )
    reference_che = models.ForeignKey(
        'Che', related_name='referenced_interfaces', on_delete=models.RESTRICT, blank=True, null=True,
    )
    longitudinal_offset_m = models.FloatField(default=0.0)
    lateral_offset_m = models.FloatField(default=0.0)
    position_spacing_m = models.FloatField(default=6.5)
    cargo_may_rest = models.BooleanField(default=False)
    requires_vehicle_present = models.BooleanField(default=False)
    is_enabled = models.BooleanField(default=True)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['asset_id', 'code']
        constraints = [
            models.UniqueConstraint(
                fields=['asset', 'code'], name='unique_transfer_interface_code_per_asset',
            )
        ]

    @property
    def layout_version(self):
        return self.asset.layout_version

    def clean(self):
        errors = {}
        if self.storage_grid_id and self.storage_grid.layout_asset.layout_version_id != self.asset.layout_version_id:
            errors['storage_grid'] = 'The storage grid must belong to the same layout version.'
        if self.axis_id and self.axis.asset.layout_version_id != self.asset.layout_version_id:
            errors['axis'] = 'The axis must belong to the same layout version.'
        if self.road_axis_id:
            if self.road_axis.asset.layout_version_id != self.asset.layout_version_id:
                errors['road_axis'] = 'The road must belong to the same layout version.'
            elif self.road_axis.axis_kind != LinearAxis.ROAD_CENTERLINE:
                errors['road_axis'] = 'Select a road-centerline axis.'
        if self.access_policy_id and self.access_policy.layout_version_id != self.asset.layout_version_id:
            errors['access_policy'] = 'The policy must belong to the same layout version.'
        if self.lane_count < 1 or self.lane_spacing_m <= 0 or self.position_spacing_m <= 0:
            errors['lane_count'] = 'Lane count and lane/position spacing must be positive.'
        for field in ('lane_spacing_m', 'position_spacing_m', 'longitudinal_offset_m', 'lateral_offset_m'):
            if not math.isfinite(getattr(self, field)):
                errors[field] = 'Use a finite meter value.'
        if self.position_reference == 'che' and not self.reference_che_id:
            errors['reference_che'] = 'Equipment-relative positions require a reference CHE.'
        if self.position_reference == 'fixed' and self.reference_che_id:
            errors['reference_che'] = 'Fixed positions cannot reference a CHE.'
        if self.reference_che_id and self.reference_che.location_id != self.asset.layout_version.location_id:
            errors['reference_che'] = 'Reference equipment must belong to this terminal.'
        for start_name, end_name in [('bay_start', 'bay_end'), ('row_start', 'row_end')]:
            start, end = getattr(self, start_name), getattr(self, end_name)
            if start is not None and end is not None and start > end:
                errors[end_name] = 'The end of a range must be greater than or equal to its start.'
        if errors:
            raise ValidationError(errors)

    def __str__(self):
        return f'{self.asset.code} / {self.name}'


class InterfacePosition(models.Model):
    transfer_interface = models.ForeignKey(
        TransferInterface, related_name='positions', on_delete=models.CASCADE,
    )
    sequence = models.PositiveIntegerField()
    lane_index = models.PositiveSmallIntegerField(default=1)
    position_index = models.PositiveIntegerField(default=1)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=100)
    latitude = models.FloatField()
    longitude = models.FloatField()
    heading_deg = models.FloatField(default=0.0)
    capacity = models.PositiveIntegerField(default=1)
    is_enabled = models.BooleanField(default=True)

    class Meta:
        ordering = ['transfer_interface_id', 'sequence']
        constraints = [
            models.UniqueConstraint(
                fields=['transfer_interface', 'sequence'], name='unique_interface_position_sequence',
            ),
            models.UniqueConstraint(
                fields=['transfer_interface', 'code'], name='unique_interface_position_code',
            ),
            models.UniqueConstraint(
                fields=['transfer_interface', 'lane_index', 'position_index'], name='unique_interface_lane_position',
            ),
        ]

    def __str__(self):
        return f'{self.transfer_interface.code} / {self.name}'


class OperationalPosition(models.Model):
    YARD_SLOT = 'yard_slot'
    TRANSFER_POSITION = 'transfer_position'
    VESSEL_SLOT = 'vessel_slot'
    WAGON_SLOT = 'wagon_slot'
    VEHICLE_SLOT = 'vehicle_slot'
    CHASSIS_SLOT = 'chassis_slot'
    WORK_POINT = 'work_point'
    PARKING_POSITION = 'parking_position'
    POSITION_KIND_CHOICES = [
        (YARD_SLOT, 'Yard slot'),
        (TRANSFER_POSITION, 'Transfer position'),
        (VESSEL_SLOT, 'Vessel slot'),
        (WAGON_SLOT, 'Wagon slot'),
        (VEHICLE_SLOT, 'Vehicle slot'),
        (CHASSIS_SLOT, 'Chassis slot'),
        (WORK_POINT, 'Work point'),
        (PARKING_POSITION, 'Parking position'),
    ]

    layout_version = models.ForeignKey(
        LayoutVersion, related_name='operational_positions', on_delete=models.CASCADE,
    )
    code = models.CharField(max_length=80)
    name = models.CharField(max_length=120)
    position_kind = models.CharField(max_length=24, choices=POSITION_KIND_CHOICES)
    asset = models.ForeignKey(
        LayoutAsset, related_name='operational_positions', on_delete=models.CASCADE,
        blank=True, null=True,
    )
    stack_position = models.OneToOneField(
        Position, related_name='operational_position', on_delete=models.CASCADE,
        blank=True, null=True,
    )
    interface_position = models.OneToOneField(
        InterfacePosition, related_name='operational_position', on_delete=models.CASCADE,
        blank=True, null=True,
    )
    axis = models.ForeignKey(
        LinearAxis, related_name='operational_positions', on_delete=models.SET_NULL,
        blank=True, null=True,
    )
    chainage_m = models.FloatField(blank=True, null=True)
    latitude = models.FloatField(blank=True, null=True)
    longitude = models.FloatField(blank=True, null=True)
    elevation_m = models.FloatField(default=0.0)
    logical_address = models.JSONField(default=dict, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']
        constraints = [
            models.UniqueConstraint(
                fields=['layout_version', 'code'], name='unique_operational_position_code',
            )
        ]

    def clean(self):
        errors = {}
        if self.asset_id and self.asset.layout_version_id != self.layout_version_id:
            errors['asset'] = 'The asset must belong to the same layout version.'
        if self.axis_id and self.axis.asset.layout_version_id != self.layout_version_id:
            errors['axis'] = 'The axis must belong to the same layout version.'
        if self.stack_position_id and self.stack_position.pile.storage_grid.layout_asset.layout_version_id != self.layout_version_id:
            errors['stack_position'] = 'The yard slot must belong to the same layout version.'
        if self.interface_position_id and self.interface_position.transfer_interface.asset.layout_version_id != self.layout_version_id:
            errors['interface_position'] = 'The interface position must belong to the same layout version.'
        if (self.latitude is None) != (self.longitude is None):
            errors['latitude'] = 'Latitude and longitude must be supplied together.'
        if errors:
            raise ValidationError(errors)

    def __str__(self):
        return self.code


class CheOperatingScope(models.Model):
    che = models.ForeignKey(
        'Che', related_name='operating_scopes', on_delete=models.CASCADE,
        blank=True, null=True,
    )
    equipment_type = models.ForeignKey(
        'EquipmentType', related_name='operating_scopes', on_delete=models.CASCADE,
        blank=True, null=True,
    )
    asset = models.ForeignKey(
        LayoutAsset, related_name='che_operating_scopes', on_delete=models.CASCADE,
        blank=True, null=True,
    )
    axis = models.ForeignKey(
        LinearAxis, related_name='che_operating_scopes', on_delete=models.CASCADE,
        blank=True, null=True,
    )
    service_lane_axis = models.ForeignKey(
        LinearAxis, related_name='service_lane_scopes', on_delete=models.SET_NULL,
        blank=True, null=True,
        help_text='Road lane used by the scoped equipment while serving this area.',
    )
    min_chainage_m = models.FloatField(blank=True, null=True)
    max_chainage_m = models.FloatField(blank=True, null=True)
    bay_start = models.PositiveIntegerField(blank=True, null=True)
    bay_end = models.PositiveIntegerField(blank=True, null=True)
    row_start = models.PositiveIntegerField(blank=True, null=True)
    row_end = models.PositiveIntegerField(blank=True, null=True)
    can_reposition = models.BooleanField(default=False)
    is_enabled = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                check=(Q(che__isnull=False, equipment_type__isnull=True) | Q(che__isnull=True, equipment_type__isnull=False)),
                name='scope_exactly_one_che_subject',
            ),
            models.CheckConstraint(
                check=(Q(asset__isnull=False) | Q(axis__isnull=False)),
                name='scope_requires_asset_or_axis',
            ),
        ]

    def clean(self):
        errors = {}
        topology = self.asset or (self.axis.asset if self.axis_id else None)
        if self.asset_id and self.axis_id and self.asset.layout_version_id != self.axis.asset.layout_version_id:
            errors['axis'] = 'Scope asset and axis must belong to the same layout version.'
        if self.service_lane_axis_id:
            if self.service_lane_axis.axis_kind != LinearAxis.ROAD_CENTERLINE:
                errors['service_lane_axis'] = 'The service lane must be a road-centerline axis.'
            elif topology and self.service_lane_axis.asset.layout_version_id != topology.layout_version_id:
                errors['service_lane_axis'] = 'The service lane must belong to the same layout version.'
            elif topology and self.service_lane_axis.asset_id != topology.id:
                errors['service_lane_axis'] = 'The service lane must belong to the scoped layout asset.'
        if self.min_chainage_m is not None and self.max_chainage_m is not None and self.min_chainage_m > self.max_chainage_m:
            errors['max_chainage_m'] = 'Maximum chainage must be at least minimum chainage.'
        if errors:
            raise ValidationError(errors)


class RouteNode(models.Model):
    JUNCTION = 'junction'
    AXIS_POINT = 'axis_point'
    INTERFACE = 'interface'
    OPERATIONAL = 'operational'
    ENTRY_EXIT = 'entry_exit'
    NODE_KIND_CHOICES = [
        (JUNCTION, 'Junction'),
        (AXIS_POINT, 'Axis point'),
        (INTERFACE, 'Transfer interface'),
        (OPERATIONAL, 'Operational position'),
        (ENTRY_EXIT, 'Entry or exit'),
    ]

    layout_version = models.ForeignKey(
        LayoutVersion, related_name='route_nodes', on_delete=models.CASCADE,
    )
    code = models.CharField(max_length=80)
    name = models.CharField(max_length=120)
    node_kind = models.CharField(max_length=16, choices=NODE_KIND_CHOICES, default=JUNCTION)
    point = models.JSONField(help_text='GeoJSON Point geometry using WGS-84 coordinates.')
    asset = models.ForeignKey(
        LayoutAsset, related_name='route_nodes', on_delete=models.CASCADE,
        blank=True, null=True,
    )
    operational_position = models.OneToOneField(
        OperationalPosition, related_name='route_node', on_delete=models.CASCADE,
        blank=True, null=True,
    )
    transfer_interface = models.OneToOneField(
        TransferInterface, related_name='route_node', on_delete=models.CASCADE,
        blank=True, null=True,
    )
    is_generated = models.BooleanField(default=False)
    is_enabled = models.BooleanField(default=True)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['code']
        constraints = [
            models.UniqueConstraint(
                fields=['layout_version', 'code'], name='unique_route_node_code',
            )
        ]

    def clean(self):
        if self.asset_id and self.asset.layout_version_id != self.layout_version_id:
            raise ValidationError({'asset': 'The asset must belong to the same layout version.'})
        if self.operational_position_id and self.operational_position.layout_version_id != self.layout_version_id:
            raise ValidationError({'operational_position': 'The position must belong to the same layout version.'})
        if self.transfer_interface_id and self.transfer_interface.layout_version.pk != self.layout_version_id:
            raise ValidationError({'transfer_interface': 'The interface must belong to the same layout version.'})

    def __str__(self):
        return self.code


class RouteEdge(models.Model):
    TRAVEL = 'travel'
    HANDLE = 'handle'
    HANDOFF = 'handoff'
    COUPLE = 'couple'
    UNCOUPLE = 'uncouple'
    WAIT = 'wait'
    EDGE_KIND_CHOICES = [
        (TRAVEL, 'Travel'), (HANDLE, 'Handle'), (HANDOFF, 'Handoff'),
        (COUPLE, 'Couple'), (UNCOUPLE, 'Uncouple'), (WAIT, 'Wait'),
    ]
    ROAD = 'road'
    FREE_DRIVE = 'free_drive'
    CRANE = 'crane'
    RAIL = 'rail'
    WATER = 'water'
    STATIC = 'static'
    MOVEMENT_MODE_CHOICES = [
        (ROAD, 'Road'), (FREE_DRIVE, 'Free drive'), (CRANE, 'Crane'),
        (RAIL, 'Rail'), (WATER, 'Water'), (STATIC, 'Static transfer'),
    ]

    layout_version = models.ForeignKey(
        LayoutVersion, related_name='route_edges', on_delete=models.CASCADE,
    )
    code = models.CharField(max_length=100)
    name = models.CharField(max_length=140, blank=True, default='')
    from_node = models.ForeignKey(RouteNode, related_name='outgoing_edges', on_delete=models.CASCADE)
    to_node = models.ForeignKey(RouteNode, related_name='incoming_edges', on_delete=models.CASCADE)
    edge_kind = models.CharField(max_length=12, choices=EDGE_KIND_CHOICES, default=TRAVEL)
    movement_mode = models.CharField(max_length=16, choices=MOVEMENT_MODE_CHOICES)
    source_axis = models.ForeignKey(
        LinearAxis, related_name='route_edges', on_delete=models.CASCADE,
        blank=True, null=True,
    )
    access_policy = models.ForeignKey(
        AccessPolicy, related_name='route_edges', on_delete=models.SET_NULL,
        blank=True, null=True,
    )
    distance_m = models.FloatField(default=0.0)
    nominal_duration_seconds = models.FloatField(blank=True, null=True)
    capacity = models.PositiveIntegerField(default=1)
    base_cost = models.FloatField(default=1.0)
    is_generated = models.BooleanField(default=False)
    is_enabled = models.BooleanField(default=True)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['code']
        constraints = [
            models.UniqueConstraint(
                fields=['layout_version', 'code'], name='unique_route_edge_code',
            ),
            models.CheckConstraint(check=~Q(from_node=models.F('to_node')), name='route_edge_distinct_nodes'),
        ]

    def clean(self):
        errors = {}
        if self.from_node_id and self.from_node.layout_version_id != self.layout_version_id:
            errors['from_node'] = 'The node must belong to the edge layout version.'
        if self.to_node_id and self.to_node.layout_version_id != self.layout_version_id:
            errors['to_node'] = 'The node must belong to the edge layout version.'
        if self.source_axis_id and self.source_axis.asset.layout_version_id != self.layout_version_id:
            errors['source_axis'] = 'The axis must belong to the edge layout version.'
        if self.access_policy_id and self.access_policy.layout_version_id != self.layout_version_id:
            errors['access_policy'] = 'The policy must belong to the edge layout version.'
        if errors:
            raise ValidationError(errors)

    def __str__(self):
        return self.code


class RouteEdgeRequirement(models.Model):
    route_edge = models.ForeignKey(
        RouteEdge, related_name='requirements', on_delete=models.CASCADE,
    )
    component_type = models.ForeignKey(
        'ComponentType', related_name='route_edge_requirements', on_delete=models.RESTRICT,
    )
    role = models.CharField(max_length=40, blank=True, default='')
    minimum_quantity = models.PositiveSmallIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['route_edge', 'component_type', 'role'],
                name='unique_route_edge_component_requirement',
            )
        ]


class LayoutPreset(models.Model):
    code = models.CharField(max_length=50)
    version = models.PositiveIntegerField(default=1)
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True, default='')
    root_asset_kind = models.CharField(max_length=24, choices=LayoutAsset.ASSET_KIND_CHOICES)
    definition = models.JSONField(default=dict)
    is_system = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name', '-version']
        constraints = [
            models.UniqueConstraint(fields=['code', 'version'], name='unique_layout_preset_version')
        ]

    def __str__(self):
        return f'{self.name} v{self.version}'


###################################
class WorkQueue(models.Model):
    name = models.CharField(max_length=30, unique=True)
    is_active = models.BooleanField(default=0)
    # equipment_pool
    description = models.CharField(max_length=30, unique=True, blank=True, null=True)

    current_user = models.ForeignKey(
        'auth.User',
        related_name='work_queue',
        on_delete=models.CASCADE, blank=True, null=True
    )

    location = models.ForeignKey(
        'Location',
        on_delete=models.RESTRICT, blank=True, null=True
    )
    # D-098 (POL-11): one queue per crane (QC) per vessel visit. Both links are
    # nullable so queues that predate D-098 (and the generic work-queue API)
    # keep working; discharge planning falls back to an unlinked queue only
    # when the visit has no queue of its own.
    crane = models.ForeignKey(
        'Che', related_name='work_queues', on_delete=models.RESTRICT,
        blank=True, null=True,
        help_text='The quay crane (STS) that works this queue.',
    )
    carrier_visit = models.ForeignKey(
        'CarrierVisit', related_name='work_queues', on_delete=models.RESTRICT,
        blank=True, null=True,
        help_text='The vessel visit this queue belongs to.',
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['crane', 'carrier_visit'],
                condition=models.Q(crane__isnull=False, carrier_visit__isnull=False),
                name='unique_work_queue_per_crane_per_visit',
                violation_error_message='This crane already has a work queue for this vessel visit.',
            ),
        ]

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        errors = {}
        if self.crane_id is not None:
            crane = self.crane
            if crane.equipment_type.equipment_type != EquipmentType.STS:
                errors['crane'] = 'A work queue crane must be a quay crane (STS).'
            elif self.location_id is not None and crane.location_id != self.location_id:
                errors['crane'] = 'Crane belongs to another terminal.'
        if self.carrier_visit_id is not None:
            visit = self.carrier_visit
            if visit.visit_type != CarrierVisit.VESSEL:
                errors['carrier_visit'] = 'A work queue can only belong to a vessel visit.'
            elif self.location_id is not None and visit.location_id != self.location_id:
                errors['carrier_visit'] = 'Vessel visit belongs to another terminal.'
        if errors:
            raise ValidationError(errors)


###################################
class Order(models.Model):
    MOVE_IN = 'IN'
    MOVE_OUT = 'OT'
    HOUSEKEEPING = 'HK'
    SHIFT = 'SF'

    ORDER_TYPES = [
        (MOVE_IN, 'Move In'),
        (MOVE_OUT, 'Move Out'),
        (HOUSEKEEPING, 'Housekeeping'),
        (SHIFT, 'Shift'),
    ]

    DRAFT = 'draft'
    PLANNED = 'planned'
    RELEASED = 'released'
    IN_PROGRESS = 'in_progress'
    COMPLETE = 'complete'
    FAILED = 'failed'
    CANCELLED = 'cancelled'
    STATUS_CHOICES = [
        (DRAFT, 'Draft'),
        (PLANNED, 'Planned'),
        (RELEASED, 'Released'),
        (IN_PROGRESS, 'In progress'),
        (COMPLETE, 'Complete'),
        (FAILED, 'Failed'),
        (CANCELLED, 'Cancelled'),
    ]

    order_type = models.CharField(
        max_length=2,
        choices=ORDER_TYPES,
        default=HOUSEKEEPING,
    )
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=DRAFT)
    priority = models.PositiveSmallIntegerField(
        default=100,
        validators=[MinValueValidator(1), MaxValueValidator(999)],
        help_text='Dispatch priority; lower values are dispatched first.',
    )
    container_number = models.ForeignKey(
        'ContainerVisit', related_name='container_visit', blank=True, null=True,
        on_delete=models.CASCADE,
    )
    work_queue = models.ForeignKey(
        'WorkQueue', related_name='orders', blank=True, null=True,
        on_delete=models.CASCADE,
    )
    ## expected time of completion
    ## actual time of completion
    etc = models.DateTimeField('expected time of completion', blank=True, null=True)
    atc = models.DateTimeField('actual time of completion', blank=True, null=True)
    released_at = models.DateTimeField(blank=True, null=True)
    completed_at = models.DateTimeField(blank=True, null=True)
    # D-056 SME N4: a job whose move had a simulator skip still counts as done;
    # this flag says so (FE-1 badge, KPI-1 exclusion, POL-11 queue counts).
    skipped_by_simulator = models.BooleanField(
        default=False,
        help_text='D-056: a step of this job was skipped by the simulator (simulator failure).',
    )
    from_position = models.ForeignKey(
        'OperationalPosition',
        on_delete=models.RESTRICT,
        related_name='from_position', blank=True, null=True
    )
    to_position = models.ForeignKey(
        'OperationalPosition',
        on_delete=models.RESTRICT,
        related_name='to_position', blank=True, null=True
    )

    def __str__(self):
        work_queue_name = self.work_queue.name if self.work_queue_id else "Unassigned"
        container_ref = self.container_number if self.container_number_id else "No Container"
        return f"{work_queue_name}-{self.pk}-{container_ref}"


class IntegrationInbox(models.Model):
    PENDING = 'pending'
    PROCESSED = 'processed'
    FAILED = 'failed'
    STATUS_CHOICES = [
        (PENDING, 'Pending'), (PROCESSED, 'Processed'), (FAILED, 'Failed'),
    ]

    event_id = models.UUIDField(primary_key=True)
    source = models.CharField(max_length=40)
    topic = models.CharField(max_length=300)
    schema = models.CharField(max_length=100)
    payload = models.JSONField()
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=PENDING)
    error = models.TextField(blank=True, default='')
    received_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ['received_at']


class IntegrationOutbox(models.Model):
    event_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    topic = models.CharField(max_length=300)
    schema = models.CharField(max_length=100)
    payload = models.JSONField()
    qos = models.PositiveSmallIntegerField(default=1)
    retain = models.BooleanField(default=False)
    attempts = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    published_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ['created_at']


class ExecutionSkip(models.Model):
    """D-056 BE-2: one OES ``step_skipped`` (one per ``SkipId``), as MiniTOS applied it.

    The audit record FE-1 ("Skipped by simulator (simulator failure)") and
    KPI-1 (distinct ``container_visit`` over skips; F2 time base from
    ``stuck_since_ms`` / ``affected_che_ids``) read. CHE ids are MiniTOS
    ``Che`` pks (the TOS CHE ids OES sends).
    """

    WAIT_CHOICES = [(value, value) for value in ('W1', 'W2', 'W3', 'W4', 'STALL')]
    SKIPPED_STEP_CHOICES = [
        (value, value) for value in (
            'tt_drive_to_source', 'qc_cycle', 'rtg_positioning',
            'tt_drive_to_destination', 'rtg_drop',
        )
    ]

    skip_id = models.UUIDField(unique=True)
    event_id = models.UUIDField(blank=True, null=True, help_text='The step_skipped event id.')
    order = models.ForeignKey(
        'Order', related_name='execution_skips', on_delete=models.CASCADE,
    )
    container_visit = models.ForeignKey(
        'ContainerVisit', related_name='execution_skips', on_delete=models.SET_NULL,
        blank=True, null=True,
    )
    container_number = models.CharField(max_length=11, blank=True, default='')
    order_leg = models.ForeignKey(
        'OrderLeg', related_name='execution_skips', on_delete=models.SET_NULL,
        blank=True, null=True, help_text='The skipped live leg.',
    )
    che = models.ForeignKey(
        'Che', related_name='+', on_delete=models.SET_NULL, blank=True, null=True,
        help_text='The stuck CHE (the skipped leg\'s CHE).',
    )
    from_che = models.ForeignKey(
        'Che', related_name='+', on_delete=models.SET_NULL, blank=True, null=True,
    )
    to_che = models.ForeignKey(
        'Che', related_name='+', on_delete=models.SET_NULL, blank=True, null=True,
    )
    handoff_id = models.UUIDField(blank=True, null=True)
    reason = models.CharField(max_length=40, choices=ExceptionReason.choices)
    detail = models.CharField(max_length=200, blank=True, default='')
    wait = models.CharField(max_length=8, choices=WAIT_CHOICES)
    skipped_step = models.CharField(max_length=32, choices=SKIPPED_STEP_CHOICES)
    stuck_since_ms = models.BigIntegerField()
    affected_che_ids = models.JSONField(default=list)
    occurred_at = models.DateTimeField(help_text='Skip time (simulation time).')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['occurred_at', 'pk']

    def __str__(self):
        return f'Skip {self.skip_id} ({self.wait}, {self.skipped_step}) on order {self.order_id}'


class ScenarioResetEpoch(models.Model):
    """QA M2: the reset epoch (generation marker) of the current scenario run.

    ``make scenario-reset`` writes one row with the same opaque value into both
    services. Every MiniTOS outbox envelope carries it as ``reset_epoch`` and the
    OES execution-event consumer ignores envelopes from any other epoch, so a
    message queued or in flight from the previous run cannot change the new one.
    No row (normal operation, or a reset without ``--reset-epoch``) means no fence.
    """

    epoch = models.CharField(max_length=64)
    scenario = models.CharField(max_length=40, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'{self.scenario or "scenario"} reset epoch {self.epoch}'

###################################
class OrderRoutePlan(models.Model):
    DRAFT = 'draft'
    ACTIVE = 'active'
    SUPERSEDED = 'superseded'
    COMPLETED = 'completed'
    STATUS_CHOICES = [
        (DRAFT, 'Draft'), (ACTIVE, 'Active'),
        (SUPERSEDED, 'Superseded'), (COMPLETED, 'Completed'),
    ]

    order = models.ForeignKey(Order, related_name='route_plans', on_delete=models.CASCADE)
    layout_version = models.ForeignKey(
        LayoutVersion, related_name='order_route_plans', on_delete=models.RESTRICT,
    )
    version = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=DRAFT)
    calculated_at = models.DateTimeField(auto_now_add=True)
    cost = models.FloatField(default=0.0)
    reason = models.TextField(blank=True, default='')

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['order', 'version'], name='unique_route_plan_order_version')
        ]

    def __str__(self):
        return f'Order {self.order_id} route v{self.version}'


###################################
class OrderLeg(models.Model):
    MOVE = 'move'
    HANDLE = 'handle'
    HANDOFF = 'handoff'
    WAIT = 'wait'
    LEG_KIND_CHOICES = [
        (MOVE, 'Move'), (HANDLE, 'Handle'), (HANDOFF, 'Handoff'), (WAIT, 'Wait'),
    ]
    PLANNED = 'planned'
    DISPATCHED = 'dispatched'
    WORKING = 'working'
    COMPLETE = 'complete'
    FAILED = 'failed'
    BLOCKED = 'blocked'
    CANCELLED = 'cancelled'
    STATUS_CHOICES = [
        (PLANNED, 'Planned'), (DISPATCHED, 'Dispatched'), (WORKING, 'Working'),
        (COMPLETE, 'Complete'), (FAILED, 'Failed'), (BLOCKED, 'Blocked'),
        (CANCELLED, 'Cancelled'),
    ]

    order = models.ForeignKey(
        'Order', related_name='order_legs',
        on_delete=models.CASCADE, blank=True, null=True,
    )
    route_plan = models.ForeignKey(
        OrderRoutePlan, related_name='legs', on_delete=models.CASCADE,
        blank=True, null=True,
    )
    sequence = models.PositiveIntegerField(default=1)
    leg_kind = models.CharField(max_length=10, choices=LEG_KIND_CHOICES, default=MOVE)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=PLANNED)
    che = models.ForeignKey(
        'Che',
        on_delete=models.RESTRICT, blank=True, null=True,
    )
    equipment_type = models.ForeignKey(
        'EquipmentType', related_name='order_legs', on_delete=models.RESTRICT,
        blank=True, null=True,
    )
    distance = models.FloatField(blank=True, null=True)
    start_position = models.ForeignKey(
        'OperationalPosition',
        on_delete=models.RESTRICT,
        related_name='starting_order_legs', blank=True, null=True
    )
    end_position = models.ForeignKey(
        'OperationalPosition',
        on_delete=models.RESTRICT,
        related_name='ending_order_legs', blank=True, null=True
    )
    planned_start = models.DateTimeField(blank=True, null=True)
    planned_end = models.DateTimeField(blank=True, null=True)
    actual_start = models.DateTimeField(blank=True, null=True)
    actual_end = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ['order_id', 'sequence']
        constraints = [
            models.UniqueConstraint(
                fields=['route_plan', 'sequence'], condition=Q(route_plan__isnull=False),
                name='unique_order_leg_sequence_per_plan',
            )
        ]

    def __str__(self):
        if self.order_id:
            order_ref = self.order
            container_ref = self.order.container_number if self.order.container_number_id else "No Container"
            return f"{order_ref}-{self.id}-{container_ref}"
        return f"OrderLeg #{self.id}"


class OrderLegRouteEdge(models.Model):
    order_leg = models.ForeignKey(
        OrderLeg, related_name='route_edges', on_delete=models.CASCADE,
    )
    route_edge = models.ForeignKey(
        RouteEdge, related_name='order_leg_usages', on_delete=models.RESTRICT,
    )
    sequence = models.PositiveIntegerField()

    class Meta:
        ordering = ['order_leg_id', 'sequence']
        constraints = [
            models.UniqueConstraint(
                fields=['order_leg', 'sequence'], name='unique_route_edge_sequence_per_leg',
            )
        ]


###################################
class Che(models.Model):
    # Cached TIC4.0 power/activity facts plus MiniTOS operational assignment facts.
    powered_on = models.BooleanField(default=False)
    working = models.BooleanField(default=False)
    is_available = models.BooleanField(default=False)
    is_dispatched = models.BooleanField(default=False)
    is_in_maintenance = models.BooleanField(default=False)
    name = models.CharField(max_length=30, unique=True)
    equipment_type = models.ForeignKey(
        'EquipmentType',
        on_delete=models.CASCADE,
    )
    current_asset = models.ForeignKey(
        'LayoutAsset', related_name='current_ches',
        on_delete=models.SET_NULL, blank=True, null=True
    )
    current_user = models.ForeignKey(
        'auth.User',
        related_name='equipments',
        on_delete=models.RESTRICT, blank=True, null=True
    )
    # highlighted = models.TextField()

    latitude = models.FloatField(blank=True, null=True)
    longitude = models.FloatField(blank=True, null=True)
    rotation = models.FloatField(blank=True, null=False, default=0.0)  # Rotation in degrees, default to 0.0
    location = models.ForeignKey(
        'Location',
        on_delete=models.CASCADE,
    )

    last_maintenance = models.DateTimeField(blank=True, null=True)
    state_updated_at = models.DateTimeField(auto_now=True)
    # assigned_tasks: This would be a ManyToMany or ForeignKey to a Task/Order model

    def __str__(self):
        return self.name

    def _component_value(self, name, default):
        if not self.pk:
            return getattr(self, '_pending_component_values', {}).get(name, default)
        from .services.che_components import get_che_legacy_value
        return get_che_legacy_value(self, name, default)

    def _set_component_value(self, name, value):
        if not hasattr(self, '_pending_component_values'):
            self._pending_component_values = {}
        self._pending_component_values[name] = value

    @property
    def fuel_level(self):
        return self._component_value('fuel_level', 100.0)

    @fuel_level.setter
    def fuel_level(self, value):
        self._set_component_value('fuel_level', value)

    @property
    def twistlock_closed(self):
        return self._component_value('twistlock_closed', False)

    @twistlock_closed.setter
    def twistlock_closed(self, value):
        self._set_component_value('twistlock_closed', value)

    @property
    def running_hours(self):
        return self._component_value('running_hours', 0.0)

    @running_hours.setter
    def running_hours(self, value):
        self._set_component_value('running_hours', value)

    @property
    def running_hours_since_last_maintenance(self):
        return self._component_value('running_hours_since_last_maintenance', 0.0)

    @running_hours_since_last_maintenance.setter
    def running_hours_since_last_maintenance(self, value):
        self._set_component_value('running_hours_since_last_maintenance', value)


###################################
class EquipmentType(models.Model):
    name = models.CharField(max_length=30, unique=True)

    TT = 'TT'
    AVG = 'AVG'
    SC = 'SC'
    AS = 'AS'
    RS = 'RS'
    TH = 'TH'
    EH = 'EH'
    FL = 'FL'
    RTG = 'RTG'
    ARTG = 'ARTG'
    RGC = 'RGC'
    RMG = 'RMG'
    ARMG = 'ARMG'
    STS = 'STS'

    EQUIPMENT_TYPES = [
        (TT, 'Terminal Tractor'),
        (AVG, 'Automated Guided Vehicle'),
        (SC, 'Shuttle Carrier'),
        (AS, 'Auto Shuttle Carrier'),
        (RS, 'Reach Stacker'),
        (TH, 'Top Handler'),
        (EH, 'Empty Handler'),
        (FL, 'Forklift'),
        (RTG, 'RT Gantry'),
        (ARTG, 'Auto Rail Gantry'),
        (RGC, 'Rail Gantry Crane'),
        (RMG, 'Rail Mounted Gantry Crane'),
        (ARMG, 'Auto Rail Mounted Gantry Crane'),
        (STS, 'Ship to Shore'),
    ]
    ## Is Yard Equipment, Quay Equipment, Rail Equipment, Gate Equipment, Horizontal Transport
    is_horizontal_transport = models.BooleanField(default=False)
    ## If can move containers within the yard
    is_yard_equipment = models.BooleanField(default=False)
    ## If can move containers from or to a vessel, barge, or train
    is_quay_equipment = models.BooleanField(default=False)
    is_rail_equipment = models.BooleanField(default=False)
    ## if can move containers from or to a truck.
    is_gate_equipment = models.BooleanField(default=False)
    ## Equipment dimensions and capabilities
    length_m = models.FloatField(default=0.0)
    width_m = models.FloatField(default=0.0)
    height_m = models.FloatField(default=0.0)
    max_lift_weight_kg = models.FloatField(default=0.0)
    is_twin_capeable = models.BooleanField(default=False)

    ## Energy source: Diesel, Electric, Hybrid, etc.
    Diesel = 'Diesel'
    Electric = 'Electric'
    Hybrid = 'Hybrid'
    Gas = 'Gas'
    Other = 'Other'

    ENERGY_SOURCE_CHOICES = [
        (Diesel, 'Diesel'),
        (Electric, 'Electric'),
        (Hybrid, 'Hybrid'),
        (Gas, 'Gas'),
        (Other, 'Other'),
    ]
    energy_source = models.CharField(
        max_length=10,
        choices=ENERGY_SOURCE_CHOICES,
        default=Diesel,
    )
    ## Maintenance schedule and intervals
    minor_maintenance_interval_hours = models.IntegerField(default=100000)
    major_maintenance_interval_hours = models.IntegerField(default=500000)

    ## Autromated or manual operation
    is_automated = models.BooleanField(default=False)

    stacking_capacity = models.IntegerField(default=1)

    equipment_type = models.CharField(
        max_length=4,
        choices=EQUIPMENT_TYPES,
        default=SC,
    )

    def __str__(self):
        return self.name

    def _component_profile_value(self, name, default):
        if not self.pk:
            return getattr(self, '_pending_component_defaults', {}).get(name, default)
        from .services.che_components import get_equipment_type_legacy_value
        return get_equipment_type_legacy_value(self, name, default)

    def _set_component_profile_value(self, name, value):
        if not hasattr(self, '_pending_component_defaults'):
            self._pending_component_defaults = {}
        self._pending_component_defaults[name] = value

    @property
    def driving_speed_full_load_kmh(self):
        return self._component_profile_value('driving_speed_full_load_kmh', 0.0)

    @driving_speed_full_load_kmh.setter
    def driving_speed_full_load_kmh(self, value):
        self._set_component_profile_value('driving_speed_full_load_kmh', value)

    @property
    def driving_speed_empty_kmh(self):
        return self._component_profile_value('driving_speed_empty_kmh', 0.0)

    @driving_speed_empty_kmh.setter
    def driving_speed_empty_kmh(self, value):
        self._set_component_profile_value('driving_speed_empty_kmh', value)

    @property
    def lifting_speed_full_load_m_per_min(self):
        return self._component_profile_value('lifting_speed_full_load_m_per_min', 0.0)

    @lifting_speed_full_load_m_per_min.setter
    def lifting_speed_full_load_m_per_min(self, value):
        self._set_component_profile_value('lifting_speed_full_load_m_per_min', value)

    @property
    def lifting_speed_empty_m_per_min(self):
        return self._component_profile_value('lifting_speed_empty_m_per_min', 0.0)

    @lifting_speed_empty_m_per_min.setter
    def lifting_speed_empty_m_per_min(self, value):
        self._set_component_profile_value('lifting_speed_empty_m_per_min', value)

    @property
    def power_rating_kw(self):
        return self._component_profile_value('power_rating_kw', 0.0)

    @power_rating_kw.setter
    def power_rating_kw(self, value):
        self._set_component_profile_value('power_rating_kw', value)

    @property
    def engine_type(self):
        return self._component_profile_value('engine_type', None)

    @engine_type.setter
    def engine_type(self, value):
        self._set_component_profile_value('engine_type', value)

    @property
    def fuel_tank_capacity(self):
        return self._component_profile_value('fuel_tank_capacity', 0.0)

    @fuel_tank_capacity.setter
    def fuel_tank_capacity(self, value):
        self._set_component_profile_value('fuel_tank_capacity', value)

    @property
    def turning_radius_m(self):
        return self._component_profile_value('turning_radius_m', 0.0)

    @turning_radius_m.setter
    def turning_radius_m(self, value):
        self._set_component_profile_value('turning_radius_m', value)


###################################
class ComponentType(models.Model):
    CHE = 'che'
    DRIVE = 'drive'
    HOIST = 'hoist'
    TROLLEY = 'trolley'
    GANTRY = 'gantry'
    BOOM = 'boom'
    SPREADER = 'spreader'
    POWER_SOURCE = 'energysupply'
    ENERGY_STORE = 'energystoragesystem'
    OTHER = 'other'

    COMPONENT_TYPES = [
        (CHE, 'CHE'),
        (DRIVE, 'Drive'),
        (HOIST, 'Hoist'),
        (TROLLEY, 'Trolley'),
        (GANTRY, 'Gantry'),
        (BOOM, 'Boom'),
        (SPREADER, 'Spreader'),
        (POWER_SOURCE, 'Energy supply'),
        (ENERGY_STORE, 'Energy storage system'),
        (OTHER, 'Other'),
    ]

    code = models.CharField(max_length=24, choices=COMPONENT_TYPES, unique=True)
    name = models.CharField(max_length=60)
    tic40_subject = models.CharField(max_length=40, blank=True, default='')
    description = models.TextField(blank=True, default='')
    is_motion_component = models.BooleanField(default=False)
    is_energy_component = models.BooleanField(default=False)
    supports_multiple = models.BooleanField(default=False)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class EquipmentTypeComponent(models.Model):
    equipment_type = models.ForeignKey(
        'EquipmentType', related_name='component_profiles', on_delete=models.CASCADE
    )
    component_type = models.ForeignKey(
        'ComponentType', related_name='equipment_type_profiles', on_delete=models.RESTRICT
    )
    role = models.CharField(max_length=40)
    display_name = models.CharField(max_length=80)
    parent_role = models.CharField(max_length=40, blank=True, default='')
    is_required = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True)
    quantity = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1)])
    default_configuration = models.JSONField(blank=True, default=dict)

    class Meta:
        ordering = ['equipment_type__name', 'role']
        constraints = [
            models.UniqueConstraint(
                fields=['equipment_type', 'role'], name='unique_equipment_type_component_role'
            ),
        ]

    def __str__(self):
        return f'{self.equipment_type.name}: {self.display_name}'


class CheComponent(models.Model):
    che = models.ForeignKey('Che', related_name='components', on_delete=models.CASCADE)
    component_type = models.ForeignKey(
        'ComponentType', related_name='installed_components', on_delete=models.RESTRICT
    )
    template = models.ForeignKey(
        'EquipmentTypeComponent', related_name='installed_components',
        on_delete=models.SET_NULL, blank=True, null=True,
    )
    parent = models.ForeignKey(
        'self', related_name='children', on_delete=models.SET_NULL, blank=True, null=True
    )
    role = models.CharField(max_length=40)
    name = models.CharField(max_length=80)
    manufacturer = models.CharField(max_length=80, blank=True, default='')
    model = models.CharField(max_length=80, blank=True, default='')
    serial_number = models.CharField(max_length=100, blank=True, default='')
    installed_at = models.DateTimeField(blank=True, null=True)
    removed_at = models.DateTimeField(blank=True, null=True)
    is_active = models.BooleanField(default=True)
    metadata = models.JSONField(blank=True, default=dict)

    class Meta:
        ordering = ['che__name', 'role']
        constraints = [
            models.UniqueConstraint(fields=['che', 'role'], name='unique_che_component_role'),
        ]

    def __str__(self):
        return f'{self.che.name}: {self.name}'


class Engine(models.Model):
    component = models.OneToOneField(
        'CheComponent', related_name='engine', on_delete=models.CASCADE
    )
    engine_type = models.CharField(max_length=80, blank=True, default='')
    fuel_type = models.CharField(max_length=40, blank=True, default='diesel')
    rated_power_kw = models.FloatField(default=0.0, validators=[MinValueValidator(0.0)])
    nominal_rpm = models.FloatField(default=0.0, validators=[MinValueValidator(0.0)])
    running_hours = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    hours_since_maintenance = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    def __str__(self):
        return f'Engine for {self.component}'


class Battery(models.Model):
    component = models.OneToOneField(
        'CheComponent', related_name='battery', on_delete=models.CASCADE
    )
    chemistry = models.CharField(max_length=40, blank=True, default='')
    capacity_kwh = models.FloatField(default=0.0, validators=[MinValueValidator(0.0)])
    nominal_voltage_v = models.FloatField(default=0.0, validators=[MinValueValidator(0.0)])
    max_charge_power_kw = models.FloatField(default=0.0, validators=[MinValueValidator(0.0)])
    max_discharge_power_kw = models.FloatField(default=0.0, validators=[MinValueValidator(0.0)])
    minimum_soc_percent = models.FloatField(
        default=0.0, validators=[MinValueValidator(0.0), MaxValueValidator(100.0)]
    )
    maximum_soc_percent = models.FloatField(
        default=100.0, validators=[MinValueValidator(0.0), MaxValueValidator(100.0)]
    )

    def __str__(self):
        return f'Battery for {self.component}'


class EnergyTank(models.Model):
    component = models.OneToOneField(
        'CheComponent', related_name='energy_tank', on_delete=models.CASCADE
    )
    fuel_type = models.CharField(max_length=40, blank=True, default='diesel')
    capacity_l = models.FloatField(default=0.0, validators=[MinValueValidator(0.0)])

    def __str__(self):
        return f'Energy tank for {self.component}'


class MotionAxis(models.Model):
    component = models.OneToOneField(
        'CheComponent', related_name='motion_axis', on_delete=models.CASCADE
    )
    maximum_speed_empty_m_s = models.FloatField(default=0.0, validators=[MinValueValidator(0.0)])
    maximum_speed_loaded_m_s = models.FloatField(default=0.0, validators=[MinValueValidator(0.0)])
    maximum_acceleration_m_s2 = models.FloatField(default=0.0, validators=[MinValueValidator(0.0)])
    maximum_deceleration_m_s2 = models.FloatField(default=0.0, validators=[MinValueValidator(0.0)])
    motion_deadband_m_s = models.FloatField(default=0.01, validators=[MinValueValidator(0.0)])
    minimum_position_m = models.FloatField(blank=True, null=True)
    maximum_position_m = models.FloatField(blank=True, null=True)
    turning_radius_m = models.FloatField(default=0.0, validators=[MinValueValidator(0.0)])
    cumulative_motion_hours = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    cumulative_distance_m = models.DecimalField(max_digits=16, decimal_places=2, default=0)

    def __str__(self):
        return f'Motion axis for {self.component}'


class Spreader(models.Model):
    component = models.OneToOneField(
        'CheComponent', related_name='spreader', on_delete=models.CASCADE
    )
    twin_capable = models.BooleanField(default=False)
    tandem_capable = models.BooleanField(default=False)
    supported_sizes_ft = models.JSONField(blank=True, default=list)
    current_size_ft = models.PositiveSmallIntegerField(blank=True, null=True)
    twistlocks_locked = models.BooleanField(default=False)
    landed = models.BooleanField(default=False)
    container_present = models.BooleanField(default=False)

    def __str__(self):
        return f'Spreader for {self.component}'


class SignalDefinition(models.Model):
    BOOLEAN = 'boolean'
    INTEGER = 'integer'
    FLOAT = 'float'
    STRING = 'string'
    JSON = 'json'
    DATA_TYPES = [
        (BOOLEAN, 'Boolean'),
        (INTEGER, 'Integer'),
        (FLOAT, 'Float'),
        (STRING, 'String'),
        (JSON, 'JSON'),
    ]

    CURRENT = 'current'
    STATE = 'state'
    CUMULATIVE = 'cumulative'
    EVENT = 'event'
    VALUE_KINDS = [
        (CURRENT, 'Current value'),
        (STATE, 'State'),
        (CUMULATIVE, 'Cumulative value'),
        (EVENT, 'Event'),
    ]

    component_type = models.ForeignKey(
        'ComponentType', related_name='signal_definitions', on_delete=models.CASCADE
    )
    code = models.CharField(max_length=100, unique=True)
    name = models.CharField(max_length=100)
    tic40_path = models.CharField(max_length=240, blank=True, default='')
    data_type = models.CharField(max_length=12, choices=DATA_TYPES)
    unit = models.CharField(max_length=30, blank=True, default='')
    value_kind = models.CharField(max_length=12, choices=VALUE_KINDS, default=CURRENT)
    standard_version = models.CharField(max_length=20, blank=True, default='2026.019')
    description = models.TextField(blank=True, default='')
    is_required_for_oee = models.BooleanField(default=False)

    class Meta:
        ordering = ['component_type__name', 'code']

    def __str__(self):
        return self.code


class SignalBinding(models.Model):
    SPARKPLUG = 'sparkplug'
    MQTT = 'mqtt'
    REST = 'rest'
    SIMULATOR = 'simulator'
    MANUFACTURER = 'manufacturer'
    MANUAL = 'manual'
    SOURCE_PROTOCOLS = [
        (SPARKPLUG, 'Sparkplug B'),
        (MQTT, 'MQTT'),
        (REST, 'REST API'),
        (SIMULATOR, 'Simulator'),
        (MANUFACTURER, 'Manufacturer interface'),
        (MANUAL, 'Manual'),
    ]

    component = models.ForeignKey(
        'CheComponent', related_name='signal_bindings', on_delete=models.CASCADE
    )
    signal_definition = models.ForeignKey(
        'SignalDefinition', related_name='bindings', on_delete=models.RESTRICT
    )
    source_protocol = models.CharField(
        max_length=16, choices=SOURCE_PROTOCOLS, default=SIMULATOR
    )
    source_metric = models.CharField(max_length=160)
    source_topic = models.CharField(max_length=240, blank=True, default='')
    scale_factor = models.FloatField(default=1.0)
    offset = models.FloatField(default=0.0)
    is_enabled = models.BooleanField(default=True)

    class Meta:
        ordering = ['component__che__name', 'signal_definition__code']
        constraints = [
            models.UniqueConstraint(
                fields=['component', 'signal_definition'], name='unique_component_signal_binding'
            ),
        ]

    def __str__(self):
        return f'{self.component}: {self.signal_definition.code}'


class CurrentSignalValue(models.Model):
    GOOD = 'good'
    UNCERTAIN = 'uncertain'
    BAD = 'bad'
    STALE = 'stale'
    QUALITIES = [
        (GOOD, 'Good'),
        (UNCERTAIN, 'Uncertain'),
        (BAD, 'Bad'),
        (STALE, 'Stale'),
    ]

    binding = models.OneToOneField(
        'SignalBinding', related_name='current_value', on_delete=models.CASCADE
    )
    value = models.JSONField(blank=True, null=True)
    source_timestamp = models.DateTimeField(blank=True, null=True)
    recorded_at = models.DateTimeField(auto_now=True)
    quality = models.CharField(max_length=10, choices=QUALITIES, default=GOOD)
    sequence = models.PositiveBigIntegerField(blank=True, null=True)

    def __str__(self):
        return f'{self.binding.signal_definition.code}={self.value}'


class OperationalStateInterval(models.Model):
    OFF = 'off'
    IDLE = 'idle'
    WORKING = 'working'
    FAULT = 'fault'
    MAINTENANCE = 'maintenance'
    UNKNOWN = 'unknown'
    STATES = [
        (OFF, 'Off'),
        (IDLE, 'Idle'),
        (WORKING, 'Working'),
        (FAULT, 'Fault'),
        (MAINTENANCE, 'Maintenance'),
        (UNKNOWN, 'Unknown'),
    ]

    che = models.ForeignKey('Che', related_name='state_intervals', on_delete=models.CASCADE)
    state = models.CharField(max_length=12, choices=STATES)
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField(blank=True, null=True)
    source = models.CharField(max_length=40, blank=True, default='derived')
    reason = models.CharField(max_length=240, blank=True, default='')
    confidence = models.FloatField(
        default=1.0, validators=[MinValueValidator(0.0), MaxValueValidator(1.0)]
    )

    class Meta:
        ordering = ['-started_at']
        constraints = [
            models.UniqueConstraint(
                fields=['che'], condition=Q(ended_at__isnull=True),
                name='one_open_operational_state_per_che',
            ),
        ]

    def __str__(self):
        return f'{self.che.name}: {self.get_state_display()}'


class HandlingCycle(models.Model):
    IN_PROGRESS = 'in_progress'
    COMPLETED = 'completed'
    FAILED = 'failed'
    ABORTED = 'aborted'
    RESULTS = [
        (IN_PROGRESS, 'In progress'),
        (COMPLETED, 'Completed'),
        (FAILED, 'Failed'),
        (ABORTED, 'Aborted'),
    ]

    che = models.ForeignKey('Che', related_name='handling_cycles', on_delete=models.CASCADE)
    order_leg = models.ForeignKey(
        'OrderLeg', related_name='handling_cycles', on_delete=models.SET_NULL,
        blank=True, null=True,
    )
    container_visit = models.ForeignKey(
        'ContainerVisit', related_name='handling_cycles', on_delete=models.SET_NULL,
        blank=True, null=True,
    )
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField(blank=True, null=True)
    result = models.CharField(max_length=12, choices=RESULTS, default=IN_PROGRESS)
    ideal_cycle_seconds = models.PositiveIntegerField(blank=True, null=True)
    start_latitude = models.FloatField(blank=True, null=True)
    start_longitude = models.FloatField(blank=True, null=True)
    end_latitude = models.FloatField(blank=True, null=True)
    end_longitude = models.FloatField(blank=True, null=True)
    metadata = models.JSONField(blank=True, default=dict)

    class Meta:
        ordering = ['-started_at']

    def __str__(self):
        return f'{self.che.name} cycle {self.pk or "new"}'



###################################
class CarrierService(models.Model):
    MONDAY = 'Monday'
    TUESDAY = 'Tuesday'
    WEDNESDAY = 'Wednesday'
    THURSDAY = 'Thursday'
    FRIDAY = 'Friday'
    SATURDAY = 'Saturday'
    SUNDAY = 'Sunday'

    WEEKDAYS = [
        (MONDAY, 'Monday'),
        (TUESDAY, 'Tuesday'),
        (WEDNESDAY, 'Wednesday'),
        (THURSDAY, 'Thursday'),
        (FRIDAY, 'Friday'),
        (SATURDAY, 'Saturday'),
        (SUNDAY, 'Sunday'),
    ]

    MONTHLY_PATTERN_DAY = 'Day'
    MONTHLY_PATTERN_SUNDAY = 'Sunday'
    MONTHLY_PATTERN_MONDAY = 'Monday'
    MONTHLY_PATTERN_TUESDAY = 'Tuesday'
    MONTHLY_PATTERN_WEDNESDAY = 'Wednesday'
    MONTHLY_PATTERN_THURSDAY = 'Thursday'
    MONTHLY_PATTERN_FRIDAY = 'Friday'
    MONTHLY_PATTERN_SATURDAY = 'Saturday'

    MONTHLY_PATTERNS = [
        (MONTHLY_PATTERN_DAY, 'Day'),
        (MONTHLY_PATTERN_SUNDAY, 'Sunday'),
        (MONTHLY_PATTERN_MONDAY, 'Monday'),
        (MONTHLY_PATTERN_TUESDAY, 'Tuesday'),
        (MONTHLY_PATTERN_WEDNESDAY, 'Wednesday'),
        (MONTHLY_PATTERN_THURSDAY, 'Thursday'),
        (MONTHLY_PATTERN_FRIDAY, 'Friday'),
        (MONTHLY_PATTERN_SATURDAY, 'Saturday'),
    ]

    WEEKMONTH_ORDINALS = [
        ('First', 'First'),
        ('Second', 'Second'),
        ('Third', 'Third'),
        ('Fourth', 'Fourth'),
        ('Last', 'Last'),
    ]

    END_ON_THIS_DAY = 'on this day'
    END_AFTER = 'after'
    END_NEVER = 'no end date'

    END_CHOICES = [
        (END_ON_THIS_DAY, 'On this day'),
        (END_AFTER, 'After'),
        (END_NEVER, 'No end date'),
    ]

    REPEAT_DAILY = 'Daily'
    REPEAT_WEEKLY = 'Weekly'
    REPEAT_MONTHLY = 'Monthly'
    REPEAT_YEARLY = 'Yearly'

    REPEAT_CHOICES = [
        (REPEAT_DAILY, 'Daily'),
        (REPEAT_WEEKLY, 'Weekly'),
        (REPEAT_MONTHLY, 'Monthly'),
        (REPEAT_YEARLY, 'Yearly'),
    ]

    name = models.CharField(max_length=50, unique=True)
    location = models.ForeignKey(
        'Location',
        on_delete=models.RESTRICT,
        related_name='carrier_services'
    )

    VESSEL = 'Vessel'
    BARGE = 'Barge'
    TRUCK = 'Truck'
    TRAIN = 'Train'

    VISIT_TYPES = [
        (VESSEL, 'Vessel'),
        (BARGE, 'Barge'),
        (TRUCK, 'Truck'),
        (TRAIN, 'Train'),
    ]

    name = models.CharField(max_length=30, unique=True)
    carrier_service_type = models.CharField(
        max_length=10,
        choices=VISIT_TYPES,
        default=VESSEL,
    )

    start_date = models.DateField()
    end_date = models.DateField(blank=True, null=True)
    end_type = models.CharField(max_length=15, choices=END_CHOICES, default=END_NEVER)
    end_after_occurrences = IntegerRangeField(min_value=1, max_value=100, blank=True, null=True)

    repeat = models.CharField(max_length=10, choices=REPEAT_CHOICES, default=REPEAT_DAILY)
    repeat_daily = IntegerRangeField(min_value=1, max_value=100, blank=True, null=True)
    repeat_weekly = IntegerRangeField(min_value=1, max_value=100, blank=True, null=True)
    on_weekdays = models.CharField(max_length=100, blank=True, null=True, help_text='Comma-separated weekdays')
    repeat_monthly = IntegerRangeField(min_value=1, max_value=100, blank=True, null=True)
    repeat_yearly = models.IntegerField(blank=True, null=True, help_text='Month number 1-12')

    on_monthly_pattern = models.CharField(max_length=10, choices=MONTHLY_PATTERNS, blank=True, null=True)
    on_monthly_day = IntegerRangeField(min_value=1, max_value=31, blank=True, null=True)
    on_monthly_week = models.CharField(max_length=6, choices=WEEKMONTH_ORDINALS, blank=True, null=True)

    window_start_time = models.TimeField(blank=True, null=True)
    window_end_time = models.TimeField(blank=True, null=True)

    window_start_weekday = models.CharField(
        max_length=10,
        choices=WEEKDAYS,
        blank=True,
        null=True
    )
    window_end_weekday = models.CharField(
        max_length=10,
        choices=WEEKDAYS,
        blank=True,
        null=True
    )

    window_start_monthday = models.IntegerField(blank=True, null=True)
    window_end_monthday = models.IntegerField(blank=True, null=True)

    moves_in = models.IntegerField(default=0)
    moves_out = models.IntegerField(default=0)
    vessel_length_m = models.FloatField(
        blank=True, null=True,
        help_text='Length overall in meters for vessel and barge services',
    )

    default_berth = models.ForeignKey(
        'BerthSegment', on_delete=models.SET_NULL, related_name='default_services',
        blank=True, null=True,
    )
    default_start_bollard = models.ForeignKey(
        'LinearMarker', on_delete=models.SET_NULL, related_name='services_starting_here',
        blank=True, null=True,
    )
    default_end_bollard = models.ForeignKey(
        'LinearMarker', on_delete=models.SET_NULL, related_name='services_ending_here',
        blank=True, null=True,
    )

    primary_equipment_type = models.ForeignKey(
        'EquipmentType', on_delete=models.SET_NULL,
        related_name='primary_carrier_services', blank=True, null=True,
        help_text='Primary entry/exit equipment used to calculate service productivity',
    )
    crane_split = models.DecimalField(
        max_digits=6, decimal_places=2, default=Decimal('1.00'),
        validators=[MinValueValidator(Decimal('0.01'))],
        help_text='Fractional number of primary equipment units assigned',
    )
    expected_productivity_per_crane = models.DecimalField(
        max_digits=8, decimal_places=2, default=Decimal('25.00'),
        validators=[MinValueValidator(Decimal('0.01'))],
        help_text='Expected moves per hour for each primary equipment unit',
    )
    horizontal_transport_per_crane = models.DecimalField(
        max_digits=6, decimal_places=2, default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00'))],
        help_text='Horizontal transport units required per primary equipment unit',
    )

    periodicity = models.CharField(max_length=20, choices=[
        ('Daily', 'Daily'),
        ('Weekly', 'Weekly'),
        ('Bi-weekly', 'Bi-weekly'),
        ('Monthly', 'Monthly'),
    ], default='Weekly')

    def __str__(self):
        return self.name

    @property
    def expected_productivity_per_hour(self):
        return self.crane_split * self.expected_productivity_per_crane

    @property
    def calculated_duration_minutes(self):
        return calculated_operation_minutes(
            self.moves_in + self.moves_out,
            self.crane_split,
            self.expected_productivity_per_crane,
        )

    @property
    def calculated_duration_display(self):
        return format_duration_minutes(self.calculated_duration_minutes)


class CarrierServiceEquipmentRequirement(models.Model):
    carrier_service = models.ForeignKey(
        CarrierService, on_delete=models.CASCADE, related_name='equipment_requirements'
    )
    equipment_type = models.ForeignKey(
        EquipmentType, on_delete=models.RESTRICT, related_name='service_requirements'
    )
    equipment_split = models.DecimalField(
        max_digits=6, decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))],
    )
    expected_productivity_per_hour = models.DecimalField(
        max_digits=8, decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))],
    )
    horizontal_transport_per_unit = models.DecimalField(
        max_digits=6, decimal_places=2, default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00'))],
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['carrier_service', 'equipment_type'],
                name='unique_equipment_requirement_per_service',
            )
        ]

    def __str__(self):
        return f'{self.carrier_service.name}: {self.equipment_type.name}'


###################################
class VisitStatusTransitionError(ValidationError):
    """D-025: a refused vessel-visit status change (backward or skipped).

    A ``ValidationError`` keyed on ``status`` so the Django admin form shows it
    next to the field; ``code`` is one of ``CarrierVisit.STATUS_TRANSITION_CODES``.
    """

    def __init__(self, message, code, from_status, to_status, allowed_next):
        self.transition_code = code
        self.transition_message = message
        self.from_status = from_status
        self.to_status = to_status
        self.allowed_next = list(allowed_next)
        super().__init__({'status': ValidationError(message, code=code)})


# S1b (vessel profile contract, 27 Dec 2026): vessel-level profile and per-site
# quay profile. See services/vessel_profiles.py.

class _RejectBoolMixin:
    """Reject ``bool`` before Django's numeric conversion turns True into 1."""

    def to_python(self, value):
        if isinstance(value, bool):
            raise ValidationError('A boolean is not a number.', code='invalid')
        return super().to_python(value)


class ProfileFloatField(_RejectBoolMixin, models.FloatField):
    pass


class ProfileIntegerField(_RejectBoolMixin, models.IntegerField):
    pass


VESSEL_PROFILE_FLOAT_FIELDS = (
    'loa_m', 'beam_m', 'draft_m', 'main_deck_above_keel_m', 'hatch_coaming_height_m',
    'tank_top_above_keel_m', 'tier_pitch_m', 'row_pitch_m', 'bay_pitch_20ft_m',
)
VESSEL_PROFILE_INT_FIELDS = (
    'deck_rows', 'hold_rows', 'deck_tier_min', 'deck_tier_max',
    'hold_tier_min', 'hold_tier_max', 'bay_min', 'bay_max',
)
# Tier and bay bounds may be zero; every other number must be > 0.
VESSEL_PROFILE_ZERO_ALLOWED = ('bay_min', 'bay_max', 'hold_tier_min')


class VesselProfile(models.Model):
    """Hull and slot-layout dimensions of one vessel, keyed by vessel name.

    Heights are above the keel. A profile is complete or absent: every numeric
    field is required and there are no per-field defaults.
    """

    vessel_name = models.CharField(max_length=50, unique=True)
    loa_m = ProfileFloatField(help_text='Length overall. Not read by berth validation (D-155).')
    beam_m = ProfileFloatField()
    draft_m = ProfileFloatField()
    main_deck_above_keel_m = ProfileFloatField()
    hatch_coaming_height_m = ProfileFloatField()
    tank_top_above_keel_m = ProfileFloatField()
    tier_pitch_m = ProfileFloatField()
    row_pitch_m = ProfileFloatField()
    bay_pitch_20ft_m = ProfileFloatField()
    deck_rows = ProfileIntegerField()
    hold_rows = ProfileIntegerField()
    deck_tier_min = ProfileIntegerField()
    deck_tier_max = ProfileIntegerField()
    hold_tier_min = ProfileIntegerField()
    hold_tier_max = ProfileIntegerField()
    bay_min = ProfileIntegerField()
    bay_max = ProfileIntegerField()
    source_note = models.CharField(max_length=200, blank=True, default='')

    class Meta:
        ordering = ['vessel_name']

    def __str__(self):
        return f'Vessel profile {self.vessel_name}'

    @property
    def outer_row_centre_to_side_m(self):
        return (self.beam_m - (self.deck_rows - 1) * self.row_pitch_m) / 2

    def clean(self):
        super().clean()
        errors = {}
        if not (self.vessel_name or '').strip():
            errors['vessel_name'] = 'The vessel name is required.'
        for field in VESSEL_PROFILE_FLOAT_FIELDS:
            value = getattr(self, field)
            if value is None:
                continue
            if not math.isfinite(value) or value <= 0:
                errors[field] = 'Must be a finite number greater than zero.'
        for field in VESSEL_PROFILE_INT_FIELDS:
            value = getattr(self, field)
            if value is None:
                continue
            if field in VESSEL_PROFILE_ZERO_ALLOWED:
                if value < 0:
                    errors[field] = 'Must be zero or greater.'
            elif value <= 0:
                errors[field] = 'Must be greater than zero.'
        if errors:
            raise ValidationError(errors)
        missing = [
            field for field in VESSEL_PROFILE_FLOAT_FIELDS + VESSEL_PROFILE_INT_FIELDS
            if getattr(self, field) is None
        ]
        if missing:
            # clean_fields already reports the missing values.
            return

        def bad(field, message):
            errors.setdefault(field, []).append(message)

        if self.tank_top_above_keel_m >= self.main_deck_above_keel_m:
            bad('tank_top_above_keel_m', 'The tank top must be below the main deck.')
        if self.draft_m >= self.main_deck_above_keel_m:
            bad('draft_m', 'The draft must be less than the depth to the main deck.')
        if self.hold_rows > self.deck_rows:
            bad('hold_rows', 'The hold cannot have more rows than the deck.')
        for field in ('deck_rows', 'hold_rows'):
            if getattr(self, field) % 2:
                bad(field, 'Odd row counts (centre row 00) are not supported yet.')
        for field in ('deck_tier_min', 'deck_tier_max', 'hold_tier_min', 'hold_tier_max'):
            if getattr(self, field) % 2:
                bad(field, 'Tier numbers are even.')
        if self.deck_tier_min < 80:
            bad('deck_tier_min', 'Deck tiers start at 80 or above.')
        if self.hold_tier_max >= 80:
            bad('hold_tier_max', 'Hold tiers are below 80.')
        if self.deck_tier_min > self.deck_tier_max:
            bad('deck_tier_min', 'The deck tier minimum must not exceed the maximum.')
        if self.hold_tier_min > self.hold_tier_max:
            bad('hold_tier_min', 'The hold tier minimum must not exceed the maximum.')
        if self.bay_min > self.bay_max:
            bad('bay_min', 'The bay minimum must not exceed the maximum.')
        if self.outer_row_centre_to_side_m <= 0:
            bad('beam_m', 'The rows do not fit across the beam.')
        if errors:
            raise ValidationError(errors)


QUAY_PROFILE_FLOAT_FIELDS = (
    'quay_height_above_water_m', 'lane_centre_to_quay_face_m', 'qc_outreach_m',
    'qc_lift_above_rail_m', 'qc_lift_below_rail_m', 'waterside_rail_setback_m',
    'rail_top_above_quay_m',
)


class QuayProfile(models.Model):
    """Quay height, truck lane offset and typical QC reach limits, one per site."""

    REACH_TYPICAL = 'typical'
    REACH_RECORDED = 'recorded'
    REACH_SOURCE_CHOICES = [(REACH_TYPICAL, 'Typical'), (REACH_RECORDED, 'Recorded')]

    site = models.OneToOneField('Site', related_name='quay_profile', on_delete=models.CASCADE)
    quay_height_above_water_m = ProfileFloatField()
    lane_centre_to_quay_face_m = ProfileFloatField()
    qc_outreach_m = ProfileFloatField()
    qc_lift_above_rail_m = ProfileFloatField()
    qc_lift_below_rail_m = ProfileFloatField()
    waterside_rail_setback_m = ProfileFloatField()
    rail_top_above_quay_m = ProfileFloatField()
    reach_source = models.CharField(max_length=10, choices=REACH_SOURCE_CHOICES, default=REACH_TYPICAL)

    def __str__(self):
        return f'Quay profile {self.site_id}'

    @property
    def outreach_limit_m(self):
        return self.lane_centre_to_quay_face_m - self.waterside_rail_setback_m + self.qc_outreach_m

    def clean(self):
        super().clean()
        errors = {}
        for field in QUAY_PROFILE_FLOAT_FIELDS:
            value = getattr(self, field)
            if value is not None and not math.isfinite(value):
                errors[field] = 'Must be a finite number.'
        if errors:
            raise ValidationError(errors)
        if any(getattr(self, field) is None for field in QUAY_PROFILE_FLOAT_FIELDS):
            return
        if self.quay_height_above_water_m <= 0:
            errors['quay_height_above_water_m'] = 'Must be greater than zero.'
        if self.lane_centre_to_quay_face_m < 0:
            errors['lane_centre_to_quay_face_m'] = 'Must be zero or greater.'
        if self.qc_outreach_m <= 0:
            errors['qc_outreach_m'] = 'Must be greater than zero.'
        if self.qc_lift_above_rail_m <= 0:
            errors['qc_lift_above_rail_m'] = 'Must be greater than zero.'
        if self.qc_lift_below_rail_m < 0:
            errors['qc_lift_below_rail_m'] = 'Must be zero or greater.'
        if self.waterside_rail_setback_m < 0:
            errors['waterside_rail_setback_m'] = 'Must be zero or greater.'
        if self.reach_source not in (self.REACH_TYPICAL, self.REACH_RECORDED):
            errors['reach_source'] = 'Must be typical or recorded.'
        if not errors and self.outreach_limit_m <= self.lane_centre_to_quay_face_m:
            errors['qc_outreach_m'] = 'The outreach limit must be beyond the quay face.'
        if errors:
            raise ValidationError(errors)


class BerthingSideLockedError(ValidationError):
    """A refused change of berthing side; the admin shows it on side_alongside."""

    lock_code = 'visit_berthing_side_locked'

    def __init__(self, message):
        self.lock_message = message
        super().__init__({'side_alongside': ValidationError(message, code=self.lock_code)})


class CarrierVisit(models.Model):
    PLANNED = 'Created'
    ANNOUNCED = 'Announced'
    ARRIVED = 'Arrived'
    IN_OPERATION = 'InOperation'
    COMPLETE = 'Complete'
    DEPARTED = 'Departed'

    STATUS_CHOICES = [
        (PLANNED, 'Created'),
        (ANNOUNCED, 'Announced'),
        (ARRIVED, 'Arrived'),
        (IN_OPERATION, 'In Operation'),
        (COMPLETE, 'Complete'),
        (DEPARTED, 'Departed'),
    ]
    # Yael's Q4 A (D-113 follow-up): the screens say "Work complete". Display
    # label only: the stored value stays 'Complete' and STATUS_CHOICES is not
    # touched, so there is no migration (same approach as ContainerVisit D-032).
    STATUS_DISPLAY_LABELS = {COMPLETE: 'Work complete'}

    @classmethod
    def status_label(cls, status):
        """The label shown for a visit status (pill, footnote, messages, API)."""
        return cls.STATUS_DISPLAY_LABELS.get(status) or dict(cls.STATUS_CHOICES).get(status, status)

    def get_status_display(self):
        return self.status_label(self.status)

    VESSEL = 'Vessel'
    BARGE = 'Barge'
    TRUCK = 'Truck'
    TRAIN = 'Train'

    VISIT_TYPES = [
        (VESSEL, 'Vessel'),
        (BARGE, 'Barge'),
        (TRUCK, 'Truck'),
        (TRAIN, 'Train'),
    ]

    name = models.CharField(max_length=30, unique=True)
    visit_type = models.CharField(
        max_length=10,
        choices=VISIT_TYPES,
        default=VESSEL,
    )
    status = models.CharField(
        max_length=15,
        choices=STATUS_CHOICES,
        default=PLANNED,
    )
    # TCL-003b: aggregate revision of the visit's status history; +1 per published
    # scms.visit.status_changed.v1 event (1 = the first status at creation).
    # Maintained by services/status_events.py; not edited by hand.
    status_revision = models.PositiveIntegerField(default=0, editable=False)
    location = models.ForeignKey(
        'Location',
        on_delete=models.RESTRICT,
    )
    eta = models.DateTimeField(blank=True, null=True)
    etd = models.DateTimeField(blank=True, null=True)
    # POL-6 / D-097: a planner-set ETD wins until it is cleared. `etd` stays
    # the effective ETD so existing readers (berth_plan.html, serializers)
    # automatically show the right value. calculated_etd is the hint.
    etd_is_manual = models.BooleanField(
        default=False,
        help_text='When true, etd is a planner-set value and save() will not overwrite it.',
    )
    ata = models.DateTimeField(blank=True, null=True)
    atd = models.DateTimeField(blank=True, null=True)
    # D-031 (demo screens, TCL-demo-screens): when the terminal received the
    # line's discharge list for this vessel call. One time per call (D-077 Q3);
    # the import_v1 seed sets it 48 h before ``eta`` (counted from ETA, not ATA;
    # import_v1.DISCHARGE_LIST_LEAD_TIME). Shown as "Discharge list received" on
    # the vessel visit panel and the discharge list page; blank means unknown
    # and shows demo_display.MISSING_VALUE ("-").
    discharge_list_received_at = models.DateTimeField(blank=True, null=True)
    vessel_name = models.CharField(max_length=50, blank=True, null=True)
    voyage_number = models.CharField(max_length=20, blank=True, null=True)
    carrier = models.CharField(max_length=50, blank=True, null=True)
    berth = models.CharField(max_length=10, blank=True, null=True)
    planned_berth = models.ForeignKey(
        'BerthSegment', on_delete=models.SET_NULL, related_name='carrier_visits',
        blank=True, null=True,
    )
    berth_start_bollard = models.ForeignKey(
        'LinearMarker', on_delete=models.SET_NULL, related_name='visits_starting_here',
        blank=True, null=True,
    )
    berth_end_bollard = models.ForeignKey(
        'LinearMarker', on_delete=models.SET_NULL, related_name='visits_ending_here',
        blank=True, null=True,
    )
    # S1b: berthing per call. Null means unknown; nothing assumes port.
    SIDE_PORT = 'port'
    SIDE_STARBOARD = 'starboard'
    SIDE_ALONGSIDE_CHOICES = [(SIDE_PORT, 'Port'), (SIDE_STARBOARD, 'Starboard')]
    side_alongside = models.CharField(
        max_length=9, choices=SIDE_ALONGSIDE_CHOICES, blank=True, null=True,
    )
    quay_face_to_side_gap_m = ProfileFloatField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_updated = models.DateTimeField(auto_now=True)

    # Reference to the CarrierService this visit is associated with
    carrier_service = models.ForeignKey(
        'CarrierService',
        on_delete=models.RESTRICT,
        blank=True,
        null=True,
    )
    window_start = models.DateTimeField(blank=True, null=True)
    ops_start = models.DateTimeField(blank=True, null=True)
    ops_end = models.DateTimeField(blank=True, null=True)
    window_end = models.DateTimeField(blank=True, null=True)
    moves_in = models.IntegerField(default=0)
    moves_out = models.IntegerField(default=0)
    moves_import = models.IntegerField(default=0)
    moves_export = models.IntegerField(default=0)
    moves_ts = models.IntegerField(default=0)
    moves_restow = models.IntegerField(default=0)
    total_moves = models.IntegerField(default=0)

    primary_equipment_type = models.ForeignKey(
        'EquipmentType', on_delete=models.SET_NULL,
        related_name='primary_carrier_visits', blank=True, null=True,
    )
    crane_split = models.DecimalField(
        max_digits=6, decimal_places=2, default=Decimal('1.00'),
        validators=[MinValueValidator(Decimal('0.01'))],
    )
    expected_productivity_per_crane = models.DecimalField(
        max_digits=8, decimal_places=2, default=Decimal('25.00'),
        validators=[MinValueValidator(Decimal('0.01'))],
    )
    horizontal_transport_per_crane = models.DecimalField(
        max_digits=6, decimal_places=2, default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00'))],
    )

    def __str__(self):
        return f"{self.name} ({self.status})"

    @property
    def expected_productivity_per_hour(self):
        return self.crane_split * self.expected_productivity_per_crane

    @property
    def calculated_duration_minutes(self):
        return calculated_operation_minutes(
            self.total_moves or self.moves_in + self.moves_out,
            self.crane_split,
            self.expected_productivity_per_crane,
        )

    @property
    def calculated_duration_display(self):
        return format_duration_minutes(self.calculated_duration_minutes)

    @property
    def calculated_etd(self):
        """ETD implied by eta + calculated duration, or None if it cannot be calculated.

        Always the computed hint, even while a manual ETD is the effective `etd`.
        """
        duration_minutes = self.calculated_duration_minutes
        if self.eta and duration_minutes is not None:
            return self.eta + timedelta(minutes=duration_minutes)
        return None

    def _apply_etd_policy(self):
        """D-097: keep a manual ETD; otherwise fill `etd` from calculated_etd.

        Clearing is either `etd_is_manual=False` or `etd=None`. When nothing
        can be calculated (no eta or no moves), a non-manual existing ETD is
        left alone, matching main before this field (QA #84 must-fix).
        Returns the names of fields that changed, so save() can extend
        update_fields.
        """
        changed = []
        if self.etd_is_manual and self.etd is not None:
            return changed
        if self.etd_is_manual:
            self.etd_is_manual = False
            changed.append('etd_is_manual')
        calculated = self.calculated_etd
        if calculated is None:
            return changed
        if self.etd != calculated:
            self.etd = calculated
            changed.append('etd')
        return changed

    @staticmethod
    def etd_before_eta_message(eta, etd):
        """Return an error message if ETD is earlier than ETA, else None."""
        if eta is None or etd is None:
            return None
        try:
            earlier = etd < eta
        except TypeError:
            if eta.tzinfo is None:
                eta = eta.replace(tzinfo=timezone.utc)
            if etd.tzinfo is None:
                etd = etd.replace(tzinfo=timezone.utc)
            earlier = etd < eta
        if earlier:
            return 'ETD cannot be earlier than ETA.'
        return None

    @classmethod
    def manual_etd_before_eta_message(cls, eta, etd, etd_is_manual):
        """Reject etd < eta only when the ETD is (or will be) manual.

        A calculated ETD is recalculated in save() from the new eta, so moving
        eta later past the old calculated etd must not fail validation.
        """
        if not etd_is_manual:
            return None
        return cls.etd_before_eta_message(eta, etd)

    class Meta:
        # D-113 addendum (option B): who may override the open-work guard on
        # the move to Complete. Active superusers have it through has_perm;
        # granting it to anyone else is Yael's call (not done in code or data).
        permissions = [
            ('override_work_complete_guard', 'Can override the open-work guard on Record work complete'),
        ]

    # D-025 (Yael, 2 Nov 2026): in the MVP the visit status only moves forward,
    # one step at a time. A backward or skipped change is refused; setting the
    # current status again is a no-op. The initial status of a new visit is not
    # a transition (the import_v1 seed creates the visit as Arrived, D-018).
    # Backward moves with a tracked reason are post-MVP (backlog).
    # D-025 order. The rule is enforced in clean()/save() (and the API/serializer
    # call status_transition_error()). QuerySet.update(status=...) and
    # bulk_update() bypass it: don't use them to change a visit's status.
    # The D-113 open-work guard on the move into Complete is enforced the same
    # way (clean()/save(), via services.visit_completion).
    STATUS_ORDER = (PLANNED, ANNOUNCED, ARRIVED, IN_OPERATION, COMPLETE, DEPARTED)
    STATUS_BACKWARD = 'visit_status_backward'
    STATUS_SKIPPED = 'visit_status_skipped'
    STATUS_TRANSITION_CODES = (STATUS_BACKWARD, STATUS_SKIPPED)
    # Backward refusal is D-025 (Yael). Skip refusal is the Sprint 2 acceptance
    # criterion, pending Yael's answer to E4 / spec Q23. If E4 allows forward
    # skips, set this to False: every later status becomes allowed, backward
    # stays refused.
    REFUSE_SKIPPED_STEPS = True

    @classmethod
    def next_status(cls, current):
        """The status after ``current`` in STATUS_ORDER, or None at the end."""
        if current not in cls.STATUS_ORDER:
            return None
        index = cls.STATUS_ORDER.index(current)
        return cls.STATUS_ORDER[index + 1] if index + 1 < len(cls.STATUS_ORDER) else None

    @classmethod
    def allowed_next_statuses(cls, current):
        """Statuses a visit in ``current`` may move to (same status excluded)."""
        if current not in cls.STATUS_ORDER:
            return []
        later = list(cls.STATUS_ORDER[cls.STATUS_ORDER.index(current) + 1:])
        return later[:1] if cls.REFUSE_SKIPPED_STEPS else later

    # D-117 addendum (Yael, 13 Dec 2026): the out-of-order refusal messages name
    # the status 'Complete' as "Completed" (past tense). Wording of these
    # messages only: the stored value, STATUS_CHOICES, the display labels
    # (STATUS_DISPLAY_LABELS / status_label) and the API are unchanged.
    # D-126 (Yael, 14 Dec 2026): the backward refusal says "vessel visit" (no
    # hyphen) and no longer cites "(D-025)"; the Django admin vessel-visit list
    # shows "Completed" (CarrierVisitAdmin.status_display).
    REFUSAL_MESSAGE_STATUS_WORDS = {COMPLETE: 'Completed'}

    @classmethod
    def _refusal_status_word(cls, status):
        return cls.REFUSAL_MESSAGE_STATUS_WORDS.get(status, status)

    @classmethod
    def _allowed_text(cls, from_status, allowed):
        if not allowed:
            return f'{cls._refusal_status_word(from_status)} is the final status.'
        if len(allowed) == 1:
            return f'The only allowed next status is {cls._refusal_status_word(allowed[0])}.'
        return f'Allowed next statuses: {", ".join(cls._refusal_status_word(s) for s in allowed)}.'

    @classmethod
    def status_transition_error(cls, name, from_status, to_status):
        """Return a VisitStatusTransitionError if ``from_status -> to_status`` is
        refused (backward: D-025; skipped: only while REFUSE_SKIPPED_STEPS), else
        None. Same status and unknown statuses return None (unknown values are
        left to the field's choices validation)."""
        if from_status == to_status:
            return None
        if from_status not in cls.STATUS_ORDER or to_status not in cls.STATUS_ORDER:
            return None
        old_i = cls.STATUS_ORDER.index(from_status)
        new_i = cls.STATUS_ORDER.index(to_status)
        if new_i > old_i and (new_i == old_i + 1 or not cls.REFUSE_SKIPPED_STEPS):
            return None
        allowed = cls.allowed_next_statuses(from_status)
        allowed_text = cls._allowed_text(from_status, allowed)
        if new_i < old_i:
            code = cls.STATUS_BACKWARD
            message = (
                f'Visit {name} cannot go back from {cls._refusal_status_word(from_status)} '
                f'to {cls._refusal_status_word(to_status)}: '
                f'vessel visit status only moves forward. {allowed_text}'
            )
        else:
            code = cls.STATUS_SKIPPED
            message = (
                f'Visit {name} cannot skip from {cls._refusal_status_word(from_status)} '
                f'to {cls._refusal_status_word(to_status)}: '
                f'vessel-visit status moves one step at a time '
                f'({", ".join(cls._refusal_status_word(s) for s in cls.STATUS_ORDER)}; D-025). {allowed_text}'
            )
        return VisitStatusTransitionError(message, code, from_status, to_status, allowed)

    def _stored_status(self):
        """The status currently in the database, or None for a new visit."""
        if self._state.adding or self.pk is None:
            return None
        return type(self).objects.filter(pk=self.pk).values_list('status', flat=True).first()

    def validate_status_transition(self):
        """Raise VisitStatusTransitionError if saving would break D-025."""
        stored = self._stored_status()
        if stored is None:
            return
        error = self.status_transition_error(self.name, stored, self.status)
        if error is not None:
            raise error

    def validate_side_alongside_change(self, value, using=None):
        """Refuse a change of berthing side once the visit is planned or a
        published snapshot records the visit (SME PR #242 point 9).

        Planning fixes the order priorities and OES takes crane geometry from
        the session snapshot, so a later change would make them disagree.
        QuerySet.update() and bulk_update() bypass save(); don't use them to
        change the side.
        """
        if self._state.adding or self.pk is None:
            return
        manager = type(self)._base_manager
        if using:
            manager = manager.using(using)
        stored = manager.filter(pk=self.pk).first()
        if stored is None or stored.side_alongside == value:
            return
        db = stored._state.db
        reason = None
        if Order._base_manager.using(db).filter(
            container_number__ib_carrier_id=self.pk, order_type=Order.MOVE_IN,
        ).exists():
            reason = 'the visit has been planned'
        else:
            sections = SiteConfigurationSnapshot._base_manager.using(db).values_list(
                'payload__vessel_profiles', flat=True,
            )
            for section in sections.iterator():
                if not isinstance(section, dict):
                    continue
                if any(
                    isinstance(entry, dict) and entry.get('carrier_visit_id') == self.pk
                    for entry in (section.get('visits') or [])
                ):
                    reason = 'a site snapshot has already recorded the visit'
                    break
        if reason is not None:
            def label(side):
                return 'unknown' if side in (None, '') else str(side)
            raise BerthingSideLockedError(
                f'Visit {stored.name} cannot change its berthing side from {label(stored.side_alongside)} '
                f'to {label(value)} because {reason}; changing it would make the discharge order and '
                'the crane geometry disagree. Set the berthing side before planning and before '
                'publishing the site snapshot, or set the berthing side in the scenario '
                'definition and reset the scenario.'
            )

    def clean(self):
        # Called by ModelForm validation, so the Django admin refuses the change
        # with the message shown on the status field.
        super().clean()
        stored_status = self._stored_status()
        self.validate_status_transition()
        # D-113: the admin change form refuses Complete while orders tied to the
        # visit are not Done, as a form error on status (after the D-025 check).
        from minitos_core.services import visit_completion
        visit_completion.enforce_work_complete_guard(self, stored_status)
        etd_error = self.manual_etd_before_eta_message(self.eta, self.etd, self.etd_is_manual)
        if etd_error:
            raise ValidationError({'etd': etd_error})
        if self.side_alongside not in (None, '', self.SIDE_PORT, self.SIDE_STARBOARD):
            raise ValidationError({'side_alongside': 'Side alongside is port, starboard or unknown.'})
        self.validate_side_alongside_change(self.side_alongside)
        gap = self.quay_face_to_side_gap_m
        if isinstance(gap, bool):
            raise ValidationError({'quay_face_to_side_gap_m': 'A boolean is not a gap.'})
        if gap is not None and (not math.isfinite(gap) or gap < 0):
            raise ValidationError({'quay_face_to_side_gap_m': 'The fender gap must be zero or greater.'})
        if self._enters_operation(self._stored_status()):
            # TCL-010: refuse InOperation in the form (field error on status)
            # if discharge planning could not run, instead of failing in save().
            from minitos_core.services import discharge_planning
            discharge_planning.check_discharge_plannable(self)

    def _enters_operation(self, stored_status):
        """TCL-010: True if this save moves a stored vessel visit into InOperation."""
        return (
            stored_status is not None
            and stored_status != self.IN_OPERATION
            and self.status == self.IN_OPERATION
            and self.visit_type == self.VESSEL
        )

    def save(self, *args, **kwargs):
        # A change of berthing side takes the same visit-row lock as planning
        # and snapshot publication, and holds it until the write commits.
        update_fields = kwargs.get('update_fields')
        if update_fields is None:
            writes_side = 'side_alongside' not in self.get_deferred_fields()
        else:
            writes_side = 'side_alongside' in update_fields
        if self._state.adding or self.pk is None or not writes_side:
            return self._save_visit(*args, **kwargs)
        from django.db import router, transaction
        using = kwargs.get('using') or router.db_for_write(type(self), instance=self)
        with transaction.atomic(using=using):
            # QA PR #242 m-1: the same-side fast path locks the visit row too.
            # Without the lock, a full save that read the same side could write
            # every field after a concurrent side change, publication and
            # planning, and silently restore the old side.
            stored = list(
                type(self).objects.using(using).select_for_update()
                .filter(pk=self.pk).values_list('side_alongside', flat=True)
            )
            if stored and stored[0] != self.side_alongside:
                self.validate_side_alongside_change(self.side_alongside, using=using)
            return self._save_visit(*args, **kwargs)

    def _save_visit(self, *args, **kwargs):
        # Enforced on every save, not only in forms/serializers, so no code path
        # (API, admin, shell, services) can move a visit backward or skip.
        update_fields = kwargs.get('update_fields')
        status_saved = update_fields is None or 'status' in update_fields
        stored_status = self._stored_status() if status_saved else None
        if status_saved:
            self.validate_status_transition()
            # D-113: every save that moves the visit into Complete (or past it)
            # checks the open-work guard: direct save(), API ViewSet, admin.
            from minitos_core.services import visit_completion
            overridden_work = visit_completion.enforce_work_complete_guard(self, stored_status)
        else:
            overridden_work = None
        enters_operation = status_saved and self._enters_operation(self._stored_status())
        # POL-6 / D-097: do not overwrite a planner-set ETD. When the manual
        # value is cleared, fall back to the calculated hint.
        etd_fields = self._apply_etd_policy()
        if etd_fields and update_fields is not None:
            kwargs['update_fields'] = list(dict.fromkeys([*update_fields, *etd_fields]))
        if overridden_work is not None:
            # D-113 addendum: an admin override of the open-work guard. The
            # status change and its audit row commit together; a failed save
            # writes no audit row. Only the exact move to Complete is
            # overridden, so this never coincides with entering InOperation.
            from django.db import transaction

            from minitos_core.services import visit_completion
            with transaction.atomic():
                super().save(*args, **kwargs)
                visit_completion.record_work_complete_override(self, stored_status, overridden_work)
            return
        if not enters_operation:
            super().save(*args, **kwargs)
            return
        # TCL-010: the status change and the discharge orders commit together.
        # A planning error (DischargePlanningError) rolls the status back too.
        from django.db import transaction

        from minitos_core.services import discharge_planning
        with transaction.atomic():
            super().save(*args, **kwargs)
            discharge_planning.plan_visit_discharge(self)
            # D-138 Track 2: rolling release hands the first batch of each QC
            # work queue to OES once planning has created the orders.
            from minitos_core.services import rolling_release
            rolling_release.on_visit_in_operation(self)



class WorkCompleteOverride(models.Model):
    """D-113 addendum (option B): audit row of one admin override of the
    Record work complete guard.

    Written in the same transaction as the visit's move to Complete. Model-only
    audit for the demo: the status event (scms.visit.status_changed.v1) is not
    changed. The open / failed / skipped counts are the visit's open work at
    the time of the override; the orders themselves are left untouched.
    """

    SOURCE_ADMIN = 'admin'
    SOURCE_CHOICES = [(SOURCE_ADMIN, 'Django admin')]

    carrier_visit = models.ForeignKey(
        CarrierVisit, on_delete=models.CASCADE, related_name='work_complete_overrides',
    )
    from_status = models.CharField(max_length=20)
    to_status = models.CharField(max_length=20)
    reason = models.TextField()
    overridden_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='+',
    )
    # Kept if the user is deleted later.
    overridden_by_username = models.CharField(max_length=150, blank=True)
    overridden_at = models.DateTimeField(default=django_timezone.now)
    open_count = models.PositiveIntegerField(default=0)
    failed_count = models.PositiveIntegerField(default=0)
    skipped_count = models.PositiveIntegerField(default=0)
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES, default=SOURCE_ADMIN)

    class Meta:
        ordering = ['-overridden_at', '-pk']

    def __str__(self):
        return f'{self.carrier_visit} {self.from_status} -> {self.to_status} by {self.overridden_by_username}'


class CarrierVisitEquipmentRequirement(models.Model):
    carrier_visit = models.ForeignKey(
        CarrierVisit, on_delete=models.CASCADE, related_name='equipment_requirements'
    )
    equipment_type = models.ForeignKey(
        EquipmentType, on_delete=models.RESTRICT, related_name='visit_requirements'
    )
    equipment_split = models.DecimalField(
        max_digits=6, decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))],
    )
    expected_productivity_per_hour = models.DecimalField(
        max_digits=8, decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))],
    )
    horizontal_transport_per_unit = models.DecimalField(
        max_digits=6, decimal_places=2, default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00'))],
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['carrier_visit', 'equipment_type'],
                name='unique_equipment_requirement_per_visit',
            )
        ]

    def __str__(self):
        return f'{self.carrier_visit.name}: {self.equipment_type.name}'


###################################
class POD(models.Model):
    name = models.CharField(max_length=30, unique=True)
    uncode = models.CharField(max_length=5, unique=True)
    country = models.CharField(max_length=30)

    def __str__(self):
        return self.name


###################################
class ServiceCargoRoute(models.Model):
    FCL = 'FCL'
    MTY = 'MTY'

    CONTAINER_TYPES = [
        (FCL, 'Full Container Load'),
        (MTY, 'Empty Container'),
    ]

    inbound_carrier_service = models.ForeignKey(
        'CarrierService',
        on_delete=models.CASCADE,
        related_name='outbound_cargo_routes'
    )
    outbound_carrier_service = models.ForeignKey(
        'CarrierService',
        on_delete=models.CASCADE,
        related_name='inbound_cargo_routes'
    )
    pod = models.ForeignKey(
        'POD',
        on_delete=models.RESTRICT,
        blank=True,
        null=True,
    )
    container_type = models.CharField(
        max_length=3,
        choices=CONTAINER_TYPES,
        default=FCL,
    )
    iso_type = models.ForeignKey(
        'ISOType',
        on_delete=models.RESTRICT,
    )
    hazard_codes = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        help_text='Comma-separated IMDG hazard codes'
    )
    is_reefer = models.BooleanField(default=False)
    container_count = models.IntegerField(default=0)
    expected_dwell_time_days = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=0.0,
        help_text='Expected dwell time in days'
    )

    class Meta:
        unique_together = ('inbound_carrier_service', 'outbound_carrier_service', 'pod', 'container_type', 'iso_type')

    def __str__(self):
        return f"{self.inbound_carrier_service.name} → {self.outbound_carrier_service.name} ({self.container_type})"


###################################
class VisitCargoRoute(models.Model):
    FCL = 'FCL'
    MTY = 'MTY'

    CONTAINER_TYPES = [
        (FCL, 'Full Container Load'),
        (MTY, 'Empty Container'),
    ]

    inbound_carrier_visit = models.ForeignKey(
        'CarrierVisit',
        on_delete=models.CASCADE,
        blank=True,
        null=True,
        related_name='outbound_visit_cargo_routes'
    )
    inbound_carrier_service = models.ForeignKey(
        'CarrierService',
        on_delete=models.CASCADE,
        related_name='inbound_service_cargo_routes'
    )
    outbound_carrier_visit = models.ForeignKey(
        'CarrierVisit',
        on_delete=models.CASCADE,
        blank=True,
        null=True,
        related_name='inbound_visit_cargo_routes'
    )
    outbound_carrier_service = models.ForeignKey(
        'CarrierService',
        on_delete=models.CASCADE,
        related_name='outbound_service_cargo_routes'
    )
    pod = models.ForeignKey(
        'POD',
        on_delete=models.RESTRICT,
        blank=True,
        null=True,
    )
    container_type = models.CharField(
        max_length=3,
        choices=CONTAINER_TYPES,
        default=FCL,
    )
    iso_type = models.ForeignKey(
        'ISOType',
        on_delete=models.RESTRICT,
    )
    hazard_codes = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        help_text='Comma-separated IMDG hazard codes'
    )
    is_reefer = models.BooleanField(default=False)
    container_count = models.IntegerField(default=0)
    expected_dwell_time_days = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=0.0,
        help_text='Expected dwell time in days'
    )

    class Meta:
        unique_together = ('inbound_carrier_visit', 'outbound_carrier_visit', 'outbound_carrier_service', 'pod', 'container_type', 'iso_type')

    def __str__(self):
        visit_name = self.inbound_carrier_visit.name if self.inbound_carrier_visit_id else "No Inbound Visit"
        service_name = self.outbound_carrier_service.name if self.outbound_carrier_service_id else "No Outbound Service"
        return f"{visit_name} → {service_name} ({self.container_type})"


###################################
class PileBooking(models.Model):
    pile = models.ForeignKey(
        'Pile',
        on_delete=models.CASCADE,
        related_name='bookings'
    )
    visit_cargo_route = models.ForeignKey(
        'VisitCargoRoute',
        on_delete=models.CASCADE,
        related_name='pile_bookings'
    )
    tier_limit = IntegerRangeField(min_value=1, max_value=20)
    start_booking_time = models.DateTimeField()
    end_booking_time = models.DateTimeField()

    class Meta:
        unique_together = ('pile', 'visit_cargo_route')

    def __str__(self):
        return f"{self.pile} → {self.visit_cargo_route} (Tier {self.tier_limit})"


###################################
class PointOfWork(models.Model):
    TERMINAL_AREA = 'terminal area'
    ENTRY_POINT = 'entry point'
    DEPARTURE_POINT = 'departure point'
    ENTRY_DEPARTURE_POINT = 'entry and departure point'

    POW_TYPE_CHOICES = [
        (TERMINAL_AREA, 'Terminal Area'),
        (ENTRY_POINT, 'Entry Point'),
        (DEPARTURE_POINT, 'Departure Point'),
        (ENTRY_DEPARTURE_POINT, 'Entry and Departure Point'),
    ]

    name = models.CharField(max_length=100)
    pow_type = models.CharField(
        max_length=25,
        choices=POW_TYPE_CHOICES,
        default=TERMINAL_AREA,
    )
    related_ches = models.ManyToManyField(
        'Che',
        related_name='points_of_work',
        blank=True,
    )
    location = models.ForeignKey(
        'Location',
        on_delete=models.CASCADE,
        related_name='points_of_work'
    )
    code = models.CharField(max_length=20)
    latitude = models.FloatField(blank=True, null=True)
    longitude = models.FloatField(blank=True, null=True)
    operational_position = models.ForeignKey(
        'OperationalPosition', related_name='points_of_work',
        on_delete=models.SET_NULL, blank=True, null=True,
    )
    route_node = models.ForeignKey(
        'RouteNode', related_name='points_of_work',
        on_delete=models.SET_NULL, blank=True, null=True,
    )
    max_throughput = models.IntegerField(blank=True, null=True, help_text='Maximum throughput in containers per hour')
    is_active = models.BooleanField(default=True)

    class Meta:
        unique_together = ('location', 'code')

    def __str__(self):
        return f"{self.code} - {self.name}"


###################################
class ProcessHierarchy(models.Model):
    GATE = 'gate'
    RAIL = 'rail'
    YARD = 'yard'
    QUAY = 'quay'
    OTHER = 'other'

    PROCESS_AREA_CHOICES = [
        (GATE, 'Gate'),
        (RAIL, 'Rail'),
        (YARD, 'Yard'),
        (QUAY, 'Quay'),
        (OTHER, 'Other'),
    ]

    name = models.CharField(max_length=100)
    code = models.CharField(max_length=30, unique=True)
    process_area = models.CharField(
        max_length=10,
        choices=PROCESS_AREA_CHOICES,
        default=OTHER,
    )
    parent = models.ForeignKey(
        'self',
        on_delete=models.CASCADE,
        related_name='children',
        null=True,
        blank=True,
    )
    description = models.TextField(blank=True, default='')
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['process_area', 'display_order', 'name']
        verbose_name_plural = 'process hierarchies'

    def __str__(self):
        return f"{self.get_process_area_display()} / {self.name}"


###################################
class BusinessProcess(models.Model):
    TRIGGER_MANUAL = 'manual'
    TRIGGER_REST_API = 'rest_api'
    TRIGGER_MQTT = 'mqtt'
    TRIGGER_TIMER = 'timer'
    TRIGGER_EVENT = 'event'

    TRIGGER_CHOICES = [
        (TRIGGER_MANUAL, 'Manual'),
        (TRIGGER_REST_API, 'REST API'),
        (TRIGGER_MQTT, 'MQTT'),
        (TRIGGER_TIMER, 'Timer'),
        (TRIGGER_EVENT, 'Application Event'),
    ]

    name = models.CharField(max_length=120)
    code = models.CharField(max_length=40, unique=True)
    hierarchy = models.ForeignKey(
        'ProcessHierarchy',
        on_delete=models.SET_NULL,
        related_name='business_processes',
        null=True,
        blank=True,
    )
    location = models.ForeignKey(
        'Location',
        on_delete=models.CASCADE,
        related_name='business_processes',
        null=True,
        blank=True,
        help_text='Optional terminal-specific process specialization.',
    )
    description = models.TextField(blank=True, default='')
    owner_role = models.CharField(max_length=80, blank=True, default='')
    trigger_type = models.CharField(
        max_length=12,
        choices=TRIGGER_CHOICES,
        default=TRIGGER_MANUAL,
    )
    input_schema = models.JSONField(default=dict, blank=True)
    output_schema = models.JSONField(default=dict, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['hierarchy__process_area', 'hierarchy__display_order', 'name']

    def __str__(self):
        return self.name


###################################
class ProcessVersion(models.Model):
    DRAFT = 'draft'
    PUBLISHED = 'published'
    RETIRED = 'retired'

    STATUS_CHOICES = [
        (DRAFT, 'Draft'),
        (PUBLISHED, 'Published'),
        (RETIRED, 'Retired'),
    ]

    business_process = models.ForeignKey(
        'BusinessProcess',
        on_delete=models.CASCADE,
        related_name='versions',
    )
    version_number = models.PositiveIntegerField()
    version_label = models.CharField(max_length=50, blank=True, default='')
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=DRAFT)
    is_current = models.BooleanField(default=False)
    nodered_flow = models.JSONField(
        default=list,
        blank=True,
        help_text='Node-RED flow JSON, typically a list of tab/node/config objects.',
    )
    input_signals = models.JSONField(
        default=list,
        blank=True,
        help_text='Signals this process listens to, such as REST endpoints, MQTT topics, or application events.',
    )
    output_signals = models.JSONField(
        default=list,
        blank=True,
        help_text='Signals this process emits, such as MQTT topics, REST calls, or SOP updates.',
    )
    sop_markdown = models.TextField(blank=True, default='')
    mqtt_announcement_topic = models.CharField(
        max_length=200,
        blank=True,
        default='',
        help_text='Future MQTT topic for broadcasting process-version changes.',
    )
    created_by = models.ForeignKey(
        'auth.User',
        on_delete=models.SET_NULL,
        related_name='process_versions',
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    published_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ['business_process__name', '-version_number']
        unique_together = ('business_process', 'version_number')

    def clean(self):
        if self.nodered_flow is not None and not isinstance(self.nodered_flow, (list, dict)):
            raise ValidationError('Node-RED flow must be a JSON array or object.')
        for field_name in ['input_signals', 'output_signals']:
            value = getattr(self, field_name)
            if value is not None and not isinstance(value, list):
                raise ValidationError({field_name: 'Signal definitions must be a JSON array.'})

    def save(self, *args, **kwargs):
        if self.is_current:
            ProcessVersion.objects.filter(
                business_process=self.business_process,
                is_current=True,
            ).exclude(pk=self.pk).update(is_current=False)
        if self.status == self.PUBLISHED and self.published_at is None:
            from django.utils import timezone
            self.published_at = timezone.now()
        super().save(*args, **kwargs)

    def __str__(self):
        label = self.version_label or f"v{self.version_number}"
        return f"{self.business_process.code} {label}"


###################################
class BusinessProcessExecution(models.Model):
    QUEUED = 'queued'
    RUNNING = 'running'
    COMPLETED = 'completed'
    FAILED = 'failed'
    CANCELLED = 'cancelled'

    STATUS_CHOICES = [
        (QUEUED, 'Queued'),
        (RUNNING, 'Running'),
        (COMPLETED, 'Completed'),
        (FAILED, 'Failed'),
        (CANCELLED, 'Cancelled'),
    ]

    business_process = models.ForeignKey(
        'BusinessProcess',
        on_delete=models.CASCADE,
        related_name='executions',
    )
    process_version = models.ForeignKey(
        'ProcessVersion',
        on_delete=models.PROTECT,
        related_name='executions',
    )
    location = models.ForeignKey(
        'Location',
        on_delete=models.SET_NULL,
        related_name='business_process_executions',
        null=True,
        blank=True,
    )
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=QUEUED)
    trigger_source = models.CharField(max_length=120, blank=True, default='')
    trigger_payload = models.JSONField(default=dict, blank=True)
    result_payload = models.JSONField(default=dict, blank=True)
    error_message = models.TextField(blank=True, default='')
    requested_by = models.ForeignKey(
        'auth.User',
        on_delete=models.SET_NULL,
        related_name='business_process_executions',
        null=True,
        blank=True,
    )
    started_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ['-started_at']

    def clean(self):
        if self.process_version_id and self.business_process_id:
            if self.process_version.business_process_id != self.business_process_id:
                raise ValidationError('Process version must belong to the selected business process.')

    def mark_completed(self, result_payload=None):
        from django.utils import timezone
        self.status = self.COMPLETED
        self.result_payload = result_payload or {}
        self.completed_at = timezone.now()
        self.save(update_fields=['status', 'result_payload', 'completed_at'])

    def __str__(self):
        return f"{self.business_process.code} execution #{self.pk}"


###################################
class ScenarioSeed(models.Model):
    """TCL-012: the RNG seed of the current scenario run (``make scenario-reset SEED=n``).

    ``reset_scenario`` wipes the MiniTOS tables and writes one row, so
    planning that runs later in another process (the admin panel, the REST or
    transition API, the ``visit-in-operation`` step) draws its random choices,
    e.g. the yard slot of a discharge order, from the same seed (D-016). No row
    (normal operation, no scenario reset) means the default planning seed.
    No timestamps on purpose: the two-resets test compares this table too.

    At most one row (BE review N-2/N-3 on #38): ``key`` is always
    ``SINGLETON_KEY`` and unique, so a second row is refused by the database
    and ``set_scenario_seed`` upserts on it instead of inserting.
    """

    SINGLETON_KEY = 'current'

    key = models.CharField(max_length=16, default=SINGLETON_KEY, editable=False)
    scenario = models.CharField(max_length=40)
    seed = models.BigIntegerField()

    class Meta:
        ordering = ['pk']
        constraints = [
            models.UniqueConstraint(fields=['key'], name='scenario_seed_singleton'),
            models.CheckConstraint(
                check=models.Q(key='current'), name='scenario_seed_key_is_singleton',
            ),
        ]

    def __str__(self):
        return f'{self.scenario} seed {self.seed}'


