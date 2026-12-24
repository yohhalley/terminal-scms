import json
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import connection, models
from django.http import Http404, HttpResponseNotModified, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST, require_safe
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from .forms import EquipmentStateOverrideForm
from .models import (
    EnterpriseProjection, EquipmentCommand, EquipmentState, ExecutionOrder,
    Handoff, SimulationSession, SiteProjection,
)
from .permissions import HasRunnerToken
from .serializers import (
    CommandEventSerializer,
    DispatchRequestSerializer,
    EquipmentCommandSerializer,
    EquipmentStateSerializer,
    EnterpriseProjectionSerializer,
    ExecutionOrderSerializer,
    RunnerClaimSerializer,
    RunnerStatusSerializer,
    SimulationSessionSerializer,
    StartSimulationSerializer,
    SiteProjectionSerializer,
)
from .scenarios import next_dispatchable_order
from .services.dispatch import (
    CANCEL_REFUSED_IN_TRANSIT,
    DISPATCH_EQUIPMENT_INVALID,
    DISPATCH_IN_FLIGHT_CODES,
    DISPATCH_INVALID_REQUEST,
    DISPATCH_SIMULATION_NOT_RUNNING,
    SIMULATION_NOT_RUNNING_MESSAGE,
    apply_command_event,
    dispatch_next_operation,
    live_leg_session_running,
    order_has_live_leg,
)
from .services.spreader_profile import build_spreader_payload, spreader_kind
from .services.live_equipment import (
    action_details_for,
    action_summary_for,
    build_equipment_live_detail_payload,
    build_live_equipment_payload,
    current_action_for,
    if_none_match,
    MalformedPositionCodeError,
    no_result_view_for,
    prefetched_equipment_queryset,
)
from .services.simulations import (
    bootstrap_document,
    claim_next_session,
    launch_environment,
    record_session_heartbeat,
    report_runner_status,
    start_simulation,
    stop_simulation,
)


def _service_error(exc):
    if hasattr(exc, "message_dict"):
        return exc.message_dict
    return {"detail": exc.messages if hasattr(exc, "messages") else [str(exc)]}


@api_view(["GET"])
@permission_classes([AllowAny])
def health(request):
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        cursor.fetchone()
    return JsonResponse({"status": "ok", "service": "terminal-oes"})


@login_required
def equipment_console(request):
    site_id = request.GET.get("site_id", "").strip()
    equipment_queryset = prefetched_equipment_queryset(site_id=site_id or None)

    selected_id = request.POST.get("equipment_id") or request.GET.get("equipment")
    selected = None
    if selected_id:
        selected = get_object_or_404(equipment_queryset, pk=selected_id)
    elif equipment_queryset.exists():
        selected = equipment_queryset.first()

    if request.method == "POST":
        if selected is None:
            messages.error(request, "Select equipment before applying an override.")
            return redirect("equipment-console")
        form = EquipmentStateOverrideForm(request.POST, instance=selected)
        if form.is_valid():
            equipment = form.save_override(request.user)
            messages.success(request, f"{equipment.name} state updated.")
            return redirect(f"{request.path}?equipment={equipment.pk}")
    else:
        form = EquipmentStateOverrideForm(instance=selected) if selected else None

    stale_before = timezone.now() - timedelta(seconds=settings.EQUIPMENT_STALE_SECONDS)
    equipment = list(equipment_queryset)
    for item in equipment:
        item.current_action = current_action_for(item)
        item.action_summary = action_summary_for(item.current_action)
        item.no_result_view = no_result_view_for(item.current_action)
    if selected is not None:
        selected = next(
            (item for item in equipment if item.pk == selected.pk),
            selected,
        )
        if not hasattr(selected, "current_action"):
            selected.current_action = current_action_for(selected)
            selected.action_summary = action_summary_for(selected.current_action)
            selected.no_result_view = no_result_view_for(selected.current_action)
        selected_current_action = selected.current_action
        selected_action_summary = selected.action_summary
        selected_no_result = selected.no_result_view
        selected_action_details = action_details_for(
            selected_current_action, selected.site,
        )
    else:
        selected_current_action = None
        selected_action_summary = action_summary_for(None)
        selected_no_result = None
        selected_action_details = []
    map_data = [
        {
            "id": item.pk,
            "name": item.name,
            "type": item.equipment_type_code or "CHE",
            "latitude": item.latitude,
            "longitude": item.longitude,
            "rotation": item.rotation,
            "powered_on": item.powered_on,
            "working": item.working,
            "available": item.is_available,
            "stale": (
                not item.device_connected
                or not item.data_valid
                or item.last_seen_at < stale_before
            ),
            "current_action": item.current_action,
            "action_tag": item.action_summary["tag"],
            "action_category": (
                item.action_summary["category"] if item.action_summary["tag"] else ""
            ),
        }
        for item in equipment
        if item.latitude is not None and item.longitude is not None
    ]
    site_options = SiteProjection.objects.filter(
        equipment__isnull=False,
    ).select_related("enterprise").distinct().order_by("enterprise__code", "code")
    return render(request, "execution/equipment_console.html", {
        "equipment": equipment,
        "selected": selected,
        "form": form,
        "map_data": map_data,
        "stale_before": stale_before,
        "site_id": site_id,
        "site_options": site_options,
        "selected_current_action": selected_current_action,
        "selected_action_summary": selected_action_summary,
        "selected_no_result": selected_no_result,
        "selected_action_details": selected_action_details,
        # D-119 spike: the template reads this to show the React islands.
        "oes_react_console_spike_enabled": settings.OES_REACT_CONSOLE_SPIKE_ENABLED,
    })


