"""Errors the planner raises; the API view maps each to an HTTP status."""


class PlannerError(Exception):
    status_code = 400
    code = "invalid_request"

    def __init__(self, message: str, *, field: str | None = None):
        super().__init__(message)
        self.message = message
        self.field = field


class LocationNotFoundError(PlannerError):
    status_code = 400
    code = "location_not_found"


class OutsideUSAError(PlannerError):
    status_code = 400
    code = "outside_usa"


class RouteNotFoundError(PlannerError):
    status_code = 422
    code = "route_not_found"


class NoFuelPlanError(PlannerError):
    status_code = 422
    code = "no_fuel_plan"


class UpstreamServiceError(PlannerError):
    status_code = 502
    code = "upstream_unavailable"
