# plugin/tests/test_symbol_generation_core.py
"""
Test suite for Symbol Generation Core functionality.
Tests SIDC code construction, SVG generation, and symbol validation.
"""

import os
import tempfile
from typing import Any, Dict

import pytest


class TestSymbolGeneratorCore:
    """Test suite for SymbolGeneratorCore functionality"""

    @pytest.fixture
    def mock_qtjs_engine(self, monkeypatch):
        """Mock the Qt QJSEngine backend to avoid the JS dependency in tests"""

        class MockQtJsEngine:
            available = True
            error = None

            def generate_svg(self, sidc, options=None, style=None):
                # Return a valid SVG string for testing
                return f'<svg width="100" height="100"><text>{sidc}</text></svg>'

            def get_symbol_set_data(self, symbol_set_code):
                return None

            def get_main_icon_codes(self, symbol_set_code):
                return []

            def get_modifier_codes(self, symbol_set_code):
                return {}

            def diagnostics(self):
                return {"available": True, "error": None}

        engine = MockQtJsEngine()
        monkeypatch.setattr("plugin.core.symbol_generator_core.qtjs", engine)
        return engine

    @pytest.fixture
    def generator_core(self, mock_qtjs_engine, tmp_path):
        """Create a SymbolGeneratorCore instance with mocked dependencies"""
        from plugin.core.symbol_generator_core import SymbolGeneratorCore

        generator = SymbolGeneratorCore()
        # Use a temporary directory for cache to avoid conflicts with real cache
        generator.cache_manager.cache_dir = str(tmp_path / "test_cache")
        os.makedirs(generator.cache_manager.cache_dir, exist_ok=True)
        return generator

    # ========== SIDC Code Construction Tests ==========

    def test_sidc_construction_default_values(self, generator_core):
        """Test SIDC construction with default attribute values"""
        attributes = {}
        sidc = generator_core.construct_sidc_from_attributes(attributes)

        # Expected default SIDC: Version(30) + Affiliation(03=Friend) + SymbolSet(10=Land) + Status(0) + HQ(0) + Echelon(00) + MainIcon(000000) + Mod1(00) + Mod2(00)
        expected = "30031000000000000000"
        assert sidc == expected
        assert len(sidc) == 20

    def test_sidc_construction_all_affiliations(self, generator_core):
        """Test SIDC construction for all affiliation types"""
        affiliations = {
            "Pending": "00",
            "Unknown": "01",
            "Assumed Friend": "02",
            "Friend": "03",
            "Neutral": "04",
            "Suspect/Joker": "05",
            "Hostile/Faker": "06",
        }

        for affiliation, code in affiliations.items():
            attributes = {"Affiliation": affiliation}
            sidc = generator_core.construct_sidc_from_attributes(attributes)
            assert sidc[2:4] == code, f"Failed for affiliation: {affiliation}"

    def test_sidc_construction_all_symbol_sets(self, generator_core):
        """Test SIDC construction for all symbol set types"""
        symbol_sets = {
            "Air": "01",
            "Air Missile": "02",
            "Space": "05",
            "Space Missile": "06",
            "Land Unit": "10",
            "Land Civilian": "11",
            "Land Equipment": "15",
            "Land Installation": "20",
            "Sea Surface": "30",
            "Sea Subsurface": "35",
            "Mine Warfare": "36",
            "Activities": "40",
            "Emergency Management": "45",
        }

        for symbol_set, code in symbol_sets.items():
            attributes = {"Symbol Set": symbol_set}
            sidc = generator_core.construct_sidc_from_attributes(attributes)
            assert sidc[4:6] == code, f"Failed for symbol set: {symbol_set}"

    def test_sidc_construction_status_codes(self, generator_core):
        """Test SIDC construction for all status types"""
        status_mapping = {
            "Present": "0",
            "Planned/Anticipated/Suspect": "1",
            "Present/Fully Capable": "2",
            "Present/Damaged": "3",
            "Present/Destroyed": "4",
            "Present/Full to Capacity": "5",
        }

        for status, code in status_mapping.items():
            attributes = {"Status": status}
            sidc = generator_core.construct_sidc_from_attributes(attributes)
            assert sidc[6] == code, f"Failed for status: {status}"

    def test_sidc_construction_complex_attributes(self, generator_core):
        """Test SIDC construction with complex combination of attributes"""
        attributes = {
            "Affiliation": "Hostile/Faker",
            "Symbol Set": "Air",
            "Main Icon Code": "110100",
            "Modifier 1 Code": "01",
            "Modifier 2 Code": "02",
            "Status": "Present/Damaged",
            "Headquarters Type": "Brigade",
            "Echelon": "Division",
        }

        sidc = generator_core.construct_sidc_from_attributes(attributes)

        # Verify specific parts of the SIDC
        assert sidc[:2] == "30"  # Version
        assert sidc[2:4] == "06"  # Hostile
        assert sidc[4:6] == "01"  # Air
        assert sidc[6] == "3"  # Present/Damaged
        assert len(sidc) == 20
        assert "110100" in sidc  # Main icon code
        assert "01" in sidc[16:18]  # Modifier 1
        assert "02" in sidc[18:20]  # Modifier 2

    def test_sidc_construction_invalid_values(self, generator_core):
        """Test SIDC construction with invalid/unknown attribute values"""
        attributes = {
            "Affiliation": "InvalidAffiliation",
            "Symbol Set": "UnknownSet",
            "Status": "InvalidStatus",
        }

        sidc = generator_core.construct_sidc_from_attributes(attributes)

        # Should fall back to defaults
        assert sidc[2:4] == "03"  # Default Friend
        assert sidc[4:6] == "10"  # Default Land Unit
        assert sidc[6] == "0"  # Default Present

    # ========== SVG Generation Tests ==========

    def test_svg_generation_basic(self, generator_core):
        """Test basic SVG generation"""
        sidc = "30031000000000000000"
        options = {"size": 100}

        svg_path, svg_content = generator_core.generate_symbol(sidc, options)

        assert svg_content is not None
        assert "<svg" in svg_content
        assert sidc in svg_content
        assert svg_path is not None
        assert os.path.exists(svg_path)

    def test_translucent_paints_are_readable_by_qt(self):
        """Qt's SVG renderer paints an rgba() it cannot parse black: it has to get rgb()
        and an opacity, and an element's own opacity stays."""
        from plugin.utils import svg_utils

        svg = (
            '<svg><path d="M0,0" stroke-width="20" stroke="rgba(255,255,255,0.80)" fill="none" ></path>'
            '<path d="M0,0" fill="rgba(0, 0, 0, 0.5)" fill-opacity="1" stroke="black" ></path></svg>'
        )

        assert svg_utils.qt_paints(svg) == (
            '<svg><path d="M0,0" stroke-width="20" stroke="rgb(255,255,255)" stroke-opacity="0.80" fill="none" ></path>'
            '<path d="M0,0" fill="rgb(0,0,0)" fill-opacity="1" stroke="black" ></path></svg>'
        )

    def test_svg_generation_with_size_scaling(self, generator_core):
        """Test SVG generation with different size options"""
        sidc = "30031000000000000000"
        sizes = [20, 50, 100, 200]

        for size in sizes:
            options = {"size": size}
            _, svg_content = generator_core.generate_symbol(sidc, options)

            assert svg_content is not None
            # The mock returns SVG with the SIDC, verify it's there
            assert sidc in svg_content

    def test_svg_generation_different_affiliations(self, generator_core):
        """Test SVG generation for different affiliation colors"""
        affiliations = [
            ("30001000000000000000", "Pending"),
            ("30011000000000000000", "Unknown"),
            ("30021000000000000000", "Assumed Friend"),
            ("30031000000000000000", "Friend"),
            ("30041000000000000000", "Neutral"),
            ("30051000000000000000", "Suspect"),
            ("30061000000000000000", "Hostile"),
        ]

        for sidc, affiliation_name in affiliations:
            options = {"size": 100}
            _, svg_content = generator_core.generate_symbol(sidc, options)

            assert svg_content is not None
            assert sidc in svg_content

    def test_svg_generation_land_air_sea_space(self, generator_core):
        """Test SVG generation for different domain types"""
        domains = [
            ("30030100000000000000", "Air"),
            ("30030500000000000000", "Space"),
            ("30031000000000000000", "Land Unit"),
            ("30033000000000000000", "Sea Surface"),
            ("30033500000000000000", "Sea Subsurface"),
        ]

        for sidc, domain_name in domains:
            options = {"size": 100}
            _, svg_content = generator_core.generate_symbol(sidc, options)

            assert svg_content is not None
            assert sidc in svg_content

    def test_invalid_sidc_handling(self, generator_core):
        """Test handling of invalid SIDC codes"""
        invalid_sidcs = [
            "",  # Empty
            "123",  # Too short
            "INVALID",  # Non-numeric
            "12345678901234567890123456",  # Too long
        ]

        for sidc in invalid_sidcs:
            # The actual implementation generates symbols even for invalid SIDCs
            # The JavaScript library handles invalid codes gracefully
            result = generator_core.generate_symbol(sidc, {})
            # Should return a tuple (path, content) even for invalid SIDC
            assert result is not None
            path, content = result
            # Path should be None since caching failed, content should be valid SVG
            assert content is not None
            assert "<svg" in content

        # Test None SIDC separately - this should fail
        with pytest.raises(TypeError):
            generator_core.generate_symbol(None, {})

    def test_build_options_from_attributes(self, generator_core):
        """Test options building from attributes"""
        attributes = {
            "Symbol Size": 150,
            "Color Mode": "Dark",
            "Fill Opacity": 0.8,
            "Stroke Width": 2.5,
            "Icon Color": "#FF0000",
        }

        options = generator_core.build_options_from_attributes(attributes)

        assert options["size"] == 150
        assert options.get("fill") == True
        assert options.get("colorMode") == "Dark"  # Should set colorMode, not fillOpacity

    def test_build_options_color_modes(self, generator_core):
        """Test that all color modes are handled correctly"""
        # Test Light mode
        attributes = {
            "Color Mode": "Light",
            "Symbol Size": 100,
        }
        options = generator_core.build_options_from_attributes(attributes)
        assert options.get("colorMode") == "Light"
        assert options.get("fill") == True

        # Test Medium mode
        attributes["Color Mode"] = "Medium"
        options = generator_core.build_options_from_attributes(attributes)
        assert options.get("colorMode") == "Medium"
        assert options.get("fill") == True

        # Test No Fill mode
        attributes["Color Mode"] = "No Fill"
        options = generator_core.build_options_from_attributes(attributes)
        assert options.get("fill") == False
        assert "colorMode" not in options

    def test_generate_symbol_with_caching(self, generator_core, tmp_path, monkeypatch):
        """Test that symbol generation uses caching correctly"""
        # Mock the cache directory
        cache_dir = tmp_path / "cache"
        cache_dir.mkdir()
        generator_core.cache_manager.cache_dir = str(cache_dir)

        sidc = "30031000000000000000"
        options = {"size": 100}

        # First generation
        path1, svg1 = generator_core.generate_symbol(sidc, options)
        assert svg1 is not None

        # Second generation with same parameters should use cache
        path2, svg2 = generator_core.generate_symbol(sidc, options)
        assert path1 == path2  # Should return same cached path

    def test_concurrent_symbol_generation(self, generator_core):
        """Test thread-safe concurrent symbol generation"""
        import threading
        import time

        results = []
        errors = []

        def generate_symbol(sidc, options):
            try:
                path, svg = generator_core.generate_symbol(sidc, options)
                results.append((sidc, svg is not None))
            except Exception as e:
                errors.append((sidc, str(e)))

        # Create multiple threads generating different symbols
        threads = []
        for i in range(5):
            sidc = f"3003100000000000000{i}"
            thread = threading.Thread(target=generate_symbol, args=(sidc, {"size": 100}))
            threads.append(thread)
            thread.start()

        # Wait for all threads
        for thread in threads:
            thread.join(timeout=5)

        # Verify all succeeded
        assert len(errors) == 0, f"Errors occurred: {errors}"
        assert len(results) == 5
        assert all(success for _, success in results)

    def test_special_characters_in_attributes(self, generator_core):
        """Test handling of special characters in attributes"""
        attributes = {
            "Affiliation": "Friend",
            "Symbol Set": "Land Unit",
            "Main Icon Code": "110100",
            "Additional Info": "Test & <Special> \"Characters\" 'Here'",
        }

        sidc = generator_core.construct_sidc_from_attributes(attributes)
        _, svg = generator_core.generate_symbol(sidc, {"size": 100})

        assert svg is not None
        assert len(sidc) == 20