def _malformed_position_code_response(exc):
    """Explicit refusal of a stored payload with the wrong JSON type (422)."""
    return JsonResponse(
        {"error": "; ".join(exc.messages), "code": exc.code},
        status=422,
    )


MAX_SINCE_SIM_MS = 2**63 - 1  # signed int64 max, the Sim/TimeMs range


def _valid_since_sim_ms(raw):
    """Non-negative ASCII decimal integer within signed int64 (PR #194 m-1)."""
    if not (raw.isascii() and raw.isdigit()):
        return False
    digits = raw.lstrip('0') or '0'
    if len(digits) > 19:
        return False
    return int(digits) <= MAX_SINCE_SIM_MS


def equipment_spreader_detail(request, equipment_id):
    """Live QC/RTG spreader side-profile: GET /equipment/<id>/spreader.json."""
    return _equipment_spreader_detail(request, equipment_id)


@login_required
@require_safe
def _equipment_spreader_detail(request, equipment_id):
    raw_since = request.GET.get('since_sim_ms')
    since_sim_ms = None
    if raw_since is not None:
        if not _valid_since_sim_ms(raw_since):
            return JsonResponse(
                {
                    'error': 'since_sim_ms must be a non-negative integer.',
                    'code': 'invalid_since_sim_ms',
                },
                status=400,
            )
        since_sim_ms = int(raw_since.lstrip('0') or '0')
    equipment = (
        EquipmentState.objects.select_related('site', 'simulation_session')
        .filter(pk=equipment_id)
        .first()
    )
    if equipment is None:
        raise Http404('Not found.')
    if spreader_kind(equipment) is None:
        return JsonResponse(
            {
                'error': 'Equipment has no spreader side-profile.',
                'code': 'not_spreader_equipment',
                'equipment_id': equipment.pk,
                'type': equipment.equipment_type_code or 'CHE',
            },
            status=404,
        )
    payload, etag = build_spreader_payload(equipment, since_sim_ms=since_sim_ms)
    if if_none_match(request, etag):
        response = HttpResponseNotModified()
    else:
        response = JsonResponse(payload)
    response['ETag'] = etag
    response['Cache-Control'] = 'private, no-cache'
    return response


@login_required
@require_safe
def equipment_live(request):
    """POL-1: JSON snapshot of the CHE fleet for the equipment console poll."""
    site_id = request.GET.get("site_id", "").strip()
    if site_id:
        try:
            site_id = int(site_id)
        except (TypeError, ValueError):
            return JsonResponse(
                {"error": "site_id must be a number."},
                status=400,
            )
    try:
        payload, etag = build_live_equipment_payload(site_id=site_id or None)
    except MalformedPositionCodeError as exc:
        return _malformed_position_code_response(exc)
    if if_none_match(request, etag):
        response = HttpResponseNotModified()
    else:
        response = JsonResponse(payload)
    response["ETag"] = etag
    response["Cache-Control"] = "private, no-cache"
    return response


