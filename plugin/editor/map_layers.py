"""The open scenario on the QGIS map: memory layers drawn from the store at the current time.

The layers are views. They are rebuilt from the store whenever the scenario, the clock or
the selection changes and are never edited directly, so nothing in them needs saving: the
scenario itself is what gets saved.
"""

from __future__ import annotations

import contextlib
import json
import math
import time
from typing import TYPE_CHECKING

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsFeature,
    QgsFeatureRequest,
    QgsField,
    QgsFields,
    QgsGeometry,
    QgsJsonUtils,
    QgsLayerTreeGroup,
    QgsLayerTreeLayer,
    QgsMarkerSymbol,
    QgsPalLayerSettings,
    QgsPointXY,
    QgsProject,
    QgsProperty,
    QgsRectangle,
    QgsSingleSymbolRenderer,
    QgsSvgMarkerSymbolLayer,
    QgsTextFormat,
    QgsUnitTypes,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)
from qgis.gui import QgsRubberBand
from qgis.PyQt.QtCore import QObject, QPointF, Qt, QTimer, QVariant
from qgis.PyQt.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap
from qgis.PyQt.QtWidgets import QWidget

from plugin.core.settings import SpatialOrbatterSettings as Settings
from plugin.editor import (
    basemap,
    control_measure_layers,
    control_measure_library,
    feature_editing,
    feature_layers,
    reference_layers,
    ring_layers,
    symbols,
    track_layers,
)
from plugin.editor.font_lock import covered_top
from plugin.editor.unit_sprites import OFF_CANVAS_PX, UnitSpriteLayer, UnitSprites
from plugin.scenario import control_measures
from plugin.utils.debug_logger import log_warning
from plugin.utils.fields import make_field
from plugin.utils.geojson import geometry_from_geojson

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession

#: Custom property that marks the layers this module owns.
LAYER_ROLE = "spatial_orbatter/scenario_layer"
#: Custom property naming the base map a layer draws (basemap.BASE_MAPS).
BASE_MAP_ROLE = "spatial_orbatter/base_map"
#: How far from a waypoint's centre a click still hits it: the 10 px dot, its 3 px ring and
#: a little more for the hand. Via points are 8 px across.
WAYPOINT_REACH_PX = 9
VIA_REACH_PX = 7
#: maplibreUnitHistory's HANDLE_HIT_TOLERANCE_PX, how near a leg's midpoint handle a press
#: grabs it; and how near the leg itself, drawn 2 px wide.
MIDPOINT_REACH_PX = 12
LEG_REACH_PX = 4
#: maplibreSnapping's DEFAULT_SNAP_TOLERANCE_PX: how near a vertex or edge snaps.
SNAP_REACH_PX = 12
#: The midpoint handles, muted as hints: white and slate at half opacity, 8 px across.
MIDPOINT_STYLE = ("#80ffffff", "#80475569", 8)
#: The arcs' opacity while the track is edited.
EDIT_ARC_OPACITY = 0.4
#: MlMapLogic's MOUSE_HIT_TOLERANCE_PX: how far from a feature a click still picks it.
FEATURE_REACH_PX = 20
#: How far past that to look for features, for the half of a large marker.
FEATURE_SEARCH_PX = 20
#: The web app's edit handles: fill, stroke and diameter in pixels.
HANDLE_STYLES = {"vertex": ("#facc15", "#111827", 12), "midpoint": ("#60a5fa", "#1e3a8a", 8)}
#: renderDragPreview's blue.
EDIT_PREVIEW = "#2563eb"


def _handle_band(canvas, fill: str, stroke: str, size: int) -> QgsRubberBand:
    band = QgsRubberBand(canvas, Qgis.GeometryType.Point)
    band.setIcon(QgsRubberBand.ICON_CIRCLE)
    band.setIconSize(size)
    band.setFillColor(QColor(fill))
    band.setStrokeColor(QColor(stroke))
    band.setWidth(2)
    return band


def _preview_band(canvas, kind) -> QgsRubberBand:
    """A dragged shape in the web app's preview: blue lines, points as blue dots."""
    band = QgsRubberBand(canvas, kind)
    band.setWidth(2)
    if kind == Qgis.GeometryType.Point:
        band.setIcon(QgsRubberBand.ICON_CIRCLE)
        band.setIconSize(10)
        band.setFillColor(QColor(EDIT_PREVIEW))
        band.setStrokeColor(QColor("#ffffff"))
    else:
        band.setStrokeColor(QColor(EDIT_PREVIEW))
    return band


WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")
#: MapLibre's zoom 0: the equator's metres per pixel with 512 px tiles.
ZOOM0_METRES_PER_PIXEL = 40075016.686 / 512
#: MlMapLogic's fitBounds of the scenario's bounding box on opening: its padding and the
#: closest zoom it goes to.
FIT_PADDING_PX = 20
FIT_MAX_ZOOM = 16


def screen_offset(canvas, lat: float, pixels: float = 24) -> tuple[float, float]:
    """``pixels`` right and down on the map, in degrees at latitude ``lat``: how far ORBAT
    Mapper moves a duplicated feature."""
    step = canvas.mapUnitsPerPixel() * pixels
    if canvas.mapSettings().destinationCrs().authid() == "EPSG:3857":
        return math.degrees(step / 6378137), -math.degrees(step * math.cos(math.radians(lat)) / 6378137)
    return step, -step


def _unfilled(fill: str) -> bool:
    """Whether a feature layer's "r,g,b,a" fill is fully transparent."""
    return float(str(fill).split(",")[-1]) <= 0


def map_zoom(canvas) -> float:
    """The map's zoom level as ORBAT Mapper counts it, MapLibre's. Taken from the size of
    a pixel rather than the scale, which QGIS may measure on the ellipsoid."""
    metres = canvas.mapUnitsPerPixel()
    if canvas.mapSettings().destinationCrs().authid() != "EPSG:3857" or metres <= 0:
        metres = canvas.scale() * 0.0254 / 96
    return math.log2(ZOOM0_METRES_PER_PIXEL / metres) if metres > 0 else 0.0


def constrained_view(view, zoom, min_zoom=None, max_zoom=None, bounds=None) -> tuple:
    """MapLibre's view constraints on a view ``(xmin, ymin, xmax, ymax)`` seen at ``zoom``:
    the zoom brought into ``[min_zoom, max_zoom]``, then, as setMaxBounds does, the view
    zoomed in until it fits inside ``bounds`` and moved into them."""
    xmin, ymin, xmax, ymax = view
    factor = 1.0
    if max_zoom is not None and zoom > max_zoom:
        factor = 2 ** (zoom - max_zoom)
    elif min_zoom is not None and zoom < min_zoom:
        factor = 2 ** (zoom - min_zoom)
    width, height = (xmax - xmin) * factor, (ymax - ymin) * factor
    x, y = (xmin + xmax) / 2, (ymin + ymax) / 2
    if bounds is not None:
        west, south, east, north = bounds
        shrink = max(width / (east - west), height / (north - south), 1.0)
        width, height = width / shrink, height / shrink
        x = min(max(x, west + width / 2), east - width / 2)
        y = min(max(y, south + height / 2), north - height / 2)
    return (x - width / 2, y - height / 2, x + width / 2, y + height / 2)


def _index_in(group: QgsLayerTreeGroup, layer: QgsVectorLayer | None) -> int:
    """Where ``layer`` is among the group's children, the end when it is not there."""
    for index, child in enumerate(group.children()):
        if layer is not None and isinstance(child, QgsLayerTreeLayer) and child.layerId() == layer.id():
            return index
    return len(group.children())


def _bounds(rect: QgsRectangle) -> tuple:
    return (rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum())


def _unit_fields() -> QgsFields:
    fields = QgsFields()
    for name, kind in (
        ("id", QVariant.String),
        ("name", QVariant.String),
        ("sidc", QVariant.String),
        ("symbol", QVariant.String),
        ("size", QVariant.Double),
        ("rotation", QVariant.Double),
        ("zorder", QVariant.Int),
        ("label", QVariant.String),
        ("label_dy", QVariant.Double),
        ("obstacle", QVariant.Double),
    ):
        fields.append(make_field(name, kind))
    return fields


def _unit_renderer() -> QgsSingleSymbolRenderer:
    marker = QgsSvgMarkerSymbolLayer("")
    marker.setSizeUnit(QgsUnitTypes.RenderPixels)
    marker.setDataDefinedProperty(QgsSvgMarkerSymbolLayer.PropertyName, QgsProperty.fromField("symbol"))
    marker.setDataDefinedProperty(QgsSvgMarkerSymbolLayer.PropertySize, QgsProperty.fromField("size"))
    marker.setDataDefinedProperty(QgsSvgMarkerSymbolLayer.PropertyAngle, QgsProperty.fromField("rotation"))
    symbol = QgsMarkerSymbol()
    symbol.changeSymbolLayer(0, marker)
    if hasattr(symbol, "setExtentBuffer"):
        # QGIS fetches only the features inside the view, so a symbol whose point is just
        # off the edge would not be drawn at all, where the sprites of a moving clock draw
        # the part of it that shows. From QGIS 3.40 a symbol can say how far it reaches.
        symbol.setExtentBuffer(OFF_CANVAS_PX)
        symbol.setExtentBufferSizeUnit(Qgis.RenderUnit.Pixels)
    renderer = QgsSingleSymbolRenderer(symbol)
    # Where symbols overlap, the one further down the screen is on top, as MapLibre
    # stacks ORBAT Mapper's unit icons (symbol-z-order "auto" with overlap allowed), and
    # units at one place in their own order. The sprites of a moving clock stack the same
    # way (unit_sprites), or the pile would reshuffle at every play and pause; without
    # any order QGIS draws features that tie in whatever order its sort leaves them.
    renderer.setOrderBy(
        QgsFeatureRequest.OrderBy(
            [QgsFeatureRequest.OrderByClause("y($geometry)", False), QgsFeatureRequest.OrderByClause("zorder", True)]
        )
    )
    renderer.setOrderByEnabled(True)
    return renderer


def _unit_labeling(draw: bool = True) -> QgsVectorLayerSimpleLabeling:
    """The unit labels below the icons, when the display settings put them there, as the
    web map's unit layer draws them: Noto Sans Italic in the settings' size, near-black on
    a white halo, each label's top clear of its symbol's frame (``label_dy``), dropped
    where they would collide. Labelled or not, the symbols keep basemap names away, as in
    ORBAT Mapper where the units draw above the map's labels; without ``draw`` that is
    all they do."""
    labels = QgsPalLayerSettings()
    labels.fieldName = "label"
    labels.drawLabels = draw and bool(Settings.get_setting(Settings.MAP_UNIT_LABEL_BELOW))
    labels.placement = Qgis.LabelPlacement.OverPoint
    labels.quadOffset = Qgis.LabelQuadrantPosition.Below
    labels.offsetUnits = Qgis.RenderUnit.Pixels
    labels.dataDefinedProperties().setProperty(
        QgsPalLayerSettings.Property.OffsetXY, QgsProperty.fromExpression("concat('0,', \"label_dy\")")
    )
    labels.multilineAlign = Qgis.LabelMultiLineAlignment.Center
    text = QgsTextFormat()
    text.setFont(symbols.label_font())
    text.setSize(symbols.map_label_size())
    text.setSizeUnit(Qgis.RenderUnit.Pixels)
    text.setColor(QColor("#111827"))
    halo = text.buffer()
    halo.setEnabled(True)
    halo.setSize(1.75)
    halo.setSizeUnit(Qgis.RenderUnit.Pixels)
    halo.setColor(QColor("white"))
    halo.setOpacity(0.9)
    text.setBuffer(halo)
    labels.setFormat(text)
    obstacle = labels.obstacleSettings()
    obstacle.setIsObstacle(True)
    obstacle.setFactor(UNIT_OBSTACLE_FACTOR)
    labels.setObstacleSettings(obstacle)
    labels.dataDefinedProperties().setProperty(
        QgsPalLayerSettings.Property.ObstacleFactor, QgsProperty.fromField("obstacle")
    )
    return QgsVectorLayerSimpleLabeling(labels)


