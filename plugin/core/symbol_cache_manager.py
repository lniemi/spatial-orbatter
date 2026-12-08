# plugin/symbol_cache_manager.py
import hashlib
import os
from typing import Any, Dict, Optional

from qgis.PyQt.QtCore import QObject, pyqtSignal

from plugin.utils.debug_logger import log_error, log_info, log_warning, trace_call, trace_return


class SymbolCacheManager(QObject):
    """Simple file-based symbol cache manager"""

    cacheStatsUpdated = pyqtSignal(dict)

    def __init__(self, cache_dir: str = None):
        super().__init__()
        trace_call("SymbolCacheManager.__init__")

        self.cache_dir = cache_dir or os.path.join(os.path.expanduser("~"), ".qgis_symbols", "svg_symbols")
        os.makedirs(self.cache_dir, exist_ok=True)

        self.stats = {"hits": 0, "misses": 0, "stored": 0, "errors": 0}

        log_info("Initialized file-based symbol cache", cache_dir=self.cache_dir)
        trace_return("SymbolCacheManager.__init__")

    def _get_cache_key(self, sidc: str, options: Dict[str, Any]) -> str:
        """Generate unique cache key from SIDC and options"""
        # Sort options for consistent ordering
        sorted_options = sorted(options.items())
        unique_str = sidc + str(sorted_options)
        return hashlib.md5(unique_str.encode("utf-8"), usedforsecurity=False).hexdigest()

    def _get_filepath(self, sidc: str, options: Dict[str, Any]) -> str:
        """Get file path for cached symbol"""
        cache_key = self._get_cache_key(sidc, options)
        return os.path.join(self.cache_dir, f"{cache_key}.svg")

    def get_symbol(self, sidc: str, options: Dict[str, Any]) -> Optional[str]:
        """Get cached symbol file path if exists"""
        filepath = self._get_filepath(sidc, options)

        # Counted, not logged: this is asked for every unit's symbol, and a line in QGIS's
        # message log is text laid out on the main thread, which waits on Qt's font lock
        # while the map renders (editor/font_lock.py): 80 ms of a playback frame.
        if os.path.exists(filepath):
            self.stats["hits"] += 1
            return filepath

        self.stats["misses"] += 1
        return None

    def store_symbol(self, sidc: str, options: Dict[str, Any], svg_content: str) -> str:
        """Store symbol to file and return path"""
        filepath = self._get_filepath(sidc, options)

        try:
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(svg_content)

            self.stats["stored"] += 1

            # Emit stats update
            self.cacheStatsUpdated.emit(self.get_statistics())

            return filepath

        except Exception as e:
            self.stats["errors"] += 1
            log_error(f"Failed to save symbol: {e}", sidc=sidc, path=filepath)
            raise

    def clear_cache(self):
        """Clear all cached symbols"""
        trace_call("clear_cache")

        count = 0
        errors = 0

        for filename in os.listdir(self.cache_dir):
            if filename.endswith(".svg"):
                try:
                    os.remove(os.path.join(self.cache_dir, filename))
                    count += 1
                except Exception as e:
                    errors += 1
                    log_warning("Failed to remove file", filename=filename, error=str(e))

        # Reset stats
        self.stats = {"hits": 0, "misses": 0, "stored": 0, "errors": 0}

        log_info("Cleared cache", files_removed=count, errors=errors)
        self.cacheStatsUpdated.emit(self.get_statistics())

        trace_return("clear_cache")

    def get_statistics(self) -> Dict[str, Any]:
        """Get cache statistics"""
        try:
            svg_files = [f for f in os.listdir(self.cache_dir) if f.endswith(".svg")]
            file_count = len(svg_files)

            total_size = sum(os.path.getsize(os.path.join(self.cache_dir, f)) for f in svg_files)

            # Calculate hit rate
            total_requests = self.stats["hits"] + self.stats["misses"]
            hit_rate = 0
            if total_requests > 0:
                hit_rate = (self.stats["hits"] / total_requests) * 100

            return {
                **self.stats,
                "file_count": file_count,
                "total_size_mb": total_size / (1024 * 1024),
                "cache_dir": self.cache_dir,
                "hit_rate": hit_rate,
            }
        except Exception as e:
            log_error(f"Error getting statistics: {e}")
            return self.stats

    def export_cache_for_project(self, export_dir: str):
        """Export cache for project sharing"""
        trace_call("export_cache_for_project", export_dir=export_dir)

        import shutil

        exported_files = []

        os.makedirs(export_dir, exist_ok=True)

        for filename in os.listdir(self.cache_dir):
            if filename.endswith(".svg"):
                src = os.path.join(self.cache_dir, filename)
                dst = os.path.join(export_dir, filename)
                try:
                    shutil.copy2(src, dst)
                    exported_files.append(filename)
                except Exception as e:
                    log_warning("Failed to export file", filename=filename, error=str(e))

        log_info("Exported cache", files=len(exported_files), to=export_dir)
        trace_return("export_cache_for_project", count=len(exported_files))

        return exported_files
