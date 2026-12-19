"""
Unit tests for the helpers behind `add_marks` in drawings_provider.

The provider imports the Tekla loader, which loads the Tekla DLLs, so these tests
are skipped in CI environments where Tekla is not available. The tool itself is
covered by the functional tests.
"""

import importlib
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

if os.getenv("CI") == "true":
    pytest.skip("Skipping all tests (Tekla not available in CI)", allow_module_level=True)

from tekla_mcp_server.models import FilterCondition, MarkGroup

dp = importlib.import_module("tekla_mcp_server.providers.drawings_provider")


class _Enum:
    """Minimal .NET-style enumerator over model objects with the given GUIDs."""

    def __init__(self, guids):
        self._items = [SimpleNamespace(Identifier=SimpleNamespace(GUID=SimpleNamespace(ToString=lambda g=g: g))) for g in guids]
        self._i = -1

    def MoveNext(self) -> bool:
        self._i += 1
        return self._i < len(self._items)

    @property
    def Current(self):
        return self._items[self._i]


def _model_obj(guid: str) -> MagicMock:
    obj = MagicMock()
    obj.Identifier.GUID.ToString.return_value = guid
    return obj


def _item(guid: str, drawing_obj="draw", assembly=None, member_guid=None):
    """A resolved view item. `guid` is the unit GUID, `member_guid` the model object's own."""
    return SimpleNamespace(model_obj=_model_obj(member_guid or guid), guid=guid, assembly=assembly, drawing_obj=drawing_obj)


class TestResolveSelectedGuids:
    CONDITION = FilterCondition(field="part.profile", op="Is Equal", value="400*400")

    @pytest.mark.parametrize(
        "kwargs",
        [
            {},
            {"guids": ["a"], "filter_name": "walls"},
            {"guids": [], "filter_name": "walls"},
            {"guids": ["a"], "tree": CONDITION},
            {"tree": CONDITION, "filter_name": "walls"},
        ],
    )
    def test_requires_exactly_one_selector(self, kwargs):
        args = {"guids": None, "tree": None, "object_types": ["part"], "filter_name": None, **kwargs}
        with pytest.raises(ValueError, match="exactly one"):
            dp._resolve_selected_guids(**args)

    def test_guids_are_normalized(self):
        selected = dp._resolve_selected_guids(["ABC-DEF "], None, ["part"], None)
        assert selected == {dp.normalize_guid("ABC-DEF ")}

    def test_empty_guids_name_nothing(self):
        assert dp._resolve_selected_guids([], None, ["part"], None) == set()

    def test_filter_tree_is_evaluated_by_tekla(self):
        model = MagicMock()
        model.get_objects_by_filter.return_value = _Enum(["g1", "g2"])
        with patch.object(dp, "TeklaModel", return_value=model), patch.object(dp, "build_filter_expression", return_value="EXPR") as build:
            selected = dp._resolve_selected_guids(None, self.CONDITION, ["rebar"], None)
        assert selected == {"g1", "g2"}
        assert build.call_args.args[1] == ["rebar"]
        model.get_objects_by_filter.assert_called_once_with("EXPR")

    def test_filter_name_is_checked_then_evaluated(self):
        model = MagicMock()
        model.get_objects_by_filter.return_value = _Enum(["g1"])
        with patch.object(dp, "TeklaModel", return_value=model), patch.object(dp, "require_selection_filter") as require:
            selected = dp._resolve_selected_guids(None, None, ["part"], "walls")
        assert selected == {"g1"}
        require.assert_called_once_with("walls")
        model.get_objects_by_filter.assert_called_once_with("walls")


