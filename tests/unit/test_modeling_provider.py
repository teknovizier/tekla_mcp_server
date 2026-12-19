"""
Unit tests for the move/copy loop in `modeling_provider`.

The provider imports the Tekla wrappers, which load the Tekla DLLs, so these tests are
skipped in CI environments where Tekla is not available. The model, the selection and
the Tekla operations are mocked, so no running Tekla model is needed.
"""

import asyncio
import importlib
import os
from typing import Any
from collections.abc import Iterator
from unittest.mock import MagicMock, patch

import pytest
from fastmcp.exceptions import ValidationError

if os.getenv("CI") == "true":
    pytest.skip("Skipping all tests (Tekla not available in CI)", allow_module_level=True)

# `providers/__init__` exports the provider object under the module's name, so load the module itself
mp = importlib.import_module("tekla_mcp_server.providers.modeling_provider")
tu = importlib.import_module("tekla_mcp_server.tekla.utils")


def _part(part_id: int) -> MagicMock:
    """Build a mocked wrapped part with the given Tekla id."""
    part = MagicMock()
    part.id = part_id
    part.guid = f"guid-{part_id}"
    return part


@pytest.fixture
def operation() -> Iterator[MagicMock]:
    """Patch the model and `Operation`, and return the mocked `Operation`."""
    with patch.object(mp, "TeklaModel") as model_class, patch.object(mp, "Operation") as op:
        model_class.return_value.commit_changes.return_value = True
        yield op


def _run(copy: bool, parts_per_object: list[list[MagicMock]]) -> dict:
    """Run the move/copy loop over selected objects that expand to the given parts."""
    selected = [MagicMock() for _ in parts_per_object]
    with patch.object(mp, "wrap_model_objects", return_value=selected), patch.object(mp, "_collect_parts", side_effect=parts_per_object):
        return mp._move_or_copy_elements(1000.0, 0.0, 0.0, copy=copy).structured_content


@pytest.mark.parametrize("copy", [False, True])
def test_part_selected_with_its_assembly_is_handled_once(operation, copy):
    """A part reached through the part itself and through its assembly is moved or copied once."""
    part = _part(1)
    secondary = _part(2)

    result = _run(copy, [[part], [part, secondary]])

    call = operation.CopyObject if copy else operation.MoveObject
    assert [c.args[0] for c in call.call_args_list] == [part.model_object, secondary.model_object]
    assert (result["total"], result["succeeded"]) == (2, 2)
    assert [r["guid"] for r in result["results"]] == ["guid-1", "guid-2"]


def test_distinct_parts_are_all_moved(operation):
    parts = [_part(1), _part(2), _part(3)]

    result = _run(False, [[parts[0]], [parts[1], parts[2]]])

    assert operation.MoveObject.call_count == 3
    assert result["succeeded"] == 3


def _raw(part_id: int) -> MagicMock:
    """Build a mocked raw Tekla object with the given id."""
    raw = MagicMock()
    raw.Identifier.ID = part_id
    return raw


def _enumerator(items: list) -> MagicMock:
    """Build a mocked Tekla enumerator over the given items."""
    enumerator = MagicMock()
    iterator = iter(items)

    def move_next() -> bool:
        enumerator.Current = next(iterator, None)
        return enumerator.Current is not None

    enumerator.MoveNext.side_effect = move_next
    return enumerator


def _typed(cls: type, object_id: int, bolts: list | None = None, **raw_attributes) -> MagicMock:
    """Build a mocked wrapper of class `cls` whose raw object has the given attributes and bolt groups."""
    obj = MagicMock(spec=cls)
    obj.id = object_id
    obj.guid = f"guid-{object_id}"
    obj.model_object = MagicMock(**raw_attributes)
    obj.model_object.GetBolts.side_effect = lambda: _enumerator(bolts or [])
    return obj


def _raw_bolt(object_id: int, *bolted_ids: int) -> MagicMock:
    """Build a mocked raw bolt group bolting the parts with the given ids."""
    to, be, *others = [_raw(i) for i in bolted_ids] + [None] * (2 - len(bolted_ids))
    return MagicMock(Identifier=MagicMock(ID=object_id), PartToBoltTo=to, PartToBeBolted=be, OtherPartsToBolt=others)


