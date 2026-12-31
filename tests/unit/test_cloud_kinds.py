"""
Unit tests for telling check clouds from revision clouds.

Importing the provider loads the Tekla DLLs, so these tests are skipped in CI.
"""

import importlib
import os
from unittest.mock import MagicMock, patch

import pytest

if os.getenv("CI") == "true":
    pytest.skip("Skipping all tests (Tekla not available in CI)", allow_module_level=True)

from tekla_mcp_server.geometry import BBox
from tekla_mcp_server.providers.drawings_provider import delete_drawing_objects
from tekla_mcp_server.tekla import drawing_utils

provider = importlib.import_module("tekla_mcp_server.providers.drawings_provider")


def _cloud(tag: str) -> MagicMock:
    cloud = MagicMock()
    cloud.GetUserProperty.return_value = (tag != "", tag)
    cloud.Delete.return_value = True
    return cloud


def _delete(clouds: list[MagicMock], **kwargs) -> dict:
    view = MagicMock(view_key="FrontView_1", is_sheet=False)
    view.get_all_objects.return_value = clouds
    with patch.object(provider, "TeklaDrawingHandler") as handler_class, patch.object(provider, "TeklaModel"):
        handler_class.return_value.index_views_by_key.return_value = {"FrontView_1": view}
        return delete_drawing_objects(**kwargs).structured_content


@pytest.mark.parametrize(("kind", "deleted"), [("check_clouds", [True, False]), ("revision_clouds", [False, True])])
def test_each_kind_deletes_only_its_own_clouds(kind, deleted):
    clouds = [_cloud("1"), _cloud("")]
    result = _delete(clouds, object_types=[kind])
    assert result["counts_by_type"] == {kind: 1}
    assert [cloud.Delete.called for cloud in clouds] == deleted


def test_both_kinds_need_confirmation_and_delete_each_cloud_once():
    clouds = [_cloud("1"), _cloud("")]
    assert _delete(clouds, object_types=["check_clouds", "revision_clouds"])["status"] == "error"
    assert _delete(clouds, object_types=["check_clouds", "revision_clouds"], confirm_all=True)["deleted_count"] == 2
    assert [cloud.Delete.call_count for cloud in clouds] == [1, 1]


def test_rectangular_clouds_are_searched_too():
    view = MagicMock(view_key="FrontView_1", is_sheet=False)
    view.get_all_objects.return_value = []
    with patch.object(provider, "TeklaDrawingHandler") as handler_class, patch.object(provider, "TeklaModel"):
        handler_class.return_value.index_views_by_key.return_value = {"FrontView_1": view}
        delete_drawing_objects(object_types=["revision_clouds"])
    assert view.get_all_objects.call_args.args[0] == [provider.Cloud, provider.RectangularCloud]


def test_graphics_deletion_leaves_both_cloud_classes():
    assert not {provider.Cloud, provider.RectangularCloud} & set(provider._DELETABLE_TYPES["graphics"])
    assert {provider.Cloud, provider.RectangularCloud} <= set(drawing_utils.CATEGORY_TYPES["graphics"])


@pytest.mark.parametrize("tag_fails", [False, True])
def test_drawn_clouds_are_tagged_and_kept_when_tagging_fails(tag_fails):
    stored: dict[str, str] = {}

    def write(name, value):
        if tag_fails:
            raise RuntimeError("no UDA")
        stored[name] = value
        return True

    with patch.object(drawing_utils, "Cloud") as cloud_class, patch.object(drawing_utils, "PointList"), patch.object(drawing_utils, "Point"):
        cloud = cloud_class.return_value
        cloud.SetUserProperty.side_effect = write
        cloud.GetUserProperty.side_effect = lambda name, default: (name in stored, stored.get(name, default))
        assert drawing_utils.draw_cloud_bbox(MagicMock(), BBox(0.0, 0.0, 10.0, 10.0), (0.0, 0.0))
    assert stored == ({} if tag_fails else {"MCP_CHECK_CLOUD": "1"})
