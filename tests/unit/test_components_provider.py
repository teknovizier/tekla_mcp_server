"""
Unit tests for host selection in the component path of `components_provider`.

The provider loads the Tekla DLLs on import, so these tests are skipped in CI. No Tekla
objects are created: `Part` is replaced with a mock subclass, so no running Tekla is needed.
"""

import importlib
import os
from unittest.mock import MagicMock, patch

import pytest
from fastmcp.tools import ToolResult

if os.getenv("CI") == "true":
    pytest.skip("Skipping all tests (Tekla not available in CI)", allow_module_level=True)

# `providers/__init__` exports the provider object under the module's name, so load the module itself
cp = importlib.import_module("tekla_mcp_server.providers.components_provider")


class FakePart(MagicMock):
    """Stand-in for `Part`: pythonnet checks `isinstance` against the CLR type, which a plain mock cannot pass."""


def _obj(guid: str, part: bool = True) -> MagicMock:
    obj = FakePart() if part else MagicMock()
    obj.Identifier.GUID.ToString.return_value = guid
    return obj


def _run(objects: list, callback: MagicMock) -> dict:
    selection = MagicMock()
    selection.__iter__.return_value = iter(objects)
    selection.GetSize.return_value = len(objects)
    with patch.object(cp, "Part", FakePart):
        return cp._process_detail_or_component(selection, callback, MagicMock(), MagicMock()).structured_content


def test_every_part_is_a_host_and_non_parts_are_skipped():
    beam, plate, assembly = _obj("BEAM"), _obj("PLATE"), _obj("ASM", part=False)
    callback = MagicMock(return_value=1)

    result = _run([beam, assembly, plate], callback)

    assert [c.args[2] for c in callback.call_args_list] == [beam, plate]
    assert result["status"] == "success"
    assert result["processed_count"] == 2
    assert result["skipped_objects"] == [{"guid": "ASM", "type": "MagicMock"}]


def test_only_non_parts_is_a_warning():
    callback = MagicMock()

    result = _run([_obj("ASM", part=False)], callback)

    callback.assert_not_called()
    assert result["status"] == "warning"


def test_handler_rejection_is_reported_per_host():
    callback = MagicMock(side_effect=[1, ValueError("Only concrete elements are supported.")])

    result = _run([_obj("WALL"), _obj("PLATE")], callback)

    assert result["status"] == "partial"
    assert result["errors"] == [{"guid": "PLATE", "error": "Only concrete elements are supported."}]


def test_every_host_failing_is_an_error():
    callback = MagicMock(side_effect=ValueError("Unsupported material type"))

    result = _run([_obj("STEEL1"), _obj("STEEL2")], callback)

    assert result["status"] == "error"
    assert [e["guid"] for e in result["errors"]] == ["STEEL1", "STEEL2"]


class FakeCustomPart(MagicMock):
    """Stand-in for `CustomPart`, which the wrappers have no class for."""


def _component(name: str, guid: str, deleted: bool = True) -> MagicMock:
    comp = MagicMock(Name=name)
    comp.Identifier.GUID = guid
    comp.Delete.return_value = deleted
    return comp


def _host(host_id: int, components: list[MagicMock]) -> FakePart:
    host = FakePart()
    host.Identifier.ID = host_id
    host.GetComponents.side_effect = lambda: iter(components)
    return host


class TestRemoveComponentsCleanup:
    def _remove(self, hosts: list, handler: MagicMock) -> dict:
        with (
            patch.object(cp, "Part", FakePart),
            patch.object(cp, "TeklaModel") as model_class,
            patch.object(cp.HandlerRegistry, "get", return_value=handler),
        ):
            model_class.return_value.get_selected_objects.return_value = hosts
            model_class.return_value.commit_changes.return_value = True
            return cp.remove_components(component_names=["lifting anchor"]).structured_content

    def test_part_that_still_holds_an_anchor_keeps_its_recesses(self):
        """The recess cleanup works per part, so a part where one anchor failed to delete is not cleaned."""
        clean = _host(1, [_component("Lifting Anchor", "a")])
        mixed = _host(2, [_component("Lifting Anchor", "b"), _component("Lifting Anchor", "c", deleted=False)])
        handler = MagicMock()
        handler.post_remove.return_value = 2

        result = self._remove([clean, mixed], handler)

        handler.post_remove.assert_called_once_with([clean])
        assert (result["removed"], result["failed_count"], result["cleaned_count"]) == ({"Lifting Anchor": 2}, 1, 2)

    def test_no_cleanup_when_every_host_keeps_an_anchor(self):
        handler = MagicMock()
        self._remove([_host(1, [_component("Lifting Anchor", "a"), _component("Lifting Anchor", "b", deleted=False)])], handler)
        handler.post_remove.assert_not_called()


