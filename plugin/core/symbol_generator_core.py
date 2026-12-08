"""
Standalone symbol generation core that can be used by forms, actions, and the main UI
"""

import os
from typing import Any, Dict, Optional, Tuple

from plugin.core import field_schema
from plugin.core.symbol_cache_manager import SymbolCacheManager
from plugin.utils import svg_utils
from plugin.utils.debug_logger import log_error, log_info, log_warning

# Module-level engine handle, normally None — the live Qt QJSEngine backend is built
# lazily via _get_qtjs(). It exists so tests can inject a fake engine by monkeypatching
# this name (e.g. monkeypatch.setattr("plugin.core.symbol_generator_core.qtjs", mock)).
qtjs = None


class SymbolGeneratorCore:
    """Core symbol generation functionality"""

    _instance = None
    _initialized = False

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        if not SymbolGeneratorCore._initialized:
            self.cache_manager = None
            self._qtjs = None  # Qt QJSEngine backend (lazy); None = not tried, False = failed
            self._initialize()
            SymbolGeneratorCore._initialized = True

    def _initialize(self):
        """Initialize the symbol generation system"""
        # Initialize cache first — it is independent of the JS engine, so symbol
        # caching/reads keep working even when symbol generation is unavailable.
        cache_dir = os.path.join(os.path.expanduser("~"), ".qgis_symbols")
        self.cache_manager = SymbolCacheManager(cache_dir=cache_dir)

        # Qt QJSEngine backend, built lazily via _get_qtjs().
        self._qtjs = None
        log_info("SymbolGeneratorCore initialized (Qt QJSEngine backend)")

    def generate_symbol(
        self, sidc: str, options: Dict[str, Any], style: Optional[Dict[str, Any]] = None
    ) -> Tuple[Optional[str], Optional[str]]:
        """
        Generate symbol and return (svg_path, svg_content)
        """
        engine = self.active_engine()
        if engine is None:
            log_error(f"Symbol generation unavailable — no JS engine. diagnostics={self.engine_diagnostics()}")
            return None, None

        # The engine name stays part of the cache key so existing qtjs-rendered cache
        # entries remain valid.
        # _svgver does the same for the post-processing in _render_svg: a cache hit
        # returns the stored file verbatim, so without it a normalization change
        # would keep serving symbols rendered by the previous pipeline.
        cache_options = options.copy()
        if style:
            cache_options["_style"] = style
        cache_options["_engine"] = engine
        cache_options["_svgver"] = svg_utils.NORMALIZATION_VERSION
        # And the milsymbol that drew it: a new release draws some symbols differently.
        cache_options["_milsymbol"] = getattr(self._get_qtjs(), "milsymbol_version", None)

        # Check cache first
        svg_path = self.cache_manager.get_symbol(sidc, cache_options)

        if svg_path:
            # Read content from cache
            try:
                with open(svg_path, encoding="utf-8") as f:
                    svg_content = f.read()
                return svg_path, svg_content
            except Exception as e:
                log_warning(f"Failed to read cached symbol: {e}")

        # Generate new symbol via the active backend
        try:
            generated = self._render_svg(engine, sidc, options, style)
            if not generated:
                log_error(f"Symbol generation returned no SVG (engine={engine})")
                return None, None

            # Store in cache
            svg_path = self.cache_manager.store_symbol(sidc, cache_options, generated)

            return svg_path, generated

        except Exception as e:
            log_error(f"Failed to generate symbol: {e}")
            return None, None

    def _render_svg(
        self, engine: str, sidc: str, options: Dict[str, Any], style: Optional[Dict[str, Any]]
    ) -> Optional[str]:
        """Render the SVG string for ``sidc`` using the Qt QJSEngine backend.

        The SVG is normalized before it is cached: milsymbol grows the canvas
        asymmetrically around the frame to fit text amplifiers, which makes
        QGIS draw the symbol off its own coordinates *and* shrink the frame.
        :func:`svg_utils.center_on_anchor` re-frames the canvas around the
        frame's anchor and stamps the size compensation
        (``canvas / amplifier-free canvas``) onto the root element, so both are
        fixed for every consumer — map renderer, form preview and KMZ export
        alike — and survive the cache.
        """
        if engine != "qtjs":
            return None
        qt = self._get_qtjs()
        if not qt:
            return None

        # ORBAT Mapper's custom standard identities (SIDC digit 7/8) are not
        # identities milsymbol knows — it would fall through to Unknown yellow.
        # Draw them as Friend with the recoloured palette, injected *under* the
        # caller's options so an explicit fillColor still wins.
        sidc, injected = field_schema.resolve_standard_identity(sidc)
        if injected:
            options = {**injected, **(options or {})}

        geometry = None
        if hasattr(qt, "generate_svg_geometry"):
            geometry = qt.generate_svg_geometry(sidc, options, style, field_schema.AMPLIFIER_OPTION_KEYS)
        if not geometry:
            # Older/injected engines only speak generate_svg — still usable,
            # just without amplifier compensation.
            return svg_utils.qt_paints(qt.generate_svg(sidc, options, style) or "") or None

        svg = svg_utils.qt_paints(geometry.get("svg") or "")
        if not svg:
            return None
        try:
            width = float(geometry.get("width") or 0)
            plain_width = float(geometry.get("plainWidth") or 0)
            anchor_x = float(geometry.get("anchorX") or 0)
            anchor_y = float(geometry.get("anchorY") or 0)
            plain_anchor_x = float(geometry.get("plainAnchorX") or 0)
        except (TypeError, ValueError):
            return svg

        # Both canvases are measured *after* centring, since that is the shape
        # QGIS actually scales: centring pads the short side to match the long.
        centred = 2 * max(anchor_x, width - anchor_x)
        plain_centred = 2 * max(plain_anchor_x, plain_width - plain_anchor_x)
        size_scale = (centred / plain_centred) if plain_centred > 0 else 1.0
        return svg_utils.center_on_anchor(svg, anchor_x, anchor_y, size_scale)

    def symbol_icon(self, sidc: str, options: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """milsymbol's own canvas for ``sidc``, not re-framed: the SVG, its size and its
        octagon anchor, as ORBAT Mapper's KMZ export draws its icons."""
        qt = self._get_qtjs()
        if not qt or not hasattr(qt, "generate_svg_geometry"):
            return None
        sidc, injected = field_schema.resolve_standard_identity(sidc)
        return qt.generate_svg_geometry(sidc, {**injected, **(options or {})}, None, ())

    def construct_sidc_from_attributes(self, attributes: Dict[str, Any]) -> str:
        """Construct SIDC from feature attributes"""
        # Extract values with defaults (tolerant of legacy Title Case keys)
        affiliation = field_schema.get_attr(attributes, "so_affiliation", "Friend")
        symbol_set = field_schema.get_attr(attributes, "so_symbol_set", "Land Unit")
        main_icon_code = field_schema.get_attr(attributes, "so_main_icon_code", "000000")
        modifier1_code = field_schema.get_attr(attributes, "so_modifier_1_code", "00")
        modifier2_code = field_schema.get_attr(attributes, "so_modifier_2_code", "00")
        status = field_schema.get_attr(attributes, "so_status", "Present")
        hq_type = field_schema.get_attr(attributes, "so_hq_type", "Not Applicable")
        echelon = field_schema.get_attr(attributes, "so_echelon", "Not Applicable")

        # Honor the version and context digits of an existing verbatim SIDC;
        # default to APP-6D version 3, reality context.
        existing = str(field_schema.get_attr(attributes, "sidc") or "").strip()
        if len(existing) >= 20 and existing[:20].isdigit():
            version = existing[0:2]
            context = existing[2:3]
        else:
            version = "30"
            context = "0"

        affiliation_code = context + field_schema.AFFILIATION_TO_CODE.get(affiliation, "03")[1]
        symbol_set_code = field_schema.SYMBOL_SET_TO_CODE.get(symbol_set, "10")
        status_code = field_schema.STATUS_TO_CODE.get(status, "0")
        hq_code = field_schema.HQ_TO_CODE.get(hq_type, "0")
        echelon_code = field_schema.ECHELON_TO_CODE.get(echelon, "00")

        # Construct SIDC
        sidc = f"{version}{affiliation_code}{symbol_set_code}{status_code}{hq_code}{echelon_code}{main_icon_code}{modifier1_code}{modifier2_code}"

        return sidc[:20]  # Ensure 20 characters

    def build_options_from_attributes(self, attributes: Dict[str, Any]) -> Dict[str, Any]:
        """Build symbol options from feature attributes"""
        options = {
            "size": field_schema.get_attr(attributes, "size", 20),  # Default to 20mm for maps
        }

        # Text amplifiers
        unique_designation = field_schema.get_attr(attributes, "uniqueDesignation") or field_schema.get_attr(
            attributes, "name"
        )
        if unique_designation:
            options["uniqueDesignation"] = unique_designation
        additional_information = field_schema.get_attr(attributes, "additionalInformation")
        if additional_information:
            options["additionalInformation"] = additional_information
        staff_comments = field_schema.get_attr(attributes, "staffComments")
        if staff_comments:
            options["staffComments"] = staff_comments
        higher_formation = field_schema.get_attr(attributes, "higherFormation")
        if higher_formation:
            options["higherFormation"] = higher_formation
        special_headquarters = field_schema.get_attr(attributes, "specialHeadquarters")
        if special_headquarters:
            options["specialHeadquarters"] = special_headquarters

        # Optional fields
        altitude_depth = field_schema.get_attr(attributes, "altitudeDepth")
        if altitude_depth:
            options["altitudeDepth"] = altitude_depth
        combat_effectiveness = field_schema.get_attr(attributes, "combatEffectiveness")
        if combat_effectiveness:
            options["combatEffectiveness"] = combat_effectiveness
        direction = field_schema.get_attr(attributes, "direction")
        if direction:
            try:
                options["direction"] = float(direction)
            except Exception:
                pass
        speed = field_schema.get_attr(attributes, "speed")
        if speed:
            options["speed"] = speed
        platform_type = field_schema.get_attr(attributes, "platformType")
        if platform_type:
            options["platformType"] = platform_type
        type_value = field_schema.get_attr(attributes, "type")
        if type_value:
            options["type"] = type_value
        quantity = field_schema.get_attr(attributes, "quantity")
        if quantity:
            try:
                qty = int(quantity)
                if qty > 1:
                    options["quantity"] = str(qty)
            except Exception:
                pass

        # Reinforced/Reduced
        reinforced = field_schema.get_attr(attributes, "reinforcedReduced", "Not Applicable")
        if reinforced and reinforced != "Not Applicable":
            options["reinforcedReduced"] = reinforced

        # Echelon
        echelon = field_schema.get_attr(attributes, "so_echelon", "Not Applicable")
        if echelon != "Not Applicable":
            options["echelon"] = echelon

        # Color mode
        color_mode = field_schema.get_attr(attributes, "colorMode", "Light")
        if color_mode != "No Fill":
            options["fill"] = True
            # Set the actual colorMode property for milsymbol
            # This controls the color scheme (Light/Medium/Dark)
            if color_mode in ["Light", "Medium", "Dark"]:
                options["colorMode"] = color_mode
            # Keep fillOpacity at default (1.0) for full color intensity
            # fillOpacity controls transparency, not color darkness
        else:
            options["fill"] = False

        # Fill color override
        fill_color = field_schema.get_attr(attributes, "fillColor")
        if fill_color:
            options["fillColor"] = fill_color

        # Optional settings - outline and info colors
        outline_color = field_schema.get_attr(attributes, "outlineColor")
        if outline_color:
            options["outlineColor"] = outline_color
        outline_width = field_schema.get_attr(attributes, "outlineWidth")
        if outline_width is not None:
            # Coerce before comparing: a string "2.5" (what an import path that
            # skips the provider sanitizer yields) used to raise TypeError here
            # and abort the whole option build, losing every option.
            try:
                width_value = float(outline_width)
            except (TypeError, ValueError):
                width_value = 0.0
            if width_value > 0:
                options["outlineWidth"] = width_value
        info_background = field_schema.get_attr(attributes, "infoBackground")
        if info_background:
            options["infoBackground"] = info_background
        info_color = field_schema.get_attr(attributes, "infoColor")
        if info_color:
            options["infoColor"] = info_color

        # Remaining milsymbol amplifier fields that map 1:1 by canonical name
        for name in field_schema.MILSYMBOL_OPTION_FIELDS:
            if name in options:
                continue
            value = field_schema.get_attr(attributes, name)
            if value:
                options[name] = value

        return options

    def get_symbol_set_data(self, symbol_set_code: str):
        """Full ``ms2525e[symbol_set_code]`` record (for the search widget), or None."""
        qt = self._get_qtjs()
        return qt.get_symbol_set_data(symbol_set_code) if qt else None

    def convert_letter_sidc(self, letter_sidc: str) -> Optional[Dict[str, Any]]:
        """Legacy letter SIDC -> 20-digit code via convert-symbology, or None.

        Result: ``{"sidc", "success", "match": "exact"|"partial"|"closest"|"failed"}``.
        """
        qt = self._get_qtjs()
        if qt is None or not getattr(qt, "convert_symbology_loaded", False):
            return None
        return qt.convert_letter_sidc(letter_sidc)

    def convert_number_sidc(self, number_sidc: str) -> Optional[Dict[str, Any]]:
        """20-digit SIDC -> legacy letter code (not always possible; check match)."""
        qt = self._get_qtjs()
        if qt is None or not getattr(qt, "convert_symbology_loaded", False):
            return None
        return qt.convert_number_sidc(number_sidc)

    def js_engine(self):
        """The Qt QJSEngine backend itself, for the bundles other than milsymbol (the
        control-measures renderer), or None when it cannot run."""
        qt = self._get_qtjs()
        return qt if qt is not None and qt.available else None

    # ---- Qt QJSEngine backend ---------------------------------------------------
    def _get_qtjs(self):
        """Lazily construct the Qt QJSEngine backend; return it, or None if unavailable.

        The module-level ``qtjs`` override (used by tests) takes precedence when set.
        """
        if qtjs is not None:
            return qtjs
        if self._qtjs is None:
            try:
                from plugin.core.qjs_engine import QtJsEngine

                self._qtjs = QtJsEngine()
            except Exception as exc:
                log_error(f"Failed to construct QtJsEngine: {exc}")
                self._qtjs = False
        return self._qtjs or None

    def _qtjs_available(self) -> bool:
        qt = self._get_qtjs()
        return bool(qt and qt.available)

    def active_engine(self) -> Optional[str]:
        """Return ``'qtjs'`` when the Qt QJSEngine backend is usable, else ``None``.

        The engine is not constructed unless actually needed.
        """
        if self._qtjs_available():
            return "qtjs"
        self._notify_engine_unavailable()
        return None

    def _notify_engine_unavailable(self) -> None:
        """Log (and once, surface) that the Qt QJSEngine backend is unavailable."""
        qt = self._get_qtjs()
        error = qt.error if qt else "QtJsEngine could not be constructed"
        log_warning(f"Qt QJSEngine backend unavailable: {error}")

    def engine_diagnostics(self) -> Dict[str, Any]:
        """Engine status, for logging and diagnostics."""
        qt = self._get_qtjs()
        return {
            "active": "qtjs" if self._qtjs_available() else None,
            "qtjs": qt.diagnostics() if qt else {"available": False, "error": "not constructed"},
        }


# Singleton instance
_symbol_generator_core = None


def get_symbol_generator_core() -> SymbolGeneratorCore:
    """Get the singleton symbol generator core instance"""
    global _symbol_generator_core
    if _symbol_generator_core is None:
        _symbol_generator_core = SymbolGeneratorCore()
    return _symbol_generator_core
