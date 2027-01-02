"""Read-only OES proxy endpoints for D-134 Slice 3 Neo4j Knowledge Graph (D-133)."""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, HttpResponseNotModified, JsonResponse
from django.views.decorators.http import require_safe

_RESET_EPOCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
_HARD_MAX_NODES = 2000
_HARD_MAX_EDGES = 5000


def _bad_request(message: str) -> JsonResponse:
    return JsonResponse({"error": message, "reason": "bad_request"}, status=400)


def _kg_unavailable() -> JsonResponse:
    return JsonResponse(
        {"error": "Knowledge graph is not available.", "reason": "kg_unavailable"},
        status=503,
    )


def _validate_reset_epoch(raw: str) -> str | None:
    value = raw.strip()
    if not value:
        return ""
    if not _RESET_EPOCH_RE.match(value):
        return None
    return value


def _validate_pos_int(raw: str, *, maximum: int | None = None) -> int | None:
    value = raw.strip()
    if not (value.isascii() and value.isdigit()):
        return None
    parsed = int(value)
    if parsed <= 0:
        return None
    if maximum is not None and parsed > maximum:
        return None
    return parsed


def _validate_bool(raw: str) -> str | None:
    lowered = raw.strip().lower()
    if lowered in {"1", "true", "yes"}:
        return "true"
    if lowered in {"0", "false", "no"}:
        return "false"
    return None