def equipment_live_detail(request, equipment_id):
    """D-119 spike: ``GET /equipment/<id>/live.json``, one CHE for the React detail panel.

    404 unless ``OES_REACT_CONSOLE_SPIKE_ENABLED`` is on (checked before the
    login, so a flag-off server answers like a route that does not exist).
    """
    if not settings.OES_REACT_CONSOLE_SPIKE_ENABLED:
        raise Http404("Not found.")
    return _equipment_live_detail(request, equipment_id)


@login_required
@require_safe
def _equipment_live_detail(request, equipment_id):
    try:
        result = build_equipment_live_detail_payload(equipment_id)
    except MalformedPositionCodeError as exc:
        return _malformed_position_code_response(exc)
    if result is None:
        raise Http404("Not found.")
    payload, etag = result
    if if_none_match(request, etag):
        response = HttpResponseNotModified()
    else:
        response = JsonResponse(payload)
    response["ETag"] = etag
    response["Cache-Control"] = "private, no-cache"
    return response


@login_required
def simulation_console(request):
    if request.method == "POST":
        action_name = request.POST.get("action")
        try:
            if action_name == "start":
                session, created = start_simulation(
                    request.POST.get("site_id"),
                    simulator_version=request.POST.get("simulator_version") or "local",
                    time_scale=float(request.POST.get("time_scale") or 1.0),
                )
                messages.success(
                    request,
                    f"Simulation {session.pk} {'created' if created else 'already active'}.",
                )
            elif action_name == "stop":
                session = stop_simulation(request.POST.get("session_id"))
                messages.success(request, f"Stop requested for simulation {session.pk}.")
        except (DjangoValidationError, ValueError) as exc:
            messages.error(request, "; ".join(_service_error(exc).get("detail", [])))
        return redirect("simulation-console")

    sites = SiteProjection.objects.select_related("enterprise").prefetch_related(
        "simulation_sessions",
    )
    sessions = SimulationSession.objects.select_related(
        "site__enterprise",
    ).order_by("-created_at")[:50]
    return render(request, "execution/simulation_console.html", {
        "sites": sites,
        "sessions": sessions,
    })


NO_DISPATCHABLE_ORDER = "no_dispatchable_order"
NO_DISPATCHABLE_ORDER_DETAIL = (
    "No released or in-progress order is ready to dispatch."
)


def _request_payload(request):
    """JSON body, or form/query fields. Invalid JSON returns None."""
    content_type = request.content_type or ""
    if "application/json" in content_type:
        if not request.body:
            return {}
        try:
            data = json.loads(request.body)
        except ValueError:
            return None
        return data if isinstance(data, dict) else None
    data = {}
    data.update(request.GET.dict())
    data.update(request.POST.dict())
    return data


def _optional_int(value, field):
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        raise DjangoValidationError({field: "Must be an integer."})


def _che_payload(equipment):
    return {
        "id": equipment.pk,
        "name": equipment.name,
        "type": equipment.equipment_type_code or "CHE",
    }


def dispatch_step_payload(assignment):
    """Compact JSON for a successful session dispatch-next step."""
    operation = assignment.operation
    order = operation.order
    handoff = (
        Handoff.objects.filter(order=order)
        .filter(models.Q(giver_operation=operation) | models.Q(receiver_operation=operation))
        .order_by("-created_at")
        .first()
    )
    assignment_ids = {assignment.pk}
    handoff_id = None
    if handoff is not None:
        handoff_id = str(handoff.handoff_id)
        for related in (handoff.giver_operation, handoff.receiver_operation):
            related_assignment = getattr(related, "assignment", None)
            if related_assignment is not None:
                assignment_ids.add(related_assignment.pk)
    # Latest command per assignment so a chained H2 does not echo the H1 DCMD.
    latest = {}
    for command in (
        EquipmentCommand.objects.filter(assignment_id__in=assignment_ids)
        .select_related("assignment__equipment")
        .order_by("created_at")
    ):
        latest[command.assignment_id] = command
    commands = list(latest.values())
    ches = []
    seen = set()
    for command in commands:
        equipment = command.assignment.equipment
        if equipment.pk not in seen:
            seen.add(equipment.pk)
            ches.append(_che_payload(equipment))
    return {
        "dispatched": True,
        "order_id": order.pk,
        "tos_order_id": order.tos_order_id,
        "container_number": order.container_number or None,
        "status": order.status,
        "operation_id": operation.pk,
        "operation_sequence": operation.sequence,
        "handoff_id": handoff_id,
        "command_ids": [str(command.command_id) for command in commands],
        "ches": ches,
    }


