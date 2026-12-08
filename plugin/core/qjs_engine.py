"""QGIS-native JavaScript engine backend for milsymbol — the plugin's symbol engine.

Qt ships its own ECMAScript engine, ``QJSEngine``, *inside* QGIS (under Program Files).
Unlike a native engine installed into the user profile it is not subject to Group Policy /
AppLocker blocks, and it needs no per-platform binaries — the vendored pure-JS bundles in
``plugin/resources/js`` are all it requires.

milsymbol.js was verified to run in a bare ECMAScript engine (no DOM/canvas/Node) and to
use only ES2016 syntax, so it runs in QJSEngine on both Qt5 (QGIS 3.x) and Qt6 (QGIS 4.x).
This module never raises on construction — callers inspect ``available``.
"""

from __future__ import annotations

import json
import os
from typing import Optional, Sequence

from plugin.utils.debug_logger import log_error, log_info, log_warning

# milsymbol's UMD bundle prints a banner via console.info at load; QJSEngine has no console
# by default, so inject a no-op one first. Version-agnostic (works on Qt5 and Qt6).
_CONSOLE_SHIM = (
    "var console = { log:function(){}, info:function(){}, warn:function(){}, error:function(){}, debug:function(){} };"
)

# convert-symbology uses Object.fromEntries (ES2019) and String.prototype.replaceAll
# (ES2021). Qt 5.15's QJSEngine has no replaceAll, so without the polyfill every letter
# SIDC conversion fails. control-measures also calls flat, flatMap, at, findLast,
# Object.hasOwn, structuredClone and globalThis, none of which Qt 5.15 has. Polyfilling
# is cheap and harmless where the native ones exist.
_POLYFILL_SHIM = (
    "var globalThis = this;"
    " if (!Object.fromEntries) { Object.fromEntries = function (entries) {"
    " var obj = {}; Array.from(entries).forEach(function (e) { obj[e[0]] = e[1]; }); return obj; }; }"
    " if (!String.prototype.replaceAll) { String.prototype.replaceAll = function (search, replacement) {"
    " var pattern = Object.prototype.toString.call(search) === '[object RegExp]' ? search"
    " : new RegExp(String(search).replace(/[.*+?^${}()|[\\]\\\\]/g, '\\\\$&'), 'g');"
    " return this.replace(pattern, replacement); }; }"
    " function _define(proto, name, fn) { if (!proto[name]) {"
    " Object.defineProperty(proto, name, { configurable: true, writable: true, value: fn }); } }"
    " _define(Array.prototype, 'flat', function (depth) {"
    " var out = []; (function walk(a, d) { for (var i = 0; i < a.length; i++) { if (!(i in a)) continue;"
    " if (Array.isArray(a[i]) && d > 0) walk(a[i], d - 1); else out.push(a[i]); } })"
    "(this, depth === undefined ? 1 : Number(depth)); return out; });"
    " _define(Array.prototype, 'flatMap', function (fn, self) { return this.map(fn, self).flat(1); });"
    " _define(Array.prototype, 'at', function (n) { n = Math.trunc(n) || 0; if (n < 0) n += this.length;"
    " return n < 0 || n >= this.length ? undefined : this[n]; });"
    " _define(String.prototype, 'at', function (n) { n = Math.trunc(n) || 0; if (n < 0) n += this.length;"
    " return n < 0 || n >= this.length ? undefined : this.charAt(n); });"
    " _define(Array.prototype, 'findLast', function (fn, self) {"
    " for (var i = this.length - 1; i >= 0; i--) { if (fn.call(self, this[i], i, this)) return this[i]; }"
    " return undefined; });"
    " if (!Object.hasOwn) { Object.hasOwn = function (object, key) {"
    " return Object.prototype.hasOwnProperty.call(object, key); }; }"
    " if (typeof structuredClone === 'undefined') { var structuredClone = function (value) {"
    " return value === undefined ? undefined : JSON.parse(JSON.stringify(value)); }; }"
)


def js_dir() -> str:
    """Directory holding the vendored pure-JS bundles (``plugin/resources/js``)."""
    core_dir = os.path.dirname(__file__)
    plugin_dir = os.path.dirname(core_dir)
    return os.path.join(plugin_dir, "resources", "js")


