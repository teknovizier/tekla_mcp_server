"""
Unit tests for the move order of `align_section_views`.

Importing the provider loads the Tekla DLLs, so these tests are skipped in CI.
"""

import importlib
import os
from unittest.mock import MagicMock, patch

import pytest

if os.getenv("CI") == "true":
    pytest.skip("Skipping all tests (Tekla not available in CI)", allow_module_level=True)

from tekla_mcp_server.geometry import BBox
from tekla_mcp_server.providers.drawings_provider import align_section_views

provider = importlib.import_module("tekla_mcp_server.providers.drawings_provider")


def _moved_keys(parents: dict[str, str], order: list[str]) -> list[str]:
    """Run the tool on sections listed in `order` and return the keys in the order they moved."""
    moved: list[str] = []
    views = []
    for index, key in enumerate(order):
        view = MagicMock(view_key=key, view_type="SectionView" if key in parents else "FrontView", is_sheet=False)
        view.frame_box = BBox(0.0, index * 20.0, 10.0, index * 20.0 + 10.0)
        def shift(dx: float, dy: float, key: str = key) -> bool:
            moved.append(key)
            return True

        view.shift.side_effect = shift
        views.append(view)

    mark = MagicMock()
    mark.LeftPoint.X, mark.LeftPoint.Y, mark.RightPoint.X, mark.RightPoint.Y = 0.0, 0.0, 100.0, 0.0
    with (
        patch.object(provider, "TeklaDrawingHandler") as handler_class,
        patch.object(provider, "find_section_mark_owners", return_value={child: [(parent, mark)] for child, parent in parents.items()}),
        patch.object(provider, "compute_section_alignment", return_value=("x", 5.0)),
        patch.object(provider, "detect_sheet_grid", return_value=None),
    ):
        handler_class.return_value.get_drawing_views.return_value = views
        handler_class.return_value.require_active_drawing.return_value.sheet_size = (420.0, 297.0)
        align_section_views()
    return moved


@pytest.mark.parametrize("order", [["C", "B", "A", "F"], ["B", "C", "F", "A"], ["A", "B", "C", "F"]])
def test_parents_move_before_their_children(order):
    assert _moved_keys({"A": "F", "B": "A", "C": "B"}, order) == ["A", "B", "C"]


def test_sections_marked_in_each_other_still_finish():
    assert sorted(_moved_keys({"A": "B", "B": "A"}, ["A", "B"])) == ["A", "B"]