@login_required
@require_POST
def dispatch_next_step(request):
    """POL-12 / D-101: session POST to dispatch the next step of an order.

    Same ``dispatch_next_operation`` path as the token API and
    ``scenario_step dispatch-next`` (fresh Command/Id and HandoffId, eligibility
    gate in ``_choose``, Q18). Auth matches the equipment console (login only).
    Optional ``site_id`` is the SiteProjection primary key (same as
    ``?site_id=`` on the console). Optional ``order_id`` is the OES
    ExecutionOrder primary key.

    - 200 ``dispatched: true``: new DCMDs queued.
    - 200 ``dispatched: false``, ``reason: no_dispatchable_order``: nothing ready.
    - 200 ``dispatched: false`` with an in-flight code (``waiting_for_handoff``,
      ``already_dispatched``, ``nothing_to_dispatch``,
      ``earlier_operation_incomplete``): idempotent re-call while a live leg
      is in a running session.
    - 409 ``dispatched: false``: no equipment, no simulation, order not
      released, or a stuck live leg (``simulation_not_running``).
    - 400: invalid JSON or non-integer ids; or an unusable ``equipment_id``.
    - 404: unknown ``site_id`` or ``order_id`` (or the order is not on that site).
    - 405 / 302: non-POST / anonymous (login redirect).
    """
    payload = _request_payload(request)
    if payload is None:
        return JsonResponse(
            {"error": "invalid_json", "detail": "Request body is not valid JSON."},
            status=400,
        )
    try:
        site_id = _optional_int(payload.get("site_id"), "site_id")
        order_id = _optional_int(payload.get("order_id"), "order_id")
        equipment_id = _optional_int(payload.get("equipment_id"), "equipment_id")
    except DjangoValidationError as error:
        return JsonResponse(
            {"error": "invalid_request", "detail": "; ".join(error.messages)},
            status=400,
        )
    if site_id is not None:
        get_object_or_404(SiteProjection, pk=site_id)
    if order_id is not None:
        order = get_object_or_404(ExecutionOrder, pk=order_id)
        if site_id is not None and order.site_id != site_id:
            return JsonResponse(
                {
                    "dispatched": False,
                    "reason": "unknown_order",
                    "detail": "That order is not on the requested site.",
                },
                status=404,
            )
    else:
        try:
            order = next_dispatchable_order(site_id=site_id)
        except DjangoValidationError:
            return JsonResponse(
                {
                    "dispatched": False,
                    "reason": NO_DISPATCHABLE_ORDER,
                    "detail": NO_DISPATCHABLE_ORDER_DETAIL,
                },
            )
    try:
        assignment = dispatch_next_operation(order.pk, equipment_id=equipment_id)
    except DjangoValidationError as exc:
        code = getattr(exc, "code", None) or "dispatch_refused"
        detail = "; ".join(exc.messages)
        order.refresh_from_db()
        if code in DISPATCH_IN_FLIGHT_CODES and order_has_live_leg(order):
            if not live_leg_session_running(order):
                return JsonResponse(
                    {
                        "dispatched": False,
                        "reason": DISPATCH_SIMULATION_NOT_RUNNING,
                        "detail": SIMULATION_NOT_RUNNING_MESSAGE,
                    },
                    status=409,
                )
            return JsonResponse(
                {
                    "dispatched": False,
                    "reason": code,
                    "detail": detail,
                    "order_id": order.pk,
                    "tos_order_id": order.tos_order_id,
                    "status": order.status,
                },
            )
        status_code = 400 if code == DISPATCH_EQUIPMENT_INVALID else 409
        return JsonResponse(
            {
                "dispatched": False,
                "reason": code,
                "detail": detail,
                "order_id": order.pk,
                "tos_order_id": order.tos_order_id,
                "status": order.status,
            },
            status=status_code,
        )
    return JsonResponse(dispatch_step_payload(assignment))


