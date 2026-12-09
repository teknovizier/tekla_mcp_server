"""
Unit tests for host selection in the component path of `components_provider`.

The provider loads the Tekla DLLs on import, so these tests are skipped in CI. No Tekla
objects are created: `Part` is replaced with a mock subclass, so no running Tekla is needed.
"""

import importlib
import os
from unittest.mock import MagicMock, patch

import pytest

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


# --- modify_components_by_names ---------------------------------------------------------


def _comp(name: str, guid: str, modify_ok: bool = True) -> MagicMock:
    comp = MagicMock()
    comp.Name = name
    comp.Identifier.GUID = guid
    comp.Modify.return_value = modify_ok
    return comp


def _host(*components: MagicMock) -> FakePart:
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
    col, brace = _host(a, other), _host(a, b)

    result, model = _modify([col, brace], ["Conn A", "conn b"], {"in": 125})

    assert result["status"] == "success"
    assert result["modified"] == {"conn a": 1, "conn b": 1}
    assert result["modified_count"] == 2
    a.Modify.assert_called_once()
    other.SetAttribute.assert_not_called()
    model.commit_changes.assert_called_once()


def test_modify_by_names_sends_ints_as_doubles_without_schema():
    comp = _comp("conn a", "G1")

    _modify([_host(comp)], ["conn a"], {"in": 125, "prof": "PL10"})

    comp.SetAttribute.assert_any_call("in", 125.0)
    assert isinstance(comp.SetAttribute.call_args_list[0].args[1], float)
    comp.SetAttribute.assert_any_call("prof", "PL10")


def test_modify_by_names_reports_missing_names_and_failed_modifies():
    ok, bad = _comp("conn a", "G1"), _comp("conn b", "G2", modify_ok=False)

    result, _ = _modify([_host(ok, bad)], ["conn a", "conn b", "missing"], {"in": 1})

    assert result["status"] == "partial"
    assert result["not_found"] == ["missing"]
    assert result["errors"] == [{"name": "conn b", "guid": "G2", "error": "Modify() returned false"}]


def test_modify_by_names_without_matches_is_a_warning_and_does_not_commit():
    result, model = _modify([_host(_comp("conn a", "G1")), MagicMock()], ["missing"], {"in": 1})

    assert result["status"] == "warning"
    model.commit_changes.assert_not_called()
