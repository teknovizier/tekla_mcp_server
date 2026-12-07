"""
Functional tests for the drawing object, annotation and API-browser tools.

Run against a scratch model with at least one GA drawing. Every object a test creates
carries the MCP_TEST_ prefix and is deleted again; the drawing is closed without saving.
"""

import pytest

from tekla_mcp_server.providers.annotations_provider import TextInput, add_text, edit_texts
from tekla_mcp_server.providers.drawing_objects_provider import (
    delete_drawing_objects,
    describe_drawing_api,
    get_drawing_object_attributes,
    get_drawing_objects,
    move_annotations,
    select_drawing_objects,
    set_drawing_object_attributes,
)
from tekla_mcp_server.providers.drawings_provider import get_drawing_views, get_drawings, get_view_annotations, open_drawing
from tekla_mcp_server.tekla.wrappers.drawing_handler import TeklaDrawingHandler

NOTE = "MCP_TEST_NOTE"


@pytest.fixture(scope="module")
def open_ga():
    """Open the first GA drawing; close it without saving afterwards."""
    handler = TeklaDrawingHandler()
    if handler.get_active_drawing() is not None:
        handler.close_active_drawing(save=False)
    marks = get_drawings(drawing_type="G").structured_content.get("marks", [])
    if not marks:
        pytest.skip("No GA drawings available in model")
    assert open_drawing(mark=marks[0]).structured_content["status"] == "success"
    yield marks[0]
    handler.close_active_drawing(save=False)


@pytest.fixture(scope="module")
def sheet_key(open_ga):
    views = get_drawing_views().structured_content["views"]
    return next(v["view_key"] for v in views if v["is_sheet"])


class TestDescribeDrawingApi:
    def test_describes_one_type(self):
        result = describe_drawing_api(query="LevelMark").structured_content
        assert result["status"] == "success"
        assert result["type"]["name"] == "LevelMark"
        assert result["type"]["constructors"]

    def test_searches_by_pattern(self):
        result = describe_drawing_api(query="*Dimension*Attributes").structured_content
        assert result["count"] > 0

    def test_enum_values(self):
        result = describe_drawing_api(query="DrawingColors").structured_content
        assert "Black" in result["type"]["values"]


class TestTextRoundTrip:
    def test_add_find_edit_move_delete(self, sheet_key):
        added = add_text(texts=[TextInput(view_key=sheet_key, text=NOTE, point={"x": 50, "y": 50})]).structured_content
        assert added["status"] == "success", added
        handle = added["results"][0]["handle"]
        assert handle and handle.startswith("Text_")

        found = get_drawing_objects(view_keys=[sheet_key], categories=["text"], content_filter={"conditions": {"match_type": "Contains", "value": NOTE}}).structured_content
        assert handle in [o["handle"] for o in found["objects"]]

        annotations = get_view_annotations(view_key=sheet_key, type_filter="text").structured_content
        assert handle in [a.get("handle") for a in annotations["annotations"]]

        edited = edit_texts(handles=[handle], text=NOTE + "_EDITED", font_height=3.5).structured_content
        assert edited["status"] in ("success", "partial"), edited
        attrs = get_drawing_object_attributes(handles=[handle], path="Attributes.Font", depth=1).structured_content
        assert attrs["objects"][handle]["value"]["Height"] == pytest.approx(3.5)

        assert move_annotations(handles=[handle], dx=5, dy=0).structured_content["status"] == "success"
        assert select_drawing_objects(handles=[handle]).structured_content["status"] == "success"

        dry = delete_drawing_objects(handles=[handle], dry_run=True).structured_content
        assert dry["would_delete"] == [handle]
        assert delete_drawing_objects(handles=[handle]).structured_content["deleted"] == [handle]

    def test_set_attributes_dry_run_changes_nothing(self, sheet_key):
        added = add_text(texts=[TextInput(view_key=sheet_key, text=NOTE, point={"x": 60, "y": 60})]).structured_content
        handle = added["results"][0]["handle"]
        try:
            before = get_drawing_object_attributes(handles=[handle], path="TextString").structured_content["objects"][handle]["value"]
            result = set_drawing_object_attributes(handles=[handle], values={"TextString": "CHANGED"}, dry_run=True).structured_content
            assert result["dry_run"] is True
            after = get_drawing_object_attributes(handles=[handle], path="TextString").structured_content["objects"][handle]["value"]
            assert before == after
        finally:
            delete_drawing_objects(handles=[handle])

    def test_unknown_handle_is_reported(self, sheet_key):
        result = delete_drawing_objects(handles=["Text_999999999"]).structured_content
        assert result["missing"] == ["Text_999999999"]