def _bolt(object_id: int, *bolted_ids: int) -> MagicMock:
    """Build a mocked wrapped bolt group bolting the parts with the given ids."""
    raw = _raw_bolt(object_id, *bolted_ids)
    obj = _typed(mp.TeklaBoltGroup, object_id)
    obj.model_object = raw
    return obj


class TestCarrierIds:
    def test_rebar_and_cut_follow_their_father(self):
        assert mp._carrier_ids(_typed(mp.TeklaReinforcement, 10, Father=_raw(1))) == {1}
        assert mp._carrier_ids(_typed(mp.TeklaBooleanPart, 11, Father=_raw(1))) == {1}

    def test_weld_follows_its_secondary_part(self):
        assert mp._carrier_ids(_typed(mp.TeklaWeld, 12, MainObject=_raw(1), SecondaryObject=_raw(2))) == {2}

    def test_bolt_on_one_part_follows_it(self):
        assert mp._carrier_ids(_bolt(13, 1, 1)) == {1}

    def test_bolt_joining_several_parts_has_no_carrier(self):
        assert mp._carrier_ids(_bolt(14, 1, 2)) == set()

    def test_part_has_no_carrier(self):
        assert mp._carrier_ids(_typed(mp.TeklaPart, 1)) == set()


@pytest.mark.parametrize("copy", [False, True])
def test_children_of_a_moved_part_go_along_once(operation, copy):
    """A rebar, cut, weld and single-part bolt selected with their carrier part are not moved again."""
    host = _typed(mp.TeklaPart, 1)
    children = [
        _typed(mp.TeklaReinforcement, 10, Father=_raw(1)),
        _typed(mp.TeklaBooleanPart, 11, Father=_raw(1)),
        _typed(mp.TeklaWeld, 12, MainObject=_raw(2), SecondaryObject=_raw(1)),
        _bolt(13, 1, 1),
    ]

    # Children come first, so the carrier must be known before the loop reaches them
    result = _run(copy, [[child] for child in children] + [[host]])

    call = operation.CopyObject if copy else operation.MoveObject
    assert [c.args[0] for c in call.call_args_list] == [host.model_object]
    assert (result["total"], result["succeeded"]) == (1, 1)
    assert "4 more went along with their parts" in result["message"]


def test_children_without_a_moved_carrier_are_moved(operation):
    """A rebar of an unselected part, a weld on the main part only and a bolt joining two parts are moved themselves."""
    host = _typed(mp.TeklaPart, 1)
    others = [
        _typed(mp.TeklaReinforcement, 10, Father=_raw(99)),
        _typed(mp.TeklaWeld, 12, MainObject=_raw(1), SecondaryObject=_raw(2)),
        _bolt(13, 1, 2),
    ]

    result = _run(False, [[host]] + [[o] for o in others])

    assert operation.MoveObject.call_count == 4
    assert result["succeeded"] == 4
    assert "went along" not in result["message"]


class TestJointBolts:
    def test_unselected_bolt_joining_moved_parts_is_moved(self, operation):
        """Moving parts one by one leaves a bolt group joining them in place, so it is moved itself."""
        joint = _raw_bolt(20, 1, 2)
        main = _typed(mp.TeklaPart, 1, bolts=[joint])
        secondary = _typed(mp.TeklaPart, 2, bolts=[joint])

        result = _run(False, [[main, secondary]])

        assert [c.args[0] for c in operation.MoveObject.call_args_list] == [main.model_object, secondary.model_object, joint]
        assert (result["total"], result["succeeded"]) == (2, 2)
        assert "1 more went along with their parts" in result["message"]

    def test_selected_joint_bolt_is_moved_once(self, operation):
        joint = _raw_bolt(20, 1, 2)
        selected = _bolt(20, 1, 2)
        selected.model_object = joint
        main = _typed(mp.TeklaPart, 1, bolts=[joint])
        secondary = _typed(mp.TeklaPart, 2, bolts=[joint])

        _run(False, [[main, secondary], [selected]])

        assert [c.args[0] for c in operation.MoveObject.call_args_list].count(joint) == 1

    def test_bolt_to_a_part_that_stays_is_left_alone(self, operation):
        joint = _raw_bolt(20, 1, 3)
        main = _typed(mp.TeklaPart, 1, bolts=[joint])

        _run(False, [[main]])

        assert joint not in [c.args[0] for c in operation.MoveObject.call_args_list]

    def test_copy_does_not_copy_joint_bolts_again(self, operation):
        """A copy of the parts brings the bolt group joining them along."""
        joint = _raw_bolt(20, 1, 2)
        parts = [_typed(mp.TeklaPart, 1, bolts=[joint]), _typed(mp.TeklaPart, 2, bolts=[joint])]

        _run(True, [parts])

        assert operation.CopyObject.call_count == 2


