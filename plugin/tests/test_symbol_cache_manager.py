# plugin/tests/test_symbol_cache_manager.py
"""
Test suite for Symbol Cache Manager functionality.
Tests caching, MD5 hashing, thread safety, and cache management.
"""

import os
import shutil
import tempfile
import threading
import time
from typing import Any, Dict
from unittest.mock import MagicMock, patch

import pytest

from plugin.core.symbol_cache_manager import SymbolCacheManager


class TestSymbolCacheManager:
    """Test suite for SymbolCacheManager functionality"""

    @pytest.fixture
    def temp_cache_dir(self):
        """Create a temporary cache directory for testing"""
        temp_dir = tempfile.mkdtemp(prefix="test_cache_")
        yield temp_dir
        # Cleanup
        if os.path.exists(temp_dir):
            shutil.rmtree(temp_dir)

    @pytest.fixture
    def cache_manager(self, temp_cache_dir):
        """Create a cache manager with temporary directory"""
        return SymbolCacheManager(cache_dir=temp_cache_dir)

    # ========== MD5 Hash Generation Tests ==========

    def test_hash_generation_consistency(self, cache_manager):
        """Test that MD5 hash generation is consistent for same inputs"""
        sidc = "30031000000000000000"
        options = {"size": 100, "fill": True}

        # Generate hash multiple times
        key1 = cache_manager._get_cache_key(sidc, options)
        key2 = cache_manager._get_cache_key(sidc, options)
        key3 = cache_manager._get_cache_key(sidc, options)

        # All should be identical
        assert key1 == key2 == key3
        assert len(key1) == 32  # MD5 hash is 32 hex characters

    def test_hash_generation_uniqueness(self, cache_manager):
        """Test that different inputs generate different hashes"""
        base_sidc = "30031000000000000000"
        base_options = {"size": 100}

        # Different SIDCs
        key1 = cache_manager._get_cache_key(base_sidc, base_options)
        key2 = cache_manager._get_cache_key("30031000000000000001", base_options)
        assert key1 != key2

        # Different options
        key3 = cache_manager._get_cache_key(base_sidc, {"size": 200})
        assert key1 != key3

        # Different option values
        key4 = cache_manager._get_cache_key(base_sidc, {"size": 100, "fill": True})
        assert key1 != key4

    def test_hash_options_order_independence(self, cache_manager):
        """Test that option order doesn't affect hash"""
        sidc = "30031000000000000000"

        # Same options in different order
        options1 = {"size": 100, "fill": True, "color": "red"}
        options2 = {"color": "red", "size": 100, "fill": True}
        options3 = {"fill": True, "color": "red", "size": 100}

        key1 = cache_manager._get_cache_key(sidc, options1)
        key2 = cache_manager._get_cache_key(sidc, options2)
        key3 = cache_manager._get_cache_key(sidc, options3)

        assert key1 == key2 == key3

    # ========== Cache Hit/Miss Behavior Tests ==========

    def test_cache_miss_empty_cache(self, cache_manager):
        """Test cache miss when cache is empty"""
        sidc = "30031000000000000000"
        options = {"size": 100}

        result = cache_manager.get_symbol(sidc, options)

        assert result is None
        assert cache_manager.stats["misses"] == 1
        assert cache_manager.stats["hits"] == 0

    def test_cache_hit_after_store(self, cache_manager):
        """Test cache hit after storing a symbol"""
        sidc = "30031000000000000000"
        options = {"size": 100}
        svg_content = '<svg width="100" height="100"><circle r="50"/></svg>'

        # Store symbol
        path = cache_manager.store_symbol(sidc, options, svg_content)
        assert os.path.exists(path)

        # Get symbol should hit cache
        cached_path = cache_manager.get_symbol(sidc, options)
        assert cached_path == path
        assert cache_manager.stats["hits"] == 1
        assert cache_manager.stats["stored"] == 1

    def test_cache_miss_different_options(self, cache_manager):
        """Test cache miss when options differ"""
        sidc = "30031000000000000000"
        svg_content = "<svg>test</svg>"

        # Store with one set of options
        cache_manager.store_symbol(sidc, {"size": 100}, svg_content)

        # Try to get with different options
        result = cache_manager.get_symbol(sidc, {"size": 200})

        assert result is None
        assert cache_manager.stats["misses"] == 1

    def test_stored_content_integrity(self, cache_manager):
        """Test that stored content is preserved correctly"""
        sidc = "30031000000000000000"
        options = {"size": 100}
        svg_content = '<svg width="100" height="100">\n  <text>Test Symbol</text>\n</svg>'

        # Store symbol
        path = cache_manager.store_symbol(sidc, options, svg_content)

        # Read back and verify content
        with open(path, encoding="utf-8") as f:
            stored_content = f.read()

        assert stored_content == svg_content

    # ========== Cache Cleanup and Size Management Tests ==========

    def test_clear_cache(self, cache_manager):
        """Test clearing all cached symbols"""
        # Store multiple symbols
        for i in range(5):
            sidc = f"3003100000000000000{i}"
            cache_manager.store_symbol(sidc, {"size": 100}, f"<svg>{i}</svg>")

        # Verify files exist
        svg_files = [f for f in os.listdir(cache_manager.cache_dir) if f.endswith(".svg")]
        assert len(svg_files) == 5

        # Clear cache
        cache_manager.clear_cache()

        # Verify files removed
        svg_files = [f for f in os.listdir(cache_manager.cache_dir) if f.endswith(".svg")]
        assert len(svg_files) == 0

        # Verify stats reset
        assert cache_manager.stats["hits"] == 0
        assert cache_manager.stats["misses"] == 0
        assert cache_manager.stats["stored"] == 0

    def test_cache_statistics(self, cache_manager):
        """Test cache statistics calculation"""
        # Store some symbols
        sizes = [100, 200, 300]
        for i, size in enumerate(sizes):
            sidc = f"3003100000000000000{i}"
            svg = f'<svg width="{size}">{"x" * size}</svg>'  # Size varies with content
            cache_manager.store_symbol(sidc, {"size": size}, svg)

        # Generate some hits and misses
        cache_manager.get_symbol("30031000000000000000", {"size": 100})  # hit
        cache_manager.get_symbol("30031000000000000001", {"size": 200})  # hit
        cache_manager.get_symbol("30031000000000000009", {"size": 999})  # miss

        stats = cache_manager.get_statistics()

        assert stats["file_count"] == 3
        assert stats["stored"] == 3
        assert stats["hits"] == 2
        assert stats["misses"] == 1
        assert stats["hit_rate"] == pytest.approx(66.67, rel=0.01)
        assert stats["total_size_mb"] > 0

    def test_cache_size_limits(self, cache_manager):
        """Test behavior with many cached files"""
        # Store many symbols
        num_symbols = 100
        for i in range(num_symbols):
            sidc = f"{30031000000000000000 + i}"
            cache_manager.store_symbol(sidc, {"id": i}, f"<svg>{i}</svg>")

        stats = cache_manager.get_statistics()
        assert stats["file_count"] == num_symbols
        assert stats["stored"] == num_symbols

        # Verify all files exist
        svg_files = [f for f in os.listdir(cache_manager.cache_dir) if f.endswith(".svg")]
        assert len(svg_files) == num_symbols

    # ========== Thread Safety Tests ==========

    def test_concurrent_cache_access(self, cache_manager):
        """Test thread-safe concurrent cache access"""
        results = []
        errors = []

        def cache_operation(thread_id):
            try:
                # Each thread stores and retrieves its own symbol
                sidc = f"300310000000000000{thread_id:02d}"
                options = {"thread": thread_id}
                svg = f"<svg>Thread {thread_id}</svg>"

                # Store
                path = cache_manager.store_symbol(sidc, options, svg)

                # Small delay to increase chance of concurrency issues
                time.sleep(0.01)

                # Retrieve
                cached_path = cache_manager.get_symbol(sidc, options)

                # Verify
                if cached_path == path:
                    with open(cached_path, encoding="utf-8") as f:
                        content = f.read()
                    results.append((thread_id, content == svg))
                else:
                    results.append((thread_id, False))

            except Exception as e:
                errors.append((thread_id, str(e)))

        # Create and start threads
        threads = []
        num_threads = 10
        for i in range(num_threads):
            thread = threading.Thread(target=cache_operation, args=(i,))
            threads.append(thread)
            thread.start()

        # Wait for all threads
        for thread in threads:
            thread.join(timeout=5)

        # Verify results
        assert len(errors) == 0, f"Errors occurred: {errors}"
        assert len(results) == num_threads
        assert all(success for _, success in results), f"Some operations failed: {results}"

    def test_concurrent_clear_and_access(self, cache_manager):
        """Test clearing cache while accessing it"""
        # Pre-populate cache
        for i in range(10):
            cache_manager.store_symbol(f"3003100000000000000{i}", {"id": i}, f"<svg>{i}</svg>")

        errors = []

        def reader_thread():
            """Continuously read from cache"""
            for _ in range(20):
                try:
                    cache_manager.get_symbol("30031000000000000005", {"id": 5})
                    time.sleep(0.01)
                except Exception as e:
                    errors.append(("reader", str(e)))

        def clearer_thread():
            """Clear cache after delay"""
            time.sleep(0.05)
            try:
                cache_manager.clear_cache()
            except Exception as e:
                errors.append(("clearer", str(e)))

        # Start threads
        reader = threading.Thread(target=reader_thread)
        clearer = threading.Thread(target=clearer_thread)

        reader.start()
        clearer.start()

        reader.join(timeout=2)
        clearer.join(timeout=2)

        # Should handle concurrent operations gracefully
        assert len(errors) == 0, f"Concurrent operations failed: {errors}"

    # ========== Cache Directory Tests ==========

    def test_cache_directory_creation(self):
        """Test automatic cache directory creation"""
        # Create cache manager with non-existent directory
        test_dir = tempfile.mktemp(prefix="test_cache_creation_")
        assert not os.path.exists(test_dir)

        try:
            manager = SymbolCacheManager(cache_dir=test_dir)
            assert os.path.exists(test_dir)
            assert os.path.isdir(test_dir)
        finally:
            # Cleanup
            if os.path.exists(test_dir):
                shutil.rmtree(test_dir)

    def test_cache_directory_permissions(self, cache_manager):
        """Test cache directory has proper permissions"""
        cache_dir = cache_manager.cache_dir

        # Directory should exist and be writable
        assert os.path.exists(cache_dir)
        assert os.access(cache_dir, os.W_OK)
        assert os.access(cache_dir, os.R_OK)

        # Test we can actually write files
        test_file = os.path.join(cache_dir, "test_permissions.txt")
        try:
            with open(test_file, "w") as f:
                f.write("test")
            assert os.path.exists(test_file)
        finally:
            if os.path.exists(test_file):
                os.remove(test_file)

    def test_default_cache_directory(self):
        """Test default cache directory location"""
        manager = SymbolCacheManager()
        expected_dir = os.path.join(os.path.expanduser("~"), ".qgis_symbols", "svg_symbols")
        assert manager.cache_dir == expected_dir

    # ========== Export Functionality Tests ==========

    def test_export_cache_for_project(self, cache_manager, temp_cache_dir):
        """Test exporting cache for project sharing"""
        # Store some symbols
        symbols = [
            ("30031000000000000000", {"size": 100}, "<svg>Symbol1</svg>"),
            ("30031000000000000001", {"size": 200}, "<svg>Symbol2</svg>"),
            ("30031000000000000002", {"size": 300}, "<svg>Symbol3</svg>"),
        ]

        for sidc, options, svg in symbols:
            cache_manager.store_symbol(sidc, options, svg)

        # Export to new directory
        export_dir = os.path.join(temp_cache_dir, "export")
        cache_manager.export_cache_for_project(export_dir)

        # Verify exported files
        assert os.path.exists(export_dir)
        exported_files = [f for f in os.listdir(export_dir) if f.endswith(".svg")]
        assert len(exported_files) == 3

        # Verify content integrity
        for sidc, options, expected_svg in symbols:
            cache_key = cache_manager._get_cache_key(sidc, options)
            export_path = os.path.join(export_dir, f"{cache_key}.svg")
            assert os.path.exists(export_path)

            with open(export_path, encoding="utf-8") as f:
                content = f.read()
            assert content == expected_svg

    # ========== Error Handling Tests ==========

    def test_store_symbol_with_invalid_path(self, cache_manager, monkeypatch):
        """Test error handling when storing fails"""

        # Mock open to raise an error
        def mock_open(*args, **kwargs):
            raise OSError("Permission denied")

        monkeypatch.setattr("builtins.open", mock_open)

        sidc = "30031000000000000000"
        options = {"size": 100}
        svg_content = "<svg>test</svg>"

        with pytest.raises(IOError):
            cache_manager.store_symbol(sidc, options, svg_content)

        assert cache_manager.stats["errors"] == 1

    def test_get_statistics_with_corrupted_cache(self, cache_manager):
        """Test statistics calculation with corrupted cache files"""
        # Create a non-SVG file in cache directory
        bad_file = os.path.join(cache_manager.cache_dir, "corrupted.txt")
        with open(bad_file, "w") as f:
            f.write("not an svg")

        # Store some valid symbols
        cache_manager.store_symbol("30031000000000000000", {"size": 100}, "<svg>test</svg>")

        # Get statistics should handle mixed content
        stats = cache_manager.get_statistics()

        # Should only count SVG files
        assert stats["file_count"] == 1
        assert stats["stored"] == 1

    def test_clear_cache_with_locked_file(self, cache_manager, monkeypatch):
        """Test clear cache handles locked files gracefully"""
        # Store a symbol
        cache_manager.store_symbol("30031000000000000000", {"size": 100}, "<svg>test</svg>")

        # Mock os.remove to fail for testing
        original_remove = os.remove

        def mock_remove(path):
            if path.endswith(".svg"):
                raise PermissionError("File is locked")
            return original_remove(path)

        monkeypatch.setattr("os.remove", mock_remove)

        # Clear cache should handle the error
        cache_manager.clear_cache()

        # File should still exist due to mock error
        svg_files = [f for f in os.listdir(cache_manager.cache_dir) if f.endswith(".svg")]
        assert len(svg_files) == 1

    # ========== Signal Tests ==========

    def test_cache_stats_signal_emission(self, cache_manager, qtbot):
        """Test that cache stats signal is emitted on updates"""
        signal_spy = []

        def on_stats_updated(stats):
            signal_spy.append(stats)

        cache_manager.cacheStatsUpdated.connect(on_stats_updated)

        # Store a symbol
        cache_manager.store_symbol("30031000000000000000", {"size": 100}, "<svg>test</svg>")

        # Check signal was emitted
        assert len(signal_spy) == 1
        assert signal_spy[0]["stored"] == 1

        # Clear cache
        cache_manager.clear_cache()

        # Check signal was emitted again
        assert len(signal_spy) == 2
        assert signal_spy[1]["stored"] == 0  # Reset after clear
