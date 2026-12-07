"""
Unit tests for `drawing_layout` - pure helpers, no Tekla import, so these run in CI.
"""

import pytest

from tekla_mcp_server.drawing_layout import (
    boxes_overlap,
    check_script_source,
    is_handle_reference,
    is_point_like,
    make_handle,
    normalize_point,
    parse_handle,
    resolve_overlaps,
    split_member_path,
    validate_script_name,
    wildcard_match,
)

VALID_SCRIPT = """
namespace Tekla.Technology.Akit.UserScript
{
    public class Script
    {
        public static void Run(Tekla.Technology.Akit.IScript akit) { }
    }
}
"""


class TestHandles:
    def test_round_trip(self):
        assert parse_handle(make_handle("Text", 48211)) == ("Text", 48211)

    def test_strips_whitespace(self):
        assert parse_handle("  Mark_7 ") == ("Mark", 7)

    @pytest.mark.parametrize("bad", ["Text", "Text_", "_12", "Text-12", "12_Text", "Text_12_3", ""])
    def test_rejects_malformed(self, bad):
        with pytest.raises(ValueError):
            parse_handle(bad)

    def test_reference_needs_at_sign(self):
        assert is_handle_reference("@Mark_12") is True
        assert is_handle_reference("Mark_12") is False
        assert is_handle_reference("@not a handle") is False
        assert is_handle_reference(12) is False


class TestWildcard:
    def test_plain_text_is_substring(self):
        assert wildcard_match("StraightDimensionSet", "dimension")

    def test_pattern(self):
        assert wildcard_match("StraightDimensionSetAttributes", "*Dimension*Attributes")
        assert not wildcard_match("TextAttributes", "*Dimension*")


class TestPoints:
    def test_dict_defaults_z(self):
        assert normalize_point({"x": 1, "y": 2}) == (1.0, 2.0, 0.0)

    def test_list_two_and_three(self):
        assert normalize_point([1, 2]) == (1.0, 2.0, 0.0)
        assert normalize_point([1, 2, 3]) == (1.0, 2.0, 3.0)

    @pytest.mark.parametrize("bad", [{"x": 1}, [1], [1, 2, 3, 4], "1,2", None])
    def test_rejects_non_points(self, bad):
        assert not is_point_like(bad)
        with pytest.raises((ValueError, TypeError)):
            normalize_point(bad)


class TestMemberPath:
    def test_splits(self):
        assert split_member_path("Attributes.Font.Height") == ["Attributes", "Font", "Height"]

    @pytest.mark.parametrize("bad", ["", "Attributes..Font", "Attributes.Font Height", "1x.y"])
    def test_rejects_bad(self, bad):
        with pytest.raises(ValueError):
            split_member_path(bad)


class TestOverlaps:
    def test_boxes_overlap_with_gap(self):
        a = (0, 0, 10, 10)
        assert boxes_overlap(a, (5, 5, 15, 15))
        assert not boxes_overlap(a, (11, 0, 20, 10))
        assert boxes_overlap(a, (11, 0, 20, 10), gap=2)

    def test_clear_boxes_do_not_move(self):
        assert resolve_overlaps({"a": (0, 0, 10, 5), "b": (20, 0, 30, 5)}) == {}

    def test_second_box_moves_clear(self):
        moves = resolve_overlaps({"a": (0, 0, 10, 5), "b": (2, 1, 12, 6)}, gap=1, step=2, max_shift=40)
        assert set(moves) == {"b"}
        dx, dy = moves["b"]
        moved = (2 + dx, 1 + dy, 12 + dx, 6 + dy)
        assert not boxes_overlap((0, 0, 10, 5), moved, gap=1)

    def test_fixed_boxes_are_avoided(self):
        moves = resolve_overlaps({"a": (0, 0, 10, 5)}, fixed=[(0, 0, 10, 5)], gap=0, step=1, max_shift=20)
        dx, dy = moves["a"]
        assert not boxes_overlap((dx, dy, 10 + dx, 5 + dy), (0, 0, 10, 5))

    def test_unclearable_box_stays(self):
        # A box surrounded by a fixed area larger than max_shift cannot be cleared
        assert resolve_overlaps({"a": (0, 0, 1, 1)}, fixed=[(-100, -100, 100, 100)], step=1, max_shift=5) == {}

    def test_deterministic(self):
        boxes = {"m2": (0, 0, 10, 5), "m1": (1, 1, 11, 6), "m3": (2, 2, 12, 7)}
        assert resolve_overlaps(boxes) == resolve_overlaps(dict(reversed(list(boxes.items()))))

    def test_step_must_be_positive(self):
        with pytest.raises(ValueError):
            resolve_overlaps({"a": (0, 0, 1, 1)}, step=0)


class TestScriptChecks:
    def test_valid_script_passes(self):
        assert check_script_source(VALID_SCRIPT, 20000) == []

    @pytest.mark.parametrize(
        "snippet",
        ["System.IO.File.Delete(x);", "System.Diagnostics.Process.Start(x);", "new System.Net.WebClient();", "Microsoft.Win32.Registry.SetValue();", '[DllImport("x")]', "File.ReadAllText(p);"],
    )
    def test_forbidden_calls_refused(self, snippet):
        problems = check_script_source(VALID_SCRIPT + snippet, 20000)
        assert problems

    def test_size_limit(self):
        assert any("limit" in p for p in check_script_source(VALID_SCRIPT, 10))

    def test_must_be_a_macro(self):
        assert any("Not a Tekla macro" in p for p in check_script_source("int x = 1;", 20000))

    def test_script_name(self):
        assert validate_script_name("MCPScript_fix_marks") == "MCPScript_fix_marks.cs"
        for bad in ["../evil", "a b", "1abc", "x" * 70]:
            with pytest.raises(ValueError):
                validate_script_name(bad)