class TestFailedCommit:
    """A failed commit does not undo what already ran in the open model, so results must not claim it did."""

    def test_move_keeps_its_results_and_warns(self, operation):
        with patch.object(mp, "TeklaModel") as model_class, patch.object(mp, "_redraw_active_views", return_value=True):
            model_class.return_value.commit_changes.return_value = False
            result = _run(False, [[_part(1)], [_part(2)]])

        assert (result["success"], result["succeeded"], result["failed"]) == (False, 2, 0)
        assert [r["guid"] for r in result["results"]] == ["guid-1", "guid-2"]
        assert result["message"].startswith("Moved 2 of 2 elements, but commit_changes() failed")
        assert "redrawn to show them" in result["message"] and "reverted" not in result["message"]

    def test_placement_keeps_its_results_and_warns(self):
        results = [mp.PlacementResult(success=True, guid="g1"), mp.PlacementResult(success=False, message="bad profile")]
        with patch.object(mp, "_redraw_active_views", return_value=True):
            content = mp._to_tool_result(results, 2, 1, "beams", commit_success=False).structured_content

        assert (content["success"], content["succeeded"], content["failed"]) == (False, 1, 1)
        assert content["results"][0] == {"success": True, "guid": "g1"}
        assert content["message"].startswith("Placed 1 of 2 beams, but commit_changes() failed")

    def test_successful_commit_has_no_note(self):
        content = mp._to_tool_result([mp.PlacementResult(success=True, guid="g1")], 1, 1, "beams", commit_success=True).structured_content
        assert (content["success"], content["message"]) == (True, "Placed 1 of 1 beams")


def test_failed_delete_commit_redraws_and_keeps_the_count():
    """Deletions run in the model before the commit, so a failed commit still reports them and redraws the view."""
    objects = [MagicMock(), MagicMock()]
    for obj in objects:
        obj.Delete.return_value = True
    with patch.object(mp, "TeklaModel") as model_class, patch.object(mp, "_redraw_active_views", return_value=True) as redraw:
        model_class.return_value.get_selected_objects.return_value = objects
        model_class.return_value.commit_changes.return_value = False
        content = mp.delete_elements().structured_content

    redraw.assert_called_once()
    # A failed commit does not undo the deletes, so the status must not invite a retry
    assert content["status"] == "success"
    assert content["commit_success"] is False
    assert content["message"].startswith("Deleted 2 of 2 objects, but commit_changes() failed")
    assert "redrawn to show them" in content["message"]


class TestCheckGridAxis:
    def test_unsorted_coordinates_and_matching_labels_pass(self):
        mp._check_grid_axis("X", [10000.0, 0.0, 5000.0], ["C", "A", "B"])

    def test_no_labels_pass(self):
        mp._check_grid_axis("Z", [0.0, 3000.0], [])

    @pytest.mark.parametrize(
        "coordinates,labels,message",
        [
            ([0.0], [], "At least two X coordinates"),
            ([0.0, float("inf")], [], "must be finite"),
            ([0.0, 5000.0, 0.0], [], r"\[0.0\] are given more than once"),
            ([0.0, 5000.0], ["A"], "1 X labels given for 2 X coordinates"),
            ([0.0, 5000.0], ["A 1", "B"], "contain whitespace"),
            ([0.0, 5000.0], ["", "B"], "are empty"),
        ],
    )
    def test_invalid_axis_is_rejected(self, coordinates, labels, message):
        with pytest.raises(ValueError, match=message):
            mp._check_grid_axis("X", coordinates, labels)


