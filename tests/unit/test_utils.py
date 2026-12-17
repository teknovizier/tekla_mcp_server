"""
Unit tests for utils module.
"""

from pathlib import Path

import pytest

from tekla_mcp_server.utils import (
    build_grid_axis,
    build_report_filename,
    dedupe_guids,
    find_bolt_catalog_error,
    flag_empty_scope,
    normalize_attribute_name,
    normalize_guid,
    format_coordinate_string,
    format_points,
    parse_coordinate_string,
    parse_label_string,
    resolve_model_relative_dir,
    sanitize_filename,
)


GUID = "c0ca35ee-b280-4e21-b61c-e47fea5c9a3b"


class TestNormalizeGuid:
    @pytest.mark.parametrize(
        "raw",
        [GUID, f" {GUID} ", GUID.upper(), f"{{{GUID}}}", f" {{ {GUID.upper()} }} "],
    )
    def test_spelling_variants_normalize_to_lowercase(self, raw):
        assert normalize_guid(raw) == GUID

    def test_empty_stays_empty(self):
        assert normalize_guid("") == ""


class TestDedupeGuids:
    def test_drops_variants_and_keeps_first_seen_order(self):
        other = "11111111-1111-1111-1111-111111111111"
        assert dedupe_guids([GUID.upper(), other, f" {GUID} ", other]) == [GUID, other]

    def test_empty_input(self):
        assert dedupe_guids([]) == []


class TestNormalizeAttributeName:
    @pytest.mark.parametrize(
        "input_name,expected",
        [
            ("assembly_top_level", "ASSEMBLY_TOP_LEVEL"),
            ("assembly-top-level", "ASSEMBLY_TOP_LEVEL"),
            ("assembly top level", "ASSEMBLY_TOP_LEVEL"),
            ("ASSEMBLY_TOP_LEVEL", "ASSEMBLY_TOP_LEVEL"),
            ("  assembly__top   level  ", "ASSEMBLY_TOP_LEVEL"),
            ("weight-total", "WEIGHT_TOTAL"),
            ("WEIGHT_TOTAL", "WEIGHT_TOTAL"),
        ],
    )
    def test_normalize(self, input_name, expected):
        assert normalize_attribute_name(input_name) == expected


class TestParseCoordinateString:
    @pytest.mark.parametrize(
        "coord_str,expected",
        [
            ("0.0 4900.0 400.0 4900.0", [0.0, 4900.0, 5300.0, 10200.0]),
            ("0.0 5*7200.0", [0.0, 7200.0, 14400.0, 21600.0, 28800.0, 36000.0]),
            ("-1000.0 5*7200.0", [-1000.0, 6200.0, 13400.0, 20600.0, 27800.0, 35000.0]),
            ("0.0", [0.0]),
            ("100 200 300", [100.0, 300.0, 600.0]),
            ("0", [0.0]),
            ("", []),
        ],
    )
    def test_parse_coordinate_string(self, coord_str, expected):
        assert parse_coordinate_string(coord_str) == expected


class TestFormatCoordinateString:
    @pytest.mark.parametrize(
        "coords,expected",
        [
            ([], ""),
            ([0], "0"),
            ([0, 5000, 10000], "0 5000 5000"),
            ([1000, 1000], "1000 0"),
            ([0, 6000, 12000, 18000], "0 6000 6000 6000"),
            ([0.0, 5000.5, 7500.0], "0 5000.5 2499.5"),
            ([-1000, 0, 1000], "-1000 1000 1000"),
        ],
    )
    def test_format_coordinate_string(self, coords, expected):
        assert format_coordinate_string(coords) == expected


class TestParseLabelString:
    @pytest.mark.parametrize(
        "label_str,expected",
        [
            ("A B C D", ["A", "B", "C", "D"]),
            ("1 2 3 4 5 6", ["1", "2", "3", "4", "5", "6"]),
            ("+0 +3600 +7200", ["+0", "+3600", "+7200"]),
            ("A", ["A"]),
            ("", []),
            ("  A   B  ", ["A", "B"]),
        ],
    )
    def test_parse_label_string(self, label_str, expected):
        assert parse_label_string(label_str) == expected


class TestBuildGridAxis:
    @pytest.mark.parametrize(
        "coord_str,label_str,expected",
        [
            # One label per line
            ("0 2*6000", "A B C", {"coords": [0.0, 6000.0, 12000.0], "labels": ["A", "B", "C"]}),
            # Unlabeled lines are kept with a None label instead of being dropped
            ("0 3*6000", "A B", {"coords": [0.0, 6000.0, 12000.0, 18000.0], "labels": ["A", "B", None, None]}),
            ("0 6000", "", {"coords": [0.0, 6000.0], "labels": [None, None]}),
            # Labels beyond the last line name nothing and are dropped
            ("0 6000", "A B C D", {"coords": [0.0, 6000.0], "labels": ["A", "B"]}),
            ("", "A B", {"coords": [], "labels": []}),
            ("", "", {"coords": [], "labels": []}),
        ],
    )
    def test_build_grid_axis(self, coord_str, label_str, expected):
        assert build_grid_axis(coord_str, label_str) == expected


