"""
Functional tests for drawings_provider.

Tests drawing retrieval, property retrieval, mark collision detection,
open/close drawing, view listing, move, scale, and delete operations.
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest
from unittest.mock import patch

from tekla_mcp_server.config import get_export_output_dir
from tekla_mcp_server.models import MarkGroup, ViewAttributes
from tekla_mcp_server.providers.drawings_provider import (
    _find_mark_properties_file,
    add_marks,
    align_section_views,
    check_for_unattached_dimensions,
    check_drawing_collisions,
    check_for_unmarked_objects,
    close_drawing,
    create_drawings,
    create_section_view,
    delete_drawing_objects,
    delete_drawings,
    delete_views,
    export_drawings,
    get_drawings,
    get_drawings_properties,
    get_drawing_views,
    get_view_annotations,
    get_view_objects,
    move_view,
    open_drawing,
    print_drawings,
    set_drawings_issue_state,
    set_drawings_properties,
    set_views_attributes,
    update_drawings,
)
from tekla_mcp_server.tekla.drawing_utils import extract_annotation_content
from tekla_mcp_server.providers.operations_provider import number_modified_objects
from tekla_mcp_server.tekla.loader import Assembly, AssemblyDrawing, CastUnitDrawing, DrawingText, Mark, Part, Point, PointList, SinglePartDrawing, StraightDimensionSetHandler, Vector
from tekla_mcp_server.tekla.wrappers.drawing_handler import TeklaDrawingHandler
from tekla_mcp_server.tekla.wrappers.model import TeklaModel
from tekla_mcp_server.utils import normalize_guid, resolve_model_relative_dir


def _delete_all_clouds():
    """
    Delete every cloud in the active drawing, so a scratch drawing stays clean.
    """
    view_keys = [v["view_key"] for v in get_drawing_views().structured_content["views"]]
    delete_drawing_objects(view_keys=view_keys, object_types=["check_clouds", "revision_clouds"], confirm_all=True)


def _skip_if_drawings_selected():
    """
    Skip the test if Tekla's Document Manager currently has a drawing selected.

    Tools that take an optional `marks` list fall back to the Document
    Manager's current selection when `marks` is omitted - so a
    "no marks and nothing selected" test only proves its point when nothing
    is selected. The Tekla Open API's `DrawingSelector` exposes only
    `GetSelected()`, with no way to clear the selection from code, so this
    suite cannot reset that precondition. It can only detect and skip when
    it isn't met (e.g. a drawing left selected from manual use).
    """
    handler = TeklaDrawingHandler()
    if list(handler.handler.GetDrawingSelector().GetSelected()):
        pytest.skip("A drawing is currently selected in the Tekla Document Manager - cannot test the 'nothing selected' path")


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    """Close any open drawing before and after the module runs."""
    handler = TeklaDrawingHandler()
    if handler.get_active_drawing() is not None:
        handler.close_active_drawing()
    yield
    if handler.get_active_drawing() is not None:
        handler.close_active_drawing()


@pytest.fixture(scope="module")
def ga_mark():
    """Return the mark of a GA drawing in the model."""
    result = get_drawings(drawing_type="G")
    marks = result.structured_content.get("marks", [])
    if not marks:
        pytest.skip("No GA drawings available in model")
    return marks[0]


@pytest.fixture(scope="module")
def cu_mark(mcp_test_drawings):
    """Return the mark of the cast unit drawing of a new MCP_TEST_ wall."""
    return mcp_test_drawings["cast_unit"]


@pytest.fixture(scope="module")
def spare_mark(mcp_test_drawings):
    """Return the mark of a second cast unit drawing, for tests that change drawing properties."""
    return mcp_test_drawings["cast_unit_spare"]


@pytest.fixture
def scratch_mark(mcp_test_drawings):
    """Create a cast unit drawing of a wall that has none for a test that changes it, and delete it afterwards."""
    sc = create_drawings(guids=[mcp_test_drawings["undrawn_wall2_guid"]]).structured_content
    assert sc["status"] == "success", sc
    mark = sc["created"][0]["drawing_mark"]
    yield mark
    handler = TeklaDrawingHandler()
    if handler.get_active_drawing() is not None:
        handler.close_active_drawing(save=False)
    found, _ = handler.find_drawings_by_marks([mark])
    for drawing in found:
        drawing.delete()


@pytest.fixture(scope="module")
def assembly_mark(mcp_test_drawings):
    """Return the mark of the assembly drawing of a new MCP_TEST_ steel beam."""
    return mcp_test_drawings["assembly"]


class TestNothingSelected:
    """
    Tools that fall back to the Document Manager selection fail when nothing is selected.

    Runs first in the module, because print, export and the DXF checks leave drawings selected
    in the Document Manager and the API cannot clear that selection.
    """

    @pytest.mark.parametrize(
        ("tool", "kwargs", "text"),
        [
            (get_drawings_properties, {}, ""),
            (print_drawings, {}, "no drawings"),
            (export_drawings, {}, "no drawings"),
            (set_drawings_properties, {"title1": "MCP_TEST_TITLE1"}, ""),
            (set_drawings_issue_state, {"action": "issue"}, ""),
            (update_drawings, {}, ""),
            (check_drawing_collisions, {}, ""),
            (check_for_unattached_dimensions, {}, ""),
        ],
    )
    def test_no_marks_and_nothing_selected_is_an_error(self, tool, kwargs, text):
        _skip_if_drawings_selected()
        sc = tool(**kwargs).structured_content
        assert sc["status"] == "error"
        assert text in sc["message"].lower()


class TestMcpTestDrawings:
    """Tests on the drawings the `mcp_test_drawings` fixture creates for new MCP_TEST_ objects."""

    def test_every_kind_of_drawing_was_created(self, mcp_test_drawings):
        """Cast unit, single-part and assembly drawings exist with their own marks."""
        marks = {mcp_test_drawings[k] for k in ("cast_unit", "cast_unit_spare", "single_part", "assembly")}
        assert len(marks) == 4
        drawings = get_drawings_properties(marks=sorted(marks)).structured_content["drawings"]
        assert {d["mark"] for d in drawings} == marks
        assert {d["drawing_type"] for d in drawings} == {"C", "W", "A"}

    def test_cast_unit_drawing_has_views(self, cu_mark):
        """A new cast unit drawing has views, and the wall is in them."""
        open_drawing(mark=cu_mark)
        try:
            views = get_drawing_views().structured_content["views"]
            assert {"FrontView", "SectionView"} <= {v["view_type"] for v in views}
        finally:
            close_drawing(save=False)

    def test_wall_reinforcement_is_in_the_drawing(self, cu_mark):
        """The mesh bars of the wall are drawn, so the mark check sees reinforcement."""
        open_drawing(mark=cu_mark)
        try:
            sc = check_for_unmarked_objects().structured_content
            assert sc["counts_by_category"]["reinforcement"]["total"] > 0
        finally:
            close_drawing(save=False)


class TestDeleteDrawings:
    """Tests for delete_drawings. Deletes a throwaway drawing it creates itself."""

    @pytest.fixture
    def throwaway_mark(self, mcp_test_drawings):
        """Create a cast unit drawing for a wall that has none, and remove it again if the test did not."""
        sc = create_drawings(guids=[mcp_test_drawings["undrawn_wall_guid"]]).structured_content
        assert sc["status"] == "success", sc
        mark = sc["created"][0]["drawing_mark"]
        yield mark
        found, _ = TeklaDrawingHandler().find_drawings_by_marks([mark])
        for drawing in found:
            drawing.delete()

    def test_delete_removes_the_drawing(self, throwaway_mark, mcp_test_drawings):
        """The drawing is gone from the drawing list afterwards."""
        sc = delete_drawings(marks=[throwaway_mark]).structured_content
        assert sc["status"] == "success"
        assert sc["deleted_marks"] == [throwaway_mark]
        assert throwaway_mark not in get_drawings().structured_content["marks"]
        # Only the drawing goes, the wall it was made for stays
        assert list(TeklaModel().get_objects_by_guid([mcp_test_drawings["undrawn_wall_guid"]]))

    def test_unknown_mark_deletes_nothing(self, mcp_test_drawings):
        """A mark with no drawing fails the whole call, so the valid mark stays."""
        mark = mcp_test_drawings["single_part"]
        result = delete_drawings(marks=[mark, "MCP_NONEXISTENT_MARK"])
        assert result.structured_content["status"] == "error"
        assert mark in get_drawings().structured_content["marks"]

    def test_open_drawing_is_refused(self, mcp_test_drawings):
        """An open drawing is not deleted."""
        mark = mcp_test_drawings["single_part"]
        open_drawing(mark=mark)
        try:
            assert delete_drawings(marks=[mark]).structured_content["status"] == "error"
        finally:
            close_drawing(save=False)
        assert mark in get_drawings().structured_content["marks"]

    def test_empty_marks_are_an_error(self):
        """An empty list is rejected and never falls back to the selection."""
        assert delete_drawings(marks=[]).structured_content["status"] == "error"

    def test_issued_drawing_is_refused_until_unissued(self, throwaway_mark):
        """An issued drawing is kept, and goes once it is unissued."""
        assert set_drawings_issue_state(marks=[throwaway_mark], action="issue").structured_content["status"] == "success"
        try:
            assert delete_drawings(marks=[throwaway_mark]).structured_content["status"] == "error"
            assert throwaway_mark in get_drawings().structured_content["marks"]
        finally:
            set_drawings_issue_state(marks=[throwaway_mark], action="unissue")
        assert delete_drawings(marks=[throwaway_mark]).structured_content["status"] == "success"


class TestGetDrawings:
    """Tests for get_drawings function."""

    def test_get_drawings_no_filters(self, mcp_test_drawings):
        """Call get_drawings without any arguments, the new MCP_TEST_ drawings are listed."""
        result = get_drawings()

        assert result.structured_content["status"] == "success"
        assert {mcp_test_drawings[k] for k in ("cast_unit", "cast_unit_spare", "single_part", "assembly")} <= set(result.structured_content["marks"])

    @pytest.mark.parametrize(("drawing_type", "kind"), [("C", "cast_unit"), ("W", "single_part"), ("A", "assembly")])
    def test_get_drawings_by_type(self, mcp_test_drawings, drawing_type, kind):
        """The type filter returns the new drawing of that type."""
        assert mcp_test_drawings[kind] in get_drawings(drawing_type=drawing_type).structured_content["marks"]

    def test_get_drawings_invalid_type(self):
        """Invalid drawing type is rejected."""
        result = get_drawings(drawing_type="U")

        assert result.structured_content["status"] == "error"

    def test_get_drawings_with_mark_filter(self):
        """Test filtering by mark using StringFilterOption."""
        result = get_drawings(mark_filter={"conditions": {"match_type": "Starts With", "value": "["}, "logic": "AND"})

        assert result.structured_content["status"] == "success"


class TestGetDrawingsProperties:
    """Tests for get_drawings_properties function."""

    def test_get_drawings_properties_with_mark(self):
        """Get a GA drawing and check its properties."""
        drawings_result = get_drawings(drawing_type="G")
        marks = drawings_result.structured_content.get("marks", [])

        if not marks:
            pytest.skip("No GA drawings available in model")

        result = get_drawings_properties(marks=[marks[0]])

        assert result.structured_content["selected_count"] == 1
        assert len(result.structured_content["drawings"]) == 1
        drawing = result.structured_content["drawings"][0]
        assert drawing["drawing_type"] == "G"
        # Revision_mark must always be present
        assert "revision_mark" in drawing
        assert drawing["revision_mark"] is None or isinstance(drawing["revision_mark"], str)
        # User-defined attributes must always be present as a dict
        assert isinstance(drawing["user_properties"], dict)


class TestEmptyMarks:
    """An empty `marks` list acts on no drawing, even when drawings are selected."""

    @pytest.fixture(autouse=True)
    def ensure_no_open_drawing(self):
        """Print, export and the DXF checks require no drawing to be open."""
        handler = TeklaDrawingHandler()
        if handler.get_active_drawing() is not None:
            handler.close_active_drawing(save=False)
        yield

    @pytest.mark.parametrize(
        ("tool", "kwargs", "verb"),
        [
            (get_drawings_properties, {}, "read"),
            (set_drawings_properties, {"title1": "MCP_TEST_TITLE1"}, "updated"),
            (set_drawings_issue_state, {"action": "issue"}, "issued"),
            (update_drawings, {}, "updated"),
            (print_drawings, {}, "printed"),
            (export_drawings, {}, "exported"),
            (check_drawing_collisions, {}, "checked"),
            (check_for_unattached_dimensions, {}, "checked"),
        ],
    )
    def test_empty_marks_do_nothing(self, tool, kwargs, verb):
        sc = tool(marks=[], **kwargs).structured_content
        assert sc["status"] == "warning"
        assert sc["message"] == f"No drawing marks given, nothing {verb}"


class TestPrintDrawings:
    """Tests for print_drawings function."""

    @pytest.fixture(autouse=True)
    def ensure_no_open_drawing_and_clean_output(self):
        """Printing requires no open drawing, and the PDFs this test creates are removed again."""
        handler = TeklaDrawingHandler()
        if handler.get_active_drawing() is not None:
            handler.close_active_drawing(save=False)
        output_dir = Path(resolve_model_relative_dir(get_export_output_dir(), TeklaModel().model_path))
        before = set(output_dir.glob("*")) if output_dir.is_dir() else set()
        yield
        if output_dir.is_dir():
            for path in set(output_dir.glob("*")) - before:
                path.unlink(missing_ok=True)

    def test_print_new_drawing_makes_a_pdf(self, cu_mark):
        """A new cast unit drawing prints to one PDF file."""
        sc = print_drawings(marks=[cu_mark]).structured_content
        assert sc["status"] == "success", sc
        assert sc["total"] == 1 and sc["exported"] == 1
        assert len(sc["files"]) == 1 and sc["files"][0].lower().endswith(".pdf")

    def test_print_open_drawing_is_refused(self, cu_mark):
        """A drawing that is open blocks printing."""
        open_drawing(mark=cu_mark)
        try:
            assert print_drawings(marks=[cu_mark]).structured_content["status"] == "error"
        finally:
            close_drawing(save=False)

    def test_print_unknown_mark_prints_nothing(self):
        """A mark with no drawing fails the whole call."""
        assert print_drawings(marks=["MCP_NONEXISTENT_MARK"]).structured_content["status"] == "error"


class TestExportDrawings:
    """Tests for export_drawings function."""

    @pytest.fixture(autouse=True)
    def ensure_no_open_drawing(self):
        """Export requires no drawing to be open."""
        handler = TeklaDrawingHandler()
        if handler.get_active_drawing() is not None:
            handler.close_active_drawing(save=True)
        yield

    @pytest.fixture(autouse=True)
    def cleanup_exported_files(self):
        """
        Remove files this test creates in the configured export output folder.

        Leftover files from a prior test run cause Tekla's export dialog to
        prompt "Overwrite?" on the next on-the-go export, which the macro
        cannot answer and which the snapshot-diff misreports as 'partial'.
        """
        model_path = TeklaModel().model_path
        output_dir = Path(resolve_model_relative_dir(get_export_output_dir(), model_path))
        before = set(output_dir.glob("*")) if output_dir.is_dir() else set()
        yield
        if output_dir.is_dir():
            for path in set(output_dir.glob("*")) - before:
                path.unlink(missing_ok=True)

    def test_export_drawings_open_drawing_rejected(self, cu_mark):
        """Export is rejected while a drawing is open."""
        open_drawing(mark=cu_mark)
        try:
            result = export_drawings(marks=[cu_mark])
            assert result.structured_content["status"] == "error"
            assert "open" in result.structured_content["message"].lower()
        finally:
            close_drawing(save=False)

    def test_export_drawings_on_the_go_dxf(self, cu_mark):
        """On-the-go DXF export produces a file in the configured output folder."""
        result = export_drawings(marks=[cu_mark], drawing_format="dxf")
        sc = result.structured_content

        assert sc["status"] == "success"
        assert sc["format"] == "dxf"
        assert sc["exported"] >= 1
        assert all(name.endswith(".dxf") for name in sc["files"])

    def test_export_drawings_dwg_version(self, cu_mark):
        """DWG export at a non-default version produces a .dwg file."""
        result = export_drawings(marks=[cu_mark], drawing_format="dwg", version="2013")
        sc = result.structured_content

        assert sc["status"] == "success"
        assert sc["format"] == "dwg"
        assert sc["version"] == "2013"
        assert all(name.endswith(".dwg") for name in sc["files"])

    def test_export_drawings_invalid_version_rejected(self, cu_mark):
        """An unsupported version is rejected by enum validation."""
        result = export_drawings(marks=[cu_mark], version="2018")

        assert result.structured_content["status"] == "error"

    def test_export_drawings_invalid_version_string_rejected(self, cu_mark):
        """A non-numeric version string is rejected by enum validation."""
        result = export_drawings(marks=[cu_mark], version="abc")

        assert result.structured_content["status"] == "error"

    def test_export_drawings_invalid_format_rejected(self, cu_mark):
        """An unsupported format is rejected by enum validation."""
        result = export_drawings(marks=[cu_mark], drawing_format="pdf")

        assert result.structured_content["status"] == "error"

    def test_export_drawings_nonexistent_setting_rejected(self, cu_mark):
        """A named setting that does not exist in Document Manager is rejected."""
        result = export_drawings(marks=[cu_mark], export_settings="MCP_TEST_NONEXISTENT_SETTING")

        assert result.structured_content["status"] == "error"

    def test_export_drawings_dgn(self, cu_mark):
        """DGN export produces a .dgn file, defaulting to version 2010."""
        result = export_drawings(marks=[cu_mark], drawing_format="dgn")
        sc = result.structured_content

        assert sc["status"] == "success"
        assert sc["format"] == "dgn"
        assert sc["version"] == "2010"
        assert all(name.endswith(".dgn") for name in sc["files"])

    def test_export_drawings_dgn_with_version(self, cu_mark):
        """DGN accepts an explicit version, same as DWG/DXF."""
        result = export_drawings(marks=[cu_mark], drawing_format="dgn", version="2013")
        sc = result.structured_content

        assert sc["status"] == "success"
        assert sc["version"] == "2013"

    def test_export_drawings_rejects_non_existent_absolute_dir(self, cu_mark):
        """On-the-go export errors when output_dir is an absolute path that does not exist."""
        non_existent = os.path.join(tempfile.gettempdir(), "MCP_TEST_NONEXISTENT_12345")
        assert not os.path.isdir(non_existent)
        with patch("tekla_mcp_server.providers.drawings_provider.get_export_output_dir", return_value=non_existent):
            with patch("tekla_mcp_server.providers.drawings_provider.get_default_export_settings", return_value=""):
                result = export_drawings(marks=[cu_mark])
                sc = result.structured_content
                assert sc["status"] == "error"
                assert "does not exist" in sc["message"]

    def test_export_drawings_rejects_non_existent_relative_dir(self, cu_mark):
        """On-the-go export errors when output_dir is a relative path that does not exist."""
        with patch("tekla_mcp_server.providers.drawings_provider.get_export_output_dir", return_value=".\\MCP_TEST_NONEXISTENT_REL"):
            with patch("tekla_mcp_server.providers.drawings_provider.get_default_export_settings", return_value=""):
                result = export_drawings(marks=[cu_mark])
                sc = result.structured_content
                assert sc["status"] == "error"
                assert "does not exist" in sc["message"]

    def test_export_drawings_accepts_existing_absolute_dir(self, cu_mark):
        """On-the-go export succeeds when output_dir is an existing absolute path."""
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch("tekla_mcp_server.providers.drawings_provider.get_export_output_dir", return_value=tmpdir):
                with patch("tekla_mcp_server.providers.drawings_provider.get_default_export_settings", return_value=""):
                    result = export_drawings(marks=[cu_mark], drawing_format="dxf")
                    sc = result.structured_content
                    assert sc["status"] == "success"
                    assert sc["format"] == "dxf"
                    assert sc["exported"] >= 1

    def test_export_drawings_rejects_non_existent_dir_dwg(self, cu_mark):
        """Error reported for non-existent dir regardless of format."""
        with patch("tekla_mcp_server.providers.drawings_provider.get_export_output_dir", return_value="Z:\\MCP_TEST_NONEXISTENT_DWG"):
            with patch("tekla_mcp_server.providers.drawings_provider.get_default_export_settings", return_value=""):
                result = export_drawings(marks=[cu_mark], drawing_format="dwg", version="2013")
                sc = result.structured_content
                assert sc["status"] == "error"
                assert "does not exist" in sc["message"]

    def test_export_drawings_rejects_non_existent_dir_dgn(self, cu_mark):
        """Error reported for non-existent dir with DGN format."""
        with patch("tekla_mcp_server.providers.drawings_provider.get_export_output_dir", return_value="Z:\\MCP_TEST_NONEXISTENT_DGN"):
            with patch("tekla_mcp_server.providers.drawings_provider.get_default_export_settings", return_value=""):
                result = export_drawings(marks=[cu_mark], drawing_format="dgn")
                sc = result.structured_content
                assert sc["status"] == "error"
                assert "does not exist" in sc["message"]


class TestOpenCloseDrawing:
    """Tests for opening and closing drawings."""

    @pytest.fixture(autouse=True)
    def ensure_no_open_drawing(self):
        """Close any open drawing before each test."""
        handler = TeklaDrawingHandler()
        if handler.get_active_drawing() is not None:
            handler.close_active_drawing()
        yield

    def test_open_drawing(self, cu_mark):
        """Open a cast unit drawing."""
        result = open_drawing(mark=cu_mark)
        assert result.structured_content["status"] == "success"
        assert result.structured_content["drawing_mark"] == cu_mark
        assert result.structured_content["drawing_type"] == "C"
        close_drawing(save=False)

    def test_open_drawing_already_open(self, cu_mark):
        """Opening when a drawing is already open raises an error."""
        open_drawing(mark=cu_mark)
        result = open_drawing(mark=cu_mark)
        assert result.structured_content["status"] == "error"
        close_drawing(save=False)

    def test_open_drawing_invalid_mark(self):
        """Opening with an invalid mark raises an error."""
        result = open_drawing(mark="MCP_NONEXISTENT_DRAWING")
        assert result.structured_content["status"] == "error"

    def test_close_drawing_no_open_drawing(self):
        """Closing when no drawing is open raises an error."""
        result = close_drawing()
        assert result.structured_content["status"] == "error"

    def test_close_drawing_with_save(self, cu_mark):
        """Close a drawing with save=True."""
        open_drawing(mark=cu_mark)
        result = close_drawing(save=True)
        assert result.structured_content["status"] == "success"
        assert result.structured_content["drawing_is_saved"] is True

    def test_close_drawing_without_save(self, cu_mark):
        """Close a drawing with save=False."""
        open_drawing(mark=cu_mark)
        result = close_drawing(save=False)
        assert result.structured_content["status"] == "success"
        assert result.structured_content["drawing_is_saved"] is False


class TestGetDrawingViews:
    """Tests for get_drawing_views function."""

    @pytest.fixture(autouse=True)
    def ensure_no_open_drawing(self):
        """Close any open drawing before each test."""
        handler = TeklaDrawingHandler()
        if handler.get_active_drawing() is not None:
            handler.close_active_drawing()
        yield

    def test_get_views_no_open_drawing(self):
        """Getting views when no drawing is open raises an error."""
        result = get_drawing_views()
        assert result.structured_content["status"] == "error"

    def test_get_views_success(self, cu_mark):
        """Get views from an open cast unit drawing."""
        open_drawing(mark=cu_mark)
        result = get_drawing_views()
        assert result.structured_content["status"] == "success"
        assert result.structured_content["view_count"] >= 1
        assert "sheet_count" in result.structured_content
        assert len(result.structured_content["views"]) >= 1
        close_drawing(save=False)

    def test_get_views_keys_are_unique(self, cu_mark):
        """Each view has a unique view_key."""
        open_drawing(mark=cu_mark)
        result = get_drawing_views()
        keys = [v["view_key"] for v in result.structured_content["views"]]
        assert len(keys) == len(set(keys))
        close_drawing(save=False)

    def test_get_views_all_have_required_fields(self, cu_mark):
        """Sheet and non-sheet views expose different field sets."""
        open_drawing(mark=cu_mark)
        result = get_drawing_views()
        common = {"name", "view_key", "view_type", "is_sheet", "origin_x", "origin_y", "width", "height"}
        # The sheet view has no label, frame origin, sheet number or display settings
        sheet_keys = common
        non_sheet_keys = common | {"label", "frame_origin_x", "frame_origin_y", "sheet_number", "display_settings"}
        for view in result.structured_content["views"]:
            expected = sheet_keys if view["is_sheet"] else non_sheet_keys
            assert set(view.keys()) == expected
        close_drawing(save=False)


class TestMoveView:
    """Tests for move_view function."""

    @pytest.fixture(autouse=True)
    def ensure_no_open_drawing(self):
        """Close any open drawing before each test."""
        handler = TeklaDrawingHandler()
        if handler.get_active_drawing() is not None:
            handler.close_active_drawing()
        yield

    def test_move_no_open_drawing(self):
        """Moving a view when no drawing is open raises an error."""
        result = move_view(view_key="dummy", dx=10, dy=10)
        assert result.structured_content["status"] == "error"

    def test_move_invalid_view_key(self, cu_mark):
        """Moving a non-existent view raises an error."""
        open_drawing(mark=cu_mark)
        result = move_view(view_key="MCP_NONEXISTENT_VIEW", dx=10, dy=10)
        assert result.structured_content["status"] == "error"
        close_drawing(save=False)

    def _first_non_sheet_view_key(self):
        """Return view_key of the first non-sheet view, or None."""
        views = get_drawing_views().structured_content["views"]
        for v in views:
            if not v["is_sheet"]:
                return v["view_key"]
        return None

    def test_move_non_sheet_view(self, cu_mark):
        """Move a non-sheet view by an offset."""
        open_drawing(mark=cu_mark)
        key = self._first_non_sheet_view_key()
        if key is None:
            pytest.skip("No non-sheet view available to move")
        result = move_view(view_key=key, dx=10, dy=5)
        assert result.structured_content["status"] == "success"
        assert result.structured_content["view_key"] == key
        assert result.structured_content["new_origin_x"] is not None
        assert result.structured_content["new_origin_y"] is not None
        close_drawing(save=False)


class TestSetViewsAttributes:
    """Tests for set_views_attributes function."""

    @pytest.fixture(autouse=True)
    def ensure_no_open_drawing(self):
        """Close any open drawing before each test."""
        handler = TeklaDrawingHandler()
        if handler.get_active_drawing() is not None:
            handler.close_active_drawing()
        yield

    def test_set_scale_no_open_drawing(self):
        """Setting attributes when no drawing is open raises an error."""
        result = set_views_attributes(views_attributes=[ViewAttributes(view_key="dummy", scale=20.0)])
        assert result.structured_content["status"] == "error"

    def test_set_scale_invalid_view_key(self, cu_mark):
        """Setting attributes on a non-existent view."""
        open_drawing(mark=cu_mark)
        result = set_views_attributes(views_attributes=[ViewAttributes(view_key="MCP_NONEXISTENT_VIEW", scale=20.0)])
        assert result.structured_content["status"] == "error"
        close_drawing(save=False)

    def test_set_scale_empty_list(self):
        """An empty list raises an error."""
        result = set_views_attributes(views_attributes=[])
        assert result.structured_content["status"] == "error"

    def test_set_scale_on_non_sheet_view(self, cu_mark):
        """Set scale on a non-sheet view."""
        open_drawing(mark=cu_mark)
        key = _first_non_sheet_view_key()
        if key is None:
            pytest.skip("No non-sheet view available")
        result = set_views_attributes(views_attributes=[ViewAttributes(view_key=key, scale=20.0)])
        assert result.structured_content["status"] == "success"
        assert result.structured_content["succeeded"] == 1
        assert result.structured_content["results"][0]["updated"] == {"scale": 20.0}
        close_drawing(save=False)

    def test_set_boolean_attribute_on_non_sheet_view(self, cu_mark):
        """Set a non-scale display attribute on a non-sheet view."""
        open_drawing(mark=cu_mark)
        key = _first_non_sheet_view_key()
        if key is None:
            pytest.skip("No non-sheet view available")
        result = set_views_attributes(views_attributes=[ViewAttributes(view_key=key, reflected_view=True)])
        assert result.structured_content["status"] == "success"
        assert result.structured_content["succeeded"] == 1
        assert result.structured_content["results"][0]["updated"] == {"reflected_view": True}
        close_drawing(save=False)

    def test_set_scale_on_sheet_view_rejected(self, cu_mark):
        """The sheet view has no scale, so it is rejected, not scaled."""
        open_drawing(mark=cu_mark)
        views = get_drawing_views().structured_content["views"]
        sheet_key = next((v["view_key"] for v in views if v["is_sheet"]), None)
        if sheet_key is None:
            pytest.skip("No sheet view found")
        result = set_views_attributes(views_attributes=[ViewAttributes(view_key=sheet_key, scale=20.0)])
        sc = result.structured_content
        assert sc["status"] == "error"
        assert sc["succeeded"] == 0
        assert sc["results"][0]["status"] == "failed"
        assert "sheet" in sc["results"][0]["message"].lower()
        close_drawing(save=False)

    def test_set_scale_multiple_non_sheet_views(self, cu_mark):
        """Set scale on all non-sheet views at once; the sheet is not included."""
        open_drawing(mark=cu_mark)
        views = get_drawing_views().structured_content["views"]
        non_sheet = [v for v in views if not v["is_sheet"]]
        if len(non_sheet) < 2:
            pytest.skip("Need at least 2 non-sheet views for multi-scale test")
        updates = [ViewAttributes(view_key=v["view_key"], scale=30.0) for v in non_sheet]
        result = set_views_attributes(views_attributes=updates)
        assert result.structured_content["status"] == "success"
        assert result.structured_content["succeeded"] == len(non_sheet)
        close_drawing(save=False)


class TestDeleteViews:
    """Tests for delete_views function."""

    @pytest.fixture(autouse=True)
    def ensure_no_open_drawing(self):
        """Close any open drawing before each test."""
        handler = TeklaDrawingHandler()
        if handler.get_active_drawing() is not None:
            handler.close_active_drawing()
        yield

    def test_delete_no_open_drawing(self):
        """Deleting views when no drawing is open raises an error."""
        result = delete_views(view_keys=["dummy"])
        assert result.structured_content["status"] == "error"

    def test_delete_invalid_view_key(self, cu_mark):
        """Deleting a non-existent view."""
        open_drawing(mark=cu_mark)
        result = delete_views(view_keys=["MCP_NONEXISTENT_VIEW"])
        assert result.structured_content["status"] == "error"
        close_drawing(save=False)

    def _non_sheet_view_keys(self, count=1):
        """Return view_keys of non-sheet views, up to count."""
        views = get_drawing_views().structured_content["views"]
        keys = [v["view_key"] for v in views if not v["is_sheet"]]
        return keys[:count]

    def test_delete_single_non_sheet_view(self, cu_mark):
        """Delete a single non-sheet view."""
        open_drawing(mark=cu_mark)
        keys = self._non_sheet_view_keys()
        if not keys:
            pytest.skip("No non-sheet view available to delete")
        result = delete_views(view_keys=[keys[0]])
        assert result.structured_content["status"] == "success"
        assert result.structured_content["succeeded"] == 1
        remaining = get_drawing_views().structured_content["views"]
        assert all(v["view_key"] != keys[0] for v in remaining)
        close_drawing(save=False)

    def test_delete_empty_list_rejected(self):
        """An empty view_keys list is rejected before touching Tekla."""
        result = delete_views(view_keys=[])
        assert result.structured_content["status"] == "error"

    def test_delete_sheet_view_fails(self, cu_mark):
        """Deleting the sheet view should fail."""
        open_drawing(mark=cu_mark)
        views = get_drawing_views().structured_content["views"]
        sheet_key = next((v["view_key"] for v in views if v["is_sheet"]), None)
        if sheet_key is None:
            pytest.skip("No sheet view found")
        result = delete_views(view_keys=[sheet_key])
        assert result.structured_content["status"] == "error"
        assert result.structured_content["results"][0]["message"] == "Cannot delete the sheet view"
        close_drawing(save=False)

    def test_delete_duplicate_keys_deleted_once(self, cu_mark):
        """A repeated view key is deleted once and not reported as a failure."""
        open_drawing(mark=cu_mark)
        keys = self._non_sheet_view_keys()
        if not keys:
            pytest.skip("No non-sheet view available to delete")
        result = delete_views(view_keys=[keys[0], keys[0]])
        assert result.structured_content["status"] == "success"
        assert result.structured_content["total"] == 1
        assert result.structured_content["succeeded"] == 1
        close_drawing(save=False)


class TestDeleteDrawingObjects:
    """Tests for delete_drawing_objects function."""

    @pytest.fixture(autouse=True)
    def ensure_no_open_drawing(self):
        """Close any open drawing before each test."""
        handler = TeklaDrawingHandler()
        if handler.get_active_drawing() is not None:
            handler.close_active_drawing()
        yield

    @staticmethod
    def _insert_text(view_key: str, text: str) -> None:
        """Insert a text into a view of the active drawing."""
        handler = TeklaDrawingHandler()
        view = handler.get_view_by_key(view_key)
        assert DrawingText(view.view, Point(0, 0, 0), text).Insert()
        assert handler.require_active_drawing().commit_changes()

    @staticmethod
    def _count_texts(view_key: str, text: str) -> int:
        """Count the texts of a view that contain the given string."""
        view = TeklaDrawingHandler().get_view_by_key(view_key)
        return sum(1 for t in view.get_all_objects([DrawingText]) if text in t.TextString)

    @staticmethod
    def _model_view_key() -> str:
        """Return the key of the first non-sheet view of the active drawing."""
        views = get_drawing_views().structured_content["views"]
        keys = [v["view_key"] for v in views if not v["is_sheet"]]
        if not keys:
            pytest.skip("No non-sheet views available")
        return keys[0]

    def test_no_open_drawing_raises(self):
        """Raises when no drawing is open."""
        result = delete_drawing_objects(view_keys=["x"], object_types=["check_clouds"])
        assert result.structured_content["status"] == "error"

    def test_invalid_view_key_rejected(self, cu_mark):
        """A non-existent view_key is rejected."""
        open_drawing(mark=cu_mark)
        result = delete_drawing_objects(view_keys=["MCP_NONEXISTENT_VIEW"], object_types=["check_clouds"])
        assert result.structured_content["status"] == "error"
        close_drawing(save=False)

    def test_criterion_must_fit_object_types(self, cu_mark):
        """A criterion that a selected kind cannot be tested on is rejected instead of ignored."""
        open_drawing(mark=cu_mark)
        key = self._model_view_key()
        content = {"conditions": {"match_type": "Contains", "value": "MCP_TEST"}}
        assert delete_drawing_objects(view_keys=[key], object_types=["dimensions"], content_filter=content).structured_content["status"] == "error"
        assert delete_drawing_objects(view_keys=[key], object_types=["text"], target_guids=["x"]).structured_content["status"] == "error"
        assert delete_drawing_objects(view_keys=[key], object_types=["level_marks"], content_filter=content).structured_content["status"] == "error"
        close_drawing(save=False)

    def test_delete_matching_everything_needs_confirmation(self, cu_mark):
        """With no criterion every text matches, so the run is refused unless `confirm_all` is set."""
        open_drawing(mark=cu_mark)
        key = self._model_view_key()
        self._insert_text(key, "MCP_TEST_ALL_A")
        self._insert_text(key, "MCP_TEST_ALL_B")
        result = delete_drawing_objects(view_keys=[key], object_types=["text"])
        assert result.structured_content["status"] == "error"
        assert self._count_texts(key, "MCP_TEST_ALL_") == 2
        close_drawing(save=False)

    def test_delete_matching_text_only(self, cu_mark):
        """Only the text matching the criterion is deleted."""
        open_drawing(mark=cu_mark)
        key = self._model_view_key()
        self._insert_text(key, "MCP_TEST_REMOVE")
        self._insert_text(key, "MCP_TEST_KEEP")
        remove = {"conditions": {"match_type": "Contains", "value": "MCP_TEST_REMOVE"}}
        sc = delete_drawing_objects(view_keys=[key], object_types=["text"], content_filter=remove).structured_content
        assert sc["status"] == "success"
        assert sc["deleted_count"] == 1
        assert sc["failed_count"] == 0
        assert sc["returned_count"] == 1
        assert sc["max_listed"] == 200
        assert sc["has_more"] is False
        assert self._count_texts(key, "MCP_TEST_REMOVE") == 0
        assert self._count_texts(key, "MCP_TEST_KEEP") == 1
        close_drawing(save=False)

    def test_sheet_view_ignores_objects_of_its_views(self, cu_mark):
        """The sheet view lists the objects of its views but deletes only its own."""
        open_drawing(mark=cu_mark)
        key = self._model_view_key()
        sheet_key = next(v["view_key"] for v in get_drawing_views().structured_content["views"] if v["is_sheet"])
        self._insert_text(key, "MCP_TEST_VIEW_OWNED")
        content = {"conditions": {"match_type": "Contains", "value": "MCP_TEST_VIEW_OWNED"}}
        assert delete_drawing_objects(view_keys=[sheet_key], object_types=["text"], content_filter=content).structured_content["matched_count"] == 0
        assert self._count_texts(key, "MCP_TEST_VIEW_OWNED") == 1
        close_drawing(save=False)

    def test_empty_lists_delete_nothing(self, cu_mark):
        """Empty `view_keys` or `object_types` act on nothing and warn, unlike omitting `view_keys`."""
        open_drawing(mark=cu_mark)
        key = self._model_view_key()
        sc = delete_drawing_objects(view_keys=[], object_types=["check_clouds"]).structured_content
        assert sc["status"] == "warning"
        assert sc["message"] == "No views given, nothing deleted"
        assert sc["deleted_count"] == 0
        sc = delete_drawing_objects(view_keys=[key], object_types=[]).structured_content
        assert sc["status"] == "warning"
        assert sc["message"] == "No object types given, nothing deleted"
        close_drawing(save=False)

    def test_omitted_view_keys_covers_all_views(self, cu_mark):
        """Omitting `view_keys` cleans every view, here a text inserted in a model view."""
        open_drawing(mark=cu_mark)
        key = self._model_view_key()
        self._insert_text(key, "MCP_TEST_ALL_VIEWS")
        content = {"conditions": {"match_type": "Contains", "value": "MCP_TEST_ALL_VIEWS"}}
        sc = delete_drawing_objects(object_types=["text"], content_filter=content).structured_content
        assert sc["deleted_count"] == 1
        assert self._count_texts(key, "MCP_TEST_ALL_VIEWS") == 0
        close_drawing(save=False)

    def test_sheet_own_text_deleted_through_sheet_view(self, cu_mark):
        """A text placed on the sheet itself is deleted through the sheet view."""
        open_drawing(mark=cu_mark)
        sheet_key = next(v["view_key"] for v in get_drawing_views().structured_content["views"] if v["is_sheet"])
        self._insert_text(sheet_key, "MCP_TEST_SHEET_OWNED")
        content = {"conditions": {"match_type": "Contains", "value": "MCP_TEST_SHEET_OWNED"}}
        sc = delete_drawing_objects(view_keys=[sheet_key], object_types=["text"], content_filter=content).structured_content
        assert sc["deleted_count"] == 1
        assert self._count_texts(sheet_key, "MCP_TEST_SHEET_OWNED") == 0
        close_drawing(save=False)

    def test_marks_deleted_by_target_guid(self, cu_mark):
        """Marks pointing at a given model object are deleted and the others stay."""
        open_drawing(mark=cu_mark)
        key = self._model_view_key()
        model = TeklaModel()
        marks = TeklaDrawingHandler().get_view_by_key(key).get_all_objects([Mark])
        guids = [extract_annotation_content(m, "marks", model).get("target_guid") for m in marks]
        target = next((g for g in guids if g), None)
        if target is None or all(g == target for g in guids):
            pytest.skip("Need marks pointing at at least two different parts")
        sc = delete_drawing_objects(view_keys=[key], object_types=["marks"], target_guids=[target]).structured_content
        assert sc["status"] == "success"
        assert sc["deleted_count"] == guids.count(target)
        assert len(TeklaDrawingHandler().get_view_by_key(key).get_all_objects([Mark])) == len(guids) - guids.count(target)
        close_drawing(save=False)

    def test_empty_target_guids_delete_nothing(self, cu_mark):
        """An empty `target_guids` list acts on nothing, even with `confirm_all`."""
        open_drawing(mark=cu_mark)
        key = self._model_view_key()
        sc = delete_drawing_objects(view_keys=[key], object_types=["marks"], target_guids=[], confirm_all=True).structured_content
        assert sc["status"] == "warning"
        assert sc["deleted_count"] == 0
        close_drawing(save=False)

    def test_marks_without_resolved_target_never_match(self, cu_mark):
        """Marks are matched by target GUID, an unknown GUID matches none."""
        open_drawing(mark=cu_mark)
        key = self._model_view_key()
        sc = delete_drawing_objects(view_keys=[key], object_types=["marks"], target_guids=["00000000-0000-0000-0000-000000000000"]).structured_content
        assert sc["status"] == "success"
        assert sc["matched_count"] == 0
        assert "unresolved_targets" in sc
        close_drawing(save=False)


class TestAlignSectionViews:
    """Tests for align_section_views function."""

    @pytest.fixture(autouse=True)
    def ensure_no_open_drawing(self):
        """Close any open drawing before each test."""
        handler = TeklaDrawingHandler()
        if handler.get_active_drawing() is not None:
            handler.close_active_drawing()
        yield

    def test_no_open_drawing(self):
        """Call without an open drawing raises an error."""
        result = align_section_views()
        assert result.structured_content["status"] == "error"

    def test_cu_drawing_aligned_zero(self, spare_mark):
        """CU drawing with no section views returns warning with 0 aligned."""
        open_drawing(mark=spare_mark)
        result = align_section_views()
        sc = result.structured_content
        assert sc["status"] == "warning"
        assert sc["aligned_count"] == 0
        assert sc["moves"] == []
        assert isinstance(sc["skipped"], list)
        close_drawing(save=False)

    def test_section_cut_by_the_tool_is_already_aligned(self, cu_mark):
        """The section `create_section_view` placed sits in projection already, so nothing moves."""
        open_drawing(mark=cu_mark)
        sc = align_section_views().structured_content
        assert sc["status"] == "success"
        assert sc["aligned_count"] == 0 and sc["moves"] == []
        assert len(sc["already_aligned"]) == 1
        close_drawing(save=False)

    def test_empty_view_keys_aligns_nothing(self, cu_mark):
        """An empty view_keys list selects no views: nothing is aligned or skipped, unlike omitting it."""
        open_drawing(mark=cu_mark)
        result = align_section_views(view_keys=[])
        sc = result.structured_content
        assert sc["status"] == "warning"
        assert sc["aligned_count"] == 0
        assert sc["moves"] == []
        assert sc["skipped"] == []
        assert sc["message"] == "No views given, nothing aligned"
        close_drawing(save=False)

    def test_unknown_view_key_errors(self, cu_mark):
        """A view_keys entry that does not exist is rejected."""
        open_drawing(mark=cu_mark)
        result = align_section_views(view_keys=["NoSuchView_999999"])
        assert result.structured_content["status"] == "error"
        close_drawing(save=False)

    def test_non_section_view_key_is_skipped(self, cu_mark):
        """A non-section view passed in view_keys is reported as skipped, not aligned."""
        open_drawing(mark=cu_mark)
        view_key = _first_non_section_view_key()
        if view_key is None:
            close_drawing(save=False)
            pytest.skip("No non-section view available in this drawing")
        result = align_section_views(view_keys=[view_key])
        sc = result.structured_content
        assert sc["aligned_count"] == 0
        assert any(s["view_key"] == view_key and "not a section view" in s["reason"] for s in sc["skipped"])
        close_drawing(save=False)

    @pytest.mark.parametrize("mark_fixture", ["assembly_mark", "cu_mark", "ga_mark"])
    def test_misplaced_section_is_realigned_on_one_axis(self, mark_fixture, request):
        """A section moved off its projection goes back on the aligned axis only, then counts as already aligned."""
        open_drawing(mark=request.getfixturevalue(mark_fixture))
        settled = align_section_views().structured_content
        candidates = settled["already_aligned"] + settled["moves"]
        if not candidates:
            close_drawing(save=False)
            pytest.skip("No alignable section view in this drawing")
        name, axis = candidates[0]["view_name"], candidates[0]["axis"]

        def view_named():
            return next(v for v in get_drawing_views().structured_content["views"] if v["name"] == name)

        moved = move_view(view_key=view_named()["view_key"], dx=7.3 if axis == "x" else 0.0, dy=7.3 if axis == "y" else 0.0)
        assert moved.structured_content["status"] == "success"
        before = view_named()
        sc = align_section_views().structured_content
        after = view_named()

        move = next(m for m in sc["moves"] if m["view_name"] == name)
        assert move["delta"] == pytest.approx(-7.3, abs=0.06)
        # The other axis must not be nudged by the move
        other = "origin_y" if axis == "x" else "origin_x"
        assert after[other] == before[other]
        again = align_section_views().structured_content
        assert any(e["view_name"] == name for e in again["already_aligned"])
        close_drawing(save=False)


def _first_non_sheet_view_key():
    """Return view_key of the first non-sheet view in the open drawing, or None."""
    views = get_drawing_views().structured_content["views"]
    for v in views:
        if not v["is_sheet"]:
            return v["view_key"]
    return None


def _first_non_section_view_key():
    """Return view_key of the first non-sheet, non-section view, or None."""
    views = get_drawing_views().structured_content["views"]
    for v in views:
        if not v["is_sheet"] and v["view_type"] != "SectionView":
            return v["view_key"]
    return None


def _view_object_guids(view_key):
    """Every model-object GUID a view exposes: top-level guids plus embedded detail member guids."""
    objects = get_view_objects(view_key=view_key, limit=1000).structured_content["objects"]
    guids = set()
    for obj in objects:
        if obj.get("element_type") == "EmbeddedDetail":
            guids.update(p["guid"] for p in obj["parts"])
        else:
            guids.add(obj["guid"])
    return guids


class TestGetViewObjects:
    """Tests for get_view_objects function (cast unit drawing)."""

    @pytest.fixture(autouse=True)
    def ensure_no_open_drawing(self):
        """Close any open drawing before each test."""
        handler = TeklaDrawingHandler()
        if handler.get_active_drawing() is not None:
            handler.close_active_drawing()
        yield

    def test_no_open_drawing(self):
        """Listing objects when no drawing is open raises an error."""
        result = get_view_objects(view_key="dummy")
        assert result.structured_content["status"] == "error"

    def test_invalid_view_key(self, cu_mark):
        """A non-existent view_key is rejected."""
        open_drawing(mark=cu_mark)
        result = get_view_objects(view_key="MCP_NONEXISTENT_VIEW")
        assert result.structured_content["status"] == "error"
        close_drawing(save=False)

    def test_success_returns_objects(self, cu_mark):
        """A cast unit view lists at least one model object."""
        open_drawing(mark=cu_mark)
        key = _first_non_sheet_view_key()
        if key is None:
            pytest.skip("No non-sheet view in cast unit drawing")
        sc = get_view_objects(view_key=key).structured_content
        assert sc["status"] == "success"
        assert sc["total_count"] >= 1
        assert sc["returned_count"] == len(sc["objects"])
        close_drawing(save=False)

    def test_every_object_has_guid_and_type(self, cu_mark):
        """Every returned object carries a guid and an element_type."""
        open_drawing(mark=cu_mark)
        key = _first_non_sheet_view_key()
        if key is None:
            pytest.skip("No non-sheet view in cast unit drawing")
        objects = get_view_objects(view_key=key).structured_content["objects"]
        for obj in objects:
            assert obj["guid"]
            assert obj["element_type"]
        close_drawing(save=False)

    def test_object_guids_are_unique(self, cu_mark):
        """Top-level object GUIDs are de-duplicated."""
        open_drawing(mark=cu_mark)
        key = _first_non_sheet_view_key()
        if key is None:
            pytest.skip("No non-sheet view in cast unit drawing")
        objects = get_view_objects(view_key=key).structured_content["objects"]
        guids = [o["guid"] for o in objects]
        assert len(guids) == len(set(guids))
        close_drawing(save=False)

    def test_limit_truncates(self, cu_mark):
        """limit caps returned_count and flags has_more when more exist."""
        open_drawing(mark=cu_mark)
        key = _first_non_sheet_view_key()
        if key is None:
            pytest.skip("No non-sheet view in cast unit drawing")
        full = get_view_objects(view_key=key).structured_content
        if full["total_count"] < 2:
            pytest.skip("View has fewer than 2 objects, cannot test truncation")
        sc = get_view_objects(view_key=key, limit=1).structured_content
        assert sc["returned_count"] <= 1
        assert sc["has_more"] is True
        close_drawing(save=False)


class TestCreateSectionView:
    """Tests for create_section_view (cast unit drawing, closed without saving)."""

    @pytest.fixture(autouse=True)
    def ensure_no_open_drawing(self):
        """Close any open drawing before and after each test, dropping the new sections."""
        handler = TeklaDrawingHandler()
        if handler.get_active_drawing() is not None:
            handler.close_active_drawing()
        yield
        if handler.get_active_drawing() is not None:
            close_drawing(save=False)

    @staticmethod
    def _front_view_and_main_part(cu_mark):
        """Open the drawing and return its first front view key and that view's main part GUID."""
        open_drawing(mark=cu_mark)
        views = get_drawing_views().structured_content["views"]
        key = next((v["view_key"] for v in views if v["view_type"] == "FrontView"), None)
        if key is None:
            pytest.skip("No front view in cast unit drawing")
        objects = get_view_objects(view_key=key, limit=1000).structured_content["objects"]
        mains = [o["guid"] for o in objects if o.get("is_main_part")]
        if not mains:
            pytest.skip("No main part in the front view")
        return key, mains[0]

    def test_no_open_drawing(self):
        """Cutting a section when no drawing is open raises an error."""
        result = create_section_view(view_key="dummy", part_guid="dummy", cut="vertical")
        assert result.structured_content["status"] == "error"

    def test_one_main_part_per_cast_unit(self, cu_mark):
        """A cast unit front view flags exactly one main part, not its embedded sub-assemblies."""
        key, _ = self._front_view_and_main_part(cu_mark)
        objects = get_view_objects(view_key=key, limit=1000).structured_content["objects"]
        assert sum(1 for o in objects if o.get("is_main_part")) == 1

    @pytest.mark.parametrize("cut", ["vertical", "horizontal"])
    def test_creates_a_section_view(self, cu_mark, cut):
        """A section through the main part becomes a new section view of the drawing."""
        key, part = self._front_view_and_main_part(cu_mark)
        sc = create_section_view(view_key=key, part_guid=part, cut=cut).structured_content
        assert sc["status"] in ("success", "warning"), sc
        assert sc["direction"] == ("right" if cut == "vertical" else "down")
        keys = [v["view_key"] for v in get_drawing_views().structured_content["views"]]
        assert sc["section_view_key"] in keys

    def test_offset_outside_the_part_is_refused(self, cu_mark):
        """An offset longer than the part creates nothing."""
        key, part = self._front_view_and_main_part(cu_mark)
        before = len(get_drawing_views().structured_content["views"])
        sc = create_section_view(view_key=key, part_guid=part, cut="vertical", offset=1_000_000.0).structured_content
        assert sc["status"] == "error"
        assert len(get_drawing_views().structured_content["views"]) == before

    def test_embedded_detail_shape(self, cu_mark):
        """When an embedded detail is present, parts carry guid+element_type and part_count matches."""
        open_drawing(mark=cu_mark)
        key = _first_non_sheet_view_key()
        if key is None:
            pytest.skip("No non-sheet view in cast unit drawing")
        objects = get_view_objects(view_key=key, limit=1000).structured_content["objects"]
        details = [o for o in objects if o.get("element_type") == "EmbeddedDetail"]
        if not details:
            pytest.skip("No embedded detail in this view")
        for d in details:
            assert d["part_count"] == len(d["parts"])
            for part in d["parts"]:
                assert part["guid"]
                assert part["element_type"]
            # No main-part properties leak onto the detail row
            assert "profile" not in d
            assert "material" not in d
        close_drawing(save=False)