class TestFindMarkTargets:
    def _find(self, items):
        with patch.object(dp, "_resolve_view_model_objects", return_value=(items, len(items), 2)):
            return dp._find_mark_targets(MagicMock(), MagicMock())

    def test_one_target_per_guid_anchored_on_first_drawing_object(self):
        with patch.object(dp, "_classify_unmarked_category", return_value="parts"):
            targets, member_to_unit, unresolved = self._find([_item("p1", "first"), _item("p1", "second"), _item("p2", "other")])
        assert [(t.guid, t.drawing_obj) for t in targets] == [("p1", "first"), ("p2", "other")]
        assert member_to_unit == {}
        assert unresolved == 2

    def test_embedded_detail_is_one_target_naming_all_members(self):
        assembly = MagicMock()
        items = [_item("asm", "d1", assembly, "m1"), _item("asm", "d2", assembly, "m2")]
        targets, member_to_unit, _ = self._find(items)
        assert len(targets) == 1
        assert targets[0].element_type == "EmbeddedDetail"
        assert targets[0].guids == {"asm", "m1", "m2"}
        assert member_to_unit == {"m1": "asm", "m2": "asm"}

    def test_embedded_detail_selects_only_the_drawing_objects_of_its_main_part(self):
        assembly = MagicMock()
        assembly.main_part.guid = "m1"
        items = [_item("asm", "d1", assembly, "m1"), _item("asm", "d2", assembly, "m2"), _item("asm", "d3", assembly, "m1")]
        targets, _, _ = self._find(items)
        assert targets[0].drawing_objs == ["d1", "d3"]

    def test_objects_that_are_not_markable_are_skipped(self):
        with patch.object(dp, "_classify_unmarked_category", return_value=None):
            targets, _, _ = self._find([_item("grid")])
        assert targets == []


class TestCreateMarks:
    def _run(self, tmp_path, selected, macro_status="success", result="OK"):
        handler = MagicMock()
        handler.get_selected_drawing_objects.return_value = selected
        run = MagicMock(return_value=SimpleNamespace(structured_content={"status": macro_status}))
        with (
            patch.object(dp, "ensure_macro_installed"),
            patch.object(dp, "get_mcp_data_dir", return_value=tmp_path),
            patch.object(dp, "run_macro", run),
            patch.object(dp, "wait_for_macro", side_effect=lambda _: (tmp_path / "create_marks.result").write_text(result, encoding="utf-8")),
        ):
            dp._create_marks(handler, "model", ["a", "b"])
        return handler, run

    def test_selects_objects_from_an_empty_selection_then_runs_the_add_command(self, tmp_path):
        handler, run = self._run(tmp_path, ["a", "b"])
        assert [c[0] for c in handler.method_calls[:2]] == ["clear_drawing_selection", "select_drawing_objects"]
        handler.select_drawing_objects.assert_called_once_with(["a", "b"])
        run.assert_called_once_with(macro_name=dp.CREATE_MARKS_MACRO)
        assert not (tmp_path / "create_marks.result").exists()

    def test_nothing_selected_is_an_error(self, tmp_path):
        with pytest.raises(RuntimeError, match="select"):
            self._run(tmp_path, [])


class TestNewUnitMarks:
    def test_extra_marks_on_a_spot_are_new_even_on_top_of_an_old_one(self):
        before = {("a", 0.0, 0.0): [("old-a", "A")]}
        after = {("a", 0.0, 0.0): [("old-a", "A"), ("new-a", None)], ("b", 1.0, 1.0): [("new-b1", "B"), ("new-b2", "B")]}
        assert dp._new_unit_marks(before, after) == [("a", "new-a", None), ("b", "new-b1", "B"), ("b", "new-b2", "B")]


class TestMarkKind:
    @pytest.mark.parametrize(("element_type", "kind"), [("Beam", "part"), ("EmbeddedDetail", "part"), ("SingleRebar", "rebar"), ("RebarGroup", "rebar"), ("BoltArray", "bolt")])
    def test_kind(self, element_type, kind):
        assert dp._mark_kind(element_type) == kind