def _proxy_get(request, upstream_path: str, params: dict[str, str]):
    base_url = (getattr(settings, "KG_SERVICE_URL", "http://knowledge-graph:8000") or "").strip().rstrip("/")
    parsed_base = urllib.parse.urlparse(base_url)
    if not base_url or parsed_base.scheme not in {"http", "https"} or not parsed_base.netloc:
        return _kg_unavailable()
    timeout = float(getattr(settings, "KG_HTTP_TIMEOUT_SECONDS", 5))
    query = urllib.parse.urlencode(params)
    url = f"{base_url}{upstream_path}" + (f"?{query}" if query else "")
    headers = {}
    inm = request.headers.get("If-None-Match", "").strip()
    if inm:
        headers["If-None-Match"] = inm
    req = urllib.request.Request(url, method="GET", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            response = HttpResponse(body, status=resp.status, content_type="application/json")
            etag = resp.headers.get("ETag")
            if etag:
                response["ETag"] = etag
            response["Cache-Control"] = "private, no-cache"
            return response
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            response = HttpResponseNotModified()
            etag = exc.headers.get("ETag") if exc.headers else None
            if etag:
                response["ETag"] = etag
            response["Cache-Control"] = "private, no-cache"
            return response
        if exc.code in {400, 404, 503}:
            raw = exc.read()
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (TypeError, ValueError, UnicodeDecodeError):
                payload = {"error": exc.reason or "Upstream error.", "reason": "upstream_error"}
            if not isinstance(payload, dict):
                payload = {"error": exc.reason or "Upstream error.", "reason": "upstream_error"}
            return JsonResponse(payload, status=exc.code)
        return _kg_unavailable()
    except (urllib.error.URLError, TimeoutError, OSError):
        return _kg_unavailable()


@login_required
@require_safe
def graph_summary(request):
    params: dict[str, str] = {}
    epoch = _validate_reset_epoch(request.GET.get("reset_epoch", ""))
    if epoch is None:
        return _bad_request("reset_epoch has an invalid format.")
    if epoch:
        params["reset_epoch"] = epoch
    return _proxy_get(request, "/api/graph/summary.json", params)


@login_required
@require_safe
def graph_subgraph(request):
    params: dict[str, str] = {}
    epoch = _validate_reset_epoch(request.GET.get("reset_epoch", ""))
    if epoch is None:
        return _bad_request("reset_epoch has an invalid format.")
    if epoch:
        params["reset_epoch"] = epoch

    for key in ("carrier_visit", "container"):
        raw = request.GET.get(key, "").strip()
        if raw:
            val = _validate_pos_int(raw)
            if val is None:
                return _bad_request(f"{key} must be a positive integer.")
            params[key] = str(val)

    raw_excl = request.GET.get("include_excluded", "").strip()
    if raw_excl:
        val = _validate_bool(raw_excl)
        if val is None:
            return _bad_request("include_excluded must be true or false.")
        params["include_excluded"] = val

    for key, hard_max in (("max_nodes", _HARD_MAX_NODES), ("max_edges", _HARD_MAX_EDGES)):
        raw = request.GET.get(key, "").strip()
        if raw:
            val = _validate_pos_int(raw, maximum=hard_max)
            if val is None:
                return _bad_request(f"{key} must be between 1 and {hard_max}.")
            params[key] = str(val)

    return _proxy_get(request, "/api/graph/subgraph.json", params)


@login_required
@require_safe
def graph_container_delays(request, container_visit_id: int):
    if container_visit_id <= 0:
        return _bad_request("container_visit_id must be a positive integer.")
    params: dict[str, str] = {}
    epoch = _validate_reset_epoch(request.GET.get("reset_epoch", ""))
    if epoch is None:
        return _bad_request("reset_epoch has an invalid format.")
    if epoch:
        params["reset_epoch"] = epoch
    raw_excl = request.GET.get("include_excluded", "").strip()
    if raw_excl:
        val = _validate_bool(raw_excl)
        if val is None:
            return _bad_request("include_excluded must be true or false.")
        params["include_excluded"] = val
    return _proxy_get(request, f"/api/graph/containers/{container_visit_id}/delays.json", params)


@login_required
@require_safe
def graph_container_custody(request, container_visit_id: int):
    if container_visit_id <= 0:
        return _bad_request("container_visit_id must be a positive integer.")
    params: dict[str, str] = {}
    epoch = _validate_reset_epoch(request.GET.get("reset_epoch", ""))
    if epoch is None:
        return _bad_request("reset_epoch has an invalid format.")
    if epoch:
        params["reset_epoch"] = epoch
    return _proxy_get(request, f"/api/graph/containers/{container_visit_id}/custody.json", params)


_CONTAINER_NUMBER_RE = re.compile(r"[A-Z]{4}[0-9]{7}")
_SEARCH_MAX_INPUT = 128


@login_required
@require_safe
def graph_search(request):
    for key in request.GET:
        if key not in ("container_number", "reset_epoch"):
            return _bad_request("Only container_number and reset_epoch parameters are allowed.")
        if len(request.GET.getlist(key)) != 1:
            return _bad_request(f"{key} must be given only once.")

    raw = request.GET.get("container_number")
    message = "container_number must be 4 letters followed by 7 digits, at most 128 characters before normalising."
    invalid = JsonResponse({"error": message, "reason": "invalid_container_number"}, status=400)
    if raw is None or len(raw) > _SEARCH_MAX_INPUT:
        return invalid
    number = "".join(ch for ch in raw.upper() if not ch.isspace())
    if not _CONTAINER_NUMBER_RE.fullmatch(number):
        return invalid

    params: dict[str, str] = {"container_number": number}
    if "reset_epoch" in request.GET:
        epoch = request.GET["reset_epoch"]
        if not _RESET_EPOCH_RE.fullmatch(epoch):
            return _bad_request("reset_epoch has an invalid format.")
        params["reset_epoch"] = epoch
    return _proxy_get(request, "/api/graph/search.json", params)


_NEIGHBOURHOOD_PARAMS = ("node", "depth", "max_nodes", "cursor", "reset_epoch", "include_excluded")


@login_required
@require_safe
def graph_neighbourhood(request):
    """GET /analytics/api/graph/neighbourhood.json — forwards the bounded neighbourhood read."""
    for key in request.GET:
        if key not in _NEIGHBOURHOOD_PARAMS:
            return _bad_request(
                "Only node, depth, max_nodes, cursor, reset_epoch and include_excluded parameters are allowed."
            )
        if len(request.GET.getlist(key)) != 1:
            return _bad_request(f"{key} must be given only once.")
    params = {key: request.GET[key] for key in _NEIGHBOURHOOD_PARAMS if key in request.GET}
    return _proxy_get(request, "/api/graph/neighbourhood.json", params)