class TestMoveCopyFailures:
    """Tekla reports a refused move or copy by its return value, and a child goes along only with a moved carrier."""

    def _part_and_rebar(self) -> list[MagicMock]:
        return [_typed(mp.TeklaPart, 1), _typed(mp.TeklaReinforcement, 2, Father=_raw(1))]

    def _failed(self, result: dict) -> dict[str, str]:
        return {r["guid"]: r["message"] for r in result["results"] if not r["success"]}

    def test_child_is_carried_when_its_part_moves(self, operation):
        operation.MoveObject.return_value = True
        result = _run(False, [self._part_and_rebar()])
        assert (result["success"], result["total"], result["succeeded"]) == (True, 1, 1)
        assert "1 more went along with their parts" in result["message"]
        assert operation.MoveObject.call_count == 1

    def test_child_listed_before_its_part_is_still_carried(self, operation):
        operation.MoveObject.return_value = True
        result = _run(False, [list(reversed(self._part_and_rebar()))])
        assert result["success"] is True and operation.MoveObject.call_count == 1

    def test_refused_move_fails_the_part_and_its_child(self, operation):
        operation.MoveObject.return_value = False
        result = _run(False, [self._part_and_rebar()])
        assert result["success"] is False
        assert self._failed(result) == {"guid-1": "Tekla refused to move the object", "guid-2": "Not moved, as the part that carries it failed to move"}
        assert operation.MoveObject.call_count == 1

    def test_raising_move_fails_the_part_and_its_child(self, operation):
        operation.MoveObject.side_effect = RuntimeError("locked")
        result = _run(False, [self._part_and_rebar()])
        assert self._failed(result) == {"guid-1": "locked", "guid-2": "Not moved, as the part that carries it failed to move"}

    def test_copy_returning_none_fails(self, operation):
        operation.CopyObject.return_value = None
        result = _run(True, [self._part_and_rebar()])
        assert result["succeeded"] == 0
        assert set(self._failed(result)) == {"guid-1", "guid-2"}

    def test_refused_joint_bolt_is_reported(self, operation):
        bolt = _raw_bolt(50, 1, 2)
        bolt.Identifier.GUID.ToString.return_value = "bolt-50"
        operation.MoveObject.side_effect = lambda obj, vec: obj is not bolt
        result = _run(False, [[_typed(mp.TeklaPart, 1, [bolt]), _typed(mp.TeklaPart, 2, [bolt])]])
        assert operation.MoveObject.call_count == 3
        assert self._failed(result) == {"bolt-50": "Bolt group joining moved parts was not moved: Tekla refused to move it"}


class TestDeleteFailures:
    """An exception from one `Delete()` must not abort the loop, so the deletes so far are counted and committed."""

    def _delete(self, objects: list[MagicMock], present: set[int], commit: bool = True) -> tuple[dict, MagicMock]:
        with patch.object(mp, "TeklaModel") as model_class, patch.object(mp, "_redraw_active_views", return_value=True):
            model = model_class.return_value
            model.get_selected_objects.return_value = objects
            model.commit_changes.return_value = commit
            model.model.SelectModelObject.side_effect = lambda identifier: object() if identifier.ID in present else None
            return mp.delete_elements().structured_content, model

    def _object(self, object_id: int, delete: bool | Exception) -> MagicMock:
        obj = _raw(object_id)
        if isinstance(delete, Exception):
            obj.Delete.side_effect = delete
        else:
            obj.Delete.return_value = delete
        return obj

    def test_exception_does_not_abort_the_loop(self):
        objects = [self._object(1, RuntimeError("locked")), self._object(2, True), self._object(3, True)]
        result, model = self._delete(objects, present={1})
        assert (result["status"], result["total_deleted"], result["failed_count"]) == ("partial", 2, 1)
        assert all(obj.Delete.called for obj in objects)
        model.commit_changes.assert_called_once()

    def test_exception_on_an_object_already_gone_counts_as_deleted(self):
        result, _ = self._delete([self._object(1, RuntimeError("father deleted"))], present=set())
        assert (result["status"], result["total_deleted"]) == ("success", 1)


