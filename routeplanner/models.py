from django.db import models


class Place(models.Model):
    """A US city, town or census-designated place (from the Census Gazetteer).

    Used to geocode "City, ST" offline, both for the fuel stations in the
    price file and for the start and finish of a request.
    """

    name = models.CharField(max_length=120)
    normalized_name = models.CharField(max_length=120)
    state = models.CharField(max_length=2)
    latitude = models.FloatField()
    longitude = models.FloatField()
    # Lower rank wins when two places normalize to the same name in a state
    # (an incorporated city beats a census-designated place, for example).
    rank = models.PositiveIntegerField(default=0)

    class Meta:
        indexes = [models.Index(fields=["normalized_name", "state", "rank"])]

    def __str__(self) -> str:
        return f"{self.name}, {self.state}"


class FuelStation(models.Model):
    opis_id = models.PositiveIntegerField(unique=True)
    name = models.CharField(max_length=200)
    address = models.CharField(max_length=255)
    city = models.CharField(max_length=120)
    state = models.CharField(max_length=2, db_index=True)
    rack_id = models.PositiveIntegerField(null=True, blank=True)
    retail_price = models.DecimalField(max_digits=8, decimal_places=5)
    latitude = models.FloatField()
    longitude = models.FloatField()
    # Where the coordinates came from: "gazetteer" (Census place centroid)
    # or "nominatim" (OpenStreetMap lookup for places the Gazetteer lacks).
    geocode_source = models.CharField(max_length=20)

    class Meta:
        ordering = ["opis_id"]

    def __str__(self) -> str:
        return f"{self.name} ({self.city}, {self.state}) ${self.retail_price}"
