from django import forms
from django.contrib import admin, messages
from django.core.exceptions import ValidationError
from django.db import router, transaction

from .models import (
    AccessPolicy, Battery, BerthSegment, BusinessProcess,
    BusinessProcessExecution, CarrierService, CarrierVisit, Che, CheComponent,
    CheOperatingScope, ComponentType, ContainerOwner, ContainerUnit,
    ContainerVisit, CurrentSignalValue, EnergyTank, Engine, Enterprise, EquipmentType,
    EquipmentTypeComponent, HandlingCycle, IntegrationInbox, IntegrationOutbox,
    InterfacePosition, ISOType,
    LayoutAsset, LayoutPreset, LayoutVersion, LinearAxis, LinearMarker, Location,
    MotionAxis, OperationalPosition, OperationalStateInterval, Order, OrderLeg,
    OrderLegRouteEdge, OrderRoutePlan, Pile, POD, PointOfWork, Position,
    ProcessHierarchy, ProcessVersion, RouteEdge, RouteEdgeRequirement, RouteNode, Site,
    SiteConfigurationSnapshot,
    SignalBinding, SignalDefinition, Spreader, StorageGrid, TransferInterface,
    WorkQueue,
)
from . import demo_display
from .services.vessel_slots import vessel_slot_for, vessel_slots_for

admin.site.register(ISOType)
admin.site.register(ContainerOwner)
admin.site.register(Location)
admin.site.register(Enterprise)
admin.site.register(Site)
admin.site.register(SiteConfigurationSnapshot)
admin.site.register(LayoutVersion)
admin.site.register(LayoutAsset)
admin.site.register(StorageGrid)
admin.site.register(Pile)
admin.site.register(Position)
admin.site.register(AccessPolicy)
admin.site.register(LinearAxis)
admin.site.register(LinearMarker)
admin.site.register(BerthSegment)
admin.site.register(TransferInterface)
admin.site.register(InterfacePosition)
admin.site.register(OperationalPosition)
admin.site.register(CheOperatingScope)
admin.site.register(RouteNode)
admin.site.register(RouteEdge)
admin.site.register(RouteEdgeRequirement)
admin.site.register(LayoutPreset)
admin.site.register(OrderLeg)
admin.site.register(OrderRoutePlan)
admin.site.register(OrderLegRouteEdge)
admin.site.register(IntegrationInbox)
admin.site.register(IntegrationOutbox)
admin.site.register(Che)
admin.site.register(EquipmentType)
admin.site.register(ComponentType)
admin.site.register(EquipmentTypeComponent)
admin.site.register(CheComponent)
admin.site.register(Engine)
admin.site.register(Battery)
admin.site.register(EnergyTank)
admin.site.register(MotionAxis)
admin.site.register(Spreader)
admin.site.register(SignalDefinition)
admin.site.register(SignalBinding)
admin.site.register(CurrentSignalValue)
admin.site.register(OperationalStateInterval)
admin.site.register(HandlingCycle)
admin.site.register(CarrierService)
admin.site.register(POD)
admin.site.register(PointOfWork)
admin.site.register(ProcessHierarchy)
admin.site.register(BusinessProcess)
admin.site.register(ProcessVersion)
admin.site.register(BusinessProcessExecution)


# Demo screens S3 (D-041, D-031; TCL-demo-screens): the spec's step-1 UI is
# the admin changelist, so ContainerVisit and Order show the ISO container
# number and the vessel slot (services/vessel_slots.py, BBBRRTT via
# logical_address.container_visit_id), and CarrierVisit shows when the
# discharge list was received (terminal local time, zone named). Formats and
# the missing value are the demo_display placeholders.
class VesselSlotColumnMixin:
    """Look up the vessel slots of a changelist page in two queries (current layouts, slots)."""

    def vessel_slot_container_visit(self, obj):  # the ContainerVisit whose slot to show
        raise NotImplementedError

    def get_changelist_instance(self, request):
        changelist = super().get_changelist_instance(request)
        objects = list(changelist.result_list)
        visits = [self.vessel_slot_container_visit(obj) for obj in objects]
        slots = vessel_slots_for(visits)
        for obj, visit in zip(objects, visits):
            obj._demo_vessel_slot = slots.get(visit.pk) if visit is not None else None
        return changelist

    @admin.display(description='Vessel slot')
    def vessel_slot(self, obj):
        if hasattr(obj, '_demo_vessel_slot'):
            stow = obj._demo_vessel_slot
        else:
            stow = vessel_slot_for(self.vessel_slot_container_visit(obj))
        return demo_display.format_vessel_slot(stow)


@admin.register(ContainerVisit)
class ContainerVisitAdmin(VesselSlotColumnMixin, admin.ModelAdmin):
    # status_display (not the raw field) so the changelist uses the D-032
    # label without changing STATUS_CHOICES or adding a migration.
    list_display = (
        '__str__', 'container_number_display', 'check_digit', 'vessel_slot', 'status_display', 'category',
        'ib_carrier', 'departed_at',
    )
    list_select_related = ('container_number', 'ib_carrier')

    def vessel_slot_container_visit(self, obj):
        return obj

    @admin.display(description='Status', ordering='status')
    def status_display(self, obj):
        return obj.get_status_display()

    @admin.display(description='Container number', ordering='container_number')
    def container_number_display(self, obj):
        return demo_display.format_container_number(obj.container_number_id)

    @admin.display(description='Check digit')
    def check_digit(self, obj):
        # D-077: a wrong ISO 6346 check digit only warns, never rejects.
        return demo_display.check_digit_warning(obj.container_number_id) or ''