class TestWorkPlaneScope:
    """`_WorkPlaneScope` switches to the global plane and puts the previous plane back."""

    @pytest.fixture
    def handler(self) -> Iterator[MagicMock]:
        """Return the mocked work plane handler of a mocked model, with `TransformationPlane` patched."""
        model = MagicMock()
        with patch.object(tu, "TransformationPlane") as plane_class:
            handler = model.model.GetWorkPlaneHandler.return_value
            handler.GetCurrentTransformationPlane.return_value = "saved plane"
            handler.global_plane = plane_class.return_value
            handler.owner = model
            yield handler

    def test_global_sets_the_global_plane_and_restores_the_saved_one(self, handler):
        with tu.WorkPlaneScope(handler.owner, "global"):
            assert handler.SetCurrentTransformationPlane.call_args_list[-1].args == (handler.global_plane,)
        assert handler.SetCurrentTransformationPlane.call_args_list[-1].args == ("saved plane",)

    def test_enter_returns_the_work_plane_handler(self, handler):
        with tu.WorkPlaneScope(handler.owner) as entered:
            assert entered is handler

    def test_global_restores_when_the_block_raises(self, handler):
        with pytest.raises(RuntimeError):
            with tu.WorkPlaneScope(handler.owner, "global"):
                raise RuntimeError("boom")
        assert handler.SetCurrentTransformationPlane.call_args_list[-1].args == ("saved plane",)

    def test_current_leaves_the_plane_alone(self, handler):
        with tu.WorkPlaneScope(handler.owner, "current"):
            pass
        handler.GetCurrentTransformationPlane.assert_not_called()
        handler.SetCurrentTransformationPlane.assert_not_called()

    @pytest.mark.parametrize("work_plane", ["local", "Global", "", None])
    def test_unknown_work_plane_is_rejected(self, handler, work_plane):
        with pytest.raises(ValueError, match="work_plane"):
            tu.WorkPlaneScope(handler.owner, work_plane)
        handler.SetCurrentTransformationPlane.assert_not_called()

    def test_failed_restore_is_flagged_and_does_not_raise(self, handler):
        handler.SetCurrentTransformationPlane.side_effect = [None, RuntimeError("restore failed")]
        scope = tu.WorkPlaneScope(handler.owner, "global")
        with scope:
            pass
        assert scope.restore_failed is True
        assert "could not be restored" in scope.failure_note

    def test_failed_restore_keeps_the_exception_of_the_block(self, handler):
        handler.SetCurrentTransformationPlane.side_effect = [None, RuntimeError("restore failed")]
        with pytest.raises(ValueError, match="from the block"):
            with tu.WorkPlaneScope(handler.owner, "global"):
                raise ValueError("from the block")

    def test_note_is_empty_after_a_clean_restore(self, handler):
        scope = tu.WorkPlaneScope(handler.owner, "global")
        with scope:
            pass
        assert scope.failure_note == ""


def test_failed_plane_restore_is_reported_in_the_move_result(operation):
    """The move result still lists what moved and says the work plane could not be restored."""
    part = _part(1)
    handler = mp.TeklaModel.return_value.model.GetWorkPlaneHandler.return_value
    handler.SetCurrentTransformationPlane.side_effect = [None, RuntimeError("restore failed")]
    with patch.object(tu, "TransformationPlane"):
        result = _run(False, [[part]])
    assert (result["total"], result["succeeded"]) == (1, 1)
    assert "could not be restored" in result["message"]


def _weld_model(main_raw: MagicMock | None) -> tuple[MagicMock, MagicMock]:
    """Build a mocked model returning the main object, and the mocked `Weld` class."""
    model = MagicMock()
    model.get_object_by_guid.return_value = main_raw
    model.commit_changes.return_value = True
    weld_class = MagicMock()
    weld_class.return_value.Insert.return_value = True
    return model, weld_class