class ReadOnlyModelViewSet(viewsets.ReadOnlyModelViewSet):
    pass


class EnterpriseProjectionViewSet(ReadOnlyModelViewSet):
    serializer_class = EnterpriseProjectionSerializer
    queryset = EnterpriseProjection.objects.all()


class SiteProjectionViewSet(ReadOnlyModelViewSet):
    serializer_class = SiteProjectionSerializer
    queryset = SiteProjection.objects.select_related("enterprise")

    def get_queryset(self):
        queryset = super().get_queryset()
        status_value = self.request.query_params.get("status")
        if status_value:
            queryset = queryset.filter(projection_status=status_value)
        return queryset

    @action(
        detail=True, methods=["post"], url_path="start-simulation",
        url_name="start-simulation",
    )
    def start_simulation_action(self, request, pk=None):
        serializer = StartSimulationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            session, created = start_simulation(
                self.get_object().pk,
                **serializer.validated_data,
            )
        except DjangoValidationError as exc:
            raise ValidationError(_service_error(exc)) from exc
        return Response(
            SimulationSessionSerializer(session).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class SimulationSessionViewSet(ReadOnlyModelViewSet):
    serializer_class = SimulationSessionSerializer
    queryset = SimulationSession.objects.select_related("site__enterprise")

    def get_permissions(self):
        if self.action in {"claim", "runner_status"}:
            return [HasRunnerToken()]
        if self.action in {"bootstrap", "heartbeat"}:
            return [AllowAny()]
        return super().get_permissions()

    @action(detail=False, methods=["post"], url_path="claim")
    def claim(self, request):
        serializer = RunnerClaimSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        session, token = claim_next_session(serializer.validated_data["runner_identity"])
        if session is None:
            return Response(status=status.HTTP_204_NO_CONTENT)
        return Response({
            "session": self.get_serializer(session).data,
            "environment": launch_environment(session, token),
        })

    @action(detail=True, methods=["post"], url_path="stop")
    def stop(self, request, pk=None):
        session = stop_simulation(self.get_object().pk)
        return Response(self.get_serializer(session).data)

    @action(detail=True, methods=["get"], url_path="bootstrap")
    def bootstrap(self, request, pk=None):
        try:
            document = bootstrap_document(
                self.get_object(), request.headers.get("X-Simulation-Token", ""),
            )
        except DjangoValidationError as exc:
            raise PermissionDenied(str(exc)) from exc
        return Response(document)

    @action(detail=True, methods=["post"], url_path="heartbeat")
    def heartbeat(self, request, pk=None):
        try:
            session = record_session_heartbeat(
                self.get_object(), request.headers.get("X-Simulation-Token", ""),
            )
        except DjangoValidationError as exc:
            raise PermissionDenied(str(exc)) from exc
        return Response(self.get_serializer(session).data)

    @action(detail=True, methods=["post"], url_path="runner-status")
    def runner_status(self, request, pk=None):
        serializer = RunnerStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            session = report_runner_status(
                self.get_object().pk,
                serializer.validated_data["runner_identity"],
                serializer.validated_data["status"],
                serializer.validated_data.get("failure_reason", ""),
            )
        except DjangoValidationError as exc:
            raise ValidationError(_service_error(exc)) from exc
        return Response(self.get_serializer(session).data)


class ExecutionOrderViewSet(ReadOnlyModelViewSet):
    serializer_class = ExecutionOrderSerializer
    queryset = ExecutionOrder.objects.prefetch_related(
        "operations__assignment__equipment", "operations__assignment__commands",
    )
    filterset_fields = ()

    def get_queryset(self):
        queryset = super().get_queryset()
        site_id = self.request.query_params.get("site_id")
        status_value = self.request.query_params.get("status")
        if site_id:
            queryset = queryset.filter(site__source_id=site_id)
        if status_value:
            queryset = queryset.filter(status=status_value)
        return queryset

    @action(detail=True, methods=["post"], url_path="dispatch-next")
    def dispatch_next(self, request, pk=None):
        """TCL-028: dispatch the order's next step as TCL-002 DCMDs.

        201: new DCMDs queued. 200: the current step is still in flight in a
        running, connected session; nothing new was sent (an idempotent re-call,
        A-18). 409: the order is not released/active, has nothing left to
        dispatch, no CHE/simulation is available, or a leg is in flight but its
        session is stopped or offline (``simulation_not_running``, TL review S-1).
        400: a bad request body (``invalid_request``, plus the DRF ``errors``) or
        an unusable ``equipment_id`` (``equipment_invalid``). 404: unknown order,
        checked before the body (QA M1). Every refusal carries ``code`` (machine)
        and ``detail`` (human).
        """
        order = self.get_object()
        serializer = DispatchRequestSerializer(data=request.data)
        if not serializer.is_valid():
            # QA M1: same {code, detail} shape as every other refusal; ``errors``
            # keeps DRF's field errors (additive).
            return Response(
                {
                    "code": DISPATCH_INVALID_REQUEST,
                    "detail": _first_error_message(serializer.errors),
                    "errors": serializer.errors,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            assignment = dispatch_next_operation(
                order.pk,
                equipment_id=serializer.validated_data.get("equipment_id"),
            )
        except DjangoValidationError as exc:
            code = getattr(exc, "code", None) or "dispatch_refused"
            detail = "; ".join(exc.messages)
            order.refresh_from_db()
            if code in DISPATCH_IN_FLIGHT_CODES and order_has_live_leg(order):
                if not live_leg_session_running(order):
                    # TL review S-1: the leg is stuck, not in flight.
                    return Response(
                        {
                            "code": DISPATCH_SIMULATION_NOT_RUNNING,
                            "detail": SIMULATION_NOT_RUNNING_MESSAGE,
                        },
                        status=status.HTTP_409_CONFLICT,
                    )
                data = dict(ExecutionOrderSerializer(
                    order, context=self.get_serializer_context(),
                ).data)
                data.update(dispatched=False, code=code, detail=detail)
                return Response(data, status=status.HTTP_200_OK)
            return Response(
                {"code": code, "detail": detail},
                status=(
                    status.HTTP_400_BAD_REQUEST if code == DISPATCH_EQUIPMENT_INVALID
                    else status.HTTP_409_CONFLICT
                ),
            )
        data = dict(ExecutionOrderSerializer(
            assignment.operation.order, context=self.get_serializer_context(),
        ).data)
        data["dispatched"] = True
        return Response(data, status=status.HTTP_201_CREATED)


def _first_error_message(errors):
    """Short human text for a DRF error dict: ``field: first message``."""
    for field, field_messages in errors.items():
        message = field_messages
        if isinstance(field_messages, list) and field_messages:
            message = field_messages[0]
        return f"Invalid request body: {field}: {message}"
    return "Invalid request body."


class EquipmentStateViewSet(ReadOnlyModelViewSet):
    serializer_class = EquipmentStateSerializer
    queryset = EquipmentState.objects.all()

    def get_queryset(self):
        queryset = super().get_queryset()
        site_id = self.request.query_params.get("site_id")
        if site_id:
            queryset = queryset.filter(site__source_id=site_id)
        return queryset


class EquipmentCommandViewSet(
    mixins.RetrieveModelMixin,
    mixins.ListModelMixin,
    viewsets.GenericViewSet,
):
    serializer_class = EquipmentCommandSerializer
    queryset = EquipmentCommand.objects.select_related(
        "assignment__operation__order", "assignment__equipment",
    )

    @action(detail=True, methods=["post"], url_path="event")
    def event(self, request, pk=None):
        serializer = CommandEventSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            command = apply_command_event(
                self.get_object().pk,
                serializer.validated_data["event"],
                position_id=serializer.validated_data.get("position_id"),
                reason=serializer.validated_data.get("reason", ""),
                detail=serializer.validated_data.get("detail", ""),
                notify_che=True,
            )
        except DjangoValidationError as exc:
            if getattr(exc, "code", None) == CANCEL_REFUSED_IN_TRANSIT:
                # D-049: same shape as the dispatch refusals (code + detail, 409).
                return Response(
                    {"code": CANCEL_REFUSED_IN_TRANSIT, "detail": "; ".join(exc.messages)},
                    status=status.HTTP_409_CONFLICT,
                )
            raise ValidationError(_service_error(exc)) from exc
        return Response(self.get_serializer(command).data)