#: Control measures are rendered ahead of the clock (_warm_control_measures) after this
#: long without a change, in slices this long with this pause between them.
WARM_IDLE_MS = 400
WARM_SLICE_S = 0.004
WARM_PAUSE_MS = 30

#: Units within this many pixels of one another are a stack, labelled once.
STACK_REACH_PX = 10
#: While the clock moves, the labels of stacked units are thinned out this often (seconds).
STACK_LABELS_S = 0.3
#: How firmly a unit's symbol keeps labels away (QGIS's 0 to 2 scale), the covered units
#: of a stack not at all. The data-defined value runs 0 to 10: QGIS divides it by 5.
UNIT_OBSTACLE_FACTOR = 2.0
OBSTACLE_FIELD_SCALE = 5

#: The map scale of web-map zoom 15, where ORBAT Mapper's zoom to a unit or a place lands.
ZOOM_15_SCALE = 18056
#: geoStore's UNIT_PAN_ONLY_ZOOM: from this zoom on, zooming to a unit only centres it.
UNIT_PAN_ONLY_ZOOM = 10
#: scenarioEvents.ts: how close the map goes to an event's units and items, and the room
#: it leaves around them.
EVENT_LOCATION_MAX_ZOOM = 15
EVENT_LOCATION_PADDING_PX = 50
#: How long a changed layer waits before it asks the map to redraw. A redraw relabels the
#: whole map in QGIS's render threads, and sizing a vector-tile base map's place names
#: there holds Qt's font lock for up to 200 ms, which the panels' own text layout then
#: waits on. The panels showing the change lay out and paint inside this wait; the redraw
#: itself takes far longer than the wait adds, and changes inside it share one redraw.
MAP_REDRAW_DELAY_MS = 25
#: How long a changed layer waits for the redraw in flight before it interrupts it after
#: all. A layer that asks while the map is drawing makes QGIS abandon that redraw and
#: start again, and with a vector-tile base map QGIS 4.2 never frees what an abandoned
#: redraw held: 2 to 4 MB each, 1.4 GB after a few hundred quick edits, where redraws left
#: to finish lose nothing. Waiting also shows whole frames at the map's own rate under a
#: run of changes, instead of none until the changes stop.
MAP_REDRAW_PATIENCE_S = 3.0
#: Opening a scenario holds the canvas still and redraws once at the end.
FREEZE_ON_OPEN = True


def _scale_at_zoom(zoom: float) -> float:
    """The map scale of a web-map zoom level."""
    return ZOOM_15_SCALE * 2 ** (15 - zoom)


def _without_flag(flags, flag):
    """``flags`` with ``flag`` cleared. PyQt 6 has the flags as one enum and inverts them;
    PyQt 5's are a QFlags, whose members do not invert, so there it goes by numbers."""
    try:
        return flags & ~flag
    except TypeError:
        return type(flags)(int(flags) & ~int(getattr(flag, "value", flag)))


def _with_flag(flags, flag):
    """``flags`` with ``flag`` set, by numbers where the binding's flags do not combine."""
    try:
        return flags | flag
    except TypeError:
        return type(flags)(int(flags) | int(getattr(flag, "value", flag)))


