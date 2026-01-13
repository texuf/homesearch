"""Distance calculation service using haversine formula."""

from math import asin, cos, radians, sin, sqrt


def haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """
    Calculate the great circle distance in miles between two points
    on the earth (specified in decimal degrees).

    Args:
        lat1: Latitude of point 1
        lon1: Longitude of point 1
        lat2: Latitude of point 2
        lon2: Longitude of point 2

    Returns:
        Distance in miles
    """
    # Convert decimal degrees to radians
    lat1, lon1, lat2, lon2 = map(radians, [lat1, lon1, lat2, lon2])

    # Haversine formula
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = sin(dlat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2
    c = 2 * asin(sqrt(a))

    # Earth's radius in miles
    r = 3958.8

    return c * r


def miles_to_meters(miles: float) -> float:
    """Convert miles to meters."""
    return miles * 1609.344


def meters_to_miles(meters: float) -> float:
    """Convert meters to miles."""
    return meters / 1609.344