def _run_weld(main: MagicMock | None, selected: list[MagicMock], weld_class: MagicMock, model: MagicMock, **kwargs: Any) -> dict:
    """Run `weld_parts` with the wrapped main part and selection patched in."""
    with (
        patch.object(mp, "TeklaModel", return_value=model),
        patch.object(mp, "Weld", weld_class),
        patch.object(mp, "wrap_model_object", return_value=main),
        patch.object(mp, "wrap_model_objects", return_value=selected),
    ):
        return mp.weld_parts(main_part_guid="main", **kwargs).structured_content


def _weldable(part_id: int) -> MagicMock:
    """Build a mocked wrapped `TeklaPart`."""
    part = MagicMock(spec=mp.TeklaPart)
    part.id = part_id
    part.guid = f"guid-{part_id}"
    part.name = f"name-{part_id}"
    part.profile = "HEA300"
    part.position = f"pos-{part_id}"
    return part


def test_weld_parts_welds_every_selected_part_to_the_main_part():
    main, first, second = _weldable(1), _weldable(2), _weldable(3)
    model, weld_class = _weld_model(MagicMock())

    result = _run_weld(main, [first, second], weld_class, model)

    assert weld_class.return_value.Insert.call_count == 2
    assert weld_class.return_value.MainObject == main.model_object
    assert result["status"] == "success"
    assert [w["guid"] for w in result["welded"]] == ["guid-2", "guid-3"]
    model.commit_changes.assert_called_once()


def test_weld_parts_result_names_the_main_and_the_welded_parts():
    main, other = _weldable(1), _weldable(2)
    model, weld_class = _weld_model(MagicMock())

    result = _run_weld(main, [other], weld_class, model)

    assert result["main_part"] == {"guid": "guid-1", "name": "name-1", "profile": "HEA300", "position": "pos-1"}
    assert result["welded"] == [{"guid": "guid-2", "name": "name-2", "profile": "HEA300", "position": "pos-2"}]


def test_weld_parts_skips_main_part_and_non_parts():
    main, other = _weldable(1), _weldable(2)
    model, weld_class = _weld_model(MagicMock())
    bolt = MagicMock()
    bolt.id, bolt.guid = 9, "guid-9"

    result = _run_weld(main, [main, bolt, other], weld_class, model)

    assert [w["guid"] for w in result["welded"]] == ["guid-2"]
    assert result["skipped"] == [{"guid": "guid-1", "reason": "is_main_part"}, {"guid": "guid-9", "reason": "not_a_part"}]
    assert result["status"] == "partial"


def test_weld_parts_failed_insert_is_skipped():
    main, other = _weldable(1), _weldable(2)
    model, weld_class = _weld_model(MagicMock())
    weld_class.return_value.Insert.return_value = False

    result = _run_weld(main, [other], weld_class, model)

    assert result["status"] == "warning"
    assert result["skipped"] == [{"guid": "guid-2", "reason": "insert_failed"}]
    model.commit_changes.assert_not_called()


def test_weld_parts_main_not_found():
    model, weld_class = _weld_model(None)

    result = _run_weld(None, [], weld_class, model)

    assert result["status"] == "error"


def test_weld_parts_failed_commit_is_an_error_that_warns_against_retrying():
    main, other = _weldable(1), _weldable(2)
    model, weld_class = _weld_model(MagicMock())
    model.commit_changes.return_value = False

    result = _run_weld(main, [other], weld_class, model)

    assert result["status"] == "error"
    assert result["commit_success"] is False
    assert "before welding again" in result["message"]


@pytest.mark.parametrize(("option", "shop_weld"), [("workshop", True), ("site", False)])
def test_weld_parts_workshop_or_site(option, shop_weld):
    main, other = _weldable(1), _weldable(2)
    model, weld_class = _weld_model(MagicMock())

    _run_weld(main, [other], weld_class, model, weld=mp.WeldProperties(workshop_site=option))

    assert weld_class.return_value.ShopWeld is shop_weld


