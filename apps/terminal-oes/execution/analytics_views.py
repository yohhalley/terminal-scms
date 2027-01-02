"""Read-only JSON endpoints for D-134 Slice 2 Analytics / Ops KPIs."""
from __future__ import annotations

import re

import psycopg
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseNotModified, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_safe

from .services.analytics_kpis import (
    HistorianUnavailableError,
    compute_visit_kpis,
    open_historian_connection,
    query_visit_timeline_payload,
    query_visits_list,
)
from .services.live_equipment import if_none_match

_RESET_EPOCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")


def _parse_reset_epoch(request) -> tuple[str | None, JsonResponse | None]:
    raw = request.GET.get("reset_epoch", "").strip()
    if not raw:
        return None, None
    if not _RESET_EPOCH_RE.match(raw):
        return None, JsonResponse(
            {"error": "reset_epoch has an invalid format.", "reason": "bad_request"},
            status=400,
        )
    return raw, None


def _historian_unavailable_response() -> JsonResponse:
    return JsonResponse(
        {"error": "Historian is not available.", "reason": "historian_unavailable"},
        status=503,
    )


def _json_with_etag(request, payload: dict, etag: str):
    if if_none_match(request, etag):
        response = HttpResponseNotModified()
    else:
        response = JsonResponse(payload)
    response["ETag"] = etag
    response["Cache-Control"] = "private, no-cache"
    return response


@login_required
@require_safe
def analytics_visits(request):
    """GET /analytics/api/visits.json?reset_epoch=

    Also returns reset_epoch_first_message_at and epoch_runs (see apps/terminal-oes/README.md).
    """
    reset_epoch, err = _parse_reset_epoch(request)
    if err is not None:
        return err
    try:
        with open_historian_connection() as conn:
            payload, etag = query_visits_list(conn, reset_epoch=reset_epoch)
    except (HistorianUnavailableError, psycopg.Error):
        return _historian_unavailable_response()
    return _json_with_etag(request, payload, etag)


@login_required
@require_safe
def analytics_kpis(request):
    """GET /analytics/api/kpis.json?carrier_visit=<id>&reset_epoch="""
    reset_epoch, err = _parse_reset_epoch(request)
    if err is not None:
        return err
    raw_visit = request.GET.get("carrier_visit", "").strip()
    if not raw_visit:
        return JsonResponse(
            {"error": "carrier_visit is required.", "reason": "bad_request"},
            status=400,
        )
    try:
        carrier_visit_id = int(raw_visit)
    except (TypeError, ValueError):
        return JsonResponse(
            {"error": "carrier_visit must be a positive integer.", "reason": "bad_request"},
            status=400,
        )
    if carrier_visit_id <= 0:
        return JsonResponse(
            {"error": "carrier_visit must be a positive integer.", "reason": "bad_request"},
            status=400,
        )
    try:
        with open_historian_connection() as conn:
            result = compute_visit_kpis(conn, carrier_visit_id, reset_epoch=reset_epoch)
    except (HistorianUnavailableError, psycopg.Error):
        return _historian_unavailable_response()
    if result is None:
        return JsonResponse(
            {"error": "Visit not found.", "reason": "visit_not_found"},
            status=404,
        )
    payload, etag = result
    return _json_with_etag(request, payload, etag)


@login_required
@require_safe
def analytics_visit_timeline(request, carrier_visit_id: int):
    """GET /analytics/api/visits/<int:carrier_visit_id>/timeline.json?reset_epoch="""
    if carrier_visit_id <= 0:
        return JsonResponse(
            {"error": "carrier_visit_id must be a positive integer.", "reason": "bad_request"},
            status=400,
        )
    reset_epoch, err = _parse_reset_epoch(request)
    if err is not None:
        return err
    try:
        with open_historian_connection() as conn:
            result = query_visit_timeline_payload(conn, carrier_visit_id, reset_epoch=reset_epoch)
    except (HistorianUnavailableError, psycopg.Error):
        return _historian_unavailable_response()
    if result is None:
        return JsonResponse(
            {"error": "Visit not found.", "reason": "visit_not_found"},
            status=404,
        )
    payload, etag = result
    return _json_with_etag(request, payload, etag)


def _analytics_page_context(initial_tab: str) -> dict:
    timeline_base = reverse("analytics-visit-timeline", args=[0]).split("0/timeline.json")[0]
    kg_containers_base = reverse("kg-container-custody", args=[0]).split("0/custody.json")[0]
    return {
        "analytics_initial_tab": initial_tab,
        "analytics_config": {
            "initialTab": initial_tab,
            "urls": {
                "visits": reverse("analytics-visits"),
                "kpis": reverse("analytics-kpis"),
                "timelineBase": timeline_base,
                "kgSummary": reverse("kg-summary"),
                "kgSubgraph": reverse("kg-subgraph"),
                "kgContainersBase": kg_containers_base,
            },
            "pollMs": 5000,
        },
    }


@login_required
@require_safe
def analytics_page(request):
    """GET /analytics/ — read-only D-134 Analytics Ops KPI & KG console."""
    response = render(request, "execution/analytics.html", _analytics_page_context("kpis"))
    response["Cache-Control"] = "private, no-cache"
    return response


@login_required
@require_safe
def kg_page(request):
    """GET /kg/ — read-only D-134 Knowledge Graph browser deep-link."""
    response = render(request, "execution/analytics.html", _analytics_page_context("kg"))
    response["Cache-Control"] = "private, no-cache"
    return response