class ScenarioMapLayers(QObject):
    def __init__(self, session: ScenarioSession, iface, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self.iface = iface
        self.units_layer: QgsVectorLayer | None = None
        # Where each drawn unit is now: (lon, lat, symbol size) and its feature id, for hit
        # tests and drag previews.
        self.unit_positions: dict[str, tuple[float, float, float]] = {}
        self.unit_feature_ids: dict[str, int] = {}
        # The scenario's drawn features, one layer per geometry kind (feature_layers.KINDS).
        self.feature_layers: dict[str, QgsVectorLayer] = {}
        self._feature_signature = ""
        # The selected units' tracks, just below the units (track_layers.KINDS).
        self.track_layers: dict[str, QgsVectorLayer] = {}
        self._track_signature = ""
        # The drawn waypoints and via points, for hit tests (track_layers.waypoints and
        # track_layers.via_points).
        self.waypoints: list[tuple] = []
        self.via_points: list[tuple] = []
        # ORBAT Mapper's "Edit track": waypoints and via points can be dragged. For the
        # session only, as there.
        self.edit_track = False
        # The draw toolbar's Edit and Translate: the picked features' handles, or the
        # features themselves, can be dragged. For the session only, as there.
        self.edit_features = False
        self.translate_features = False
        self._handles: list[dict] = []
        canvas = iface.mapCanvas()
        self._handle_bands = {kind: _handle_band(canvas, *style) for kind, style in HANDLE_STYLES.items()}
        self._edit_preview = {
            kind: _preview_band(canvas, kind) for kind in (Qgis.GeometryType.Line, Qgis.GeometryType.Point)
        }
        # "Edit track"'s straight legs (track_layers.legs) over the dimmed arcs, with a
        # handle halfway along each segment: their points on the canvas, for hit tests.
        self.legs: list[dict] = []
        self._leg_points: list[list[QgsPointXY]] = []
        self._midpoints: list[tuple] = []
        self._leg_band = QgsRubberBand(canvas, Qgis.GeometryType.Line)
        self._leg_band.setStrokeColor(track_layers.TRACK_COLOR)
        self._leg_band.setWidth(2)
        self._midpoint_band = _handle_band(canvas, *MIDPOINT_STYLE)
        self._midpoint_band.setWidth(1)
        # The control measures over the features (control_measure_layers.KINDS), each one's
        # rendered parts by id for picking, and the dashed box around the picked ones.
        self.control_measure_layers: dict[str, QgsVectorLayer] = {}
        self._control_measure_signature = ""
        self.control_measure_parts: dict[str, list[dict]] = {}
        self._control_measure_band = QgsRubberBand(canvas, Qgis.GeometryType.Polygon)
        self._control_measure_band.setFillColor(QColor(0, 0, 0, 0))
        self._control_measure_band.setStrokeColor(QColor(control_measure_layers.HIGHLIGHT_COLOR))
        self._control_measure_band.setWidth(round(control_measure_layers.HIGHLIGHT_WIDTH))
        self._control_measure_band.setLineStyle(Qt.PenStyle.DashLine)
        # A control measure being drawn: its render in the draft layers over the others,
        # the dashed guide through its clicks, and its clicked points while they make no
        # measure yet (tactical-draw's outline preview: white dots, black rims).
        self.control_measure_draft_layers: dict[str, QgsVectorLayer] = {}
        # A control measure whose shape is being edited is drawn from the edit, not the
        # store, with its handles and box over it.
        self.editing_control_measure_id = ""
        self._edit_outline = QgsRubberBand(canvas, Qgis.GeometryType.Line)
        self._edit_outline.setStrokeColor(QColor(control_measure_layers.BOX_OUTLINE_COLOR))
        self._edit_outline.setWidth(1)
        self._edit_handles: dict[str, QgsRubberBand] = {}
        for kind, (radius, fill, stroke, width) in control_measure_layers.EDIT_HANDLE_STYLES.items():
            band = QgsRubberBand(canvas, Qgis.GeometryType.Point)
            band.setIcon(QgsRubberBand.ICON_CIRCLE)
            band.setIconSize(round(radius * 2 + width))
            band.setFillColor(QColor(fill))
            band.setStrokeColor(QColor(stroke))
            band.setWidth(round(width))
            self._edit_handles[kind] = band
        self._draft_guide = QgsRubberBand(canvas, Qgis.GeometryType.Line)
        self._draft_guide.setStrokeColor(QColor(control_measure_layers.GUIDE_COLOR))
        self._draft_guide.setWidth(1)
        self._draft_guide.setLineStyle(Qt.PenStyle.DashLine)
        self._draft_vertices = QgsRubberBand(canvas, Qgis.GeometryType.Point)
        self._draft_vertices.setIcon(QgsRubberBand.ICON_CIRCLE)
        self._draft_vertices.setIconSize(10)
        self._draft_vertices.setFillColor(QColor("white"))
        self._draft_vertices.setStrokeColor(QColor("black"))
        self._draft_vertices.setWidth(1)
        # The units' range rings, below the tracks.
        self.ring_layer: QgsVectorLayer | None = None
        self._ring_signature = ""
        # The scenario's map (reference) layers under its features, by QGIS layer id.
        self.reference_layer_ids: list[str] = []
        self._reference_signature = ""
        self.clock = _MapClock(iface.mapCanvas(), iface.messageBar())
        # After the bar has laid itself out for the message that came or went.
        self._place_clock = lambda *_args: QTimer.singleShot(0, self.clock.place)
        iface.messageBar().widgetAdded.connect(self._place_clock)
        iface.messageBar().widgetRemoved.connect(self._place_clock)
        # The units while the clock moves (see unit_sprites); the layer stands empty then.
        self.sprites = UnitSpriteLayer(iface.mapCanvas(), z_value=1, message_bar=iface.messageBar())
        self._sprites_stale = False
        # The Units layer draws nothing while the clock moves (_on_time_animation).
        self._units_hidden = False
        # What the sprites were last drawn for, apart from where the units are: while it
        # holds, a move of the clock changes only the units the move changed.
        self._sprites_for: tuple | None = None
        # Per unit, what of its look the clock can change (the SIDC, the reinforced mark
        # and the turn of its timed state) as the sprites last drew it (_move_units).
        self._sprites_drawn_as: dict[str, tuple] = {}
        # When the labels under stacked units were last thinned out while the clock moved.
        self._stacks_at = 0.0
        # The store and its count of layer projections when the features and control
        # measures were last drawn for a move of the clock.
        self._layers_drawn_for: tuple | None = None
        # The selected units in their selected look, over the Units layer while the clock
        # rests. The layer draws every unit unselected, so picking a unit redraws no
        # layer (and relabels no map); a dragged unit moves as one of these too.
        self.selection_sprites = UnitSprites(iface.mapCanvas(), base_z=2)
        # The canvas's own preview-render setting, put back when the layers go.
        self._previews_were_on: bool | None = None
        self._profile_was_on: bool | None = None
        # Units a drag moved or turned: sprites too until the map shows the layer again.
        self._carried: set[str] = set()
        # Each unit's look by (id, selected, SIDC, reinforced status), and what it is good
        # for (drawn_units).
        self._unit_looks: dict = {}
        self._unit_looks_epoch: tuple = ()
        # What the Units layer holds now (_unit_rows), so a change that moves and restyles
        # no unit leaves the layer alone.
        self._units_drawn: list[tuple] | None = None
        # Layers waiting to ask for a redraw (MAP_REDRAW_DELAY_MS), by layer id.
        self._repaints: dict[str, QgsVectorLayer] = {}
        # The control measures still to render ahead of the clock: what they are for and
        # an iterator over them (_warm_control_measures).
        self._warming: tuple | None = None
        self._warm_timer = QTimer(self)
        self._warm_timer.setSingleShot(True)
        self._warm_timer.timeout.connect(self._warm_control_measures)
        #: How often each layer asked for a redraw, by name, for dev.profile: every one
        #: is a render of the whole map.
        self.repaints_asked: dict[str, int] = {}
        self._redraw_timer = QTimer(self)
        self._redraw_timer.setSingleShot(True)
        self._redraw_timer.setInterval(MAP_REDRAW_DELAY_MS)
        self._redraw_timer.timeout.connect(self._flush_repaints)
        # When the waiting layers began to wait for a redraw in flight (monotonic seconds).
        self._waiting_since: float | None = None
        # A refresh asked for while the canvas is still drawing waits for that frame, so
        # playback runs as fast as QGIS can render instead of restarting every frame.
        self._refresh_pending = False
        # The units to redraw then, or None for all of them.
        self._pending_units: set | None = None
        iface.mapCanvas().mapCanvasRefreshed.connect(self._flush_pending_refresh)
        # Units and features with a zoom limit show or hide as the map zooms.
        self._zoom_limited = False
        iface.mapCanvas().scaleChanged.connect(self._on_scale_changed)
        # The scenario's view constraints hold however the map is moved.
        self._constraining = False
        iface.mapCanvas().extentsChanged.connect(self._constrain_view)
        # The sprites hold map coordinates.
        iface.mapCanvas().destinationCrsChanged.connect(self.refresh_units)
        session.scenarioReplaced.connect(self._on_scenario_replaced)
        session.changed.connect(self._on_changed)
        session.timeChanged.connect(self._on_time)
        session.timeAnimationChanged.connect(self._on_time_animation)
        session.selectionChanged.connect(self._on_selection)
        session.waypointSelectionChanged.connect(self.refresh_tracks)
        session.scenarioEventVisited.connect(self.show_event_location)

    def _stop_preview_renders(self) -> None:
        """After every redraw QGIS renders the eight map extents around the view, to have
        them at hand for panning. An editor redraws on every change, so each change
        started eight more renders of the base map, labels and all, and cancelled the
        last change's: with a vector-tile base map QGIS 4.2 then kept about 4 MB more per
        change, 1.4 GB after 300, and its render threads held the font lock (see
        MAP_REDRAW_DELAY_MS) nine times as long. Off while a scenario is open; the
        canvas gets its own setting back when the layers go."""
        canvas = self.iface.mapCanvas()
        if self._previews_were_on is None:
            self._previews_were_on = canvas.previewJobsEnabled()
        canvas.setPreviewJobsEnabled(False)
        self._stop_render_profiling()

    def _stop_render_profiling(self) -> None:
        """QGIS's canvas records a profile of every redraw for its Debugging/Development
        panel, a row per layer, and QGIS 4.2 does not free the one it replaces: about
        5 kB a layer a redraw, in plain QGIS with no plugin loaded, which with this
        editor's fifteen layers and a redraw for every change is 90 kB an edit and half
        a megabyte a second in a soak run. Without the flag the same run stays level.
        Off while a scenario is open, so that panel shows no "rendering" rows then; the
        canvas gets the flag back when the layers go."""
        flag = getattr(getattr(Qgis, "MapSettingsFlag", None), "RecordProfile", None)
        if flag is None:
            return
        canvas = self.iface.mapCanvas()
        try:
            recording = canvas.mapSettings().testFlag(flag)
            if self._profile_was_on is None:
                self._profile_was_on = recording
            if recording:
                canvas.setMapSettingsFlags(_without_flag(canvas.mapSettings().flags(), flag))
        except (TypeError, ValueError, AttributeError):
            # Flags that will not be taken apart (an older binding): the profile stays
            # on, which costs memory but opens the scenario.
            self._profile_was_on = False

    def _repaint(self, layer: QgsVectorLayer) -> None:
        """Ask for ``layer`` to be redrawn, a moment from now (MAP_REDRAW_DELAY_MS)."""
        self._repaints[layer.id()] = layer
        self.repaints_asked[layer.name()] = self.repaints_asked.get(layer.name(), 0) + 1
        if not self._redraw_timer.isActive():
            self._redraw_timer.start()

    def _write(self, layer: QgsVectorLayer, features: list) -> None:
        """Replace ``layer``'s features and have it redrawn. An empty layer that stays
        empty is left alone: redrawing it would still relabel the map."""
        provider = layer.dataProvider()
        if not features and provider.featureCount() == 0:
            return
        provider.truncate()
        provider.addFeatures(features)
        layer.updateExtents()
        self._repaint(layer)

    def flush_repaints(self) -> None:
        """Ask for the waiting redraws now, for a caller that wants the map as it is."""
        self._redraw_timer.stop()
        self._flush_repaints(patient=False)

    def _flush_repaints(self, patient: bool = True) -> None:
        if patient and self._repaints and self.iface.mapCanvas().isDrawing():
            now = time.monotonic()
            if self._waiting_since is None:
                self._waiting_since = now
            if now - self._waiting_since < MAP_REDRAW_PATIENCE_S:
                # Look again shortly: the redraw in flight is left to finish.
                self._redraw_timer.start()
                return
        self._waiting_since = None
        if self._profile_was_on is not None:
            # Should anything have put the render profile back on, off again it goes
            # before this redraw adds to what QGIS does not free.
            self._stop_render_profiling()
        project = QgsProject.instance()
        waiting, self._repaints = self._repaints, {}
        for layer_id in waiting:
            layer = project.mapLayer(layer_id)
            if layer is not None:
                layer.triggerRepaint()

    def _on_changed(self, changes) -> None:
        # A step that touched only some units' own fields redraws only those.
        only_units = changes.units and not (
            changes.structure or changes.catalogs or changes.info or changes.time or changes.everything
        )
        self.refresh_units(set(changes.units) if only_units else None)
        self.refresh_features(force=changes.layers or changes.everything)
        self.refresh_control_measures()
        self.refresh_edit_handles()
        self.refresh_tracks()
        self.refresh_rings()
        if changes.layers or changes.everything:
            self.refresh_reference_layers()
            self._place_ring_layer()
            self._warm_later()
        if changes.info or changes.everything:
            self._constrain_view()

    def _on_selection(self) -> None:
        if self.session.time_animation:
            self.refresh_units()
        else:
            # Picking changes no row of the Units layer (the yellow look is sprites), so
            # the rows are not worked out again to find that out: 17 ms at 2,000 units.
            self._show_selection()
        self.refresh_features()
        self.refresh_control_measure_highlight()
        self.refresh_tracks()
        self.refresh_edit_handles()

    def _on_scale_changed(self, _scale: float) -> None:
        if self._zoom_limited:
            self.refresh_units()
        self.refresh_features()
        self.refresh_control_measures()
        self._warm_later()

    def _warm_later(self) -> None:
        """Have every control measure of the scenario rendered ahead of the clock, at
        this zoom, once things have been quiet for a moment."""
        self._warming = None
        self._warm_timer.start(WARM_IDLE_MS)

    def _warm_control_measures(self) -> None:
        """A few milliseconds of rendering control measures the clock has not reached
        yet (control_measure_layers.warm), then a pause, until all are done: the frame
        of playback that first showed a measure waited for the library to draw it, 110 ms
        with the sample scenario's opening moves."""
        store = self.session.store
        if store is None or not self.session.is_open or not self.control_measure_layers:
            return
        resolution = ZOOM0_METRES_PER_PIXEL / 2 ** map_zoom(self.iface.mapCanvas())
        wanted = (id(store), store.revision, resolution)
        if self._warming is None or self._warming[0] != wanted:
            forms = control_measures.every_form(store.state, control_measure_library.catalog())
            self._warming = (wanted, forms)
        if not control_measure_layers.warm(self._warming[1], resolution, WARM_SLICE_S):
            self._warm_timer.start(WARM_PAUSE_MS)

    def refresh(self) -> None:
        self.refresh_units()
        self.refresh_features()
        self.refresh_control_measures()
        self.refresh_tracks()
        self.refresh_rings()
        self.clock.show_time(self.session.format_time(self.session.store.state.current_time))

    def _on_time(self, _timestamp: int) -> None:
        """The clock moved, perhaps for the sixtieth time this second: only what the
        move changed is looked at. The units it moved, and the features and control
        measures when it crossed a time at which one of them shows, goes or changes
        (``layers_projection``); working out afresh what they all draw, to find it the
        same, was 7 ms a move with 260 of them."""
        store = self.session.store
        if self.session.time_animation:
            self._move_units()
        else:
            self.refresh_units()
        layers = (id(store), store.state.layers_projection)
        if layers != self._layers_drawn_for:
            self._layers_drawn_for = layers
            self.refresh_features()
            self.refresh_control_measures()
        self.refresh_tracks()
        self.refresh_rings()
        self.clock.show_time(self.session.format_time(store.state.current_time))

    def refresh_reference_layers(self) -> None:
        """The scenario's map layers under its features, the first in the stack lowest, as
        reference_layers draws them; rebuilt when they would look different. The web app
        interleaves them with the feature layers by stack order."""
        store = self.session.store
        if store is None:
            return
        state = store.state
        references = [
            state.layer_stack_map[layer_id]
            for layer_id in state.layer_stack
            if state.layer_stack_map[layer_id].get("kind") == "reference"
        ]
        signature = json.dumps(references, sort_keys=True, default=str)
        if signature == self._reference_signature:
            return
        self._reference_signature = signature
        project = QgsProject.instance()
        for layer_id in self.reference_layer_ids:
            project.removeMapLayer(layer_id)
        self.reference_layer_ids = []
        group = self._group()
        # Each one goes in above the ones before it, all of them under the scenario's own.
        below = len(group.children())
        for layer in references:
            source = layer.get("source") or {}
            shown = not (source.get("isHidden") or layer.get("isHidden") or layer.get("_hidden"))
            for drawn in reference_layers.build(layer):
                drawn.setCustomProperty(LAYER_ROLE, f"reference-{layer['id']}")
                project.addMapLayer(drawn, False)
                group.insertLayer(below, drawn).setItemVisibilityChecked(shown)
                self.reference_layer_ids.append(drawn.id())

    def zoom_to_reference_layer(self, layer_id: str) -> None:
        """zoomToMapLayer: fit the QGIS layers a map layer is drawn with."""
        project = QgsProject.instance()
        canvas = self.iface.mapCanvas()
        extent = QgsRectangle()
        for drawn_id in self.reference_layer_ids:
            drawn = project.mapLayer(drawn_id)
            if drawn is None or drawn.customProperty(LAYER_ROLE) != f"reference-{layer_id}":
                continue
            to_canvas = QgsCoordinateTransform(drawn.crs(), canvas.mapSettings().destinationCrs(), project)
            extent.combineExtentWith(to_canvas.transformBoundingBox(drawn.extent()))
        if extent.isEmpty():
            return
        canvas.setExtent(extent.buffered(max(extent.width(), extent.height()) * 0.05))
        canvas.refresh()

    def _on_scenario_replaced(self) -> None:
        """The layers of the scenario just opened, and the map moved to it. The canvas
        is held still meanwhile and redrawn once at the end: adding the base map, the
        layers and the zoom each asked for a redraw of their own, every one cancelling
        the one before, and QGIS 4.2 does not always clean up after a cancelled redraw
        of a vector-tile base map. (Measured in a warm process the opens themselves
        cost no memory either way; this saves the redraws.)"""
        canvas = self.iface.mapCanvas()
        if not FREEZE_ON_OPEN:
            self._show_replaced_scenario()
            return
        was_frozen = canvas.isFrozen()
        canvas.freeze(True)
        try:
            self._show_replaced_scenario()
        finally:
            canvas.freeze(was_frozen)
            if not was_frozen:
                canvas.refresh()

    def _show_replaced_scenario(self) -> None:
        self._stop_preview_renders()
        self._warm_later()
        project = QgsProject.instance()
        empty = not project.mapLayers()
        if empty:
            self.set_base_map(basemap.remembered_base_map())
        self._ensure_units_layer()
        self._ensure_track_layers()
        self._ensure_ring_layer()
        self._ensure_feature_layers()
        self._ensure_control_measure_layers()
        self._feature_signature = self._track_signature = self._ring_signature = self._reference_signature = ""
        self._control_measure_signature = ""
        for warning in control_measures.load_warnings(self.session.store.state, control_measure_library.catalog()):
            log_warning(warning)
        self.refresh_reference_layers()
        self._place_ring_layer()
        if empty:
            # An empty project gets ORBAT Mapper's look: Web Mercator, over the base map
            # picked last (Positron at first). The layer
            # tree bridge would later give the project the CRS of its first layer, the units
            # layer's WGS 84, so its pending update runs first and the CRS is set after it.
            self.iface.layerTreeCanvasBridge().setCanvasLayers()
            project.setCrs(QgsCoordinateReferenceSystem("EPSG:3857"))
        self.refresh()
        self.zoom_to_scenario()
        self._constrain_view()

    def _base_map_layers(self) -> list[tuple]:
        """The base map layers this editor added, with their base map's id. A Positron
        layer from before layers were marked counts too."""
        found = []
        for layer in QgsProject.instance().mapLayers().values():
            base_map_id = layer.customProperty(BASE_MAP_ROLE)
            positron = basemap.BASE_MAPS[basemap.DEFAULT_BASE_MAP].title
            if not base_map_id and layer.type() == Qgis.LayerType.VectorTile and layer.name() == positron:
                base_map_id = basemap.DEFAULT_BASE_MAP
            if base_map_id:
                found.append((layer, base_map_id))
        return found

    def base_map_id(self) -> str:
        """The base map under the scenario, or basemap.NO_BASE_MAP."""
        layers = self._base_map_layers()
        return layers[0][1] if layers else basemap.NO_BASE_MAP

    def set_base_map(self, base_map_id: str) -> bool:
        """Show ``base_map_id`` under everything else in place of the base map there, and
        remember it for the next scenario. False, leaving the map as it was, when its
        service cannot be reached."""
        layer = basemap.base_map_layer(base_map_id)
        if layer is None and base_map_id != basemap.NO_BASE_MAP:
            return False
        project = QgsProject.instance()
        for old, _old_id in self._base_map_layers():
            project.removeMapLayer(old.id())
        if layer is not None:
            layer.setCustomProperty(BASE_MAP_ROLE, base_map_id)
            project.addMapLayer(layer, False)
            root = project.layerTreeRoot()
            root.insertLayer(len(root.children()), layer)
        basemap.remember_base_map(base_map_id)
        return True

    def _group(self) -> QgsLayerTreeGroup:
        root = QgsProject.instance().layerTreeRoot()
        name = self.session.store.state.info.get("name") or "Scenario"
        for group in root.findGroups():
            if group.customProperty(LAYER_ROLE) == "group":
                group.setName(name)
                return group
        group = root.insertGroup(0, name)
        group.setCustomProperty(LAYER_ROLE, "group")
        return group

    def _ensure_units_layer(self) -> None:
        if self.units_layer is not None and QgsProject.instance().mapLayer(self.units_layer.id()):
            self._group()
            return
        layer = QgsVectorLayer("Point?crs=EPSG:4326", "Units", "memory")
        self._units_drawn = None
        layer.dataProvider().addAttributes(_unit_fields())
        layer.updateFields()
        layer.setRenderer(_unit_renderer())
        layer.setLabeling(_unit_labeling(draw=not self._units_hidden))
        if self._units_hidden:
            layer.renderer().symbol().setOpacity(0.0)
        layer.setLabelsEnabled(True)
        layer.setCustomProperty(LAYER_ROLE, "units")
        # A view of the scenario, rebuilt on demand: QGIS need not warn that it is unsaved.
        layer.setCustomProperty("skipMemoryLayersCheck", 1)
        layer.setReadOnly(True)
        QgsProject.instance().addMapLayer(layer, False)
        self._group().insertLayer(0, layer)
        self.units_layer = layer
        layer.willBeDeleted.connect(self._forget_units_layer)

    def _forget_units_layer(self) -> None:
        self.units_layer = None
        self._units_drawn = None
        self.selection_sprites.clear()

    def _ensure_feature_layers(self) -> None:
        """The feature layers, below the units: points over lines over areas."""
        project = QgsProject.instance()
        group = self._group()
        for kind in feature_layers.KINDS:
            layer = self.feature_layers.get(kind)
            if layer is not None and project.mapLayer(layer.id()):
                continue
            layer = feature_layers.create_layer(kind)
            layer.setCustomProperty(LAYER_ROLE, f"features-{kind}")
            layer.setCustomProperty("skipMemoryLayersCheck", 1)
            layer.setReadOnly(True)
            project.addMapLayer(layer, False)
            group.addLayer(layer)
            self.feature_layers[kind] = layer
            layer.willBeDeleted.connect(lambda gone=kind: self.feature_layers.pop(gone, None))

    def _ensure_control_measure_layers(self) -> None:
        """The control-measure layers right over the features: labels over lines over
        areas."""
        project = QgsProject.instance()
        group = self._group()
        above = self.feature_layers.get("points")
        # The point symbols last, so over the measures' labels.
        for kind in (*reversed(control_measure_layers.KINDS), control_measure_layers.SYMBOLS):
            layer = self.control_measure_layers.get(kind)
            if layer is None or not project.mapLayer(layer.id()):
                layer = control_measure_layers.create_layer(kind)
                layer.setCustomProperty(LAYER_ROLE, f"control-measures-{kind}")
                layer.setCustomProperty("skipMemoryLayersCheck", 1)
                layer.setReadOnly(True)
                project.addMapLayer(layer, False)
                group.insertLayer(_index_in(group, above), layer)
                self.control_measure_layers[kind] = layer
                layer.willBeDeleted.connect(lambda gone=kind: self.control_measure_layers.pop(gone, None))
            above = layer
        for kind in reversed(control_measure_layers.KINDS):
            layer = self.control_measure_draft_layers.get(kind)
            if layer is None or not project.mapLayer(layer.id()):
                layer = control_measure_layers.create_layer(kind, f"Control measure draft: {kind}")
                layer.setCustomProperty(LAYER_ROLE, f"control-measure-draft-{kind}")
                layer.setCustomProperty("skipMemoryLayersCheck", 1)
                layer.setReadOnly(True)
                project.addMapLayer(layer, False)
                group.insertLayer(_index_in(group, above), layer)
                self.control_measure_draft_layers[kind] = layer
                layer.willBeDeleted.connect(lambda gone=kind: self.control_measure_draft_layers.pop(gone, None))
            above = layer

    def preview_control_measure(self, render: dict | None, vertices: list, guide: list) -> None:
        """A control measure being drawn: ``render`` in the draft layers, the ``guide``
        lines dashed, and ``vertices`` as dots while the clicks make no measure yet."""
        resolution = ZOOM0_METRES_PER_PIXEL / 2 ** map_zoom(self.iface.mapCanvas())
        fields = {kind: layer.fields() for kind, layer in self.control_measure_draft_layers.items()}
        built, _parts = control_measure_layers.render_features([("draft", render)], fields, resolution)
        for kind, layer in self.control_measure_draft_layers.items():
            self._write(layer, built.get(kind, []))
        to_canvas = self._to_canvas()
        self._draft_guide.reset(Qgis.GeometryType.Line)
        for line in guide:
            self._draft_guide.addGeometry(
                QgsGeometry.fromPolylineXY([to_canvas.transform(QgsPointXY(point[0], point[1])) for point in line])
            )
        self._draft_vertices.reset(Qgis.GeometryType.Point)
        for point in vertices:
            self._draft_vertices.addPoint(to_canvas.transform(QgsPointXY(point[0], point[1])), True)

    def clear_control_measure_preview(self) -> None:
        self.preview_control_measure(None, [], [])

    def show_control_measure_handles(self, handles: dict, outlines: list) -> None:
        """An edited control measure's handles, [lon, lat] each by kind
        (control_measure_layers.EDIT_HANDLE_STYLES), and its box outlines as rings."""
        to_canvas = self._to_canvas()
        self._edit_outline.reset(Qgis.GeometryType.Line)
        for ring in outlines:
            self._edit_outline.addGeometry(
                QgsGeometry.fromPolylineXY([to_canvas.transform(QgsPointXY(point[0], point[1])) for point in ring])
            )
        for kind, band in self._edit_handles.items():
            band.reset(Qgis.GeometryType.Point)
            for point in handles.get(kind, []):
                band.addPoint(to_canvas.transform(QgsPointXY(point[0], point[1])), True)

    def clear_control_measure_handles(self) -> None:
        self.show_control_measure_handles({}, [])

    def refresh_control_measures(self) -> None:
        """Redraw the control measures when what they draw changed: which are shown, what
        they are, or the scale their pixel sizes are taken at."""
        store = self.session.store
        if store is None or not self.control_measure_layers:
            return
        items, _unsupported = control_measures.render_plan(store.state, control_measure_library.catalog())
        items = [item for item in items if item["id"] != self.editing_control_measure_id]
        point_symbols = control_measures.point_symbols(store.state)
        resolution = ZOOM0_METRES_PER_PIXEL / 2 ** map_zoom(self.iface.mapCanvas())
        signature = json.dumps(
            [[control_measures.drawn_signature(item) for item in items], point_symbols, f"{resolution:.6g}"],
            default=str,
        )
        if signature == self._control_measure_signature:
            return
        self._control_measure_signature = signature
        fields = {kind: layer.fields() for kind, layer in self.control_measure_layers.items()}
        built, self.control_measure_parts = control_measure_layers.build_features(items, fields, resolution)
        if control_measure_layers.SYMBOLS in fields:
            built[control_measure_layers.SYMBOLS], symbol_parts = control_measure_layers.symbol_features(
                point_symbols, fields[control_measure_layers.SYMBOLS], resolution
            )
            self.control_measure_parts.update(symbol_parts)
        for kind, layer in self.control_measure_layers.items():
            self._write(layer, built.get(kind, []))
        self.refresh_control_measure_highlight()

    def refresh_control_measure_highlight(self) -> None:
        """tactical-draw's highlight: a dashed box around each picked measure's drawn
        points."""
        band = self._control_measure_band
        band.reset(Qgis.GeometryType.Polygon)
        to_canvas = self._to_canvas()
        for measure_id in self.session.selected_feature_ids:
            positions = control_measure_layers.drawn_positions(self.control_measure_parts.get(measure_id) or [])
            if not positions:
                continue
            points = [to_canvas.transform(QgsPointXY(lon, lat)) for lon, lat in positions]
            xs, ys = [point.x() for point in points], [point.y() for point in points]
            band.addGeometry(QgsGeometry.fromRect(QgsRectangle(min(xs), min(ys), max(xs), max(ys))))

    def control_measures_at(self, point: QgsPointXY) -> list[str]:
        """The control measures under ``point`` (canvas map coordinates), the topmost
        first."""
        canvas = self.iface.mapCanvas()
        to_wgs84 = QgsCoordinateTransform(canvas.mapSettings().destinationCrs(), WGS84, QgsProject.instance())
        return control_measure_layers.parts_at(
            self.control_measure_layers, point, self._to_canvas(), to_wgs84, canvas.mapUnitsPerPixel()
        )

    def _ensure_track_layers(self) -> None:
        """The track layers, right below the units: waypoints over the line."""
        project = QgsProject.instance()
        group = self._group()
        for kind in reversed(track_layers.KINDS):
            layer = self.track_layers.get(kind)
            if layer is not None and project.mapLayer(layer.id()):
                continue
            layer = track_layers.create_layer(kind)
            layer.setCustomProperty(LAYER_ROLE, f"track-{kind}")
            layer.setCustomProperty("skipMemoryLayersCheck", 1)
            layer.setReadOnly(True)
            project.addMapLayer(layer, False)
            group.insertLayer(1, layer)
            self.track_layers[kind] = layer
            layer.willBeDeleted.connect(lambda gone=kind: self.track_layers.pop(gone, None))

    def refresh_tracks(self) -> None:
        """Redraw the selected units' tracks when they would look different."""
        store = self.session.store
        if store is None or not self.track_layers:
            return
        # With "Show unit track" off there is no track; "Show timestamps" only shows labels.
        unit_ids = list(self.session.selected_unit_ids) if track_layers.show_unit_track() else []
        points = self.track_layers.get("points")
        stamps = track_layers.show_waypoint_timestamps()
        if points is not None and points.labelsEnabled() != stamps:
            points.setLabelsEnabled(stamps)
            self._repaint(points)
        picked = self.session.selected_waypoints
        # "Edit track" changes the look too: legs and their handles over dimmed arcs.
        signature = track_layers.signature(store.state, unit_ids, picked) + str(self.edit_track)
        if signature == self._track_signature:
            return
        self._track_signature = signature
        self.waypoints = track_layers.waypoints(store.state, unit_ids)
        self.via_points = track_layers.via_points(store.state, unit_ids)
        self.legs = track_layers.legs(store.state, unit_ids) if self.edit_track else []
        self._draw_track_edit()
        lines = self.track_layers.get("lines")
        if lines is not None:
            lines.setOpacity(EDIT_ARC_OPACITY if self.edit_track else 1.0)
        fields = {kind: layer.fields() for kind, layer in self.track_layers.items()}
        built = track_layers.build_features(
            store.state, unit_ids, fields, lambda t: self.session.format_time(t, "short"), picked
        )
        for kind, layer in self.track_layers.items():
            self._write(layer, built.get(kind, []))

    def _ensure_ring_layer(self) -> None:
        """The range rings, below the units and their tracks."""
        project = QgsProject.instance()
        if self.ring_layer is not None and project.mapLayer(self.ring_layer.id()):
            return
        layer = ring_layers.create_layer()
        layer.setCustomProperty(LAYER_ROLE, "range-rings")
        layer.setCustomProperty("skipMemoryLayersCheck", 1)
        layer.setReadOnly(True)
        project.addMapLayer(layer, False)
        self._group().insertLayer(1 + len(self.track_layers), layer)
        self.ring_layer = layer
        layer.willBeDeleted.connect(self._forget_ring_layer)

    def _forget_ring_layer(self) -> None:
        self.ring_layer = None

    def _place_ring_layer(self) -> None:
        """Put the ring layer where the scenario's layer stack has the range rings: over
        the control measures when its stack layer says so; over the features when no
        feature layer stands above it in the stack; else among the map layers, under
        those the stack has above it. A scenario that never moved its rings has them
        lowest, under every map layer."""
        store = self.session.store
        layer = self.ring_layer
        if store is None or layer is None:
            return
        state = store.state
        stack = state.layer_stack
        group = self._group()
        node = group.findLayer(layer.id())
        if node is None:
            return

        def role(child) -> str:
            found = child.layer() if isinstance(child, QgsLayerTreeLayer) else None
            return str(found.customProperty(LAYER_ROLE) or "") if found is not None else ""

        children = group.children()
        current = _index_in(group, layer)
        # The group's other children, top first; the target is an index among them.
        others = [role(child) for index, child in enumerate(children) if index != current]

        def first(prefix: str) -> int:
            return next((index for index, each in enumerate(others) if each.startswith(prefix)), len(others))

        rings_at = next(
            (i for i, each in enumerate(stack) if (state.layer_stack_map.get(each) or {}).get("kind") == "rangeRings"),
            None,
        )
        above = [
            state.layer_stack_map.get(each) or {} for each in (stack[rings_at + 1 :] if rings_at is not None else [])
        ]
        if rings_at is None or (state.layer_stack_map.get(stack[rings_at]) or {}).get("aboveControlMeasures"):
            target = first("control-measure")
        elif not any(
            each.get("kind") == "overlay" and not control_measures.is_control_measure_layer(each) for each in above
        ):
            target = first("features-")
        else:
            # The map layers draw top first in the group, each with one or more QGIS layers.
            higher = {f"reference-{each['id']}" for each in above if each.get("kind") == "reference"}
            target = first("reference-") + sum(1 for each in others if each in higher)
        if target == current:
            return
        # The copy goes in before the node comes out: a layer with no node left in the
        # tree is taken out of the project.
        group.insertChildNode(target if target <= current else target + 1, node.clone())
        group.removeChildNode(node)

    def refresh_rings(self) -> None:
        """Redraw the range rings when a unit with rings moved or its rings changed."""
        store = self.session.store
        if store is None or self.ring_layer is None:
            return
        signature = ring_layers.signature(store)
        if signature == self._ring_signature:
            return
        self._ring_signature = signature
        self._write(self.ring_layer, ring_layers.build_features(store, self.ring_layer.fields()))

    def refresh_features(self, force: bool = False) -> None:
        """Redraw the features when what is visible changed: the clock moves many times a
        second in playback, and most moves show or hide nothing."""
        store = self.session.store
        if store is None or not self.feature_layers:
            return
        zoom = map_zoom(self.iface.mapCanvas())
        selected = frozenset(self.session.selected_feature_ids)
        signature = feature_layers.signature(store.state, zoom, selected)
        if not force and signature == self._feature_signature:
            return
        self._feature_signature = signature
        fields = {kind: layer.fields() for kind, layer in self.feature_layers.items()}
        built = feature_layers.build_features(store.state, fields, zoom, selected)
        for kind, layer in self.feature_layers.items():
            self._write(layer, built.get(kind, []))

    def remove_layers(self) -> None:
        """Take the derived layers and their group out of the project."""
        self._redraw_timer.stop()
        self._repaints.clear()
        if self._previews_were_on is not None:
            self.iface.mapCanvas().setPreviewJobsEnabled(self._previews_were_on)
            self._previews_were_on = None
        flag = getattr(getattr(Qgis, "MapSettingsFlag", None), "RecordProfile", None)
        if self._profile_was_on and flag is not None:
            canvas = self.iface.mapCanvas()
            with contextlib.suppress(TypeError, ValueError, AttributeError):
                canvas.setMapSettingsFlags(_with_flag(canvas.mapSettings().flags(), flag))
        self._profile_was_on = None
        self.iface.messageBar().widgetAdded.disconnect(self._place_clock)
        self.iface.messageBar().widgetRemoved.disconnect(self._place_clock)
        self.sprites.clear()
        self.sprites.dispose()
        self.selection_sprites.clear()
        self._carried.clear()
        scene = self.iface.mapCanvas().scene()
        bands = [*self._handle_bands.values(), *self._edit_preview.values(), self._leg_band, self._midpoint_band]
        bands += [self._control_measure_band, self._draft_guide, self._draft_vertices, self._edit_outline]
        for band in [*bands, *self._edit_handles.values()]:
            scene.removeItem(band)
        project = QgsProject.instance()
        if self.units_layer is not None:
            project.removeMapLayer(self.units_layer.id())
        rings = [self.ring_layer] if self.ring_layer is not None else []
        drawn = [*self.feature_layers.values(), *self.control_measure_layers.values(), *self.track_layers.values()]
        drawn += list(self.control_measure_draft_layers.values())
        for layer in [*drawn, *rings]:
            project.removeMapLayer(layer.id())
        for layer_id in self.reference_layer_ids:
            project.removeMapLayer(layer_id)
        root = project.layerTreeRoot()
        for group in root.findGroups():
            if group.customProperty(LAYER_ROLE) == "group":
                root.removeChildNode(group)

    def _flush_pending_refresh(self) -> None:
        if self._refresh_pending:
            self._refresh_pending = False
            self.refresh_units(self._pending_units)
        elif not self._repaints and not self.session.time_animation:
            # The map now shows the layer as it is: what stood in for it can go.
            if self._sprites_stale:
                self._sprites_stale = False
                self.sprites.clear()
            if self._carried:
                self._carried.clear()
                self._show_selection()

    def _on_time_animation(self, active: bool) -> None:
        """While the clock moves the units are sprites over the map, so nothing asks
        QGIS to render; when it rests the layer draws them again and the sprites go.
        Meanwhile the layer keeps its units where they stood, drawn invisible and
        unlabelled: they go on keeping the base map's names away, which would otherwise
        appear around every unit when playback starts and go again when it stops."""
        layer = self.units_layer
        if layer is None:
            return
        self._units_hidden = active
        layer.renderer().symbol().setOpacity(0.0 if active else 1.0)
        layer.setLabeling(_unit_labeling(draw=not active))
        if active:
            self._sprites_stale = False
            self.selection_sprites.clear()
        else:
            # Gone once the canvas shows the layer again, so the units never blink out.
            self._sprites_stale = True
        self._repaint(layer)
        self.refresh_units()

    def apply_display_settings(self) -> None:
        """The units drawn anew as the display settings now say, labelled or not."""
        layer = self.units_layer
        if layer is not None:
            layer.setLabeling(_unit_labeling(draw=not self._units_hidden))
            self._units_drawn = None
        self.refresh_units()

    def drawn_units(self, highlight: bool = True, only: list[str] | None = None) -> list[tuple]:
        """The units drawn now, each as (id, selected, (SVG path, width, height), the
        size clicks reach, lon, lat, heading, label, the label's top below the point in
        pixels, the symbol's obstacle factor for labels). Without ``highlight`` every
        unit comes in its unselected look, as the Units layer draws them; ``only`` keeps
        to those units."""
        store = self.session.store
        selected = set(self.session.selected_unit_ids) if highlight else set()
        zoom = map_zoom(self.iface.mapCanvas())
        label_size = symbols.map_label_size()
        # How each unit looks, kept until an edit or a display setting could change it:
        # playback asks for every unit on every tick, and working the symbol out again
        # was a third of a tick. Where the unit is, and how it is turned, is read anew.
        epoch = (id(store), store.revision, symbols.display(), label_size)
        if epoch != self._unit_looks_epoch:
            self._unit_looks_epoch = epoch
            self._unit_looks = {}
        looks = self._unit_looks
        drawn = []
        if only is None:
            self._zoom_limited = False
            units = store.visible_units()
        else:
            unit_map = store.state.unit_map
            units = [
                unit
                for unit in (unit_map.get(unit_id) for unit_id in only)
                if unit is not None
                and (unit.get("_state") or {}).get("location")
                and not store.is_unit_hidden(unit["id"])
            ]
        for unit in units:
            entry = self._drawn_unit(unit, unit["id"] in selected, zoom, label_size, looks)
            if entry is not None:
                drawn.append(entry)
        if only is None and symbols.display().labels_below:
            return self._one_label_per_stack(drawn)
        return drawn

    def _drawn_unit(self, unit: dict, is_selected: bool, zoom: float, label_size: float, looks: dict) -> tuple | None:
        """drawn_units' entry for one unit with a place on the map, or None when it is
        not drawn at this zoom or has no symbol."""
        store = self.session.store
        style = unit.get("style")
        if style:
            self._zoom_limited = self._zoom_limited or bool(style.get("limitVisibility"))
            if not feature_layers.shown_at_zoom(style, zoom):
                return None
        current = unit["_state"]
        sidc = store.unit_sidc(unit)
        # The timeline changes a unit's symbol through its SIDC and its reinforced or
        # reduced mark; everything else in its look waits for an edit.
        key = (unit["id"], is_selected, sidc, current.get("reinforcedStatus"))
        look = looks.get(key)
        if look is None:
            options = symbols.map_symbol_options(store, unit, is_selected)
            svg = symbols.map_symbol_svg(sidc, options, is_selected)
            # Clicks reach as far as the symbol drawn, a custom one's larger square too.
            scale = symbols.custom_map_scale() if symbols.custom_symbol(sidc) else 1
            size = options["size"] * scale
            label = symbols.map_label(unit)
            label_dy = symbols.map_label_offset(size, sidc) * label_size if label else 0.0
            look = looks[key] = (svg, size, label, label_dy)
        svg, size, label, label_dy = look
        if svg is None:
            return None
        lon, lat = current["location"][:2]
        return (
            unit["id"],
            is_selected,
            svg,
            size,
            lon,
            lat,
            float(current.get("symbolRotation") or 0),
            label,
            label_dy,
            UNIT_OBSTACLE_FACTOR * OBSTACLE_FIELD_SCALE,
        )

    def _one_label_per_stack(self, drawn: list[tuple]) -> list[tuple]:
        """Units drawn on top of one another (a base's ships) keep one label, the first
        unit's, as MapLibre keeps the first label it places and hides those colliding
        with it; QGIS would drop every label of the stack instead, and the covered units'
        symbols would keep the one label away as obstacles, so they stop being any."""
        to_canvas = self._to_canvas()
        units_per_pixel = self.iface.mapCanvas().mapUnitsPerPixel()
        cell = STACK_REACH_PX * units_per_pixel
        taken: set[tuple[int, int]] = set()
        result = []
        for entry in drawn:
            unit_id, is_selected, svg, size, lon, lat, heading, label, _label_dy, _obstacle = entry
            point = to_canvas.transform(QgsPointXY(lon, lat))
            column, row = int(point.x() // cell), int(point.y() // cell)
            around = {(column + dx, row + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)}
            if label and not around.isdisjoint(taken):
                entry = (unit_id, is_selected, svg, size, lon, lat, heading, "", 0.0, 0.0)
            taken.add((column, row))
            result.append(entry)
        return result

    def refresh_units(self, changed: set | None = None) -> None:
        """Draw the units as the store has them now. ``changed`` names the only units a
        step touched, when it touched nothing else: the layer then takes just their new
        rows, where rebuilding all 5,000 of a large scenario cost 45 ms a step."""
        store = self.session.store
        layer = self.units_layer
        if store is None or layer is None:
            return
        if self.session.time_animation:
            drawn = self.drawn_units()
            self.unit_positions = {unit_id: (lon, lat, size) for unit_id, _sel, _svg, size, lon, lat, *_rest in drawn}
            self.sprites.show(drawn, self._to_canvas(), self._unit_marker())
            self._sprites_for = self._sprites_key()
            self._sprites_drawn_as = {}
            self._stacks_at = time.monotonic()
            return
        self._show_selection()
        if self.iface.mapCanvas().isDrawing():
            # The units changed while waiting add up; anything wider redraws them all.
            if not self._refresh_pending:
                self._pending_units = set()
            if changed and self._pending_units is not None:
                self._pending_units |= changed
            else:
                self._pending_units = None
            self._refresh_pending = True
            return
        if changed and self._patch_units(changed):
            return
        rows = self._unit_rows(self.drawn_units(highlight=False))
        if rows == self._units_drawn:
            return
        fields = layer.fields()
        features = []
        for _unit_id, lon, lat, _size, attributes in rows:
            feature = QgsFeature(fields)
            feature.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(lon, lat)))
            feature.setAttributes(attributes)
            features.append(feature)
        provider = layer.dataProvider()
        provider.truncate()
        added, features = provider.addFeatures(features)
        self._units_drawn = rows if added else None
        self.unit_positions = {unit_id: (lon, lat, size) for unit_id, lon, lat, size, _attributes in rows}
        self.unit_feature_ids = {feature["id"]: feature.id() for feature in features} if added else {}
        layer.updateExtents()
        self._repaint(layer)

    def _unit_marker(self) -> tuple:
        """What the Units layer's marker hands QGIS's SVG cache with a symbol's file and
        size (QgsSvgMarkerSymbolLayer.renderPoint): its fill and stroke colours, its
        stroke width in pixels, and the canvas's pixels per millimetre. The sprites ask
        the cache the same, and so get the layer's own pictures."""
        marker = self.units_layer.renderer().symbol().symbolLayer(0)
        per_millimetre = self.iface.mapCanvas().mapSettings().outputDpi() / 25.4
        return (
            QColor(marker.fillColor()),
            QColor(marker.strokeColor()),
            marker.strokeWidth() * per_millimetre,
            per_millimetre,
        )

    def _sprites_key(self) -> tuple:
        """What the sprites depend on besides where the units are and what the clock
        made of them: the scenario as edited, the selection, the display settings, the
        zoom when a unit shows only at some zooms, and the map's coordinate system."""
        store = self.session.store
        canvas = self.iface.mapCanvas()
        return (
            id(store),
            store.revision,
            tuple(self.session.selected_unit_ids),
            symbols.display(),
            symbols.map_label_size(),
            map_zoom(canvas) if self._zoom_limited else None,
            canvas.mapSettings().destinationCrs().authid(),
        )

    def _move_units(self) -> None:
        """The sprites after a move of the clock: the units the move changed
        (``time_changed_units``) are drawn anew or taken away and the rest are left
        alone, where listing every unit again cost 10 ms a move at 2,000 units."""
        store = self.session.store
        changed = store.state.time_changed_units
        labels_below = symbols.display().labels_below
        # With labels under the icons a unit's label depends on its neighbours (one per
        # stack): thinned out afresh a few times a second, not on every move.
        stacks_due = labels_below and time.monotonic() - self._stacks_at > STACK_LABELS_S
        if changed is None or stacks_due or self._sprites_for != self._sprites_key() or self.units_layer is None:
            self.refresh_units()
            return
        if not changed:
            return
        selected = set(self.session.selected_unit_ids)
        zoom = map_zoom(self.iface.mapCanvas())
        label_size = symbols.map_label_size()
        looks = self._unit_looks
        positions = self.unit_positions
        drawn_as = self._sprites_drawn_as
        is_hidden = store.is_unit_hidden
        # Units the move put under another side or group may be hidden or shown by it.
        rehomed = store.state.time_rehomed_units
        places, entries, gone = [], [], []
        for unit in changed:
            unit_id = unit["id"]
            current = unit.get("_state")
            location = current.get("location") if current else None
            known = positions.get(unit_id)
            if location:
                # What the clock can change of a unit's look. While it is as last drawn
                # the unit has only moved, which is most of what a tick does.
                look = (current.get("sidc"), current.get("reinforcedStatus"), current.get("symbolRotation"))
                if known is not None and drawn_as.get(unit_id) == look and unit_id not in rehomed:
                    lon, lat = location[0], location[1]
                    positions[unit_id] = (lon, lat, known[2])
                    places.append((unit_id, lon, lat))
                    continue
            entry = None
            if location and ((known is not None and unit_id not in rehomed) or not is_hidden(unit_id)):
                entry = self._drawn_unit(unit, unit_id in selected, zoom, label_size, looks)
            if entry is None:
                drawn_as.pop(unit_id, None)
                if positions.pop(unit_id, None) is not None:
                    gone.append(unit_id)
                continue
            if labels_below and entry[7] and known is not None and not self.sprites.labelled(unit_id):
                # Its stack's label is another unit's until the stacks are next thinned.
                entry = (*entry[:7], "", 0.0, 0.0)
            drawn_as[unit_id] = look
            positions[unit_id] = (entry[4], entry[5], entry[3])
            entries.append(entry)
        if entries or gone:
            self.sprites.move(entries, gone)
        if places:
            self.sprites.shift(places)

    def _unit_rows(self, drawn: list[tuple], ranks: dict | None = None) -> list[tuple]:
        """Each drawn unit as the Units layer holds it: (id, lon, lat, the size clicks
        reach, the feature's attributes in _unit_fields' order). The layer draws every
        unit unselected (see selection_sprites). A unit's ``zorder`` is its place in
        ``drawn``, or in ``ranks`` when that gives the places of units already there."""
        store = self.session.store
        unit_map = store.state.unit_map
        rows = []
        for rank, entry in enumerate(drawn):
            unit_id, _selected, (path, width, _height), size, lon, lat, heading, label, label_dy, obstacle = entry
            unit = unit_map[unit_id]
            attributes = [
                unit_id,
                unit.get("name") or "",
                store.unit_sidc(unit),
                path,
                width,
                heading,
                rank if ranks is None else ranks.get(unit_id, rank),
                label,
                label_dy,
                obstacle,
            ]
            rows.append((unit_id, lon, lat, size, attributes))
        return rows

    def _patch_units(self, changed: set) -> bool:
        """Give the layer the new rows of ``changed`` units only. False, with nothing
        done, when that is not all the layer needs: nothing drawn yet, a unit that
        appears or goes, or labels below the icons, where one unit's label depends on
        its neighbours'."""
        previous = self._units_drawn
        if previous is None or symbols.display().labels_below or len(changed) > len(previous) // 4:
            return False
        index = {row[0]: position for position, row in enumerate(previous)}
        fresh = {row[0]: row for row in self._unit_rows(self.drawn_units(highlight=False, only=list(changed)), index)}
        if any((unit_id in index) != (unit_id in fresh) for unit_id in changed):
            return False
        geometries, attributes = {}, {}
        for unit_id, row in fresh.items():
            if row == previous[index[unit_id]]:
                continue
            feature_id = self.unit_feature_ids.get(unit_id)
            if feature_id is None:
                return False
            _unit_id, lon, lat, size, values = row
            geometries[feature_id] = QgsGeometry.fromPointXY(QgsPointXY(lon, lat))
            attributes[feature_id] = dict(enumerate(values))
            previous[index[unit_id]] = row
            self.unit_positions[unit_id] = (lon, lat, size)
        if geometries:
            layer = self.units_layer
            provider = layer.dataProvider()
            provider.changeGeometryValues(geometries)
            provider.changeAttributeValues(attributes)
            layer.updateExtents()
            self._repaint(layer)
        return True

    def _show_selection(self, moved: dict[str, list[float]] | None = None, turned: dict | None = None) -> None:
        """The selected units' sprites over the layer, where the store has them or, for
        units being dragged (selected or not), at ``moved``'s positions or ``turned``'s
        headings. Their labels stay the layer's."""
        moved, turned = moved or {}, turned or {}
        self._carried.update(moved, turned)
        unit_ids = list(dict.fromkeys([*self.session.selected_unit_ids, *self._carried]))
        drawn = []
        for unit_id, selected, svg, size, lon, lat, heading, _label, _label_dy, obstacle in (
            self.drawn_units(only=unit_ids) if unit_ids else []
        ):
            if unit_id in moved:
                lon, lat = moved[unit_id][:2]
            drawn.append((unit_id, selected, svg, size, lon, lat, turned.get(unit_id, heading), "", 0.0, obstacle))
        self.selection_sprites.show(drawn, self._to_canvas())

    def _to_canvas(self) -> QgsCoordinateTransform:
        return QgsCoordinateTransform(
            WGS84, self.iface.mapCanvas().mapSettings().destinationCrs(), QgsProject.instance()
        )

    def units_at(self, point: QgsPointXY) -> list[str]:
        """Units whose symbol covers ``point`` (canvas map coordinates): selected ones
        first, then the nearest."""
        to_canvas = self._to_canvas()
        units_per_pixel = self.iface.mapCanvas().mapUnitsPerPixel()
        selected = set(self.session.selected_unit_ids)
        hits = []
        # The pointer moves over thousands of units: only those in the box a symbol could
        # reach from are measured (100 px covers any symbol size in use).
        reach = 100 * units_per_pixel
        try:
            box = to_canvas.transformBoundingBox(
                QgsRectangle(point.x() - reach, point.y() - reach, point.x() + reach, point.y() + reach),
                Qgis.TransformDirection.Reverse,
            )
            west, south, east, north = box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum()
        except QgsCsException:
            west, south, east, north = -180.0, -90.0, 180.0, 90.0
        for unit_id, (lon, lat, size) in self.unit_positions.items():
            if not (west <= lon <= east and south <= lat <= north) and size <= 100:
                continue
            distance = to_canvas.transform(QgsPointXY(lon, lat)).distance(point) / units_per_pixel
            # A unit frame spans about 1.5 times milsymbol's size, so half of that reaches its edge.
            if distance <= size * 0.75:
                hits.append((unit_id not in selected, distance, unit_id))
        return [unit_id for *_order, unit_id in sorted(hits)]

    def waypoints_at(self, point: QgsPointXY) -> list[tuple]:
        """Drawn waypoints within reach of ``point`` (canvas map coordinates), nearest
        first, as ``track_layers.waypoints`` gives them."""
        return self._near(self.waypoints, point, WAYPOINT_REACH_PX)

    def via_at(self, point: QgsPointXY) -> list[tuple]:
        """Drawn via points within reach of ``point``, nearest first, as
        ``track_layers.via_points`` gives them."""
        return self._near(self.via_points, point, VIA_REACH_PX)

    def _near(self, items: list[tuple], point: QgsPointXY, reach: float) -> list[tuple]:
        """The items, with lon and lat at [3] and [4], within ``reach`` pixels of ``point``."""
        to_canvas = self._to_canvas()
        units_per_pixel = self.iface.mapCanvas().mapUnitsPerPixel()
        hits = []
        for item in items:
            distance = to_canvas.transform(QgsPointXY(item[3], item[4])).distance(point) / units_per_pixel
            if distance <= reach:
                hits.append((distance, item))
        return [item for _distance, item in sorted(hits, key=lambda hit: hit[0])]

    def _draw_legs(self, legs: list[dict]) -> list[list[QgsPointXY]]:
        """``legs`` on the leg band; their vertices on the canvas."""
        to_canvas = self._to_canvas()
        self._leg_band.reset(Qgis.GeometryType.Line)
        drawn = []
        for leg in legs:
            points = [to_canvas.transform(QgsPointXY(lon, lat)) for lon, lat in leg["coords"]]
            self._leg_band.addGeometry(QgsGeometry.fromPolylineXY(points))
            drawn.append(points)
        return drawn

    def _draw_track_edit(self) -> None:
        """The legs, and a midpoint handle halfway along each segment as drawn
        (getRenderedMidpoint)."""
        self._leg_points = self._draw_legs(self.legs)
        self._midpoint_band.reset(Qgis.GeometryType.Point)
        self._midpoints = []
        for leg_no, (leg, points) in enumerate(zip(self.legs, self._leg_points)):
            for seg_no, (state_index, via_index) in enumerate(leg["segments"]):
                a, b = points[seg_no], points[seg_no + 1]
                middle = QgsPointXY((a.x() + b.x()) / 2, (a.y() + b.y()) / 2)
                self._midpoints.append(((leg["unit"], state_index, via_index, leg_no, seg_no), middle))
        for index, (_handle, middle) in enumerate(self._midpoints):
            self._midpoint_band.addPoint(middle, index == len(self._midpoints) - 1)

    def midpoint_at(self, point: QgsPointXY) -> tuple | None:
        """The midpoint handle a press at ``point`` grabs, the closest within reach: (unit
        id, entry index and via index of the via point it inserts, leg, segment)."""
        per_pixel = self.iface.mapCanvas().mapUnitsPerPixel()
        hits = []
        for handle, middle in self._midpoints:
            dx, dy = abs(middle.x() - point.x()) / per_pixel, abs(middle.y() - point.y()) / per_pixel
            if dx <= MIDPOINT_REACH_PX and dy <= MIDPOINT_REACH_PX:
                hits.append((math.hypot(dx, dy), handle))
        return min(hits)[1] if hits else None

    def leg_at(self, point: QgsPointXY) -> tuple | None:
        """The leg segment under a press at ``point``, the closest within reach, as
        midpoint_at gives it (findClosestLegSegment)."""
        per_pixel = self.iface.mapCanvas().mapUnitsPerPixel()
        press = QgsGeometry.fromPointXY(point)
        hits = []
        for leg_no, (leg, points) in enumerate(zip(self.legs, self._leg_points)):
            for seg_no, (state_index, via_index) in enumerate(leg["segments"]):
                segment = QgsGeometry.fromPolylineXY(points[seg_no : seg_no + 2])
                distance = segment.distance(press) / per_pixel
                if distance <= LEG_REACH_PX:
                    hits.append((distance, (leg["unit"], state_index, via_index, leg_no, seg_no)))
        return min(hits)[1] if hits else None

    def preview_track(self, kind: str, handle: tuple, location: list[float]) -> None:
        """The legs with a dragged waypoint or via point at ``location``, or a via point
        being inserted there, as previewLines draws them."""
        legs = []
        for leg_no, leg in enumerate(self.legs):
            coords = list(leg["coords"])
            if kind == "insert_via":
                if leg_no == handle[3]:
                    coords.insert(handle[4] + 1, tuple(location))
            elif leg["unit"] == handle[0]:
                vertex = (handle[2], None) if kind == "waypoint" else (handle[1], handle[2])
                coords = [
                    tuple(location) if drawn == vertex else coord for coord, drawn in zip(coords, leg["vertices"])
                ]
            legs.append({**leg, "coords": coords})
        self._draw_legs(legs)

    def clear_track_preview(self) -> None:
        self._draw_legs(self.legs)

    def features_at(self, point: QgsPointXY, reach_px: float = FEATURE_REACH_PX) -> list[str]:
        """Features drawn under ``point`` (canvas map coordinates), the topmost first:
        points over lines over areas, and in each the one drawn last. As in ORBAT
        Mapper, what lies right under the pointer wins, and only when nothing does do
        the features within ``reach_px`` count, which makes thin lines easy to pick."""
        canvas = self.iface.mapCanvas()
        per_pixel = canvas.mapUnitsPerPixel()
        search = (reach_px + FEATURE_SEARCH_PX) * per_pixel
        box = QgsRectangle(point.x() - search, point.y() - search, point.x() + search, point.y() + search)
        to_wgs84 = QgsCoordinateTransform(canvas.mapSettings().destinationCrs(), WGS84, QgsProject.instance())
        to_canvas = self._to_canvas()
        click = QgsGeometry.fromPointXY(point)
        exact, near = [], []
        for rank, kind in enumerate(("points", "lines", "areas")):
            layer = self.feature_layers.get(kind)
            if layer is None:
                continue
            for feature in layer.getFeatures(QgsFeatureRequest().setFilterRect(to_wgs84.transformBoundingBox(box))):
                shape = QgsGeometry(feature.geometry())
                shape.transform(to_canvas)
                if kind == "areas" and _unfilled(feature["fill"]):
                    # ORBAT Mapper draws no fill for these, so only the outline is there to hit.
                    shape = shape.convertToType(Qgis.GeometryType.Line, True)
                gap = shape.distance(click) / per_pixel
                drawn = feature["marker_size"] / 2 if kind == "points" else feature["stroke_width"] / 2
                order = (rank, -feature["zorder"], feature["id"])
                if gap <= drawn:
                    exact.append(order)
                elif gap <= drawn + reach_px:
                    near.append(order)
        found: list[str] = []
        for *_order, feature_id in sorted(exact or near):
            if feature_id not in found:
                found.append(feature_id)
        return found

    def snap_point(self, point: QgsPointXY, exclude: frozenset | set = frozenset()) -> list[float] | None:
        """getMapLibreSnapPosition: the drawn vertex within 12 px of ``point`` (canvas map
        coordinates), else the nearest point on a drawn edge, of the scenario's features,
        units and KML layers, as [lon, lat]; None when there is none. A vertex comes back
        exactly as drawn, an edge's point that far along the edge in degrees as it is on
        screen (closestRenderedSegmentPosition). ``exclude`` leaves out features by id,
        such as the one whose vertex is being dragged."""
        canvas = self.iface.mapCanvas()
        canvas_crs = canvas.mapSettings().destinationCrs()
        per_pixel = canvas.mapUnitsPerPixel()
        reach = SNAP_REACH_PX * per_pixel
        box = QgsRectangle(point.x() - reach, point.y() - reach, point.x() + reach, point.y() + reach)
        project = QgsProject.instance()
        layers = [self.feature_layers.get(kind) for kind in ("points", "lines", "areas")] + [self.units_layer]
        layers += [project.mapLayer(layer_id) for layer_id in self.reference_layer_ids]
        best = None
        for layer in layers:
            if not isinstance(layer, QgsVectorLayer):
                continue
            to_layer = QgsCoordinateTransform(canvas_crs, layer.crs(), project)
            to_canvas = QgsCoordinateTransform(layer.crs(), canvas_crs, project)
            has_id = layer.fields().indexOf("id") >= 0
            for feature in layer.getFeatures(QgsFeatureRequest().setFilterRect(to_layer.transformBoundingBox(box))):
                if has_id and feature["id"] in exclude:
                    continue
                drawn = feature.geometry()
                shape = QgsGeometry(drawn)
                shape.transform(to_canvas)
                _vertex, index, *_rest, vertex_distance = shape.closestVertex(point)
                candidates = [(0, math.sqrt(vertex_distance) / per_pixel, index)]
                if shape.type() != Qgis.GeometryType.Point:
                    edge_distance, edge_point, after, _left = shape.closestSegmentWithContext(point)
                    if edge_distance >= 0:
                        a, b = shape.vertexAt(after - 1), shape.vertexAt(after)
                        dx, dy = b.x() - a.x(), b.y() - a.y()
                        length = dx * dx + dy * dy
                        ratio = (
                            ((edge_point.x() - a.x()) * dx + (edge_point.y() - a.y()) * dy) / length if length else 0
                        )
                        candidates.append((1, math.sqrt(edge_distance) / per_pixel, (after, min(1.0, max(0.0, ratio)))))
                for rank, distance, detail in candidates:
                    if distance <= SNAP_REACH_PX and (best is None or (rank, distance) < best[:2]):
                        best = (rank, distance, detail, drawn, layer.crs())
        if best is None:
            return None
        rank, _distance, detail, drawn, crs = best
        if rank == 0:
            vertex = drawn.vertexAt(detail)
            found = QgsPointXY(vertex.x(), vertex.y())
        else:
            after, ratio = detail
            a, b = drawn.vertexAt(after - 1), drawn.vertexAt(after)
            found = QgsPointXY(a.x() + (b.x() - a.x()) * ratio, a.y() + (b.y() - a.y()) * ratio)
        if crs != WGS84:
            found = QgsCoordinateTransform(crs, WGS84, project).transform(found)
        return [found.x(), found.y()]

    def editable_feature_ids(self) -> list[str]:
        """The picked features Edit and Translate may change: neither they nor their layer
        locked."""
        store = self.session.store
        if store is None:
            return []
        state = store.state
        found = []
        for feature_id in self.session.selected_feature_ids:
            item = state.layer_item_map.get(feature_id)
            layer = state.layer_stack_map.get((item or {}).get("_pid")) or {}
            # Features, and point symbols, which move the same way.
            if item is not None and item.get("kind", "geometry") in ("geometry", "pointSymbol"):
                if not item.get("locked") and not layer.get("locked"):
                    found.append(feature_id)
        return found

    def refresh_edit_handles(self) -> None:
        """The picked features' handles, while Edit is on."""
        store = self.session.store
        self._handles = []
        if store is not None and self.edit_features:
            for feature_id in self.editable_feature_ids():
                self._handles += feature_editing.edit_handles(store.state.layer_item_map[feature_id])
        to_canvas = self._to_canvas()
        for kind, band in self._handle_bands.items():
            band.reset(Qgis.GeometryType.Point)
            points = [
                to_canvas.transform(QgsPointXY(*handle["position"][:2]))
                for handle in self._handles
                if handle["kind"] == kind
            ]
            for index, point in enumerate(points):
                band.addPoint(point, index == len(points) - 1)

    def feature_handle_at(self, point: QgsPointXY) -> dict | None:
        """The edit handle a press at ``point`` (canvas map coordinates) grabs, as the web
        app's getTopDrawHandle picks it."""
        if not (self.edit_features and self._handles):
            return None
        pixels = self.iface.mapCanvas().getCoordinateTransform()
        at = pixels.transform(point)
        to_canvas = self._to_canvas()
        candidates = []
        for handle in self._handles:
            spot = pixels.transform(to_canvas.transform(QgsPointXY(*handle["position"][:2])))
            dx, dy = abs(spot.x() - at.x()), abs(spot.y() - at.y())
            reach = feature_editing.HANDLE_REACH_PX + feature_editing.HANDLE_RADIUS_PX[handle["kind"]]
            if dx <= reach and dy <= reach:
                candidates.append((math.hypot(dx, dy), handle))
        return feature_editing.pick_handle(candidates)

    def preview_feature_edit(self, geometries: list[dict]) -> None:
        """renderDragPreview: the dragged features' new shapes, outlined in blue."""
        to_canvas = self._to_canvas()
        parts: dict = {Qgis.GeometryType.Line: [], Qgis.GeometryType.Point: []}
        for geometry in geometries:
            shape = geometry_from_geojson(geometry)
            if shape.isNull():
                continue
            shape.transform(to_canvas)
            for part in shape.asGeometryCollection():
                if part.type() == Qgis.GeometryType.Point:
                    parts[Qgis.GeometryType.Point].append(part)
                elif part.type() == Qgis.GeometryType.Polygon:
                    parts[Qgis.GeometryType.Line].append(part.convertToType(Qgis.GeometryType.Line, True))
                else:
                    parts[Qgis.GeometryType.Line].append(part)
        for kind, band in self._edit_preview.items():
            band.reset(kind)
            if parts[kind]:
                band.setToGeometry(QgsGeometry.collectGeometry(parts[kind]), None)

    def clear_feature_preview(self) -> None:
        for kind, band in self._edit_preview.items():
            band.reset(kind)

    def units_in(self, rect: QgsRectangle) -> list[str]:
        """Units drawn inside ``rect`` (canvas map coordinates)."""
        to_canvas = self._to_canvas()
        return [
            unit_id
            for unit_id, (lon, lat, _size) in self.unit_positions.items()
            if rect.contains(to_canvas.transform(QgsPointXY(lon, lat)))
        ]

    def preview_positions(self, positions: dict[str, list[float]]) -> None:
        """Draw units at temporary positions while they are dragged, as sprites following
        the pointer with no map redraw; the layer keeps them where they were until the
        drop. The next refresh draws the store's positions again."""
        self._show_selection(moved=positions)

    def preview_rotation(self, headings: dict[str, float]) -> None:
        self._show_selection(turned={unit_id: float(heading) for unit_id, heading in headings.items()})

    def zoom_to_units(self, unit_ids: list) -> None:
        """Zoom to the units' current positions: one unit to about web-map zoom 15, like
        ORBAT Mapper, several to fit them all."""
        points = self._locations(unit_ids)
        if not points:
            return
        canvas = self.iface.mapCanvas()
        transform = self._to_canvas()
        if len(points) == 1:
            canvas.setCenter(transform.transform(QgsPointXY(points[0][0], points[0][1])))
            # unitZoomTarget: never zoom out, and only zoom in when the map is so far out
            # that the unit is hard to see.
            if map_zoom(canvas) < UNIT_PAN_ONLY_ZOOM:
                canvas.zoomScale(ZOOM_15_SCALE)
        else:
            lons, lats = [p[0] for p in points], [p[1] for p in points]
            extent = transform.transformBoundingBox(QgsRectangle(min(lons), min(lats), max(lons), max(lats)))
            canvas.setExtent(extent.buffered(max(extent.width(), extent.height()) * 0.1))
            # Several units are fitted, no closer than zoom 15.
            if canvas.scale() < ZOOM_15_SCALE:
                canvas.zoomScale(ZOOM_15_SCALE)
        canvas.refresh()

    def show_event_location(self, event: dict) -> None:
        """flyToEventLocation: the map moved to where a scenario event points, when it
        points somewhere. A fixed shape is fitted, no closer than its ``maxZoom`` when
        it gives one; units and map items are framed where they are now, with a margin
        and no closer than zoom 15 unless told otherwise. Missing units and items are
        skipped."""
        where = event.get("where") or {}
        kind = where.get("type")
        positions: list = []
        max_zoom = where.get("maxZoom")
        if kind == "geometry":
            positions = feature_layers.positions(where.get("geometry"))
        elif kind in ("units", "items"):
            positions = [location[:2] for location in self._locations(where.get("units") or [])]
            items = self.session.store.state.layer_item_map
            bounds = feature_layers.feature_bounds([items[f] for f in where.get("features") or [] if f in items])
            if bounds is not None:
                positions += [[bounds[0], bounds[1]], [bounds[2], bounds[3]]]
            if max_zoom is None:
                max_zoom = EVENT_LOCATION_MAX_ZOOM
        if not positions:
            return
        canvas = self.iface.mapCanvas()
        transform = self._to_canvas()
        lons, lats = [p[0] for p in positions], [p[1] for p in positions]
        if min(lons) == max(lons) and min(lats) == max(lats):
            canvas.setCenter(transform.transform(QgsPointXY(lons[0], lats[0])))
            canvas.zoomScale(_scale_at_zoom(max_zoom if max_zoom is not None else EVENT_LOCATION_MAX_ZOOM))
        else:
            extent = transform.transformBoundingBox(QgsRectangle(min(lons), min(lats), max(lons), max(lats)))
            canvas.setExtent(extent)
            if kind != "geometry":
                # The web app's 50 px around units and items.
                canvas.setExtent(extent.buffered(EVENT_LOCATION_PADDING_PX * canvas.mapUnitsPerPixel()))
            if max_zoom is not None and canvas.scale() < _scale_at_zoom(max_zoom):
                canvas.zoomScale(_scale_at_zoom(max_zoom))
        canvas.refresh()

    def show_place(self, coordinates: list[float], extent: list[float] | None) -> None:
        """The search palette's place: the map fitted to its extent but no closer than
        web-map zoom 15, else centred on it at zoom 15 (MapLibre's fitBounds and
        animateView as onPlaceSelect calls them)."""
        canvas = self.iface.mapCanvas()
        transform = self._to_canvas()
        if extent:
            west, south, east, north = extent
            canvas.setExtent(transform.transformBoundingBox(QgsRectangle(west, south, east, north)))
            if canvas.scale() < ZOOM_15_SCALE:
                canvas.zoomScale(ZOOM_15_SCALE)
        else:
            canvas.setCenter(transform.transform(QgsPointXY(coordinates[0], coordinates[1])))
            canvas.zoomScale(ZOOM_15_SCALE)
        canvas.refresh()

    def _locations(self, unit_ids: list) -> list[list[float]]:
        unit_map = self.session.store.state.unit_map
        return [
            unit_map[u]["_state"]["location"]
            for u in unit_ids
            if u in unit_map and (unit_map[u].get("_state") or {}).get("location")
        ]

    def pan_to_units(self, unit_ids: list) -> None:
        """Centre the map on the units without changing the scale."""
        points = self._locations(unit_ids)
        if not points:
            return
        lon = sum(p[0] for p in points) / len(points)
        lat = sum(p[1] for p in points) / len(points)
        canvas = self.iface.mapCanvas()
        canvas.setCenter(self._to_canvas().transform(QgsPointXY(lon, lat)))
        canvas.refresh()

    def zoom_to_features(self, feature_ids: list) -> None:
        """Fit the features as they are now; a single point to about web-map zoom 15, as
        for units."""
        items = self.session.store.state.layer_item_map
        bounds = feature_layers.feature_bounds([items[f] for f in feature_ids if f in items])
        if bounds is None:
            return
        canvas = self.iface.mapCanvas()
        transform = self._to_canvas()
        west, south, east, north = bounds
        if west == east and south == north:
            canvas.setCenter(transform.transform(QgsPointXY(west, south)))
            canvas.zoomScale(ZOOM_15_SCALE)
        else:
            extent = transform.transformBoundingBox(QgsRectangle(west, south, east, north))
            canvas.setExtent(extent.buffered(max(extent.width(), extent.height()) * 0.1))
        canvas.refresh()

    def pan_to_features(self, feature_ids: list) -> None:
        """Centre the map on the features without changing the scale."""
        items = self.session.store.state.layer_item_map
        bounds = feature_layers.feature_bounds([items[f] for f in feature_ids if f in items])
        if bounds is None:
            return
        west, south, east, north = bounds
        canvas = self.iface.mapCanvas()
        canvas.setCenter(self._to_canvas().transform(QgsPointXY((west + east) / 2, (south + north) / 2)))
        canvas.refresh()

    def zoom_to_scenario(self) -> None:
        """The web app's first view of a scenario: its bounding box, fitted as MapLibre's
        fitBounds fits it. Without one, every unit that has a position now, where the web
        app only centres on them at the zoom it had."""
        box = self.session.store.state.bounding_box
        canvas = self.iface.mapCanvas()
        if box and len(box) == 4:
            extent = self._to_canvas().transformBoundingBox(QgsRectangle(*box))
            size = canvas.mapSettings().outputSize()
            pad = 2 * FIT_PADDING_PX
            per_pixel = max(extent.width() / max(size.width() - pad, 1), extent.height() / max(size.height() - pad, 1))
            canvas.setExtent(
                QgsRectangle.fromCenterAndSize(extent.center(), per_pixel * size.width(), per_pixel * size.height())
            )
            if map_zoom(canvas) > FIT_MAX_ZOOM:
                view = constrained_view(_bounds(canvas.extent()), map_zoom(canvas), max_zoom=FIT_MAX_ZOOM)
                canvas.setExtent(QgsRectangle(*view))
        elif self.units_layer is not None and self.units_layer.featureCount():
            extent = self.units_layer.extent()
            transform = canvas.mapSettings().layerTransform(self.units_layer)
            if transform is not None:
                extent = transform.transformBoundingBox(extent)
            canvas.setExtent(extent.buffered(max(extent.width(), extent.height()) * 0.05 or 1000))
        elif canvas.extent().isEmpty():
            # Nothing to fit and the canvas has no view yet, as in a fresh QGIS 4 project:
            # left alone it would draw at 1:1 around the origin, a blank map.
            canvas.zoomToFullExtent()
        else:
            return
        canvas.refresh()

    def _constrain_view(self) -> None:
        """Hold the map within the scenario's view constraints, its zoom range and max
        extent, as the web app's setMinZoom, setMaxZoom and setMaxBounds hold MapLibre."""
        store = self.session.store
        if store is None or self._constraining:
            return
        settings = store.state.map_settings
        box = settings.get("maxExtent")
        if settings.get("minZoom") is None and settings.get("maxZoom") is None and not box:
            return
        canvas = self.iface.mapCanvas()
        view = _bounds(canvas.extent())
        bounds = _bounds(self._to_canvas().transformBoundingBox(QgsRectangle(*box))) if box else None
        fixed = constrained_view(view, map_zoom(canvas), settings.get("minZoom"), settings.get("maxZoom"), bounds)
        tolerance = (view[2] - view[0]) * 1e-6
        if all(abs(a - b) <= tolerance for a, b in zip(view, fixed)):
            return
        # Setting the extent emits extentsChanged again, which finds nothing to do.
        self._constraining = True
        canvas.setExtent(QgsRectangle(*fixed))
        self._constraining = False
        canvas.refresh()


