"""GeoJSON geometry to QgsGeometry on every supported QGIS."""

import json

from qgis.core import QgsFields, QgsGeometry, QgsJsonUtils


def geometry_from_geojson(geometry: dict) -> QgsGeometry:
    """The QGIS geometry of a GeoJSON geometry object; a null geometry when it has none."""
    if hasattr(QgsJsonUtils, "geometryFromGeoJson"):
        return QgsJsonUtils.geometryFromGeoJson(json.dumps(geometry))
    # QGIS 3.34 reads GeoJSON only as features.
    feature = json.dumps({"type": "Feature", "properties": {}, "geometry": geometry})
    features = QgsJsonUtils.stringToFeatureList(feature, QgsFields())
    return features[0].geometry() if features else QgsGeometry()