class TestSanitizeFilename:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("Floor_3", "Floor_3"),
            ("Floor 3", "Floor 3"),
            ("Floor/3", "Floor_3"),
            ("Floor\\3", "Floor_3"),
            ('a:b*c?d"e<f>g|h', "a_b_c_d_e_f_g_h"),
            ("..\\wall", "_wall"),
            ("../wall", "_wall"),
            ("  spaced  ", "spaced"),
            ("...dots...", "dots"),
            ("name.with.dots", "name.with.dots"),
        ],
    )
    def test_sanitize_returns_cleaned_string(self, raw, expected):
        assert sanitize_filename(raw) == expected

    @pytest.mark.parametrize(
        "raw",
        [
            "",
            "   ",
            "...",
            " . . ",
        ],
    )
    def test_sanitize_returns_none_when_nothing_remains(self, raw):
        assert sanitize_filename(raw) is None


class TestBuildReportFilename:
    def test_uses_template_name_when_filename_omitted(self):
        assert build_report_filename("Cast_Unit_List", None) == "Cast_Unit_List.xsr"

    def test_empty_filename_falls_back_to_template(self):
        assert build_report_filename("Cast_Unit_List", "") == "Cast_Unit_List.xsr"

    def test_uses_provided_filename(self):
        assert build_report_filename("Cast_Unit_List", "my_report") == "my_report.xsr"

    def test_keeps_explicit_extension(self):
        assert build_report_filename("Cast_Unit_List", "report.csv") == "report.csv"

    def test_sanitizes_invalid_characters(self):
        assert build_report_filename("Cast_Unit_List", "my:report*x") == "my_report_x.xsr"

    @pytest.mark.parametrize("name", ["ab", "ab.xsr", "x.csv"])
    def test_short_stem_raises(self, name):
        with pytest.raises(ValueError, match="at least 3 characters"):
            build_report_filename("Cast_Unit_List", name)

    def test_short_template_name_raises_when_filename_omitted(self):
        with pytest.raises(ValueError, match="at least 3 characters"):
            build_report_filename("ab", None)

    @pytest.mark.parametrize("name", ["abc", "abc.xsr", "report"])
    def test_long_enough_stem_accepted(self, name):
        # Stem has >= 3 characters, so no exception is raised.
        build_report_filename("Cast_Unit_List", name)

    @pytest.mark.parametrize("name", ["...", "   ", " . . "])
    def test_no_valid_characters_raises(self, name):
        with pytest.raises(ValueError, match="no valid filename characters"):
            build_report_filename("Cast_Unit_List", name)


class TestResolveModelRelativeDir:
    def test_absolute_path_is_normalized(self, tmp_path):
        sub = tmp_path / "out"
        sub.mkdir()
        result = resolve_model_relative_dir(str(sub), str(tmp_path / "model"))
        assert result == str(sub.resolve())

    def test_relative_path_resolved_against_model(self, tmp_path):
        model_dir = tmp_path / "model"
        (model_dir / "reports").mkdir(parents=True)
        result = resolve_model_relative_dir("reports", str(model_dir))
        assert result == str((model_dir / "reports").resolve())

    def test_dot_relative_path_resolved_against_model(self, tmp_path):
        # pathlib normalizes a leading "./" on both Windows and POSIX.
        model_dir = tmp_path / "model"
        model_dir.mkdir()
        result = resolve_model_relative_dir("./out", str(model_dir))
        assert result == str((model_dir / "out").resolve())

    def test_relative_path_without_model_uses_cwd(self):
        # No model path: relative paths fall back to the process working directory.
        result = resolve_model_relative_dir("reports", "")
        assert result == str((Path.cwd() / "reports").resolve())


BOLT_CATALOG = [
    {"standard": "7990", "size": 12.0},
    {"standard": "7990", "size": 16.0},
    {"standard": "NELSON", "size": 15.869999885559082},
]


class TestFindBoltCatalogError:
    @pytest.mark.parametrize("standard,size", [("7990", 16.0), ("7990", 12), ("NELSON", 15.87)])
    def test_known_combination_is_valid(self, standard, size):
        assert find_bolt_catalog_error(standard, size, BOLT_CATALOG) is None

    def test_unknown_standard_lists_standards(self):
        error = find_bolt_catalog_error("NOPE", 16.0, BOLT_CATALOG)
        assert error is not None
        assert "'NOPE'" in error
        assert "['7990', 'NELSON']" in error

    def test_unknown_size_lists_sizes_of_the_standard(self):
        error = find_bolt_catalog_error("7990", 17.0, BOLT_CATALOG)
        assert error is not None
        assert "[12.0, 16.0]" in error


class TestFlagEmptyScope:
    def test_empty_list_turns_result_into_warning(self):
        result = flag_empty_scope({"status": "success"}, [], "No views given, nothing deleted")
        assert result == {"status": "warning", "message": "No views given, nothing deleted"}

    def test_omitted_list_leaves_result_alone(self):
        result = {"status": "success"}
        assert flag_empty_scope(result, None, "unused") == {"status": "success"}

    def test_non_empty_list_leaves_result_alone(self):
        result = {"status": "partial", "message": "kept"}
        assert flag_empty_scope(result, ["A1"], "unused") == {"status": "partial", "message": "kept"}

    def test_changes_the_result_in_place(self):
        result = {"status": "error"}
        assert flag_empty_scope(result, [], "No marks given") is result
        assert result["status"] == "warning"

    def test_empty_tuple_counts_as_empty(self):
        assert flag_empty_scope({"status": "success"}, (), "No marks given")["status"] == "warning"


def test_format_points_rounds_and_separates():
    assert format_points([(99.99999999999999, 200.0, 300.004), (0.0, -1.256, 5.0)]) == "(100.00, 200.00, 300.00); (0.00, -1.26, 5.00)"


def test_format_points_empty():
    assert format_points([]) == ""
