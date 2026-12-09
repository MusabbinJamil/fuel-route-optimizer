from rest_framework import serializers


class RouteRequestSerializer(serializers.Serializer):
    start = serializers.CharField(
        max_length=200,
        help_text='Start location in the USA: "City, ST", a street address, a ZIP code or "lat,lon".',
    )
    finish = serializers.CharField(max_length=200, help_text="Finish location in the USA, same formats as start.")
    stop_penalty = serializers.FloatField(
        required=False,
        min_value=0,
        max_value=1000,
        help_text=(
            "Dollars charged per fuel stop when choosing stops (driver time). "
            "Default 15; 0 counts only the fuel spent detouring to each station."
        ),
    )
    include_geometry = serializers.BooleanField(
        default=True, help_text="Include the route line as GeoJSON (set false for a smaller response)."
    )
    include_candidates = serializers.BooleanField(
        default=False, help_text="Include every station that was considered along the route."
    )

    def validate(self, attrs):
        if attrs["start"].strip().lower() == attrs["finish"].strip().lower():
            raise serializers.ValidationError("start and finish must be different locations.")
        return attrs
