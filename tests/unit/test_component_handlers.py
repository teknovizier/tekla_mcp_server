"""
Unit tests for component handlers.

Tests the HandlerRegistry and LiftingAnchorsHandler classes.
"""

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from tekla_mcp_server.tekla.component_handlers import HandlerRegistry, LiftingAnchorsHandler


@pytest.fixture
def anchor_types():
    return {
        "A": {"element_type": ["CONCRETE_WALL"], "active": True, "capacity": 1.5},
        "B": {"element_type": ["CONCRETE_WALL"], "active": True, "capacity": 2.0},
        "C": {"element_type": ["CONCRETE_WALL"], "active": True, "capacity": 0.5},
    }


@pytest.fixture
def handler(anchor_types):
    return LiftingAnchorsHandler(config={"safety_margin": 10, "anchor_types": anchor_types})


class TestLiftingAnchorsHandler:
    def test_handler_tekla_name(self, handler):
        assert handler.tekla_name == "Lifting Anchor"

    def test_handler_safety_margin(self, handler):
        assert handler.safety_margin_prop == 10

    def test_get_required_anchors_two_anchors(self, handler, anchor_types):
        n, valid = handler.get_required_anchors("CONCRETE_WALL", 2000)
        assert n == 2
        assert "A" in valid or "B" in valid

    def test_get_required_anchors_four_anchors(self, handler):
        """Use low capacity anchors to force 4-anchor requirement."""
        handler.anchor_types = {"A": {"element_type": ["CONCRETE_WALL"], "active": True, "capacity": 1.0}}
        n, valid = handler.get_required_anchors("CONCRETE_WALL", 3600)
        assert n == 4

    def test_get_required_anchors_no_valid_anchors(self, handler):
        with pytest.raises(ValueError, match="No lifting anchors found"):
            handler.get_required_anchors("CONCRETE_WALL", 10000)

    def test_calculate_anchor_placement_two_anchors(self, handler):
        res = handler.calculate_anchor_placement(300.0, 5000.0, 2500.0, 2)
        assert len(res) == 3
        assert all(isinstance(x, (int, float)) for x in res)

    def test_calculate_anchor_placement_four_anchors(self, handler):
        res = handler.calculate_anchor_placement(300.0, 5000.0, 2500.0, 4)
        assert len(res) == 3
        assert all(isinstance(x, (int, float)) for x in res)

    def test_calculate_anchor_placement_short_element(self, handler):
        """Test with 4 anchors on a very short element - should raise ValueError."""
        with pytest.raises(ValueError, match="too short"):
            handler.calculate_anchor_placement(900.0, 1000.0, 500.0, 4)

    @pytest.mark.parametrize("number_of_anchors", [2, 4])
    @pytest.mark.parametrize("cog_x", [1000.0, 5000.0])
    def test_calculate_anchor_placement_off_center_cog_keeps_edge_distance(self, handler, cog_x, number_of_anchors):
        """An off-center COG must never give a distance below the minimum edge distance."""
        start, end, _ = handler.calculate_anchor_placement(300.0, 6000.0, cog_x, number_of_anchors)
        assert start >= 300.0
        assert end >= 300.0

    @pytest.mark.parametrize("number_of_anchors", [2, 4])
    def test_calculate_anchor_placement_centered_cog_with_float_noise_is_symmetric(self, handler, number_of_anchors):
        """Float noise in the COG must not shift one side by a whole rounding step."""
        start, end, _ = handler.calculate_anchor_placement(360.0, 8000.0, 4000.0000000000005, number_of_anchors)
        assert start == end

    def test_calculate_anchor_placement_off_center_cog_too_short(self, handler):
        """Clamping both sides can leave no room between the anchors - should raise ValueError."""
        with pytest.raises(ValueError, match="too short"):
            handler.calculate_anchor_placement(900.0, 2000.0, 100.0, 2)