class TestGetViewAnnotations:
    """Tests for get_view_annotations function (cast unit drawing)."""

    @pytest.fixture(autouse=True)
    def ensure_no_open_drawing(self):
        """Close any open drawing before each test."""
        handler = TeklaDrawingHandler()
        if handler.get_active_drawing() is not None:
            handler.close_active_drawing()
        yield

    def test_no_open_drawing(self):
        """Reading annotations when no drawing is open raises an error."""
        result = get_view_annotations(view_key="dummy")
        assert result.structured_content["status"] == "error"

    def test_invalid_view_key(self, cu_mark):
        """A non-existent view_key is rejected."""
        open_drawing(mark=cu_mark)
        result = get_view_annotations(view_key="MCP_NONEXISTENT_VIEW")
        assert result.structured_content["status"] == "error"
        close_drawing(save=False)

    def test_success_shape(self, cu_mark):
        """A cast unit view returns the expected envelope."""
        open_drawing(mark=cu_mark)
        key = _first_non_sheet_view_key()
        if key is None:
            pytest.skip("No non-sheet view in cast unit drawing")
        sc = get_view_annotations(view_key=key).structured_content
        assert sc["status"] == "success"
        assert sc["returned_count"] == len(sc["annotations"])
        assert isinstance(sc["counts_by_category"], dict)
        close_drawing(save=False)

    def test_type_filter_marks_only(self, cu_mark):
        """type_filter='marks' returns only mark-category annotations."""
        open_drawing(mark=cu_mark)
        key = _first_non_sheet_view_key()
        if key is None:
            pytest.skip("No non-sheet view in cast unit drawing")
        annotations = get_view_annotations(view_key=key, type_filter="marks").structured_content["annotations"]
        for ann in annotations:
            assert ann["category"] == "marks"
        close_drawing(save=False)

    def test_marks_carry_target_guid(self, cu_mark):
        """Every mark annotation carries a target_guid (str or None)."""
        open_drawing(mark=cu_mark)
        key = _first_non_sheet_view_key()
        if key is None:
            pytest.skip("No non-sheet view in cast unit drawing")
        marks = get_view_annotations(view_key=key, type_filter="marks").structured_content["annotations"]
        if not marks:
            pytest.skip("No marks in this view")
        for mark in marks:
            assert "target_guid" in mark
            assert mark["target_guid"] is None or isinstance(mark["target_guid"], str)
        close_drawing(save=False)

    def test_mark_targets_join_to_view_objects(self, cu_mark):
        """At least one mark's target_guid resolves to a part shown in the view (coverage join)."""
        open_drawing(mark=cu_mark)
        key = _first_non_sheet_view_key()
        if key is None:
            pytest.skip("No non-sheet view in cast unit drawing")
        marks = get_view_annotations(view_key=key, type_filter="marks").structured_content["annotations"]
        target_guids = {m["target_guid"] for m in marks if m["target_guid"]}
        if not target_guids:
            pytest.skip("No marks resolve to a model object in this view")
        view_guids = _view_object_guids(key)
        assert target_guids & view_guids, "no mark target_guid matched a view object guid"
        close_drawing(save=False)