class _MapClock(QWidget):
    """The scenario time over the map's top-left corner, like ORBAT Mapper's clock: bold
    monospace in light grey with a dark halo, so it reads over dark and light maps. The
    text changes on every playback frame, so each glyph's halo and face are drawn once
    and blitted: stroking the whole text's outline each frame cost as much as the frame."""

    GLYPH_PAD = 3

    def __init__(self, canvas, message_bar=None) -> None:
        super().__init__(canvas)
        self._canvas = canvas
        self._message_bar = message_bar
        self._font = QFont("monospace")
        self._font.setStyleHint(QFont.StyleHint.Monospace)
        self._font.setPixelSize(24)
        self._font.setBold(True)
        self._text = ""
        self._glyphs: dict[str, tuple[QPixmap, QPixmap, int]] = {}
        # Asked once: any question about a font waits on Qt's one font lock, which a
        # render thread labelling a vector-tile base map keeps for 200 ms at a time, and
        # asking on every move of the clock stalled playback that long at every redraw.
        self._line_height = QFontMetrics(self._font).height()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.move(44, 8)
        self.hide()

    def show_time(self, text: str) -> None:
        if text == self._text and self.isVisible():
            return
        self._text = text
        self.resize(sum(self._glyph(char)[2] for char in text) + 8, self._line_height + 8)
        if not self.isVisible():
            self.show()
            self.raise_()
        self.place()
        self.update()

    def place(self) -> None:
        """Under QGIS's message bar when it shows, which lies over the map's top: the
        clock stays in sight, and its repaint on every frame of playback does not have
        the bar repaint its text with it, which waits on the font lock while the map
        renders (font_lock.py)."""
        top = 8 + covered_top(self._canvas, self._message_bar)
        if top != self.y():
            self.move(44, top)

    def _glyph(self, char: str) -> tuple[QPixmap, QPixmap, int]:
        """(halo, face, advance) of one character."""
        hit = self._glyphs.get(char)
        if hit is None:
            metrics = QFontMetrics(self._font)
            advance = metrics.horizontalAdvance(char)
            pad, ratio = self.GLYPH_PAD, self.devicePixelRatioF()
            path = QPainterPath()
            path.addText(pad, pad + metrics.ascent(), self._font, char)
            halo = QPen(QColor(0, 0, 0, 190), 4)
            halo.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            layers = []
            for outline in (True, False):
                picture = QPixmap(
                    max(1, round((advance + 2 * pad) * ratio)), max(1, round((metrics.height() + 2 * pad) * ratio))
                )
                picture.setDevicePixelRatio(ratio)
                picture.fill(Qt.GlobalColor.transparent)
                painter = QPainter(picture)
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                if outline:
                    painter.strokePath(path, halo)
                else:
                    painter.fillPath(path, QColor("#f3f4f6"))
                painter.end()
                layers.append(picture)
            hit = self._glyphs[char] = (layers[0], layers[1], advance)
        return hit

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        top = 4 - self.GLYPH_PAD
        # Every halo first, then every face, so a halo never covers its neighbour's face.
        for layer in (0, 1):
            x = 4 - self.GLYPH_PAD
            for char in self._text:
                glyph = self._glyph(char)
                painter.drawPixmap(QPointF(x, top), glyph[layer])
                x += glyph[2]
        painter.end()
