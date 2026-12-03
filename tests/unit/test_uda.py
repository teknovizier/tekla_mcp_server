"""
Unit tests for the `Uda` writer.

Tekla is simulated by `FakeUdas`, which reproduces what was measured on a live model:
text cut at 255 characters, characters outside the code page replaced, text and
integer values kept in separate slots and an empty text unsetting the UDA.
"""

import pytest

from tekla_mcp_server.uda import Uda


class FakeUdas:
    """In-memory stand-in for the UDA calls of a Tekla object."""

    def __init__(self, text_limit: int = 255, replace: dict[str, str] | None = None, accept: bool = True):
        self.slots: dict[tuple[str, type], object] = {}
        self.text_limit = text_limit
        self.replace = replace or {}
        self.accept = accept
        self.writes: list[tuple[str, object]] = []

    def get(self, name, sample):
        key = (name, type(sample))
        if key in self.slots:
            return True, self.slots[key]
        return False, type(sample)()

    def set(self, name, value):
        self.writes.append((name, value))
        if not self.accept:
            return False
        if isinstance(value, str):
            value = "".join(self.replace.get(char, char) for char in value[: self.text_limit])
            if value == "":
                self.slots.pop((name, str), None)
                return True
        self.slots[(name, type(value))] = value
        return True


def _uda(fake: FakeUdas, encoding: str = "") -> Uda:
    return Uda(fake.get, fake.set, encoding)


class TestWrite:
    def test_stores_and_returns_true(self):
        fake = FakeUdas()
        assert _uda(fake).write("COMMENT", "ok") is True
        assert fake.slots[("COMMENT", str)] == "ok"

    def test_refused_write_returns_false(self):
        assert _uda(FakeUdas(accept=False)).write("COMMENT", "ok") is False

    @pytest.mark.parametrize("name", ["A", "N" * 18, "N" * 19])
    def test_name_up_to_the_limit_is_stored(self, name):
        assert _uda(FakeUdas()).write(name, "x") is True

    @pytest.mark.parametrize("name", ["N" * 20, "MCP_TEST_COLLIDE_AAAA_ONE"])
    def test_long_name_is_refused_before_any_write(self, name):
        fake = FakeUdas()
        with pytest.raises(ValueError, match="characters long"):
            _uda(fake).write(name, "x")
        assert fake.writes == []

    def test_text_outside_code_page_is_refused_before_any_write(self):
        fake = FakeUdas()
        with pytest.raises(ValueError, match="cannot store") as error:
            _uda(fake, "cp1251").write("COMMENT", "För ß")
        assert "ö" in str(error.value)
        assert "ß" in str(error.value)
        assert fake.writes == []

    def test_name_that_would_fold_into_another_is_refused_before_any_write(self):
        # Tekla would fold the umlaut away and the name could overwrite an existing one
        fake = FakeUdas()
        with pytest.raises(ValueError, match="name with characters"):
            _uda(fake, "cp1251").write("BJÄLKE", "x")
        assert fake.writes == []

    def test_text_inside_code_page_is_stored(self):
        fake = FakeUdas()
        _uda(fake, "cp1251").write("COMMENT", "Привет €")
        _uda(fake, "cp1252").write("COMMENT2", "Bjälklag åäö")
        assert fake.slots[("COMMENT2", str)] == "Bjälklag åäö"

    def test_cut_text_is_refused_and_a_new_uda_is_left_unset(self):
        fake = FakeUdas()
        with pytest.raises(ValueError, match="255 of 300"):
            _uda(fake).write("COMMENT", "x" * 300)
        assert ("COMMENT", str) not in fake.slots

    def test_cut_text_restores_the_previous_value(self):
        fake = FakeUdas()
        uda = _uda(fake)
        uda.write("COMMENT", "before")
        with pytest.raises(ValueError, match="previous value was restored"):
            uda.write("COMMENT", "x" * 300)
        assert fake.slots[("COMMENT", str)] == "before"

    def test_replaced_characters_are_refused_and_restored(self):
        fake = FakeUdas(replace={"ö": "o"})
        uda = _uda(fake)
        uda.write("COMMENT", "before")
        with pytest.raises(ValueError, match="instead of"):
            uda.write("COMMENT", "För")
        assert fake.slots[("COMMENT", str)] == "before"

    def test_empty_text_is_accepted_although_it_cannot_be_read_back(self):
        fake = FakeUdas()
        uda = _uda(fake)
        uda.write("COMMENT", "before")
        assert uda.write("COMMENT", "") is True
        assert ("COMMENT", str) not in fake.slots

    def test_unreadable_value_is_undone(self):
        fake = FakeUdas()
        real_get = fake.get
        fake.get = lambda name, sample: (False, type(sample)()) if fake.writes else real_get(name, sample)
        with pytest.raises(ValueError, match="could not be read back"):
            _uda(fake).write("COMMENT", "x")

    def test_numbers_round_trip(self):
        fake = FakeUdas()
        uda = _uda(fake)
        assert uda.write("COUNT", 7) is True
        assert uda.write("RATIO", 2.5) is True
        assert fake.slots[("COUNT", int)] == 7
        assert fake.slots[("RATIO", float)] == 2.5

    def test_number_tekla_changes_is_undone(self):
        fake = FakeUdas()
        fake.slots[("COUNT", int)] = 7
        real_set = fake.set
        # Tekla stores 0 whatever number is written
        fake.set = lambda name, value: real_set(name, 0 if isinstance(value, int) and value != 7 else value)
        with pytest.raises(ValueError, match="instead of 9"):
            _uda(fake).write("COUNT", 9)
        assert fake.slots[("COUNT", int)] == 7


class TestUndo:
    def test_failed_restore_is_reported_as_such(self):
        fake = FakeUdas()
        fake.slots[("COMMENT", str)] = "before"
        real_set = fake.set
        # Tekla cuts the new text and then refuses to put the old one back
        fake.set = lambda name, value: real_set(name, value) if value != "before" else True
        with pytest.raises(ValueError, match="could not be restored"):
            _uda(fake).write("COMMENT", "x" * 300)

    def test_new_numeric_uda_is_left_unset_after_a_mismatch(self):
        fake = FakeUdas()
        real_set = fake.set
        # Tekla stores 0 whatever number is written, and removes a UDA written as the unset value
        fake.set = lambda name, value: fake.slots.pop((name, int), None) is None or True if value == -2147483648 else real_set(name, 0)
        with pytest.raises(ValueError, match="previous value was restored"):
            _uda(fake).write("COUNT", 9)
        assert ("COUNT", int) not in fake.slots

    def test_new_float_uda_is_left_unset_after_a_mismatch(self):
        fake = FakeUdas()
        real_set = fake.set
        fake.set = lambda name, value: fake.slots.pop((name, float), None) is None or True if value == float(-2147483648) else real_set(name, 0.0)
        with pytest.raises(ValueError, match="previous value was restored"):
            _uda(fake).write("RATIO", 9.5)
        assert ("RATIO", float) not in fake.slots


class TestEmpty:
    @pytest.mark.parametrize("value, expected", [("x", ""), (3, -2147483648), (2.5, float(-2147483648)), (True, None), (None, None)])
    def test_empty_value(self, value, expected):
        result = Uda.empty(value)
        assert result == expected
        assert type(result) is type(expected)