class TestSetDrawingsProperties:
    """Tests for set_drawings_properties function."""

    @pytest.fixture(autouse=True)
    def ensure_no_open_drawing(self):
        """Close any open drawing before each test."""
        handler = TeklaDrawingHandler()
        if handler.get_active_drawing() is not None:
            handler.close_active_drawing()
        yield

    def test_invalid_mark(self):
        """A non-existent mark raises an error."""
        result = set_drawings_properties(marks=["MCP_NONEXISTENT_DRAWING"], title1="MCP_TEST_TITLE1")
        assert result.structured_content["status"] == "error"

    def test_no_properties_provided(self, spare_mark):
        """Calling with only marks and no properties results in no modifications."""
        result = set_drawings_properties(marks=[spare_mark])
        sc = result.structured_content
        assert sc["status"] == "warning"
        assert sc["modified_count"] == 0
        assert sc["selected_count"] == 1

    def test_set_titles_and_uda(self, spare_mark):
        """Setting titles and a UDA succeeds and is reflected by get_drawings_properties afterwards."""
        before = get_drawings_properties(marks=[spare_mark]).structured_content["drawings"][0]
        handler = TeklaDrawingHandler()
        target_drawing = handler.get_drawings_by_marks([spare_mark])[0]
        try:
            checker_before = target_drawing.get_user_property("CHECKER", str)
        except AttributeError:
            checker_before = ""

        result = set_drawings_properties(
            marks=[spare_mark],
            title1="MCP_TEST_TITLE1",
            title2="MCP_TEST_TITLE2",
            title3="MCP_TEST_TITLE3",
            user_properties={"CHECKER": "MCP_TEST"},
        )
        sc = result.structured_content
        assert sc["status"] == "success"
        assert sc["modified_count"] == 1
        assert sc["changes_applied"]["title1"] == 1
        assert sc["changes_applied"]["title2"] == 1
        assert sc["changes_applied"]["title3"] == 1
        assert sc["changes_applied"]["udas"] == 1
        assert sc["property_errors"] == []

        after = get_drawings_properties(marks=[spare_mark]).structured_content["drawings"][0]
        assert after["title1"] == "MCP_TEST_TITLE1"
        assert after["title2"] == "MCP_TEST_TITLE2"
        assert after["title3"] == "MCP_TEST_TITLE3"
        assert after["user_properties"]["CHECKER"] == "MCP_TEST"

        # Restore original titles and UDA
        set_drawings_properties(
            marks=[spare_mark],
            title1=before["title1"],
            title2=before["title2"],
            title3=before["title3"],
            user_properties={"CHECKER": checker_before},
        )

    def test_set_name(self, spare_mark):
        """Setting the drawing name succeeds and is reflected by get_drawings_properties afterwards."""
        before = get_drawings_properties(marks=[spare_mark]).structured_content["drawings"][0]

        result = set_drawings_properties(marks=[spare_mark], name="MCP_TEST_NAME")
        sc = result.structured_content
        assert sc["status"] == "success"
        assert sc["modified_count"] == 1
        assert sc["changes_applied"]["name"] == 1
        assert sc["property_errors"] == []

        after = get_drawings_properties(marks=[spare_mark]).structured_content["drawings"][0]
        assert after["name"] == "MCP_TEST_NAME"

        # Restore original name
        set_drawings_properties(marks=[spare_mark], name=before["name"])

    def test_invalid_user_property_type(self, spare_mark):
        """An unsupported UDA value type is reported as a per-property error."""
        result = set_drawings_properties(marks=[spare_mark], user_properties={"CHECKER": [1, 2, 3]})
        sc = result.structured_content
        assert sc["property_errors"]
        errors = sc["property_errors"][0]["errors"]
        assert any(e["property"] == "uda:CHECKER" for e in errors)