def test_get_components_lists_custom_parts():
    """A CustomPart can hold components but has no wrapper class, so it must not be dropped."""
    custom = FakeCustomPart()
    custom.Identifier.GUID.ToString.return_value = "CUSTOM"
    custom.GetComponents.return_value = MagicMock(MoveNext=MagicMock(side_effect=[True, False]), Current=MagicMock(Name="Unconfigured", Number=7))
    with patch.object(cp, "CustomPart", FakeCustomPart), patch.object(cp, "TeklaModel") as model_class:
        model_class.return_value.get_selected_objects.return_value = [custom]
        result = cp.get_components().structured_content

    assert result["total_elements"] == 1
    assert result["elements"][0]["guid"] == "CUSTOM"
    assert [c["name"] for c in result["elements"][0]["components"]] == ["Unconfigured"]


@pytest.mark.parametrize("tool", ["remove_components", "explode_components"])
def test_blank_component_names_are_rejected(tool):
    with patch.object(cp, "TeklaModel") as model_class:
        result = getattr(cp, tool)(component_names=[" ", ""]).structured_content
    assert result["status"] == "error" and "non-blank" in result["message"]
    model_class.assert_not_called()


def test_remove_continues_after_a_delete_raises():
    raising = _component("Lifting Anchor", "a")
    raising.Delete.side_effect = RuntimeError("locked")
    host = _host(1, [raising, _component("Lifting Anchor", "b")])
    with patch.object(cp, "Part", FakePart), patch.object(cp, "TeklaModel") as model_class, patch.object(cp.HandlerRegistry, "get", return_value=None):
        model = model_class.return_value
        model.get_selected_objects.return_value = [host]
        model.commit_changes.return_value = True
        model.model.SelectModelObject.side_effect = lambda identifier: object() if identifier.GUID == "a" else None
        result = cp.remove_components(component_names=["Lifting Anchor"]).structured_content
    assert (result["status"], result["removed"], result["failed_count"]) == ("partial", {"Lifting Anchor": 1}, 1)
    model.commit_changes.assert_called_once()


class TestExplodeSelection:
    """The explode macro acts on the current selection, so it must not run when the components were not selected."""

    def _explode(self, selected: bool) -> tuple[dict, MagicMock, MagicMock, list]:
        hosts = [_host(1, [_component("Lifting Anchor", "a")])]
        with (
            patch.object(cp, "Part", FakePart),
            patch.object(cp, "TeklaModel") as model_class,
            patch.object(cp, "ensure_macro_installed"),
            patch.object(cp, "run_macro", return_value=ToolResult(structured_content={"status": "success"})) as run_macro,
            patch.object(cp, "wait_for_macro"),
        ):
            model = model_class.return_value
            model.get_selected_objects.return_value = hosts
            model.commit_changes.return_value = True
            model.model.SelectModelObject.return_value = None
            model_class.select_objects.side_effect = [selected, True]
            result = cp.explode_components(component_names=["Lifting Anchor"]).structured_content
        return result, run_macro, model_class.select_objects, hosts

    def test_failed_selection_stops_before_the_macro(self):
        result, run_macro, select_objects, hosts = self._explode(selected=False)
        assert result["status"] == "error" and "Could not select" in result["message"]
        run_macro.assert_not_called()
        # The original selection is restored even so
        assert select_objects.call_args_list[-1].args[0] == hosts

    def test_successful_selection_runs_the_macro(self):
        result, run_macro, _, _ = self._explode(selected=True)
        assert (result["status"], result["exploded"]) == ("success", {"Lifting Anchor": 1})
        run_macro.assert_called_once()


