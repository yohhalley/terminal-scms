"""Plan 1 UNS Explorer read-only shell page & JSON endpoints (design v0.2 §3.5).

Login required (anonymous -> 302 /login/), GET/HEAD only (405 otherwise), and
no MQTT settings anywhere in a response or template context.
"""
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseNotModified, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_safe

from execution.services.live_equipment import if_none_match

from .services import FilterError, build_snapshot, topic_messages

CACHE_CONTROL = "private, no-cache"
POLL_INTERVAL_MS = 2000


def _json(payload, status=200):
    response = JsonResponse(payload, status=status)
    response["Cache-Control"] = CACHE_CONTROL
    return response


@login_required
@require_safe
def explorer_page(request):
    config = {
        "snapshot_url": reverse("uns_explorer:snapshot"),
        "messages_url": reverse("uns_explorer:topic-messages"),
        "interval_ms": POLL_INTERVAL_MS,
    }
    response = render(request, "uns_explorer/explorer.html", {
        "uns_explorer_config": config,
    })
    response["Cache-Control"] = CACHE_CONTROL
    return response


@login_required
@require_safe
def snapshot(request):
    try:
        result = build_snapshot(request.GET)
    except FilterError as exc:
        return _json({"error": str(exc)}, status=400)
    if result.etag is None:
        return _json(result.payload, status=result.status)
    if if_none_match(request, result.etag):
        response = HttpResponseNotModified()
        response["Cache-Control"] = CACHE_CONTROL
    else:
        response = _json(result.payload, status=result.status)
    response["ETag"] = result.etag
    return response


@login_required
@require_safe
def messages(request):
    topic = request.GET.get("topic", "")
    if not topic:
        return _json({"error": "topic is required (exact topic)."}, status=400)
    ring = int(settings.UNS_EXPLORER_MESSAGES_PER_TOPIC)
    raw_limit = request.GET.get("limit", "").strip()
    try:
        limit = int(raw_limit) if raw_limit else min(20, ring)
    except ValueError:
        return _json({"error": "limit must be a whole number."}, status=400)
    if limit < 1:
        return _json({"error": "limit must be at least 1."}, status=400)
    limit = min(limit, ring)
    result = topic_messages(topic, limit)
    if result is None:
        return _json({"error": "Unknown topic.", "topic": topic}, status=404)
    return _json(result)