class TestSetDrawingsIssueState:
    """Tests for set_drawings_issue_state function."""

    @pytest.fixture(autouse=True)
    def ensure_no_open_drawing(self):
        """Close any open drawing before each test."""
        handler = TeklaDrawingHandler()
        if handler.get_active_drawing() is not None:
            handler.close_active_drawing()
        yield

    def test_invalid_mark(self):
        """A non-existent mark raises an error."""
        result = set_drawings_issue_state(marks=["MCP_NONEXISTENT_DRAWING"], action="issue")
        assert result.structured_content["status"] == "error"

    def test_invalid_action(self, spare_mark):
        """An unsupported action value is rejected."""
        result = set_drawings_issue_state(marks=[spare_mark], action="invalid")
        assert result.structured_content["status"] == "error"

    def test_issue_then_unissue(self, spare_mark):
        """Issuing a drawing sets is_issued, unissuing reverts it."""
        # Make sure we start from a known (unissued) state
        set_drawings_issue_state(marks=[spare_mark], action="unissue")

        result = set_drawings_issue_state(marks=[spare_mark], action="issue")
        sc = result.structured_content
        assert sc["status"] == "success"
        assert sc["modified_count"] == 1
        assert sc["errors"] == []

        after_issue = get_drawings_properties(marks=[spare_mark]).structured_content["drawings"][0]
        assert after_issue["is_issued"] is True
        assert after_issue["issuing_date"] is not None

        result = set_drawings_issue_state(marks=[spare_mark], action="unissue")
        sc = result.structured_content
        assert sc["status"] == "success"
        assert sc["modified_count"] == 1
        assert sc["errors"] == []

        after_unissue = get_drawings_properties(marks=[spare_mark]).structured_content["drawings"][0]
        assert after_unissue["is_issued"] is False