class TestPutComponentsCatalogCheck:
    """A name that is not configured must be in Tekla's catalog, as a failed insert of an unknown one still leaves its input point."""

    def _put(self, name: str, catalog_name: str | None) -> tuple[dict, MagicMock, MagicMock]:
        with (
            patch.object(cp, "find_catalog_component", return_value=catalog_name) as find,
            patch.object(cp, "_manage_components_on_selected_objects", return_value=ToolResult(structured_content={"status": "success"})) as manage,
        ):
            result = cp.put_components(component_name=name).structured_content
        return result, find, manage

    def test_unknown_name_is_rejected_before_touching_the_model(self):
        result, _, manage = self._put("NonExistentComponent", None)
        assert result["status"] == "error" and "component catalog" in result["message"]
        manage.assert_not_called()

    def test_catalog_component_is_inserted_with_the_catalog_spelling(self):
        result, find, manage = self._put("wall_top_joint", "WALL_TOP_JOINT")
        assert result["status"] == "success"
        find.assert_called_once_with("wall_top_joint")
        assert manage.call_args.args[1].name == "WALL_TOP_JOINT"

    def test_configured_component_skips_the_catalog(self):
        _, find, manage = self._put("MeshBars", None)
        find.assert_not_called()
        manage.assert_called_once()

# --- modify_components_by_names ---------------------------------------------------------


def _comp(name: str, guid: str, modify_ok: bool = True) -> MagicMock:
    comp = MagicMock()
    comp.Name = name
    comp.Identifier.GUID = guid
    comp.Modify.return_value = modify_ok
    return comp


def _host_with_components(*components: MagicMock) -> FakePart:
    host = FakePart()
    host.GetComponents.return_value = list(components)
    return host


def _modify(objects: list, names: list[str], props: dict) -> tuple[dict, MagicMock]:
    model = MagicMock()
    model.get_selected_objects.return_value = objects
    model.commit_changes.return_value = True
    with (
        patch.object(cp, "TeklaModel", return_value=model),
        patch.object(cp, "Part", FakePart),
        patch.object(cp, "CustomPart", FakePart),
        patch("tekla_mcp_server.tekla.utils.TransformationPlane"),
    ):
        return cp.modify_components_by_names(component_names=names, custom_properties=props).structured_content, model


def test_modify_by_names_sets_every_named_component_once():
    a, b, other = _comp("conn a", "G1"), _comp("conn b", "G2"), _comp("conn c", "G3")
    # "conn a" joins both selected parts, so both report it
    col, brace = _host_with_components(a, other), _host_with_components(a, b)

    result, model = _modify([col, brace], ["Conn A", "conn b"], {"in": 125})

    assert result["status"] == "success"
    assert result["modified"] == {"conn a": 1, "conn b": 1}
    assert result["modified_count"] == 2
    a.Modify.assert_called_once()
    other.SetAttribute.assert_not_called()
    model.commit_changes.assert_called_once()


def test_modify_by_names_sends_ints_as_doubles_without_schema():
    comp = _comp("conn a", "G1")

    _modify([_host_with_components(comp)], ["conn a"], {"in": 125, "prof": "PL10"})

    comp.SetAttribute.assert_any_call("in", 125.0)
    assert isinstance(comp.SetAttribute.call_args_list[0].args[1], float)
    comp.SetAttribute.assert_any_call("prof", "PL10")


def test_modify_by_names_reports_missing_names_and_failed_modifies():
    ok, bad = _comp("conn a", "G1"), _comp("conn b", "G2", modify_ok=False)

    result, _ = _modify([_host_with_components(ok, bad)], ["conn a", "conn b", "missing"], {"in": 1})

    assert result["status"] == "partial"
    assert result["not_found"] == ["missing"]
    assert result["errors"] == [{"name": "conn b", "guid": "G2", "error": "Modify() returned false"}]


def test_modify_by_names_without_matches_is_a_warning_and_does_not_commit():
    result, model = _modify([_host_with_components(_comp("conn a", "G1")), MagicMock()], ["missing"], {"in": 1})

    assert result["status"] == "warning"
    model.commit_changes.assert_not_called()

def test_every_host_failing_is_an_error():
    callback = MagicMock(side_effect=ValueError("Unsupported material type"))

    result = _run([_obj("STEEL1"), _obj("STEEL2")], callback)

    assert result["status"] == "error"
    assert [e["guid"] for e in result["errors"]] == ["STEEL1", "STEEL2"]


class FakeCustomPart(MagicMock):
    """Stand-in for `CustomPart`, which the wrappers have no class for."""
    