def test_weld_parts_is_workshop_by_default():
    main, other = _weldable(1), _weldable(2)
    model, weld_class = _weld_model(MagicMock())

    _run_weld(main, [other], weld_class, model)

    assert weld_class.return_value.ShopWeld is True


def test_weld_parts_writes_the_settings_on_each_weld_before_the_insert():
    main, first, second = _weldable(1), _weldable(2), _weldable(3)
    model, weld_class = _weld_model(MagicMock())
    at_insert: list[tuple] = []
    weld = weld_class.return_value
    weld.Insert.side_effect = lambda: at_insert.append((weld.SizeAbove, weld.PrefixAboveLine, weld.AroundWeld, weld.ShopWeld, weld.LengthBelow)) or True

    result = _run_weld(main, [first, second], weld_class, model, weld=mp.WeldProperties(size_above=6.0, prefix_above="a", edge_around="around", workshop_site="site", length_below=0.0))

    assert result["status"] == "success"
    assert at_insert == [(6.0, "a", True, False, 0.0)] * 2


@pytest.mark.parametrize(
    ("settings", "named"),
    [
        ({"weld_type_above": "no_such_type"}, "weld_type_above"),
        ({"weld_type_above": "fillet", "weld_type_below": "bogus"}, "weld_type_below"),
    ],
)
def test_weld_parts_invalid_settings_stop_before_any_weld(settings, named):
    main, other = _weldable(1), _weldable(2)
    model, weld_class = _weld_model(MagicMock())

    weld = mp.WeldProperties(**{key.removeprefix("weld_"): value for key, value in settings.items()})
    result = _run_weld(main, [other], weld_class, model, weld=weld)

    assert result["status"] == "error"
    assert named in result["message"]
    weld_class.return_value.Insert.assert_not_called()
    model.commit_changes.assert_not_called()


def test_weld_parts_is_marked_destructive_because_it_merges_assemblies():
    tool = mp.modeling_provider._components["tool:weld_parts@"]
    assert tool.annotations.destructive_hint is True
    assert tool.annotations.read_only_hint is False


def test_weld_parts_unnumbered_part_has_a_placeholder_position_and_is_still_welded():
    main, other = _weldable(1), _weldable(2)
    type(other).position = property(lambda self: (_ for _ in ()).throw(RuntimeError("Failed to retrieve property `PART_POS`.")))
    model, weld_class = _weld_model(MagicMock())

    result = _run_weld(main, [other], weld_class, model)

    assert result["status"] == "success"
    assert result["welded"][0]["position"] == "(?)"
    model.commit_changes.assert_called_once()


def test_weld_parts_is_workshop_when_only_other_settings_are_given():
    main, other = _weldable(1), _weldable(2)
    model, weld_class = _weld_model(MagicMock())

    _run_weld(main, [other], weld_class, model, weld=mp.WeldProperties(size_above=5.0))

    assert weld_class.return_value.ShopWeld is True
    assert weld_class.return_value.SizeAbove == 5.0


@pytest.mark.parametrize("weld", [{"size_above": -1.0}, {"length_below": float("nan")}, {"size_below": float("inf")}, {"weld_size_above": 5.0}])
def test_weld_parts_tool_call_rejects_invalid_weld_before_the_tool_runs(weld):
    """Through the real tool call, an invalid number or an old flat name fails validation and no model is touched."""
    tool = mp.modeling_provider._components["tool:weld_parts@"]
    with patch.object(mp, "TeklaModel") as model_class, pytest.raises(ValidationError):
        asyncio.run(tool.run({"main_part_guid": "main", "weld": weld}))
    model_class.assert_not_called()


@pytest.mark.parametrize("weld", [None, mp.WeldProperties(), mp.WeldProperties(workshop_site=None)])
def test_weld_parts_is_workshop_when_workshop_site_is_omitted_or_null(weld):
    main, other = _weldable(1), _weldable(2)
    model, weld_class = _weld_model(MagicMock())

    _run_weld(main, [other], weld_class, model, weld=weld)

    assert weld_class.return_value.ShopWeld is True