class TestUpdateDrawings:
    """Tests for update_drawings function."""

    @pytest.fixture(autouse=True)
    def ensure_no_open_drawing(self):
        """Close any open drawing before each test."""
        handler = TeklaDrawingHandler()
        if handler.get_active_drawing() is not None:
            handler.close_active_drawing()
        yield

    def test_invalid_mark(self):
        """A non-existent mark raises an error."""
        result = update_drawings(marks=["MCP_NONEXISTENT_DRAWING"])
        assert result.structured_content["status"] == "error"

    def test_update_up_to_date_drawing(self, spare_mark):
        """Updating an already up-to-date, closed drawing is skipped, not an error."""
        before = get_drawings_properties(marks=[spare_mark]).structured_content["drawings"][0]
        if before["up_to_date_status"] != "DrawingIsUpToDate":
            pytest.skip("Drawing is not up to date, cannot test the skip path")

        result = update_drawings(marks=[spare_mark])
        sc = result.structured_content
        assert sc["status"] == "success"
        assert sc["selected_count"] == 1
        assert sc["modified_count"] == 0
        assert sc["skipped_count"] == 1
        assert sc["errors"] == []

        after = get_drawings_properties(marks=[spare_mark]).structured_content["drawings"][0]
        assert after["up_to_date_status"] == "DrawingIsUpToDate"

    def test_update_refreshes_a_drawing_after_the_wall_changed(self, scratch_mark, mcp_test_drawings):
        """Changing the wall and renumbering makes the drawing out of date, and `update_drawings` refreshes it."""
        wall = next(iter(TeklaModel().get_objects_by_guid([mcp_test_drawings["undrawn_wall2_guid"]])))
        wall.EndPoint = Point(wall.EndPoint.X + 100, wall.EndPoint.Y, wall.EndPoint.Z)
        assert wall.Modify()
        TeklaModel().commit_changes()
        assert number_modified_objects().structured_content["status"] == "success"
        before = get_drawings_properties(marks=[scratch_mark]).structured_content["drawings"][0]
        assert before["up_to_date_status"] == "PartsWereModified"

        sc = update_drawings(marks=[scratch_mark]).structured_content
        assert sc["status"] == "success" and sc["modified_count"] == 1, sc
        after = get_drawings_properties(marks=[scratch_mark]).structured_content["drawings"][0]
        assert after["up_to_date_status"] != "PartsWereModified"


