"""
Settings management for spatial-orbatter plugin
"""

from typing import Any, Optional

from qgis.core import QgsSettings


class SpatialOrbatterSettings:
    """Manage plugin settings"""

    SETTINGS_PREFIX = "spatial_orbatter/"

    # Setting keys
    # Remote-control API (plugin/remote). The token is generated on first start.
    REMOTE_CONTROL_ENABLED = "remote_control_enabled"
    REMOTE_CONTROL_PORT = "remote_control_port"
    # ORBAT Mapper's map display settings (mapSettingsStore, the measurements and
    # reference grid stores), kept for this user as the web app keeps them in the browser.
    SHOW_POINTER_LOCATION = "show_pointer_location"
    SHOW_FEATURE_TOOLTIP = "show_feature_tooltip"
    FEATURE_TOOLTIP_LANGUAGE = "feature_tooltip_language"
    POINT_SYMBOL_SIZE_UNIT = "point_symbol_size_unit"
    MAP_SIZE_UNITS_BY_ECHELON = "map_size_units_by_echelon"
    MAP_ECHELON_SIZE_RATIOS = "map_echelon_size_ratios"
    SHORT_NAME_MAX_LENGTH = "short_name_max_length"
    SHORT_NAME_UPPERCASE = "short_name_uppercase"
    SHORT_NAME_ALLOW_WHITESPACE = "short_name_allow_whitespace"
    SHORT_NAME_FORCE_LENGTH = "short_name_force_length"
    SHOW_DAY_NIGHT_TERMINATOR = "show_day_night_terminator"
    MAP_ICON_SIZE = "map_icon_size"
    MAP_CUSTOM_ICON_SCALE = "map_custom_icon_scale"
    MAP_UNIT_LABEL_BELOW = "map_unit_label_below"
    MAP_LABEL_SIZE = "map_label_size"
    MAP_WRAP_UNIT_LABELS = "map_wrap_unit_labels"
    MAP_WRAP_LABEL_WIDTH = "map_wrap_label_width"
    ORBAT_ICON_SIZE = "orbat_icon_size"
    ORBAT_SHORT_NAME = "orbat_short_name"
    SIMPLE_STATUS_MODIFIER = "simple_status_modifier"
    # timeFormatStore: {"timeFormat", "locale", "dateStyle", "timeStyle"} as JSON.
    SCENARIO_TIME_FORMAT = "scenario_time_format"
    TRACK_TIME_FORMAT = "track_time_format"
    COORDINATE_FORMAT = "coordinate_format"  # "DecimalDegrees" | "DegreeMinuteSeconds" | "MGRS"
    MEASUREMENT_UNIT = "measurement_unit"  # "metric" | "imperial" | "nautical"
    MEASURE_SHOW_CIRCLE = "measure_show_circle"
    MEASURE_GEODESIC = "measure_geodesic"
    GRID_MODE = "reference_grid_mode"  # "mgrs" | "latlong"
    GRID_MGRS_INTERVAL = "reference_grid_mgrs_interval"
    GRID_LATLONG_INTERVAL = "reference_grid_latlong_interval"
    GRID_COLOR = "reference_grid_color"
    GRID_OPACITY = "reference_grid_opacity"
    GRID_STROKE_WIDTH = "reference_grid_stroke_width"
    REMOTE_CONTROL_AUTH = "remote_control_token"  # the settings key the API token is kept under

    # Default values
    DEFAULTS = {
        REMOTE_CONTROL_ENABLED: False,
        REMOTE_CONTROL_PORT: 8765,
        REMOTE_CONTROL_AUTH: "",
        SHOW_POINTER_LOCATION: True,
        SHOW_FEATURE_TOOLTIP: True,
        FEATURE_TOOLTIP_LANGUAGE: "",
        POINT_SYMBOL_SIZE_UNIT: "pixels",
        MAP_SIZE_UNITS_BY_ECHELON: False,
        # JSON: only the rows a user changed, echelon code -> ratio of the map symbol size.
        MAP_ECHELON_SIZE_RATIOS: "{}",
        SHORT_NAME_MAX_LENGTH: 8,
        SHORT_NAME_UPPERCASE: True,
        SHORT_NAME_ALLOW_WHITESPACE: True,
        SHORT_NAME_FORCE_LENGTH: False,
        SHOW_DAY_NIGHT_TERMINATOR: False,
        MAP_ICON_SIZE: 25,
        MAP_CUSTOM_ICON_SCALE: 1.7,
        MAP_UNIT_LABEL_BELOW: False,
        MAP_LABEL_SIZE: 12,
        MAP_WRAP_UNIT_LABELS: False,
        MAP_WRAP_LABEL_WIDTH: 15,
        ORBAT_ICON_SIZE: 20,
        ORBAT_SHORT_NAME: False,
        SIMPLE_STATUS_MODIFIER: False,
        SCENARIO_TIME_FORMAT: '{"timeFormat": "local", "locale": "", "dateStyle": "medium", "timeStyle": "short"}',
        TRACK_TIME_FORMAT: '{"timeFormat": "local", "locale": "", "dateStyle": "short", "timeStyle": "short"}',
        COORDINATE_FORMAT: "DecimalDegrees",
        MEASUREMENT_UNIT: "metric",
        MEASURE_SHOW_CIRCLE: True,
        MEASURE_GEODESIC: True,
        GRID_MODE: "mgrs",
        GRID_MGRS_INTERVAL: 1000,
        GRID_LATLONG_INTERVAL: 0.01,
        GRID_COLOR: "#658cbb",
        GRID_OPACITY: 0.52,
        GRID_STROKE_WIDTH: 1.0,
    }

    @classmethod
    def get_setting(cls, key: str, default: Optional[Any] = None) -> Any:
        """
        Get a setting value

        Args:
            key: Setting key (without prefix)
            default: Default value if not found

        Returns:
            Setting value or default
        """
        settings = QgsSettings()
        full_key = cls.SETTINGS_PREFIX + key

        # Use provided default or look up in DEFAULTS
        if default is None and key in cls.DEFAULTS:
            default = cls.DEFAULTS[key]

        # Determine type from default value
        if isinstance(default, bool):
            return settings.value(full_key, default, type=bool)
        if isinstance(default, int):
            return settings.value(full_key, default, type=int)
        if isinstance(default, float):
            return settings.value(full_key, default, type=float)
        return settings.value(full_key, default, type=str)

    @classmethod
    def set_setting(cls, key: str, value: Any) -> None:
        """
        Set a setting value

        Args:
            key: Setting key (without prefix)
            value: Value to set
        """
        settings = QgsSettings()
        full_key = cls.SETTINGS_PREFIX + key
        settings.setValue(full_key, value)

    # -- map visualisation --------------------------------------------------

    @classmethod
    def export_settings(cls) -> dict:
        """
        Export all settings as a dictionary

        Returns:
            Dictionary of all settings
        """
        result = {}
        for key in cls.DEFAULTS.keys():
            result[key] = cls.get_setting(key)
        return result
