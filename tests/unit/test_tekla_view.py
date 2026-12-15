"""
Unit tests for TeklaDrawingView wrapper.

These tests require a live Tekla Structures environment and will be skipped in CI environments
where Tekla is not available.
"""

import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

if os.getenv("CI") == "true":
    pytest.skip("Skipping all tests (Tekla not available in CI)", allow_module_level=True)

from tekla_mcp_server.tekla.wrappers.view import TeklaDrawingView


class TextElement:
    """Stand-in for PropertyElement/TextElement."""

    def __init__(self, value: str):
        self.Value = value


class SpaceElement:
    """Stand-in for Tekla's SpaceElement. Name matches the real type."""


class NewLineElement:
    """Stand-in for Tekla's NewLineElement. Name matches the real type."""


def _make_tag_a(*content: object) -> MagicMock:
    """Return a mock `ViewMarkTagAttributes` with the given `TagContent` elements."""
    return MagicMock(TagContent=list(content))


@pytest.fixture
def mock_view() -> MagicMock:
    """Return a minimal mock DrawingView."""
    view = MagicMock()
    view.Origin.X = 100.0
    view.Origin.Y = 200.0
    view.Attributes = MagicMock(
        Scale=0.5,
        ShowPartOpeningsOrRecessSymbol=True,
        ReflectedView=False,
        UndeformedView=False,
        UnfoldedView=False,
        TagsAttributes=MagicMock(
            TagA1=_make_tag_a(TextElement("F"), SpaceElement(), TextElement("-"), SpaceElement(), TextElement("F")),
            TagA2=_make_tag_a(TextElement("1:30")),
            TagA3=_make_tag_a(),
            TagA4=_make_tag_a(),
            TagA5=_make_tag_a(),
        ),
    )
    view.IsSheet = False
    view.Width = 500.0
    view.Height = 300.0
    view.Modify.return_value = True
    view.Delete.return_value = True
    view.ViewType = "FrontView"
    return view


@pytest.fixture
def wrapper(mock_view: MagicMock) -> TeklaDrawingView:
    return TeklaDrawingView(mock_view)