class TestCheckDrawingCollisions:
    """Tests for check_drawing_collisions function."""

    @pytest.fixture(autouse=True)
    def ensure_no_open_drawing(self):
        """Close any open drawing before each test."""
        handler = TeklaDrawingHandler()
        if handler.get_active_drawing() is not None:
            handler.close_active_drawing()
        yield

    def test_runs_on_one_drawing_and_response_has_required_fields(self, cu_mark):
        """Checking one drawing returns the expected report shape, then clean up any clouds drawn."""
        before = get_drawings_properties(marks=[cu_mark]).structured_content["drawings"][0]
        if before["up_to_date_status"] != "DrawingIsUpToDate":
            pytest.skip("Drawing is not up to date, cannot run collision check")

        result = check_drawing_collisions(marks=[cu_mark])
        sc = result.structured_content
        assert sc["status"] in {"success", "partial"}
        assert sc["drawings_selected"] == 1
        assert {"drawings_succeeded", "drawings_failed", "total_issues", "issues_by_category", "clouds_drawn", "cloud_failures", "per_drawing"}.issubset(sc.keys())

        # Clean up any clouds the check drew, so the scratch drawing stays clean
        if sc["clouds_drawn"] > 0:
            open_drawing(mark=cu_mark)
            _delete_all_clouds()
            close_drawing(save=True)

    def test_view_parked_on_another_view_is_found(self, scratch_mark):
        """A section moved onto the front view is reported as a view overlap and clouded."""
        open_drawing(mark=scratch_mark)
        front = next(v for v in get_drawing_views().structured_content["views"] if v["view_type"] == "FrontView")
        part = next(o["guid"] for o in get_view_objects(view_key=front["view_key"], limit=1000).structured_content["objects"] if o.get("is_main_part"))
        section_key = create_section_view(view_key=front["view_key"], part_guid=part, cut="vertical").structured_content["section_view_key"]
        section = next(v for v in get_drawing_views().structured_content["views"] if v["view_key"] == section_key)
        move_view(view_key=section_key, dx=front["origin_x"] - section["origin_x"], dy=front["origin_y"] - section["origin_y"])
        close_drawing(save=True)

        sc = check_drawing_collisions(marks=[scratch_mark]).structured_content
        assert sc["status"] == "success", sc
        assert "cross_view_same_sheet_collision" in sc["issues_by_category"]
        assert sc["clouds_drawn"] >= 1 and sc["cloud_failures"] == 0