@admin.register(WorkQueue)
class WorkQueueAdmin(admin.ModelAdmin):
    # D-098 (POL-11): one queue per crane (QC) per vessel visit.
    list_display = ('name', 'is_active', 'crane', 'carrier_visit', 'location')
    list_select_related = ('crane', 'carrier_visit', 'location')
    list_filter = ('is_active', 'location')
    search_fields = ('name', 'description', 'crane__name', 'carrier_visit__name')
    raw_id_fields = ('crane', 'carrier_visit')


@admin.register(Order)
class OrderAdmin(VesselSlotColumnMixin, admin.ModelAdmin):
    list_display = ('__str__', 'order_type', 'status', 'container_number_display', 'vessel_slot', 'work_queue')
    list_select_related = ('container_number__container_number', 'container_number__ib_carrier', 'work_queue')

    def vessel_slot_container_visit(self, obj):
        return obj.container_number

    @admin.display(description='Container number', ordering='container_number__container_number')
    def container_number_display(self, obj):
        visit = obj.container_number
        return demo_display.format_container_number(visit.container_number_id if visit else None)


class CarrierVisitAdminForm(forms.ModelForm):
    """POL-6: make setting and clearing a manual ETD obvious in the admin.

    Entering or changing ETD marks it as planner-set. Clearing the ETD field,
    or unticking etd_is_manual, lets save() fall back to the calculated ETD.
    """

    class Meta:
        model = CarrierVisit
        fields = '__all__'

    def clean(self):
        cleaned = super().clean()
        etd = cleaned.get('etd')
        if etd is None:
            cleaned['etd_is_manual'] = False
        elif 'etd' in self.changed_data and not (
            'etd_is_manual' in self.changed_data and not cleaned.get('etd_is_manual')
        ):
            cleaned['etd_is_manual'] = True
        etd_error = CarrierVisit.manual_etd_before_eta_message(
            cleaned.get('eta'), cleaned.get('etd'), cleaned.get('etd_is_manual'),
        )
        if etd_error:
            self.add_error('etd', etd_error)
        return cleaned


@admin.register(CarrierVisit)
class CarrierVisitAdmin(admin.ModelAdmin):
    # QA review of #54, S2: ata goes through the same helper and display zone
    # as the received time, so one row never mixes UTC and terminal time.
    form = CarrierVisitAdminForm
    list_display = ('name', 'visit_type', 'status', 'vessel_name', 'ata_display', 'discharge_list_received')
    list_select_related = ('location',)
    readonly_fields = ('calculated_etd_display',)

    def get_object(self, request, object_id, from_field=None):
        """Load the visit with a row lock on POST (QA #147 m-2: admin + admin race).

        Django's ``changeform_view`` (and ``delete_view``) run inside
        ``transaction.atomic()`` but load the object unlocked, so two concurrent
        admin saves could both read In Operation, both pass the D-025 and D-113
        checks, and both write Complete and a Complete status event. Locking the
        row here, before form validation, makes the second POST wait and then
        read the status the first one committed.

        GET never locks, so viewing the change, delete or history page holds no
        row. A POST outside an atomic block also stays unlocked, because
        ``select_for_update()`` would raise ``TransactionManagementError`` on
        PostgreSQL there.
        """
        if request.method != 'POST' or not transaction.get_connection(
            router.db_for_write(self.model)
        ).in_atomic_block:
            return super().get_object(request, object_id, from_field)
        queryset = self.get_queryset(request).select_for_update()
        model = queryset.model
        field = (
            model._meta.pk if from_field is None else model._meta.get_field(from_field)
        )
        try:
            object_id = field.to_python(object_id)
            return queryset.get(**{field.name: object_id})
        except (model.DoesNotExist, ValidationError, ValueError):
            return None

    @admin.display(description='Calculated ETD')
    def calculated_etd_display(self, obj):
        return obj.calculated_etd

    @admin.display(description='Berthed (ATA)', ordering='ata')
    def ata_display(self, obj):
        return demo_display.format_local_time(obj.ata, obj.location, with_zone=True)

    @admin.display(description='Discharge list received', ordering='discharge_list_received_at')
    def discharge_list_received(self, obj):
        return demo_display.format_local_time(obj.discharge_list_received_at, obj.location, with_zone=True)


@admin.register(ContainerUnit)
class ContainerUnitAdmin(admin.ModelAdmin):
    """D-077: a wrong ISO 6346 check digit is a warning on entry, never a rejection."""

    list_display = ('container_number', 'check_digit', 'iso_type', 'owner', 'is_in_terminal')

    @admin.display(description='Check digit')
    def check_digit(self, obj):
        return demo_display.check_digit_warning(obj.container_number) or ''

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        warning = demo_display.check_digit_warning(obj.container_number)
        if warning:
            messages.warning(request, f'{obj.container_number}: {warning} Saved anyway.')