class TestOrigin:
    def test_getter_returns_tuple(self, wrapper: TeklaDrawingView):
        ox, oy = wrapper.origin
        assert isinstance(ox, float)
        assert isinstance(oy, float)

    def test_getter_values(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        mock_view.Origin.X = 123.45
        mock_view.Origin.Y = 678.91
        assert wrapper.origin == (123.5, 678.9)

    def test_setter_creates_point(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        with patch("tekla_mcp_server.tekla.wrappers.view.Point") as mock_point:
            wrapper.origin = (300.0, 400.0)
            mock_point.assert_called_once_with(300.0, 400.0, 0)
            assert mock_view.Origin == mock_point.return_value


class TestShift:
    @pytest.fixture
    def exact_origin(self, mock_view: MagicMock):
        # Unrounded origin, as Tekla keeps it
        mock_view.Origin = SimpleNamespace(X=100.04512, Y=200.04987, Z=0.0)

    def test_adds_offset_to_exact_origin(self, wrapper: TeklaDrawingView, mock_view: MagicMock, exact_origin):
        assert wrapper.shift(5.0, 0.0) is True
        assert mock_view.Origin.X == pytest.approx(105.04512, abs=1e-9)
        # The axis without an offset keeps its exact value, no rounding nudge
        assert mock_view.Origin.Y == pytest.approx(200.04987, abs=1e-9)

    def test_restores_origin_when_modify_fails(self, wrapper: TeklaDrawingView, mock_view: MagicMock, exact_origin):
        mock_view.Modify.return_value = False
        assert wrapper.shift(5.0, 3.0) is False
        assert (mock_view.Origin.X, mock_view.Origin.Y) == pytest.approx((100.04512, 200.04987), abs=1e-9)

    def test_restores_origin_when_modify_raises(self, wrapper: TeklaDrawingView, mock_view: MagicMock, exact_origin):
        mock_view.Modify.side_effect = RuntimeError("boom")
        with pytest.raises(RuntimeError, match="boom"):
            wrapper.shift(5.0, 3.0)
        assert (mock_view.Origin.X, mock_view.Origin.Y) == pytest.approx((100.04512, 200.04987), abs=1e-9)


class TestToSheet:
    def test_scales_from_exact_origin(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        mock_view.Origin = SimpleNamespace(X=10.04, Y=20.06, Z=0.0)
        # Scale 0.5 in the fixture: 1 mm in the view is 2 mm on the sheet
        assert wrapper.to_sheet(3.0, -4.0) == pytest.approx((16.04, 12.06))


class TestModify:
    def test_returns_true_on_success(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        assert wrapper.modify() is True

    def test_returns_false_on_failure(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        mock_view.Modify.return_value = False
        assert wrapper.modify() is False

    def test_forwards_call(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        wrapper.modify()
        mock_view.Modify.assert_called_once_with()


class TestDelete:
    def test_returns_true_on_success(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        assert wrapper.delete() is True

    def test_returns_false_on_failure(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        mock_view.Delete.return_value = False
        assert wrapper.delete() is False

    def test_forwards_call(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        wrapper.delete()
        mock_view.Delete.assert_called_once_with()


class TestSetAttributes:
    def test_sets_scale_and_modifies(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        assert wrapper.set_attributes(scale=1.0) is True
        assert mock_view.Attributes.Scale == 1.0
        mock_view.Modify.assert_called_once_with()

    def test_returns_false_when_modify_fails(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        mock_view.Modify.return_value = False
        assert wrapper.set_attributes(scale=0.25) is False

    def test_reassigns_attributes(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        wrapper.set_attributes(scale=2.0)
        assert mock_view.Attributes.Scale == 2.0

    def test_sets_multiple_attributes(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        wrapper.set_attributes(scale=2.0, reflected_view=True, unfolded_view=False)
        assert mock_view.Attributes.Scale == 2.0
        assert mock_view.Attributes.ReflectedView is True
        assert mock_view.Attributes.UnfoldedView is False

    def test_unset_attributes_are_left_unchanged(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        mock_view.Attributes.ReflectedView = "untouched"
        wrapper.set_attributes(scale=2.0)
        assert mock_view.Attributes.ReflectedView == "untouched"


class TestViewKeyFallback:
    def test_fallback_to_origin_on_reflection_failure(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        with patch.object(mock_view.GetType(), "GetProperty", return_value=None):
            key = wrapper.view_key
            assert key == "FrontView_100_200"

    def test_fallback_to_origin_on_reflection_exception(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        mock_view.GetType().GetProperty.side_effect = Exception("boom")
        key = wrapper.view_key
        assert key == "FrontView_100_200"

    def test_includes_identifier_id_when_available(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        mock_id = MagicMock()
        mock_id.ID = 42
        mock_view.GetType().GetProperty.return_value.GetValue.return_value = mock_id
        key = wrapper.view_key
        assert key == "FrontView_42"


class TestViewKeyStability:
    def test_different_views_have_different_keys(self, mock_view: MagicMock):
        v1 = MagicMock()
        v1.Origin.X = 100.0
        v1.Origin.Y = 200.0
        v1.ViewType = "FrontView"

        v2 = MagicMock()
        v2.Origin.X = 300.0
        v2.Origin.Y = 400.0
        v2.ViewType = "SectionView"

        with patch.object(v1.GetType(), "GetProperty", return_value=None), patch.object(v2.GetType(), "GetProperty", return_value=None):
            w1 = TeklaDrawingView(v1)
            w2 = TeklaDrawingView(v2)
            assert w1.view_key != w2.view_key


class TestGetAllObjects:
    def test_returns_list_of_objects(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        obj_a, obj_b = MagicMock(), MagicMock()
        enum = MagicMock()
        enum.MoveNext.side_effect = [True, True, False]
        enum.Current = obj_a
        mock_view.GetAllObjects.return_value = enum

        # Make Current return different values on successive calls
        type(enum).Current = property(lambda self, _objs=[obj_a, obj_b]: _objs.pop(0))  # type: ignore[misc]
        result = wrapper.get_all_objects()
        assert result == [obj_a, obj_b]

    def test_filters_none_objects(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        enum = MagicMock()
        enum.MoveNext.side_effect = [True, True, False]
        currents = [None, MagicMock()]
        type(enum).Current = property(lambda self, c=currents: c.pop(0))  # type: ignore[misc]
        mock_view.GetAllObjects.return_value = enum

        result = wrapper.get_all_objects()
        assert len(result) == 1

    def test_returns_empty_list_for_empty_view(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        enum = MagicMock()
        enum.MoveNext.return_value = False
        mock_view.GetAllObjects.return_value = enum

        assert wrapper.get_all_objects() == []

    def test_returns_none_when_get_all_objects_raises(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        mock_view.GetAllObjects.side_effect = Exception("disconnected")
        assert wrapper.get_all_objects() is None

    def test_returns_none_when_move_next_raises(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        enum = MagicMock()
        enum.MoveNext.side_effect = Exception("mid-enumeration failure")
        mock_view.GetAllObjects.return_value = enum

        assert wrapper.get_all_objects() is None

    def test_passes_type_filter_to_tekla(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        enum = MagicMock()
        enum.MoveNext.return_value = False
        mock_view.GetAllObjects.return_value = enum

        class FakeCloud:
            pass

        with patch("tekla_mcp_server.tekla.wrappers.view.SystemArray") as mock_array:
            wrapper.get_all_objects([FakeCloud])
            mock_array.__getitem__.return_value.assert_called_once_with([FakeCloud])
            mock_view.GetAllObjects.assert_called_once()

    def test_no_type_filter_calls_tekla_without_args(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        enum = MagicMock()
        enum.MoveNext.return_value = False
        mock_view.GetAllObjects.return_value = enum

        wrapper.get_all_objects()

        mock_view.GetAllObjects.assert_called_once_with()


class TestLabel:
    def test_joins_non_empty_slots_with_pipe(self, wrapper: TeklaDrawingView):
        assert wrapper.label == "F - F | 1:30"

    def test_skips_empty_slots(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        mock_view.Attributes.TagsAttributes = MagicMock(
            TagA1=_make_tag_a(TextElement("B")),
            TagA2=_make_tag_a(),
            TagA3=_make_tag_a(TextElement("B")),
            TagA4=_make_tag_a(),
            TagA5=_make_tag_a(),
        )
        assert wrapper.label == "B | B"

    def test_skips_none_slots(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        mock_view.Attributes.TagsAttributes = MagicMock(TagA1=_make_tag_a(TextElement("B")), TagA2=None, TagA3=None, TagA4=None, TagA5=None)
        assert wrapper.label == "B"

    def test_returns_empty_string_when_no_tags_attributes(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        mock_view.Attributes = MagicMock(spec=["Scale"])
        assert wrapper.label == ""

    def test_returns_empty_string_when_all_slots_empty(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        mock_view.Attributes.TagsAttributes = MagicMock(TagA1=_make_tag_a(), TagA2=_make_tag_a(), TagA3=_make_tag_a(), TagA4=_make_tag_a(), TagA5=_make_tag_a())
        assert wrapper.label == ""


class TestToDict:
    def test_returns_dict_with_all_keys(self, wrapper: TeklaDrawingView):
        d = wrapper.to_dict()
        expected_keys = {
            "name",
            "label",
            "view_key",
            "view_type",
            "is_sheet",
            "origin_x",
            "origin_y",
            "frame_origin_x",
            "frame_origin_y",
            "width",
            "height",
            "sheet_number",
            "display_settings",
        }
        assert set(d.keys()) == expected_keys

    def test_values_match_properties(self, wrapper: TeklaDrawingView, mock_view: MagicMock):
        d = wrapper.to_dict()
        assert d["is_sheet"] == mock_view.IsSheet
        assert d["origin_x"] == round(mock_view.Origin.X, 1)
        assert d["origin_y"] == round(mock_view.Origin.Y, 1)
        assert d["width"] == round(mock_view.Width, 1)
        assert d["height"] == round(mock_view.Height, 1)
        assert d["display_settings"] == {
            "scale": mock_view.Attributes.Scale,
            "show_part_openings_or_recess_symbol": mock_view.Attributes.ShowPartOpeningsOrRecessSymbol,
            "reflected_view": mock_view.Attributes.ReflectedView,
            "undeformed_view": mock_view.Attributes.UndeformedView,
            "unfolded_view": mock_view.Attributes.UnfoldedView,
        }

    def test_sheet_view_omits_display_settings(self, mock_view: MagicMock):
        mock_view.IsSheet = True
        wrapper = TeklaDrawingView(mock_view)
        d = wrapper.to_dict()
        assert "display_settings" not in d
        assert "scale" not in d
        assert d["is_sheet"] is True