class TestCheckForUnattachedDimensions:
    """Tests for check_for_unattached_dimensions function."""

    @pytest.fixture(autouse=True)
    def ensure_no_open_drawing(self):
        """Close any open drawing before each test."""
        handler = TeklaDrawingHandler()
        if handler.get_active_drawing() is not None:
            handler.close_active_drawing()
        yield

    def test_rejects_open_drawing(self, cu_mark):
        """An open drawing blocks the check - the export needs the Document Manager."""
        open_drawing(mark=cu_mark)
        try:
            result = check_for_unattached_dimensions(marks=[cu_mark])
            assert result.structured_content["status"] == "error"
        finally:
            close_drawing(save=False)

    def test_runs_on_one_drawing_and_response_has_required_fields(self, cu_mark):
        """Checking one drawing returns the expected report shape, then clean up any clouds drawn."""
        before = get_drawings_properties(marks=[cu_mark]).structured_content["drawings"][0]
        if before["up_to_date_status"] != "DrawingIsUpToDate":
            pytest.skip("Drawing is not up to date, cannot run attachment check")

        result = check_for_unattached_dimensions(marks=[cu_mark])
        sc = result.structured_content
        assert sc["status"] in {"success", "partial"}
        assert sc["drawings_selected"] == 1
        assert {"drawings_succeeded", "drawings_failed", "dimension_points_checked", "total_unattached", "clouds_drawn", "cloud_failures", "per_drawing"}.issubset(sc.keys())

        # Each unattached point reported carries its sheet location and source view
        for drawing_result in sc["per_drawing"]:
            for pt in drawing_result.get("unattached_points", []):
                assert {"x", "y", "view"}.issubset(pt.keys())

        # Clean up any clouds the check drew, so the scratch drawing stays clean
        if sc["clouds_drawn"] > 0:
            open_drawing(mark=cu_mark)
            _delete_all_clouds()
            close_drawing(save=True)

    def test_floating_dimension_is_found_and_clouded(self, scratch_mark):
        """A fresh drawing has no unattached dimension, and one added away from any part edge is found."""
        baseline = check_for_unattached_dimensions(marks=[scratch_mark]).structured_content
        assert baseline["status"] == "success" and baseline["total_unattached"] == 0, baseline

        open_drawing(mark=scratch_mark)
        view = next(v for v in TeklaDrawingHandler().get_drawing_views() if not v.is_sheet)
        points = PointList()
        points.Add(Point(123.4, 77.7, 0))
        points.Add(Point(623.4, 77.7, 0))
        assert StraightDimensionSetHandler().CreateDimensionSet(view.view, points, Vector(0, 1, 0), 150.0) is not None
        close_drawing(save=True)

        sc = check_for_unattached_dimensions(marks=[scratch_mark]).structured_content
        assert sc["status"] == "success", sc
        assert sc["total_unattached"] == 2 and sc["clouds_drawn"] == 2 and sc["cloud_failures"] == 0
        assert {pt["view"] for pt in sc["per_drawing"][0]["unattached_points"]} == {view.view_key}


class TestCheckForUnmarkedObjects:
    """Tests for check_for_unmarked_objects function (cast unit drawing)."""

    @pytest.fixture(autouse=True)
    def ensure_no_open_drawing(self):
        """Close any open drawing before each test."""
        handler = TeklaDrawingHandler()
        if handler.get_active_drawing() is not None:
            handler.close_active_drawing()
        yield

    def test_no_open_drawing(self):
        """Checking when no drawing is open raises an error."""
        result = check_for_unmarked_objects()
        assert result.structured_content["status"] == "error"

    def test_invalid_view_key(self, assembly_mark):
        """A non-existent view_key is rejected."""
        open_drawing(mark=assembly_mark)
        result = check_for_unmarked_objects(view_keys=["MCP_NONEXISTENT_VIEW"])
        assert result.structured_content["status"] == "error"
        close_drawing(save=False)

    def test_mix_of_valid_and_invalid_view_keys_is_rejected(self, assembly_mark):
        """One invalid key among otherwise-valid ones still fails the whole call."""
        open_drawing(mark=assembly_mark)
        views = get_drawing_views().structured_content["views"]
        valid_key = next(v["view_key"] for v in views if not v["is_sheet"])
        result = check_for_unmarked_objects(view_keys=[valid_key, "MCP_NONEXISTENT_VIEW"])
        assert result.structured_content["status"] == "error"
        close_drawing(save=False)

    def test_success_shape(self, assembly_mark):
        """A cast unit drawing returns the expected envelope."""
        open_drawing(mark=assembly_mark)
        sc = check_for_unmarked_objects().structured_content
        assert sc["status"] == "success"
        assert set(sc["counts_by_category"]).issubset({"parts", "reinforcement", "bolts"})
        assert sc["categories_checked"]
        close_drawing(save=False)

    def test_omitted_view_keys_checks_every_non_sheet_view(self, assembly_mark):
        """Omitting view_keys checks every non-sheet view."""
        open_drawing(mark=assembly_mark)
        views = get_drawing_views().structured_content["views"]
        non_sheet_keys = {v["view_key"] for v in views if not v["is_sheet"]}
        sc = check_for_unmarked_objects().structured_content
        assert set(sc["view_keys_checked"]) == non_sheet_keys
        close_drawing(save=False)

    def test_empty_view_keys_checks_nothing(self, assembly_mark):
        """An empty view_keys list checks no view and warns."""
        open_drawing(mark=assembly_mark)
        sc = check_for_unmarked_objects(view_keys=[]).structured_content
        assert sc["status"] == "warning"
        assert sc["message"] == "No views given, nothing checked"
        assert sc["view_keys_checked"] == []
        close_drawing(save=False)

    def test_duplicate_view_keys_are_not_double_counted(self, assembly_mark):
        """Repeating the same view_key must not double-count totals or unmarked entries."""
        open_drawing(mark=assembly_mark)
        views = get_drawing_views().structured_content["views"]
        valid_key = next(v["view_key"] for v in views if not v["is_sheet"])
        once = check_for_unmarked_objects(view_keys=[valid_key]).structured_content
        twice = check_for_unmarked_objects(view_keys=[valid_key, valid_key]).structured_content
        assert twice["view_keys_checked"] == [valid_key]
        assert twice["counts_by_category"] == once["counts_by_category"]
        assert len(twice["unmarked"]) == len(once["unmarked"])
        close_drawing(save=False)

    def test_categories_filter_scopes_counts_by_category(self, assembly_mark):
        """Scoping to one category must not pad counts_by_category with the others."""
        open_drawing(mark=assembly_mark)
        sc = check_for_unmarked_objects(categories=["parts"]).structured_content
        assert sc["categories_checked"] == ["parts"]
        assert set(sc["counts_by_category"]) == {"parts"}
        close_drawing(save=False)

    def test_all_literal_checks_every_category(self, assembly_mark):
        """categories=['all'] is equivalent to omitting categories."""
        open_drawing(mark=assembly_mark)
        sc = check_for_unmarked_objects(categories=["all"]).structured_content
        assert sorted(sc["categories_checked"]) == ["bolts", "parts", "reinforcement"]
        close_drawing(save=False)

    def test_limit_truncates_and_sets_has_more(self, assembly_mark):
        """limit caps returned unmarked items and flags has_more when more exist."""
        open_drawing(mark=assembly_mark)
        full = check_for_unmarked_objects().structured_content
        if len(full["unmarked"]) < 2:
            pytest.skip("Fewer than 2 unmarked objects in this drawing, cannot test truncation")
        sc = check_for_unmarked_objects(limit=1).structured_content
        assert len(sc["unmarked"]) == 1
        assert sc["has_more"] is True
        close_drawing(save=False)

    def test_unmarked_items_reference_real_view_objects(self, assembly_mark):
        """Every unmarked guid corresponds to an object actually shown in its view."""
        open_drawing(mark=assembly_mark)
        sc = check_for_unmarked_objects().structured_content
        if not sc["unmarked"]:
            pytest.skip("No unmarked objects in this drawing")
        by_view: dict[str, set[str]] = {}
        for item in sc["unmarked"]:
            by_view.setdefault(item["view_key"], set()).add(item["guid"])
        for view_key, guids in by_view.items():
            assert guids & _view_object_guids(view_key)
        close_drawing(save=False)

    def test_bolt_entries_carry_bolt_specific_fields_not_name_or_position(self, assembly_mark):
        """An unmarked bolt has null name/position but carries bolt_standard/bolt_size/connected_parts."""
        open_drawing(mark=assembly_mark)
        sc = check_for_unmarked_objects(categories=["bolts"]).structured_content
        bolts = [u for u in sc["unmarked"] if u["category"] == "bolts"]
        if not bolts:
            pytest.skip("No unmarked bolts in this drawing")
        for bolt in bolts:
            assert bolt["name"] is None
            assert bolt["position"] is None
            assert "bolt_standard" in bolt
            assert "bolt_size" in bolt
            assert set(bolt["connected_parts"]) == {"part_to_be_bolted", "part_to_bolt_to"}
            for connected in bolt["connected_parts"].values():
                assert set(connected) == {"guid", "name", "position"}
        close_drawing(save=False)

    def test_embedded_detail_units_use_mark_scope_assembly(self, assembly_mark):
        """An unmarked embedded detail is reported once, scoped at assembly level."""
        open_drawing(mark=assembly_mark)
        sc = check_for_unmarked_objects().structured_content
        details = [u for u in sc["unmarked"] if u["element_type"] == "EmbeddedDetail"]
        if not details:
            pytest.skip("No unmarked embedded detail in this drawing")
        for detail in details:
            assert detail["mark_scope"] == "assembly"
        close_drawing(save=False)


# Drawing class and the property that names the drawing's model object, per drawing type
_CREATED_DRAWINGS = {
    "assembly": (AssemblyDrawing, "AssemblyIdentifier"),
    "cast_unit": (CastUnitDrawing, "CastUnitIdentifier"),
    "single_part": (SinglePartDrawing, "PartIdentifier"),
}


def _top_assembly(part: Part) -> Assembly:
    """Return the top-level assembly of a part."""
    assembly = part.GetAssembly()
    return assembly.GetAssembly() or assembly


def _drawn_objects(drawing_type: str) -> dict[int, list]:
    """Return the existing drawings of a drawing type by the ID of their model object."""
    drawing_class, identifier_property = _CREATED_DRAWINGS[drawing_type]
    drawn: dict[int, list] = {}
    for drawing in TeklaDrawingHandler().get_all_drawings():
        if isinstance(drawing.drawing, drawing_class):
            drawn.setdefault(getattr(drawing.drawing, identifier_property).ID, []).append(drawing.drawing)
    return drawn


def _count_marks() -> int:
    """
    Count the marks and associative notes in the non-sheet views of the active drawing.
    """
    return sum(len(view.get_all_objects([Mark]) or []) for view in TeklaDrawingHandler().get_drawing_views() if not view.is_sheet)


