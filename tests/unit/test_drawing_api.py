"""
Unit tests for `tekla.drawing_api` with mocked drawing objects.

These tests require a live Tekla Structures environment and will be skipped in CI environments
where Tekla is not available, since `drawing_api` imports `tekla/loader.py`.
"""

import os
from unittest.mock import MagicMock, patch

import pytest

if os.getenv("CI") == "true":
    pytest.skip("Skipping all tests (Tekla not available in CI)", allow_module_level=True)

from tekla_mcp_server.tekla import drawing_api
from tekla_mcp_server.tekla.drawing_api import HandleIndex, object_handle, to_json


class TestToJson:
    @pytest.mark.parametrize("value", [None, True, 3, 2.5, "text"])
    def test_python_primitives_pass_through(self, value):
        assert to_json(value) == value


class TestObjectHandle:
    def test_reads_nonpublic_identifier(self):
        obj = MagicMock()
        obj.GetType.return_value.Name = "Text"
        obj.GetType.return_value.GetProperty.return_value.GetValue.return_value.ID = 48211
        assert object_handle(obj) == "Text_48211"

    def test_none_when_identifier_missing(self):
        obj = MagicMock()
        obj.GetType.return_value.GetProperty.return_value = None
        assert object_handle(obj) is None

    def test_none_when_reflection_raises(self):
        obj = MagicMock()
        obj.GetType.return_value.GetProperty.side_effect = Exception("boom")
        assert object_handle(obj) is None


class TestHandleIndex:
    def _index(self, objects: dict[str, object]) -> HandleIndex:
        index = HandleIndex(sheet=MagicMock())
        handles = {id(o): h for h, o in objects.items()}
        patchers = [
            patch.object(drawing_api, "iter_drawing_objects", return_value=list(objects.values())),
            patch.object(drawing_api, "object_handle", side_effect=lambda o: handles.get(id(o))),
        ]
        for p in patchers:
            p.start()
        self._patchers = patchers
        return index

    def teardown_method(self):
        for p in getattr(self, "_patchers", []):
            p.stop()

    def test_get_accepts_at_prefix(self):
        text = object()
        index = self._index({"Text_1": text})
        assert index.get("@Text_1") is text
        assert index.get("Text_1") is text

    def test_unknown_handle_raises(self):
        index = self._index({"Text_1": object()})
        with pytest.raises(ValueError, match="No object with handle"):
            index.get("Mark_2")

    def test_malformed_handle_raises(self):
        index = self._index({})
        with pytest.raises(ValueError, match="Invalid drawing object handle"):
            index.get("not-a-handle")

    def test_resolve_splits_found_and_missing(self):
        mark = object()
        index = self._index({"Mark_5": mark})
        found, missing = index.resolve(["Mark_5", "Mark_6"])
        assert found == {"Mark_5": mark}
        assert missing == ["Mark_6"]

    def test_index_built_once(self):
        index = self._index({"Text_1": object()})
        index.get("Text_1")
        index.get("Text_1")
        assert drawing_api.iter_drawing_objects.call_count == 1
