/* The editor's questions to @orbat-mapper/control-measures that take several calls or
   read its function-valued metadata, answered with JSON-safe values. Evaluated after
   control-measures.js by plugin/core/qjs_engine.py; written for Qt 5.15's ES2016. */
var ControlMeasuresHost = (function (cm, preview) {
  function effectiveOptions(kind, options) {
    return Object.assign({}, cm.getDefaultOptions(kind), options || {});
  }

  // ControlMeasureExtendedStyleSettings' isTransformBoxParameter: an option the
  // transform box already turns or scales, found by probing the box's own hook.
  function isTransformBoxParameter(kind, meta, effective, parameter) {
    if (parameter.type !== "number") return false;
    var probe = Object.assign({}, effective);
    var pair = (meta.sizePairs || []).filter(function (each) {
      return each.pixels === parameter.key || each.meters === parameter.key;
    })[0];
    if (pair) delete probe[parameter.key === pair.pixels ? pair.meters : pair.pixels];
    if (probe[parameter.key] === undefined) {
      probe[parameter.key] = parameter.min != null ? parameter.min : parameter.step != null ? parameter.step : 1;
    }
    var patch = cm.applyBoxTransformOptions(kind, probe, { scale: 1.1, rotationRadians: 0.1 });
    return Object.prototype.hasOwnProperty.call(patch || {}, parameter.key);
  }

  // What the Style and Amplifiers tabs need of a kind: the options in force, each
  // parameter with its role, tier and visibility, and each size pair resolved.
  function panel(kind, options) {
    var meta = cm.getControlMeasureMetadata(kind);
    var effective = effectiveOptions(kind, options);
    var folds = cm.foldsBoxTransformOptions(kind);
    return {
      effective: effective,
      params: (meta.params || []).map(function (parameter) {
        var described = JSON.parse(JSON.stringify(parameter));
        described.role = cm.resolveParameterSemanticRole(parameter);
        described.tier = cm.resolveParameterPresentationTier(parameter);
        described.visible = parameter.visibleWhen ? !!parameter.visibleWhen(effective) : true;
        described.transformBox = folds && isTransformBoxParameter(kind, meta, effective, parameter);
        return described;
      }),
      sizes: (meta.sizePairs || []).map(function (pair) {
        return { pair: pair, resolved: cm.resolveSizePair({ kind: kind, options: options || undefined, dimension: pair.id }) };
      })
    };
  }

  function switchSize(kind, dimension, options, unit, metresPerPixel) {
    return cm.switchSizePairUnit({
      kind: kind,
      dimension: dimension,
      options: options || undefined,
      unit: unit,
      constructionMetersPerCssPixel: metresPerPixel == null ? undefined : metresPerPixel
    });
  }

  // buildControlMeasurePreview with ControlMeasurePreview.vue's per-label figures.
  function previewOf(kind, dims, textAmplifiers, options, fallbackFontSize, maxFontSize) {
    var projected = preview.projectRenderToShapes(
      preview.renderRepresentative(kind, { textAmplifiers: textAmplifiers || undefined, options: options || undefined }),
      dims
    );
    function fontSize(shape) {
      var size = shape.heightPx != null ? shape.heightPx : fallbackFontSize != null ? fallbackFontSize : 14;
      return maxFontSize != null ? Math.min(size, maxFontSize) : size;
    }
    return {
      ok: projected.ok,
      viewBox: preview.viewBoxString(projected.shapes, dims, fontSize),
      shapes: projected.shapes.map(function (shape) {
        var described = JSON.parse(JSON.stringify(shape));
        if (shape.type === "text") {
          described.fontSize = fontSize(shape);
          described.transform = preview.svgTextTransform(shape) || null;
          described.backgroundWidth = preview.previewLabelBackgroundWidth(shape.text, described.fontSize);
        }
        return described;
      })
    };
  }

  // What a draw session needs of a kind's draw rule (tactical-draw's runFixedLengthDraw
  // and runVariableLengthDraw read the same fields).
  function drawRule(kind) {
    var meta = cm.getControlMeasureMetadata(kind);
    var rule = meta.rule || null;
    var min = meta.minCoordinates;
    var max = meta.maxCoordinates;
    var fixed = !!(rule && rule.canonicalPointCount !== undefined) ||
      (typeof min === "number" && typeof max === "number" && min === max);
    var guide = meta.geometry === "point" ? false : rule && rule.showGuide === true ? true : !fixed;
    return {
      fixed: fixed,
      geometry: meta.geometry,
      min: typeof min === "number" ? min : null,
      max: typeof max === "number" ? max : null,
      hasRule: !!rule,
      minimumUserPoints: rule && rule.minimumUserPoints != null ? rule.minimumUserPoints : null,
      minimumPreviewPoints: rule && rule.minimumPreviewPoints != null ? rule.minimumPreviewPoints : null,
      finishOnLastPointRepeat: !!(rule && rule.finishOnLastPointRepeat),
      trailingFixedSlots: (rule && rule.trailingFixedSlots) || 0,
      closedRing: !!(rule && rule.closedRing),
      guide: guide,
      constrains: !!(rule && rule.constrainAngles)
    };
  }

  function ruleOf(kind) {
    return cm.getControlMeasureMetadata(kind).rule || null;
  }

  function derive(kind, points) {
    var rule = ruleOf(kind);
    return rule ? rule.derive(points) : points;
  }

  function guidePoints(kind, points) {
    var rule = ruleOf(kind);
    return rule && rule.guidePoints ? rule.guidePoints(points) : points;
  }

  function constrain(kind, points, index) {
    var rule = ruleOf(kind);
    return rule && rule.constrainAngles ? rule.constrainAngles(points, index) : points;
  }

  function roundPoints(points) {
    return points.map(function (point) {
      return point.map(function (value) { return cm.roundToFixed(value, 6); });
    });
  }

  // tactical-draw's buildSnapshot for a "ground" size anchor: the points derived and
  // rounded when asked, the draw-time label size captured, the pixel-authored sizes
  // defaulted, and every pixel size baked to metres at the scale the draw ended at.
  function commitMeasure(kind, points, deriveFirst, options, metresPerPixel) {
    var meta = cm.getControlMeasureMetadata(kind);
    var finalPoints = deriveFirst ? roundPoints(derive(kind, points)) : points;
    var sized = Object.assign({}, options || {});
    if (meta.capturesLabelSize && typeof sized.labelSizePixels !== "number" && typeof sized.labelSize !== "number") {
      sized.labelSizePixels = 14;
    }
    (meta.sizePairs || []).forEach(function (spec) {
      if (spec.captureOnDraw || spec.defaultUnit !== "px") return;
      if (sized[spec.pixels] !== undefined || sized[spec.meters] !== undefined) return;
      var resolved = cm.resolveSizePair({ kind: kind, dimension: spec.id, options: sized });
      if (resolved.status === "resolved") sized[spec.pixels] = resolved.value;
    });
    return { controlPoints: finalPoints, options: bakeToGround(kind, sized, metresPerPixel) };
  }

  // bakePixelSizeToGround: every pixel size in metres at this scale, or the options as
  // they were when any size cannot be converted.
  function bakeToGround(kind, options, metresPerPixel) {
    var meta = cm.getControlMeasureMetadata(kind);
    var specs = (meta.sizePairs || []).filter(function (spec) { return options[spec.pixels] !== undefined; });
    if (!specs.length || metresPerPixel == null || !isFinite(metresPerPixel) || metresPerPixel <= 0) return options;
    var baked = options;
    for (var i = 0; i < specs.length; i++) {
      var result = cm.switchSizePairUnit({
        kind: kind, dimension: specs[i].id, options: baked, unit: "m", constructionMetersPerCssPixel: metresPerPixel
      });
      if (result.status !== "converted") return options;
      baked = result.options;
    }
    delete baked.metersPerPixel;
    return baked;
  }

  // getSizeAnchor: "screen" when the measure's sizes are in pixels, else "ground".
  function sizeAnchor(kind, options) {
    options = options || {};
    var screen = (cm.getControlMeasureMetadata(kind).sizePairs || []).some(function (spec) {
      if (options[spec.pixels] !== undefined) return true;
      if (options[spec.meters] !== undefined) return false;
      return !spec.captureOnDraw && spec.defaultUnit === "px";
    });
    return screen ? "screen" : "ground";
  }

  // What an edit session needs of a kind (tactical-draw's runEdit reads the same).
  function editRule(kind) {
    var meta = cm.getControlMeasureMetadata(kind);
    var rule = meta.rule || null;
    return {
      midpoints: !rule || rule.canonicalPointCount === undefined,
      hidden: (rule && rule.hiddenControlPointIndices) || [],
      trailingFixedSlots: (rule && rule.trailingFixedSlots) || 0,
      closedRing: !!(rule && rule.closedRing),
      minimumUserPoints: rule && rule.minimumUserPoints != null ? rule.minimumUserPoints : null,
      geometry: meta.geometry,
      guide: drawRule(kind).guide,
      folds: cm.foldsBoxTransformOptions(kind),
      constrains: !!(rule && rule.constrainAngles)
    };
  }

  function optionHandles(kind, points, options) {
    return cm.getControlMeasureOptionHandles(kind, points, options || {});
  }

  function dragOptionHandle(kind, points, options, handleId, position) {
    return cm.dragControlMeasureOptionHandle(kind, points, options || {}, handleId, position) || null;
  }

  function transformPoints(kind, previous, next, index) {
    var rule = ruleOf(kind);
    return rule ? rule.transform({ previous: previous, next: next, activePointIndex: index }) : next;
  }

  function freezeOrientation(kind, points, options) {
    return cm.freezeOrientationOptions(kind, points, options || {}) || null;
  }

  function boxTransformOptions(kind, options, scale, rotation) {
    return cm.applyBoxTransformOptions(kind, options || {}, { scale: scale, rotationRadians: rotation }) || null;
  }

  // Whether the kind has a direction to run the other way, and the control points
  // and options that do it (reverseControlMeasure), or null.
  function canReverse(kind) {
    return !!cm.canReverseControlMeasure && cm.canReverseControlMeasure(kind);
  }

  function reverse(kind, points, options) {
    return cm.reverseControlMeasure({ kind: kind, controlPoints: points, options: options || {} }) || null;
  }

  function previewPatterns() {
    return { patterns: preview.PREVIEW_FILL_PATTERNS, tile: preview.PREVIEW_PATTERN_TILE, dot: preview.PREVIEW_PATTERN_DOT_RADIUS };
  }

  return {
    panel: panel,
    switchSize: switchSize,
    preview: previewOf,
    previewPatterns: previewPatterns,
    drawRule: drawRule,
    derive: derive,
    guidePoints: guidePoints,
    constrain: constrain,
    roundPoints: roundPoints,
    commitMeasure: commitMeasure,
    bakeToGround: bakeToGround,
    sizeAnchor: sizeAnchor,
    editRule: editRule,
    optionHandles: optionHandles,
    dragOptionHandle: dragOptionHandle,
    transformPoints: transformPoints,
    freezeOrientation: freezeOrientation,
    boxTransformOptions: boxTransformOptions,
    canReverse: canReverse,
    reverse: reverse
  };
})(ControlMeasures, ControlMeasurePreview);