class TestFindMarkPropertiesFile:
    def _find(self, tmp_path, name, kind):
        folders = {"XS_PROJECT": [str(tmp_path / "project")], "XS_FIRM": [], "XS_SYSTEM": [str(tmp_path / "system")]}
        with (
            patch.object(dp, "TeklaModel", return_value=SimpleNamespace(model_path=str(tmp_path / "model"))),
            patch.object(dp, "get_advanced_option_directories", side_effect=lambda option: folders[option]),
        ):
            return dp._find_mark_properties_file(name, kind)

    @staticmethod
    def _file(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
        return path

    def test_only_a_file_of_the_mark_kind_counts(self, tmp_path):
        pm = self._file(tmp_path / "model" / "attributes" / "X.pm")
        rm = self._file(tmp_path / "project" / "sub" / "X.rm")
        mrm = self._file(tmp_path / "system" / "Y.mrm")
        assert self._find(tmp_path, "X", "rebar") == rm
        assert self._find(tmp_path, "X", "part") == pm
        assert self._find(tmp_path, "Y", "rebar") == mrm
        # A bolt mark loads only an '.sm' file, never a part or reinforcement mark file
        assert self._find(tmp_path, "X", "bolt") is None


class TestLoadMarkProperties:
    def test_file_is_loaded_through_a_temporary_note_copy_that_is_removed(self, tmp_path):
        (tmp_path / "attributes").mkdir()
        source = tmp_path / "W.rm"
        source.write_text("rmark_dial.content_1 1\ntext rmark_dial.x\n", encoding="utf-8")
        seen = []

        def load(name):
            copy = tmp_path / "attributes" / f"{name}.note"
            seen.append(copy.read_text(encoding="utf-8"))
            return True

        marks = [MagicMock(), MagicMock()]
        for mark in marks:
            mark.Attributes.LoadAttributes.side_effect = load
        with patch.object(dp, "_find_mark_properties_file", return_value=source) as find:
            assert dp._load_mark_properties(str(tmp_path), marks, "W", "rebar") == [True, True]
        find.assert_called_once_with("W", "rebar")
        # Only a dialog name at the start of a line is changed
        assert seen == ["note_dial.content_1 1\ntext rmark_dial.x\n"] * 2
        assert list((tmp_path / "attributes").iterdir()) == []

    def test_missing_file_or_failed_load_is_false(self, tmp_path):
        (tmp_path / "attributes").mkdir()
        source = tmp_path / "W.pm"
        source.write_text("", encoding="utf-8")
        mark = MagicMock()
        mark.Attributes.LoadAttributes.return_value = False
        loading = MagicMock()
        loading.Attributes.LoadAttributes.return_value = True
        with patch.object(dp, "_find_mark_properties_file", return_value=None):
            assert dp._load_mark_properties(str(tmp_path), [mark], "W", "part") == [False]
        with patch.object(dp, "_find_mark_properties_file", return_value=source):
            # One mark failing does not fail the others
            assert dp._load_mark_properties(str(tmp_path), [mark, loading], "W", "part") == [False, True]
        assert list((tmp_path / "attributes").iterdir()) == []


class TestInsertAssociativeNotes:
    @staticmethod
    def _call(name="standard", inserted=True, solid=True, content="M", error=None, loaded=True):
        notes = []

        def make_note(anchor):
            if error:
                raise error
            note = MagicMock()
            note.Insert.return_value = inserted
            notes.append((anchor, note))
            return note

        low, high = SimpleNamespace(X=0, Y=0, Z=0), SimpleNamespace(X=100, Y=200, Z=300)
        model_obj = MagicMock(spec=["GetSolid"])
        model_obj.GetSolid.return_value = SimpleNamespace(MinimumPoint=low, MaximumPoint=high) if solid else None
        model = SimpleNamespace(get_object_by_id=lambda _id: model_obj, model_path="model")
        view = MagicMock()
        view.to_view_coords.side_effect = lambda p: (p.X + 1, p.Y + 1)
        main = SimpleNamespace(ModelIdentifier=SimpleNamespace(ID=7))
        target = dp._MarkTarget(guid="a", element_type="EmbeddedDetail", drawing_obj=main, guids={"a"}, drawing_objs=[main, "member"])
        with (
            patch.object(dp, "Mark", side_effect=make_note),
            patch.object(dp, "WorkPlaneScope"),
            patch.object(dp, "Point", side_effect=lambda x, y, z: SimpleNamespace(X=x, Y=y, Z=z)),
            patch.object(dp, "extract_annotation_content", return_value={"content": content}),
            patch.object(dp, "_load_mark_properties", return_value=[loaded]) as load,
        ):
            outcome = dp._insert_associative_notes(view, model, [({"guid": "a"}, target)], name, "part")
        return outcome, notes, main, load

    def test_one_note_on_the_main_part_placed_at_the_object_centre_with_the_file(self):
        outcome, notes, main, load = self._call("Ancer")
        assert outcome == {"a": ("note", None)}
        assert [anchor for anchor, _ in notes] == [main]
        note = notes[0][1]
        load.assert_called_once_with("model", [note], "Ancer", "part")
        assert (note.InsertionPoint.X, note.InsertionPoint.Y, note.InsertionPoint.Z) == (51, 101, 0)
        note.Insert.assert_called_once()

    def test_object_without_a_solid_gets_no_note(self):
        outcome, notes, _, load = self._call(solid=False)
        assert outcome["a"][0] == "failed"
        assert notes == []
        load.assert_not_called()

    def test_exception_is_reported_not_raised(self):
        outcome = self._call(error=TypeError("no ctor"))[0]
        assert outcome["a"][0] == "failed"
        assert "TypeError: no ctor" in outcome["a"][1]


class TestRequireMarkProperties:
    def test_names_use_the_same_lookup_as_the_load(self):
        files = {("WALL_MARK", "part"), ("REBAR_MARK", "rebar")}
        with patch.object(dp, "_find_mark_properties_file", side_effect=lambda name, kind: (name, kind) in files) as find:
            dp._require_mark_properties({"WALL_MARK", "REBAR_MARK", "standard"})
            with pytest.raises(ValueError, match="Ancr"):
                dp._require_mark_properties({"Ancr", "WALL_MARK"})
        assert ("standard", "part") not in [c.args for c in find.call_args_list]


def _per_mark(result, marks):
    """Turn a fake load result into the per-mark list `_load_mark_properties` returns."""
    return result if isinstance(result, list) else [result] * len(marks)


class _FakeMark:
    """A mark whose content a file load can change."""

    def __init__(self, name, content):
        self.name, self.content = name, content
        self.Modify = MagicMock(return_value=True)
        self.IsAssociativeNote = False
        self.Select = MagicMock(return_value=True)

    def __repr__(self) -> str:
        return self.name


class TestAddMarks:
    @staticmethod
    def _target(guid, element_type="Beam"):
        return dp._MarkTarget(guid=guid, element_type=element_type, drawing_obj=f"obj-{guid}", guids={guid}, drawing_objs=[f"obj-{guid}"])

    def _run(self, groups, wanted, targets_by_view, existing=None, create=None, load=None, notes=None, only_unmarked=True, view_keys="all", add_notes=None, broken_view=None):
        """
        Run `add_marks` against fake views.

        `existing` holds the marks before the run as view -> [(guid, content)], `create` maps the objects
        of one view's add run to the (guid, content) marks Tekla adds, by default one visible mark each.
        `load(marks, name, kind)` stands for loading a file, by default it succeeds and shows the file name.
        `notes` maps an object GUID to its associative-note (outcome, message), by default ('note', None).
        """
        views = {key: [(guid, _FakeMark(f"old-{guid}", content)) for guid, content in (existing or {}).get(key, [])] for key in targets_by_view}
        view_of = {target.guid: key for key, targets in targets_by_view.items() for target in targets}
        handler = MagicMock()
        handler.get_view_by_key.side_effect = lambda key: SimpleNamespace(view_key=key, name=f"name-{key}", is_sheet=False)
        handler.get_drawing_views.return_value = [SimpleNamespace(view_key=key, name=key, is_sheet=False) for key in targets_by_view] + [SimpleNamespace(view_key="sheet", name="", is_sheet=True)]

        def unit_marks(view, _model, _members, units):
            found = {}
            for guid, mark in views[view.view_key]:
                if guid in units:
                    # Every mark sits on the same spot, so new ones are told apart by count only
                    found.setdefault((guid, 0.0, 0.0), []).append((mark, mark.content))
            return found

        def collect(view, _model, _members):
            return {guid for guid, mark in views[view.view_key] if mark.content is not None}

        def create_marks(_handler, _path, objs):
            for guid, content in create(objs) if create else [(obj.removeprefix("obj-"), "M") for obj in objs]:
                views[view_of[guid]].append((guid, _FakeMark(f"mark-{guid}", content)))

        def find(view, _model):
            if view.view_key == broken_view:
                raise RuntimeError("view broke")
            return targets_by_view[view.view_key], {}, 0

        def default_load(marks, name, _kind):
            for mark in marks:
                mark.content = name
            return True

        with (
            patch.object(dp, "TeklaDrawingHandler", return_value=handler),
            patch.object(dp, "TeklaModel", return_value=SimpleNamespace(model_path="model")),
            patch.object(dp, "_resolve_group_selectors", return_value=wanted),
            patch.object(dp, "_require_mark_properties") as require,
            patch.object(dp, "_find_mark_targets", side_effect=find),
            patch.object(dp, "_collect_marked_units", side_effect=collect),
            patch.object(dp, "_create_marks", side_effect=create_marks) as create_mock,
            patch.object(dp, "_load_mark_properties", side_effect=lambda _path, marks, name, kind: _per_mark((load or default_load)(marks, name, kind), marks)) as load_mock,
            patch.object(dp, "extract_annotation_content", side_effect=lambda mark, _kind, _model: {"content": mark.content}),
            patch.object(dp, "_unit_marks", side_effect=unit_marks),
            patch.object(dp, "_insert_associative_notes", side_effect=lambda _v, _m, items, _n, _k: {r["guid"]: (notes or {}).get(r["guid"], ("note", None)) for r, _ in items}) as notes_mock,
        ):
            keys = list(targets_by_view) if view_keys == "all" else view_keys
            result = getattr(dp.add_marks, "fn", dp.add_marks)(groups=groups, view_keys=keys, only_unmarked=only_unmarked, add_notes_if_no_marks=add_notes)
        self.notes_mock, self.load_mock, self.handler = notes_mock, load_mock, handler
        return result.structured_content, create_mock, require

    @staticmethod
    def _loads(load_mock):
        return [(c.args[1], c.args[2], c.args[3]) for c in load_mock.call_args_list]

    def test_one_add_run_per_view_then_each_group_file_on_its_new_marks(self):
        groups = [MarkGroup(guids=["a", "b"], mark_properties="WALL_MARK"), MarkGroup(all=True, mark_properties="Ancer")]
        targets = {"V1": [self._target("a"), self._target("c")], "V2": [self._target("b")]}
        content, create_marks, require = self._run(groups, [{"a", "b"}, None], targets)
        require.assert_called_once_with({"WALL_MARK", "Ancer"})
        # Tekla marks an object selected in several views in only one of them, so each view gets its own run
        assert [c.args[2] for c in create_marks.call_args_list] == [["obj-a", "obj-c"], ["obj-b"]]
        assert [(str(marks), name, kind) for marks, name, kind in self._loads(self.load_mock)] == [
            ("[mark-a]", "WALL_MARK", "part"),
            ("[mark-c]", "Ancer", "part"),
            ("[mark-b]", "WALL_MARK", "part"),
        ]
        assert content["status"] == "success"
        assert [(r["view_key"], r["guid"], r["group"]) for r in content["added"]] == [("V1", "a", 0), ("V1", "c", 1), ("V2", "b", 0)]

    def test_view_settings_group_loads_no_file(self):
        groups = [MarkGroup(guids=["a"]), MarkGroup(all=True, mark_properties="Ancer")]
        content, _, _ = self._run(groups, [{"a"}, None], {"V1": [self._target("a"), self._target("b")]})
        assert [(str(m), n) for m, n, _ in self._loads(self.load_mock)] == [("[mark-b]", "Ancer")]
        assert sorted((r["guid"], r["group"]) for r in content["added"]) == [("a", 0), ("b", 1)]

    def test_blank_mark_in_a_view_with_part_marks_is_reported_empty(self):
        content, _, _ = self._run([MarkGroup(all=True)], [None], {"V1": [self._target("a"), self._target("b")]}, create=lambda _objs: [("a", "M"), ("b", None)])
        assert content["status"] == "partial"
        assert [r["guid"] for r in content["added"]] == ["a"]
        assert [r["guid"] for r in content["added_empty"]] == ["b"]
        assert "mark_properties" in content["added_empty"][0]["error"]
        self.load_mock.assert_not_called()

    def test_blank_mark_from_an_earlier_run_is_reused_not_added_again(self):
        targets = {"V1": [self._target("a"), self._target("b")]}
        content, create_marks, _ = self._run([MarkGroup(all=True)], [None], targets, existing={"V1": [("a", None)]}, create=lambda _objs: [])
        # Only 'b' goes to Tekla's command, 'a' keeps its one blank mark
        assert create_marks.call_args.args[2] == ["obj-b"]
        assert content["skipped_views"][0]["blank_marks_left"] == 1

    def test_blank_marks_only_need_no_run_and_get_the_file_in_a_note_view(self):
        content, create_marks, _ = self._run([MarkGroup(all=True, mark_properties="Ancer")], [None], {"V1": [self._target("a")]}, existing={"V1": [("a", None)]}, add_notes=["V1"])
        create_marks.assert_not_called()
        assert [(str(m), n) for m, n, _ in self._loads(self.load_mock)] == [("[old-a]", "Ancer")]
        assert [r["guid"] for r in content["added"]] == ["a"]

    def test_only_the_mark_that_failed_to_load_is_reported(self):
        groups = [MarkGroup(all=True, mark_properties="Ancer")]
        content, _, _ = self._run(groups, [None], {"V1": [self._target("a"), self._target("b")]}, load=lambda marks, _n, _k: [mark.name != "mark-a" for mark in marks])
        assert [r["guid"] for r in content["added"]] == ["b"]
        assert [r["guid"] for r in content["added_with_default_properties"]] == ["a"]

    def test_mark_that_is_not_saved_is_reported(self):
        def load(marks, name, _kind):
            for mark in marks:
                mark.content = name
                mark.Modify.return_value = False
            return True

        content, _, _ = self._run([MarkGroup(all=True, mark_properties="Ancer")], [None], {"V1": [self._target("a")]}, load=load)
        assert content["added"] == []
        assert [r["guid"] for r in content["added_with_default_properties"]] == ["a"]

    def test_drawing_is_committed_even_when_a_later_view_fails(self):
        content, _, _ = self._run([MarkGroup(all=True)], [None], {"V1": [self._target("a")], "V2": [self._target("b")]}, broken_view="V2")
        assert content["status"] == "error"
        assert "view broke" in content["message"]
        self.handler.require_active_drawing.return_value.commit_changes.assert_called_once()

    def test_file_that_fails_to_load_is_reported_and_other_files_still_load(self):
        def load(marks, name, _kind):
            if name == "Bad":
                raise RuntimeError("locked")
            return True

        groups = [MarkGroup(guids=["a"], mark_properties="Bad"), MarkGroup(guids=["b"], mark_properties="Ancer")]
        content, _, _ = self._run(groups, [{"a"}, {"b"}], {"V1": [self._target("a"), self._target("b")]}, load=load)
        assert [n for _, n, _ in self._loads(self.load_mock)] == ["Bad", "Ancer"]
        assert content["status"] == "partial"
        assert [r["guid"] for r in content["added"]] == ["b"]
        assert [r["guid"] for r in content["added_with_default_properties"]] == ["a"]
        assert "Bad" in content["added_with_default_properties"][0]["error"]
        assert content["groups"][0]["added_with_default_properties_count"] == 1

    def test_view_without_part_marks_is_skipped_and_reported(self):
        targets = {"V1": [self._target("a"), self._target("b")], "V2": [self._target("c")]}
        create = lambda objs: [("a", None)] if "obj-a" in objs else [("c", "M")]  # noqa: E731
        content, _, _ = self._run([MarkGroup(all=True, mark_properties="Ancer")], [None], targets, create=create)
        self.notes_mock.assert_not_called()
        # Only the view with part marks gets its file loaded
        assert [str(m) for m, _, _ in self._loads(self.load_mock)] == ["[mark-c]"]
        assert content["status"] == "partial"
        assert list(content)[1] == "skipped_views"
        [skipped] = content["skipped_views"]
        assert (skipped["view_key"], skipped["objects"], skipped["blank_marks_left"], skipped["guids"]) == ("V1", 2, 1, ["a", "b"])
        assert "add_notes_if_no_marks" in skipped["message"] and "['V1']" in skipped["message"]
        assert [r["guid"] for r in content["added"]] == ["c"]
        assert content["failed"] == []

    def test_notes_only_where_asked_using_the_group_file(self):
        groups = [MarkGroup(guids=["a", "b"], mark_properties="Ancer"), MarkGroup(all=True)]
        targets = {"V1": [self._target("a"), self._target("b"), self._target("c")]}
        content, _, _ = self._run(groups, [{"a", "b"}, None], targets, create=lambda _objs: [("a", None), ("c", None)], add_notes=["V1"])
        # Blank marks get the group file or 'standard', objects without a mark get notes with the group file
        assert [(str(m), n) for m, n, _ in self._loads(self.load_mock)] == [("[mark-a]", "Ancer"), ("[mark-c]", "standard")]
        assert [(c.args[3], [r["guid"] for r, _ in c.args[2]]) for c in self.notes_mock.call_args_list] == [("Ancer", ["b"])]
        assert [r["guid"] for r in content["added"]] == ["a"]
        assert [r["guid"] for r in content["added_with_default_properties"]] == ["c"]
        assert [r["guid"] for r in content["added_as_notes"]] == ["b"]
        assert content["skipped_views"] == []
        assert content["status"] == "partial"

    def test_notes_are_not_added_in_a_view_with_part_marks(self):
        content, _, _ = self._run([MarkGroup(all=True)], [None], {"V1": [self._target("a"), self._target("b")]}, create=lambda _objs: [("a", "M")], add_notes=["V1"])
        self.notes_mock.assert_not_called()
        assert content["add_notes_ignored_views"] == ["V1"]
        assert [r["guid"] for r in content["failed"]] == ["b"]
        assert "leave out this object type" in content["failed"][0]["error"]

    def test_note_view_must_be_one_of_the_views_marked(self):
        content, create_marks, _ = self._run([MarkGroup(all=True)], [None], {"V1": [self._target("a")]}, add_notes=["V2"])
        assert content["status"] == "error"
        assert "V2" in content["message"]
        create_marks.assert_not_called()

    def test_marked_object_without_a_new_mark_fails(self):
        targets = {"V1": [self._target("a"), self._target("b")]}
        content, _, _ = self._run([MarkGroup(all=True)], [None], targets, existing={"V1": [("a", "A")]}, create=lambda _objs: [("b", "B")], only_unmarked=False)
        assert [r["guid"] for r in content["added"]] == ["b"]
        assert [r["guid"] for r in content["failed"]] == ["a"]
        assert "already has one" in content["failed"][0]["error"]

    def test_failing_add_run_is_reported_and_other_views_still_run(self):
        def create(objs):
            if objs == ["obj-a"]:
                raise RuntimeError("Macro failed: busy")
            return [("b", "B")]

        content, _, _ = self._run([MarkGroup(all=True)], [None], {"V1": [self._target("a")], "V2": [self._target("b")]}, create=create)
        self.notes_mock.assert_not_called()
        assert content["status"] == "partial"
        assert [(r["guid"], r["error"]) for r in content["failed"]] == [("a", "Macro failed: busy")]
        assert [r["guid"] for r in content["added"]] == ["b"]

    def test_omitted_view_keys_mark_every_view_but_sheets(self):
        content, create_marks, _ = self._run([MarkGroup(all=True)], [None], {"V1": [self._target("a")]}, view_keys=None)
        self.handler.get_view_by_key.assert_not_called()
        assert content["view_keys"] == ["V1"]
        assert content["status"] == "success"

    def test_empty_view_keys_mark_nothing(self):
        content, create_marks, _ = self._run([MarkGroup(all=True)], [None], {"V1": [self._target("a")]}, view_keys=[])
        create_marks.assert_not_called()
        assert content["status"] == "warning"
        assert "No views" in content["message"]


class TestResolveGroupSelectors:
    CONDITION = FilterCondition(field="part.class", op="Is Equal", value=1)

    def test_empty_guids_is_a_valid_selector(self):
        with patch.object(dp, "_resolve_selected_guids", return_value=set()):
            assert dp._resolve_group_selectors([MarkGroup(guids=[])]) == [set()]

    def test_all_group_takes_the_rest(self):
        with patch.object(dp, "_resolve_selected_guids", return_value={"g1"}) as resolve:
            wanted = dp._resolve_group_selectors([MarkGroup(filter=self.CONDITION), MarkGroup(all=True)])
        assert wanted == [{"g1"}, None]
        resolve.assert_called_once()

    @pytest.mark.parametrize(
        ("groups", "message"),
        [
            ([MarkGroup()], "names no objects"),
            ([MarkGroup(all=True, guids=["a"])], "together with a selector"),
            ([MarkGroup(all=True), MarkGroup(filter=CONDITION)], "last group"),
        ],
    )
    def test_invalid_groups_are_rejected(self, groups, message):
        with pytest.raises(ValueError, match=message):
            dp._resolve_group_selectors(groups)


class TestMarkGroup:
    def test_defaults_and_unknown_fields(self):
        group = MarkGroup()
        assert (group.guids, group.filter, group.object_types, group.mark_properties) == (None, None, ["part"], None)

    def test_empty_guids_is_a_selector_that_names_nothing(self):
        assert MarkGroup(guids=[]).guids == []

    @pytest.mark.parametrize(("value", "expected"), [("", None), ("  ", None), (None, None), (" Ancer ", "Ancer")])
    def test_empty_mark_properties_means_view_settings(self, value, expected):
        assert MarkGroup(all=True, mark_properties=value).mark_properties == expected
        with pytest.raises(ValueError):
            MarkGroup(unknown=1)