class TestHandlerRegistry:
    def test_get_returns_handler_for_lifting_anchor(self):
        handler = HandlerRegistry.get("Lifting Anchor")
        assert handler is not None
        assert isinstance(handler, LiftingAnchorsHandler)

    @pytest.mark.parametrize("name", ["lifting anchor", "LIFTING ANCHOR", " Lifting Anchor "])
    def test_get_ignores_case_and_surrounding_spaces(self, name):
        assert isinstance(HandlerRegistry.get(name), LiftingAnchorsHandler)

    def test_has_handler(self):
        assert HandlerRegistry.has_handler("Lifting Anchor") is True
        assert HandlerRegistry.has_handler("NonExistent") is False

    def test_clear(self):
        HandlerRegistry.clear()
        assert HandlerRegistry._instances == {}


class TestPostProcessRecesses:
    """Recesses are made for the anchors' cuts on the part, so a failed insert must not add them for older anchors."""

    @pytest.mark.parametrize("inserted,expected_calls", [(0, 0), (2, 1)])
    def test_recesses_only_after_an_insert(self, handler, monkeypatch, inserted, expected_calls):
        calls = []
        monkeypatch.setattr(handler, "_process_recesses", lambda obj, cog: calls.append(obj))
        # `post_process` imports `tekla.utils` inside, which loads the Tekla DLLs, so a stand-in keeps the test runnable in CI
        monkeypatch.setitem(sys.modules, "tekla_mcp_server.tekla.utils", SimpleNamespace(insert_component=MagicMock(return_value=True)))
        count = handler.post_process(component=None, selected_object="part", initial_count=inserted, context={"number_of_anchors": 2})
        assert (count, len(calls)) == (inserted, expected_calls)


class TestPostProcessReport:
    """The extra anchors of the 4-anchor configuration are inserted with the report."""

    def test_report_is_passed_to_the_extra_insert(self, handler, monkeypatch):
        monkeypatch.setattr(handler, "_process_recesses", lambda obj, cog: None)
        insert = MagicMock(return_value=True)
        monkeypatch.setitem(sys.modules, "tekla_mcp_server.tekla.utils", SimpleNamespace(insert_component=insert))
        component, report = MagicMock(), object()
        handler.post_process(component=component, selected_object="part", initial_count=1, context={"number_of_anchors": 4}, report=report)
        assert insert.call_args.args == ("part", component, report)


class TestRecessCutterCleanup:
    """`add_cut` deletes the cutter only after a cut that removed volume, so the handler removes it otherwise."""

    def _create(self, cut_ok: bool, inserted: bool = True) -> tuple[bool, MagicMock]:
        beam = MagicMock()
        beam.Insert.return_value = inserted
        target, cutter = MagicMock(), MagicMock()
        target.add_cut.return_value = cut_ok
        selected = MagicMock()
        selected.GetSolid.return_value.MinimumPoint.Z = 0.0
        selected.GetSolid.return_value.MaximumPoint.Z = 200.0
        # The handler imports these inside the method, so stand-ins keep the test free of Tekla DLLs
        loader = SimpleNamespace(Beam=MagicMock(return_value=beam), Point=MagicMock(), Position=MagicMock(), Solid=MagicMock())
        wrappers = SimpleNamespace(wrap_model_object=lambda raw: target if raw is selected else cutter)
        with patch.dict(sys.modules, {"tekla_mcp_server.tekla.loader": loader, "tekla_mcp_server.tekla.wrappers.model_object": wrappers}):
            result = LiftingAnchorsHandler()._create_boolean_cut(selected, 0.0, 0.0, 50.0, 0.0, 100.0)
        if inserted:
            target.add_cut.assert_called_once_with(cutter, True)
        return result, beam

    def test_cutter_is_kept_for_add_cut_after_a_cut(self):
        result, beam = self._create(cut_ok=True)
        assert result is True
        beam.Delete.assert_not_called()

    def test_cutter_is_deleted_after_a_failed_cut(self):
        result, beam = self._create(cut_ok=False)
        assert result is False
        beam.Delete.assert_called_once()

    def test_nothing_to_delete_when_insert_fails(self):
        result, beam = self._create(cut_ok=False, inserted=False)
        assert result is False
        beam.Delete.assert_not_called()