class _JsObj(dict):
    """A ``dict`` that also allows attribute access (``obj.x`` as well as ``obj["x"]``).

    QJSEngine data is delivered to Python via ``JSON.stringify`` + ``json.loads``, which
    yields plain dicts. Parts of the plugin (notably the search service) read the symbol
    data with attribute access — e.g. ``symbol_data.mainIcon`` — so parsed objects are
    wrapped in this class.
    """

    def __getattr__(self, name: str):
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


class QtJsEngine:
    """Run milsymbol.js inside Qt's ``QJSEngine``. Construction never raises.

    After construction, check :attr:`available`; if False, :attr:`error` explains why.
    """

    def __init__(self) -> None:
        self.available: bool = False
        self.error: Optional[str] = None
        self.qt_version: Optional[str] = None
        self.qjs_source: Optional[str] = None
        self.milsymbol_loaded: bool = False
        self.milstandard_loaded: bool = False
        self.convert_symbology_loaded: bool = False
        self.control_measures_loaded: bool = False
        self._control_measures_failed = False
        self.milsymbol_version: Optional[str] = None
        self._engine = None
        self._initialize()

    def _resolve_qjsengine(self):
        """Locate the ``QJSEngine`` class, trying several import paths.

        ``QJSEngine`` lives in Qt's QtQml module. QGIS's ``qgis.PyQt`` compatibility
        shim does NOT always expose a QtQml passthrough — many builds ship no
        ``qgis.PyQt.QtQml`` at all — so if that fails, import QtQml *directly* from the
        matching PyQt binding. The engine's native library (``Qt*Qml``) loads from the
        QGIS install directory, so it is not subject to Group Policy blocks on the
        user-profile plugin folder. Returns ``(QJSEngine_or_None, errors)``.
        """
        import importlib

        try:
            qt_major = int(str(self.qt_version).split(".", 1)[0])
        except Exception:
            qt_major = 5
        direct_binding = "PyQt6.QtQml" if qt_major >= 6 else "PyQt5.QtQml"
        candidates = ("qgis.PyQt.QtQml", direct_binding)
        log_info(f"QtJsEngine: locating QJSEngine (Qt major={qt_major}); trying {list(candidates)}")

        errors = []
        for modpath in candidates:
            try:
                cls = importlib.import_module(modpath).QJSEngine
                self.qjs_source = modpath
                log_info(f"QtJsEngine: QJSEngine imported from {modpath}")
                return cls, errors
            except Exception as exc:
                # Not a warning: many builds have no qgis.PyQt.QtQml and the next one works.
                log_info(f"QtJsEngine: import of {modpath} failed: {exc!r}")
                errors.append(f"{modpath} -> {exc}")
        return None, errors

    def _initialize(self) -> None:
        # Distinctive banner so the QGIS log makes the running build obvious.
        log_info(f"QtJsEngine: init starting; js_dir={js_dir()}")

        # QT_VERSION_STR comes from the same shim the rest of the plugin uses; this
        # import is known-good because the plugin has already loaded by this point.
        try:
            from qgis.PyQt.QtCore import QT_VERSION_STR

            self.qt_version = QT_VERSION_STR
            log_info(f"QtJsEngine: Qt version = {self.qt_version}")
        except Exception as exc:
            self.error = f"Could not read Qt version (qgis.PyQt.QtCore): {exc}"
            log_warning(self.error)
            return

        QJSEngine, import_errors = self._resolve_qjsengine()
        if QJSEngine is None:
            self.error = "QJSEngine (Qt QtQml) could not be imported: " + " ; ".join(import_errors)
            log_warning(self.error)
            return

        try:
            engine = QJSEngine()
            engine.evaluate(_CONSOLE_SHIM)
            engine.evaluate(_POLYFILL_SHIM)

            for filename, attr, label in (
                ("milsymbol.js", "milsymbol_loaded", "milsymbol"),
                ("milstandard.js", "milstandard_loaded", "milstandard-e"),
            ):
                path = os.path.join(js_dir(), filename)
                if not os.path.isfile(path):
                    self.error = f"Bundled JS missing: {path}"
                    log_warning(self.error)
                    return
                size = os.path.getsize(path)
                log_info(f"QtJsEngine: evaluating {filename} ({size} bytes)")
                with open(path, encoding="utf-8") as fh:
                    result = engine.evaluate(fh.read(), path)
                if result.isError():
                    self.error = f"{label} failed to evaluate in QJSEngine: {result.toString()}"
                    log_error(self.error)
                    return
                setattr(self, attr, True)
                log_info(f"QtJsEngine: {label} loaded OK")

            check = engine.evaluate("typeof ms !== 'undefined' && typeof ms.Symbol === 'function'")
            if not check.toBool():
                self.error = "milsymbol global 'ms' not found after evaluating the bundle"
                log_error(self.error)
                return
            self.milsymbol_version = engine.evaluate("String(ms.version)").toString()
            log_info(f"QtJsEngine: milsymbol {self.milsymbol_version}")

            # convert-symbology (legacy letter SIDC <-> 20-digit conversion, the same
            # library ORBAT Mapper uses). Loading is deliberately NON-fatal: a failure
            # here must never take the whole symbol engine down.
            convert_path = os.path.join(js_dir(), "convert-symbology.umd.cjs")
            try:
                if os.path.isfile(convert_path):
                    with open(convert_path, encoding="utf-8") as fh:
                        result = engine.evaluate(fh.read(), convert_path)
                    if result.isError():
                        log_warning(f"convert-symbology failed to evaluate (non-fatal): {result.toString()}")
                    else:
                        check = engine.evaluate(
                            "typeof ConvertSymbology !== 'undefined'"
                            " && typeof ConvertSymbology.convertLetterSidc2NumberSidc === 'function'"
                        )
                        self.convert_symbology_loaded = bool(check.toBool())
                        if self.convert_symbology_loaded:
                            log_info("QtJsEngine: convert-symbology loaded OK")
                        else:
                            log_warning("convert-symbology evaluated but global not found (non-fatal)")
                else:
                    log_warning(f"convert-symbology bundle missing (non-fatal): {convert_path}")
            except Exception as exc:
                log_warning(f"convert-symbology load failed (non-fatal): {exc}")

            self._engine = engine
            self.available = True
            log_info(f"QtJsEngine: READY (Qt {self.qt_version} via {self.qjs_source})")
        except Exception as exc:
            self.error = f"QJSEngine initialization failed: {exc}"
            log_error(self.error)

    def generate_svg(self, sidc: str, options: Optional[dict] = None, style: Optional[dict] = None) -> Optional[str]:
        """Return milsymbol SVG for ``sidc``, or None on failure.

        Evaluates ``new ms.Symbol(sidc, options, style)``: milsymbol merges the extra
        option objects, so ``options`` and ``style`` are both forwarded.
        """
        if not self.available or self._engine is None:
            return None
        # Build the JS call by concatenation (the template contains milsymbol's own
        # JS braces, so an f-string/%-format would be awkward). Args are JSON-encoded.
        sidc_js = json.dumps(sidc)
        options_js = json.dumps(options or {})
        style_js = json.dumps(style or {})
        expr = (
            "(function(){ try { return new ms.Symbol("
            + sidc_js
            + ", "
            + options_js
            + ", "
            + style_js
            + ").asSVG(); } catch(e){ return 'MILSYMBOL_ERROR:' + e; } })()"
        )
        result = self._engine.evaluate(expr)
        if result.isError():
            log_error(f"QJSEngine eval error: {result.toString()}")
            return None
        svg = result.toString()
        if svg.startswith("MILSYMBOL_ERROR:"):
            log_error(svg)
            return None
        return svg

    def generate_svg_geometry(
        self,
        sidc: str,
        options: Optional[dict] = None,
        style: Optional[dict] = None,
        amplifier_keys: Optional[Sequence[str]] = None,
    ) -> Optional[dict]:
        """SVG plus the geometry needed to place and scale it.

        Returns ``{svg, width, height, anchorX, anchorY, octagonX, octagonY,
        plainWidth, plainAnchorX}`` where the ``plain*`` values describe the same symbol
        with every text amplifier stripped. That reference is what makes the
        rendered frame independent of the amplifiers: milsymbol keeps the frame
        at its natural size and simply grows the canvas around it, so the ratio
        of the two canvases is exactly the compensation QGIS needs.

        Both symbols are built in one evaluation to keep this to a single
        round trip through the JS engine.
        """
        if not self.available or self._engine is None:
            return None
        expr = (
            "(function(){ try {"
            "  var o = " + json.dumps(options or {}) + ";"
            "  var st = " + json.dumps(style or {}) + ";"
            "  var amp = " + json.dumps(list(amplifier_keys or ())) + ";"
            "  var s = new ms.Symbol(" + json.dumps(sidc) + ", o, st);"
            "  var sz = s.getSize(), an = s.getAnchor(), oc = s.getOctagonAnchor();"
            "  var po = {}; for (var k in o) { if (amp.indexOf(k) < 0) { po[k] = o[k]; } }"
            "  var p = new ms.Symbol(" + json.dumps(sidc) + ", po, st);"
            "  var psz = p.getSize(), pan = p.getAnchor();"
            "  return {svg: s.asSVG(), width: sz.width, height: sz.height,"
            "          anchorX: an.x, anchorY: an.y, octagonX: oc.x, octagonY: oc.y,"
            "          plainWidth: psz.width, plainAnchorX: pan.x};"
            "} catch(e){ return {error: '' + e}; } })()"
        )
        result = self._eval_json(expr)
        if result is None:
            return None
        error = result.get("error") if hasattr(result, "get") else None
        if error:
            log_error(f"MILSYMBOL_ERROR: {error}")
            return None
        return result

    def _eval_json(self, js_expr: str):
        """Evaluate ``js_expr`` (which must yield a JSON-serializable value) and return
        the parsed Python value, or None on error.

        Dicts come back as :class:`_JsObj` so that both ``obj["x"]`` and ``obj.x`` work
        (e.g. the search service reads ``symbol_data.mainIcon``).
        """
        if not self.available or self._engine is None:
            return None
        expr = "(function(){ try { return JSON.stringify(" + js_expr + "); } catch(e){ return null; } })()"
        result = self._engine.evaluate(expr)
        if result.isError():
            log_error(f"QJSEngine eval error: {result.toString()}")
            return None
        if result.isNull() or result.isUndefined():
            return None
        try:
            return json.loads(result.toString(), object_hook=_JsObj)
        except Exception as exc:
            log_error(f"QJSEngine JSON parse failed: {exc}")
            return None

    def get_symbol_set_data(self, symbol_set_code: str):
        """Full ``ms2525e[symbol_set_code]`` record (entities + modifiers), or None."""
        code_js = json.dumps(symbol_set_code)
        return self._eval_json("milstd2525.ms2525e[" + code_js + "]")

    def get_main_icon_codes(self, symbol_set_code: str) -> list:
        """List of main-icon entries for a symbol set (empty list if none)."""
        code_js = json.dumps(symbol_set_code)
        data = self._eval_json("(milstd2525.ms2525e[" + code_js + "]||{}).mainIcon || []")
        return data or []

    def get_modifier_codes(self, symbol_set_code: str) -> dict:
        """``{modifier1: [...], modifier2: [...]}`` for a symbol set (empty dict if none)."""
        code_js = json.dumps(symbol_set_code)
        data = self._eval_json(
            "(function(d){ d = d || {}; return {modifier1: d.modifier1, modifier2: d.modifier2}; })"
            "(milstd2525.ms2525e[" + code_js + "])"
        )
        return data or {}

    # ---- legacy letter SIDC conversion (convert-symbology) -----------------

    def convert_letter_sidc(self, letter_sidc: str) -> Optional[dict]:
        """Convert a 2525C/APP-6C letter SIDC to a 20-digit 2525D/APP-6D code.

        Returns ``{"sidc": str, "success": bool, "match": "exact"|"partial"|"closest"|"failed"}``
        (the library's own honesty signal — surface ``match`` to the user for
        anything below "exact"), or None when the converter is unavailable.
        """
        if not self.convert_symbology_loaded:
            return None
        return self._converted("convertLetterSidc2NumberSidc", str(letter_sidc))

    def convert_number_sidc(self, number_sidc: str) -> Optional[dict]:
        """Convert a 20-digit 2525D/APP-6D SIDC to a 2525C/APP-6C letter code.

        Same result shape as :meth:`convert_letter_sidc`; conversion down to the
        letter standard is not always possible — check ``match``.
        """
        if not self.convert_symbology_loaded:
            return None
        return self._converted("convertNumberSidc2LetterSidc", str(number_sidc))

    def _converted(self, function: str, sidc: str) -> Optional[dict]:
        """A conversion by convert-symbology, remembered per code: an export or import
        asks once per unit, 3 ms each in the engine, and units share few codes."""
        cache = self.__dict__.setdefault("_conversions", {})
        key = (function, sidc)
        if key not in cache:
            cache[key] = self._eval_json(f"ConvertSymbology.{function}({json.dumps(sidc)})")
        result = cache[key]
        return dict(result) if isinstance(result, dict) else result

    # ---- tactical graphics (@orbat-mapper/control-measures) -----------------

    def _control_measures(self) -> bool:
        """Load the control-measures bundle on first use. Scenarios without tactical
        graphics never pay for its 300 kB, and a failure leaves units untouched."""
        if self.control_measures_loaded or self._control_measures_failed or self._engine is None:
            return self.control_measures_loaded
        for filename in ("control-measures.js", "control-measures-host.js"):
            path = os.path.join(js_dir(), filename)
            with open(path, encoding="utf-8") as fh:
                result = self._engine.evaluate(fh.read(), path)
            if result.isError():
                log_error(f"{filename} failed to evaluate in QJSEngine: {result.toString()}")
                self._control_measures_failed = True
                return False
        self.control_measures_loaded = True
        return True

    #: What control-measures-host.js answers.
    CONTROL_MEASURE_HOST_FUNCTIONS = frozenset(
        {
            "panel",
            "switchSize",
            "preview",
            "previewPatterns",
            "drawRule",
            "derive",
            "guidePoints",
            "constrain",
            "roundPoints",
            "commitMeasure",
            "bakeToGround",
            "sizeAnchor",
            "editRule",
            "optionHandles",
            "dragOptionHandle",
            "transformPoints",
            "freezeOrientation",
            "boxTransformOptions",
            "canReverse",
            "reverse",
        }
    )

    def control_measure_host(self, function: str, *args):
        """``ControlMeasuresHost.<function>(*args)``, JSON in and out, or None when it
        cannot run or throws."""
        if function not in self.CONTROL_MEASURE_HOST_FUNCTIONS:
            raise ValueError(f"not a control-measures host function: {function}")
        if not self._control_measures():
            return None
        return self._eval_json(f"ControlMeasuresHost.{function}(" + ", ".join(json.dumps(a) for a in args) + ")")

    def control_measure_catalog(self) -> list:
        """Every kind's metadata, in the library's order. The ``visibleWhen`` functions
        do not survive JSON; control_measure_host's "panel" answers for them."""
        if not self._control_measures():
            return []
        return self._eval_json("ControlMeasures.listControlMeasureMetadata()") or []

    def control_measure_fill_patterns(self) -> dict:
        """FILL_PATTERN_DEFINITIONS: each fill pattern's tile as drawing commands."""
        if not self._control_measures():
            return {}
        return self._eval_json("ControlMeasures.FILL_PATTERN_DEFINITIONS") or {}

    def control_measure_defaults(self, kind: str) -> dict:
        if not self._control_measures():
            return {}
        return self._eval_json("ControlMeasures.getDefaultOptions(" + json.dumps(kind) + ")") or {}

    def render_control_measure(self, measure: dict, options: Optional[dict] = None) -> Optional[dict]:
        """``renderControlMeasure(measure, options)``: a FeatureCollection of the
        measure's parts, or None with the library's error logged."""
        if not self._control_measures():
            return None
        expr = (
            "(function(){ try { return JSON.stringify(ControlMeasures.renderControlMeasure("
            + json.dumps(measure)
            + ", "
            + json.dumps(options or {})
            + ")); } catch(e){ return 'CONTROL_MEASURE_ERROR:' + e; } })()"
        )
        result = self._engine.evaluate(expr)
        text = result.toString()
        if result.isError() or text.startswith("CONTROL_MEASURE_ERROR:"):
            log_error(f"{measure.get('kind')}: {text}")
            return None
        return json.loads(text)

    def diagnostics(self) -> dict:
        """Machine-readable status for the test UI."""
        return {
            "available": self.available,
            "qt_version": self.qt_version,
            "qjs_source": self.qjs_source,
            "milsymbol_loaded": self.milsymbol_loaded,
            "milstandard_loaded": self.milstandard_loaded,
            "convert_symbology_loaded": self.convert_symbology_loaded,
            "error": self.error,
        }
