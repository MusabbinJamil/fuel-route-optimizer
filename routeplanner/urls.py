from django.urls import path

from . import views

urlpatterns = [
    path("api/v1/route/", views.RoutePlanView.as_view(), name="route-plan"),
    path("api/v1/route/map/", views.RouteMapView.as_view(), name="route-map"),
    path("", views.HomeView.as_view(), name="home"),
]
