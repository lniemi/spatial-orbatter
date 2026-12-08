"""Layer fields that every supported QGIS accepts without a deprecation warning."""

from qgis.core import QgsField
from qgis.PyQt.QtCore import QMetaType, QVariant

# QGIS 3.38 deprecated QgsField(name, QVariant.Type) for QMetaType.Type, which older
# releases do not take; QGIS 4 maps the QVariant names itself.
_META_TYPES = {}
if hasattr(QMetaType, "Type") and hasattr(QMetaType.Type, "QString"):
    for _variant, _meta in (
        ("String", "QString"),
        ("Int", "Int"),
        ("LongLong", "LongLong"),
        ("Double", "Double"),
        ("Bool", "Bool"),
        ("DateTime", "QDateTime"),
    ):
        _META_TYPES[getattr(QVariant, _variant)] = getattr(QMetaType.Type, _meta)


def make_field(name: str, kind, *args, **kwargs) -> QgsField:
    """``QgsField(name, kind, ...)`` with ``kind`` given as a ``QVariant`` type."""
    try:
        return QgsField(name, _META_TYPES.get(kind, kind), *args, **kwargs)
    except TypeError:  # a QGIS whose QgsField takes only the QVariant type
        return QgsField(name, kind, *args, **kwargs)