class TestAddMarks:
    """Tests for add_marks on a new cast unit drawing of an MCP_TEST_ wall with mesh bars. The drawing is deleted afterwards."""

    @pytest.fixture(autouse=True)
    def ensure_no_open_drawing(self):
        """Close any open drawing before and after each test."""
        handler = TeklaDrawingHandler()
        if handler.get_active_drawing() is not None:
            handler.close_active_drawing()
        yield
        if handler.get_active_drawing() is not None:
            handler.close_active_drawing(save=False)

    def test_no_open_drawing(self):
        """Marking when no drawing is open raises an error."""
        assert add_marks(groups=[MarkGroup(all=True)]).structured_content["status"] == "error"

    def test_empty_view_keys_and_unknown_note_views_change_nothing(self, scratch_mark):
        """An empty view list marks nothing, a note view outside the marked views is an error."""
        open_drawing(mark=scratch_mark)
        before = _count_marks()
        sc = add_marks(groups=[MarkGroup(all=True)], view_keys=[]).structured_content
        assert sc["status"] == "warning"
        assert sc["message"] == "No views given, nothing marked"
        key = next(v["view_key"] for v in get_drawing_views().structured_content["views"] if not v["is_sheet"])
        sc = add_marks(groups=[MarkGroup(all=True)], view_keys=[], add_notes_if_no_marks=[key]).structured_content
        assert sc["status"] == "error"
        assert _count_marks() == before

    @pytest.fixture
    def mark_file(self):
        """A mark properties file of the model, copied from Tekla's 'standard' part mark file, removed afterwards."""
        source = _find_mark_properties_file("standard", "part")
        if source is None:
            pytest.skip("Tekla's 'standard' part mark file was not found")
        target = Path(TeklaModel().model_path) / "attributes" / "MCP_TEST_MARK.pm"
        shutil.copyfile(source, target)
        yield target.stem
        target.unlink(missing_ok=True)

    def test_marks_every_object_once_with_a_file_and_a_rerun_adds_nothing(self, scratch_mark, mark_file):
        """Every unmarked object gets a mark with the file, or its view is reported as having no part marks."""
        open_drawing(mark=scratch_mark)
        sc = add_marks(groups=[MarkGroup(all=True, mark_properties=mark_file)]).structured_content
        assert sc["status"] in ("success", "partial", "warning"), sc
        assert sc["failed"] == [] and sc["added_as_notes"] == []
        assert sc["added_with_default_properties"] == [], "the file did not load onto every mark"
        skipped = {entry["view_key"] for entry in sc["skipped_views"]}
        marked_views = [key for key in sc["view_keys"] if key not in skipped]
        assert sc["added_count"] or skipped
        # Whatever is still unmarked sits in a view without part marks
        unmarked = check_for_unmarked_objects(limit=1000).structured_content["unmarked"]
        assert {entry["view_key"] for entry in unmarked} <= skipped
        # No temporary copy of the file is left behind
        assert not list((Path(TeklaModel().model_path) / "attributes").glob("mcp_*.note"))

        if not marked_views:
            pytest.skip("No view of the new drawing has part marks, the rerun has nothing to check")
        before = _count_marks()
        again = add_marks(groups=[MarkGroup(all=True, mark_properties=mark_file)], view_keys=marked_views).structured_content
        assert again["status"] == "warning"
        assert again["added_count"] == again["failed_count"] == 0
        assert again["skipped_already_marked_count"] > 0
        assert _count_marks() == before

    def test_notes_only_in_the_views_asked_for(self, scratch_mark, mark_file):
        """A view listed in `add_notes_if_no_marks` gets notes only if it has no part marks, showing the group's file."""
        open_drawing(mark=scratch_mark)
        keys = [v["view_key"] for v in get_drawing_views().structured_content["views"] if not v["is_sheet"]]
        sc = add_marks(groups=[MarkGroup(all=True, mark_properties=mark_file)], add_notes_if_no_marks=keys).structured_content
        assert sc["skipped_views"] == []
        assert sc["failed"] == []
        assert sc["added_empty"] == [] and sc["added_with_default_properties"] == [], "the file did not load onto every mark or note"
        notes = {entry["view_key"] for entry in sc["added_as_notes"]}
        assert not notes & set(sc.get("add_notes_ignored_views", []))
        # Every object ends up with a mark or a note
        assert check_for_unmarked_objects(limit=1000).structured_content["unmarked"] == []


class TestCreateDrawings:
    """Tests for create_drawings against the live model. Drawings the tests create are deleted again."""

    @pytest.fixture(autouse=True)
    def ensure_no_open_drawing(self):
        """Close any open drawing before and after each test."""
        handler = TeklaDrawingHandler()
        if handler.get_active_drawing() is not None:
            handler.close_active_drawing()
        yield
        if handler.get_active_drawing() is not None:
            close_drawing(save=False)

    def _create_and_clean_up(self, guid: str, drawing_type: str, object_id: int) -> dict:
        """Create drawings for one object, check the new drawing is in the drawing list, delete it and return the result."""
        sc = create_drawings(guids=[guid]).structured_content
        marks = {entry["drawing_mark"] for entry in sc.get("created", [])}
        new = [d for d in _drawn_objects(drawing_type).get(object_id, []) if d.Mark in marks]
        for drawing in new:
            drawing.Delete()
        assert len(new) == len(marks), f"created drawings missing from the drawing list: {sc}"
        return sc

    @pytest.fixture
    def drawn_element(self, mcp_test_drawings):
        """Return (guid, drawing type, existing marks, assembly) of the new wall's cast unit, which has a drawing."""
        assembly = _top_assembly(next(iter(TeklaModel().get_objects_by_guid(mcp_test_drawings["wall_guids"][:1]))))
        return normalize_guid(assembly.Identifier.GUID.ToString()), "cast_unit", {mcp_test_drawings["cast_unit"]}, assembly

    @pytest.fixture
    def undrawn_element(self, mcp_test_drawings):
        """Return (guid, drawing type, object ID) of the new wall that has no drawing."""
        assembly = _top_assembly(next(iter(TeklaModel().get_objects_by_guid([mcp_test_drawings["undrawn_wall_guid"]]))))
        return normalize_guid(assembly.Identifier.GUID.ToString()), "cast_unit", assembly.Identifier.ID

    @pytest.fixture
    def undrawn_steel_part_in_cast_unit(self, mcp_test_drawings):
        """Return (guid, part ID) of the new steel part inside a cast unit, which has no single-part drawing."""
        part = next(iter(TeklaModel().get_objects_by_guid([mcp_test_drawings["embed_guid"]])))
        return normalize_guid(part.Identifier.GUID.ToString()), part.Identifier.ID

    def test_position_with_a_drawing_is_skipped(self, drawn_element):
        """An element that already has a drawing gets no second one."""
        guid, drawing_type, marks, _ = drawn_element
        sc = create_drawings(guids=[guid]).structured_content
        assert sc["created"] == [] and sc["failed"] == [], sc
        [skipped] = sc["skipped"]
        assert skipped["reason"] == "has_drawing"
        assert skipped["drawing_type"] == drawing_type
        assert skipped["drawing_mark"] in marks

    def test_parts_of_one_element_share_its_drawing(self, drawn_element):
        """A concrete main part and its cast unit resolve to one drawing, reported under the GUID given first."""
        guid, drawing_type, _, assembly = drawn_element
        main = assembly.GetMainPart()
        _, material_type = main.GetReportProperty("MATERIAL_TYPE", str())
        if drawing_type != "cast_unit" or material_type == "STEEL":
            pytest.skip("Needs a drawn cast unit with a concrete main part")
        main_guid = normalize_guid(main.Identifier.GUID.ToString())
        sc = create_drawings(guids=[main_guid, guid]).structured_content
        assert sc["created"] == [] and sc["failed"] == [], sc
        reasons = {entry["guid"]: entry for entry in sc["skipped"]}
        assert (reasons[main_guid]["reason"], reasons[main_guid]["drawing_type"]) == ("has_drawing", "cast_unit")
        assert (reasons[guid]["reason"], reasons[guid]["other_guid"]) == ("same_position_as", main_guid)

    def test_creates_a_drawing_of_the_element_type(self, undrawn_element):
        """An element without a drawing gets one of its type, and it shows in the drawing list."""
        guid, drawing_type, object_id = undrawn_element
        sc = self._create_and_clean_up(guid, drawing_type, object_id)
        assert sc["status"] == "success", sc
        assert [entry["drawing_type"] for entry in sc["created"]] == [drawing_type]

    def test_steel_part_in_a_cast_unit_gets_a_single_part_drawing(self, undrawn_steel_part_in_cast_unit):
        """A steel embed selected as a part gets its own drawing, not the drawing of its cast unit."""
        guid, part_id = undrawn_steel_part_in_cast_unit
        sc = self._create_and_clean_up(guid, "single_part", part_id)
        assert sc["status"] == "success", sc
        assert [(entry["drawing_type"], entry["guid"]) for entry in sc["created"]] == [("single_part", guid)]

    def test_empty_guids_create_nothing(self):
        """An empty list acts on nothing, unlike an omitted one that takes the selection."""
        sc = create_drawings(guids=[]).structured_content
        assert sc["status"] == "warning"
        assert sc["created"] == [] and sc["skipped"] == [] and sc["failed"] == []

    def test_open_drawing_is_refused(self, drawn_element):
        """Tekla cannot insert a drawing while another is open, so the tool stops first."""
        open_drawing(mark=next(iter(drawn_element[2])))
        sc = create_drawings(guids=[drawn_element[0]]).structured_content
        assert sc["status"] == "error"
        assert "close_drawing" in sc["message"]

    def test_unknown_settings_are_refused(self, undrawn_element):
        """Tekla silently falls back for a missing settings file, so the tool checks the name first."""
        guid, drawing_type, object_id = undrawn_element
        sc = create_drawings(guids=[guid], **{f"{drawing_type}_settings": "MCP_TEST_NO_SUCH_SETTINGS"}).structured_content
        assert sc["status"] == "error"
        assert "MCP_TEST_NO_SUCH_SETTINGS" in sc["message"]
        assert object_id not in _drawn_objects(drawing_type)

    def test_too_many_new_drawings_are_refused(self, monkeypatch, mcp_test_drawings):
        """A batch over the cap creates nothing, so a client timeout cannot hide created drawings."""
        guids = [mcp_test_drawings["undrawn_wall_guid"], mcp_test_drawings["undrawn_wall2_guid"]]
        # The package exports a provider named like the module, so take the module itself
        monkeypatch.setattr(sys.modules["tekla_mcp_server.providers.drawings_provider"], "get_max_new_drawings", lambda: 1)
        before = {(type(d.drawing).__name__, d.mark) for d in TeklaDrawingHandler().get_all_drawings()}
        try:
            sc = create_drawings(guids=guids).structured_content
        finally:
            new = [d.drawing for d in TeklaDrawingHandler().get_all_drawings() if (type(d.drawing).__name__, d.mark) not in before]
            for drawing in new:
                drawing.Delete()
        assert sc["status"] == "error", sc
        assert "at most 1 per call" in sc["message"]
        assert new == []
