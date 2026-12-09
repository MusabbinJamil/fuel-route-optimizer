from urllib.parse import urlencode

from django.shortcuts import render
from django.urls import reverse
from django.views import View
from rest_framework.response import Response
from rest_framework.views import APIView

from .serializers import RouteRequestSerializer
from .services.errors import PlannerError
from .services.planner import TripResult, plan_trip


def _error(status: int, code: str, message: str, fields=None) -> Response:
    body = {"error": {"code": code, "message": message}}
    if fields:
        body["error"]["fields"] = fields
    return Response(body, status=status)


def _query(start: str, finish: str, stop_penalty: float | None) -> str:
    params = {"start": start, "finish": finish}
    if stop_penalty is not None:
        params["stop_penalty"] = f"{stop_penalty:g}"
    return urlencode(params)


def _map_url(request, start: str, finish: str, stop_penalty: float | None) -> str:
    return request.build_absolute_uri(f"{reverse('route-map')}?{_query(start, finish, stop_penalty)}")


class RoutePlanView(APIView):
    """Plan the cheapest fuel stops for a drive between two US locations.

    GET  /api/v1/route/?start=New York, NY&finish=Los Angeles, CA
    POST /api/v1/route/  {"start": "...", "finish": "..."}
    """

    def get(self, request):
        return self._plan(request, request.query_params)

    def post(self, request):
        return self._plan(request, request.data)

    def _plan(self, request, data):
        serializer = RouteRequestSerializer(data=data)
        if not serializer.is_valid():
            return _error(400, "invalid_request", "Check the request parameters.", serializer.errors)
        params = serializer.validated_data

        try:
            result = plan_trip(params["start"], params["finish"], params.get("stop_penalty"))
        except PlannerError as exc:
            return _error(exc.status_code, exc.code, exc.message, {exc.field: [exc.message]} if exc.field else None)

        return Response(self._body(request, result, params))

    @staticmethod
    def _body(request, result: TripResult, params: dict) -> dict:
        plan = result.plan
        route = dict(plan["route"])
        if not params["include_geometry"]:
            route.pop("geometry")
        body = {
            "start": result.start.as_dict(),
            "finish": result.finish.as_dict(),
            "summary": {
                "distance_miles": route["distance_miles"],
                "duration_hours": route["duration_hours"],
                **plan["summary"],
            },
            "fuel_stops": plan["fuel_stops"],
            "map_url": _map_url(request, params["start"], params["finish"], params.get("stop_penalty")),
            "vehicle": plan["vehicle"],
            "route": route,
            "meta": {
                "external_api_calls": result.calls.as_dict(),
                "cached": result.cached,
                "processing_time_ms": round(result.elapsed_ms, 1),
                **plan["search"],
            },
        }
        if params["include_candidates"]:
            body["candidate_stations"] = plan["candidates"]
        return body


class RouteMapView(View):
    """An HTML map (Leaflet + OpenStreetMap) of a planned route and its stops."""

    def get(self, request):
        start = request.GET.get("start", "").strip()
        finish = request.GET.get("finish", "").strip()
        context = {"start": start, "finish": finish}
        serializer = RouteRequestSerializer(data=request.GET)
        if not serializer.is_valid():
            message = "; ".join(f"{field}: {' '.join(map(str, errors))}" for field, errors in serializer.errors.items())
            return render(request, "routeplanner/map.html", {**context, "error": message}, status=400)
        stop_penalty = serializer.validated_data.get("stop_penalty")
        try:
            result = plan_trip(start, finish, stop_penalty)
        except PlannerError as exc:
            return render(request, "routeplanner/map.html", {**context, "error": exc.message}, status=exc.status_code)

        payload = {
            "start": result.start.as_dict(),
            "finish": result.finish.as_dict(),
            **result.plan,
        }
        query = _query(start, finish, stop_penalty)
        return render(
            request,
            "routeplanner/map.html",
            {
                **context,
                "plan": payload,
                "summary": result.plan["summary"],
                "route": result.plan["route"],
                "stops": result.plan["fuel_stops"],
                "api_url": f"{reverse('route-plan')}?{query}",
            },
        )


class HomeView(View):
    def get(self, request):
        return render(request, "routeplanner/home.html")
