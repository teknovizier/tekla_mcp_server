"""
Safe writing of user-defined attributes (UDAs).

`SetUserProperty` returns True even when Tekla stores something else, so a value is
checked before the write and read back after it. Nothing here imports Tekla, which
keeps it unit-testable without the DLLs.
"""

from __future__ import annotations

import math
import sys
from collections.abc import Callable

UdaValue = str | int | float


def ansi_encoding() -> str | None:
    """
    Return the Windows ANSI code page Tekla keeps UDA text in.

    Returns:
        Codec name such as 'cp1251', None when not on Windows
    """
    if sys.platform != "win32":
        return None
    import ctypes

    return f"cp{ctypes.windll.kernel32.GetACP()}"


class Uda:
    """
    Writes UDAs of one Tekla object and checks that Tekla stored them as given.

    Tekla 2026 cuts names at 19 characters and text at 255,
    and keeps text in the Windows code page, replacing other characters with a look-alike
    or '?'. Two names that end up equal overwrite each other. A failed write is undone.
    """

    NAME_MAX_LENGTH = 19

    def __init__(
        self,
        get: Callable[[str, UdaValue], tuple[bool, UdaValue]],
        set_: Callable[[str, UdaValue], bool],
        encoding: str | None = None,
    ):
        """
        Wrap the UDA calls of a Tekla object.

        Args:
            get: Reads a UDA, `GetUserProperty` of the object
            set_: Writes a UDA, `SetUserProperty` of the object
            encoding: Code page Tekla keeps text in, defaults to the system one. An empty string skips the text check
        """
        self._get = get
        self._set = set_
        self._encoding = ansi_encoding() if encoding is None else encoding

    @staticmethod
    def empty(value: object) -> UdaValue | None:
        """
        Return the value that clears a UDA of the same type as `value`.

        Tekla treats an empty string and the minimum 32-bit integer as an unset UDA.

        Args:
            value: Current UDA value

        Returns:
            The empty value for the UDA type, or None when the type is not supported
        """
        if isinstance(value, bool):
            return None
        if isinstance(value, str):
            return ""
        if isinstance(value, int):
            return -2147483648
        if isinstance(value, float):
            return float(-2147483648)
        return None

    def write(self, name: str, value: UdaValue) -> bool:
        """
        Set a UDA, read it back and undo the write if Tekla stored something else.

        Args:
            name: UDA name
            value: Value to set

        Returns:
            False if Tekla refused the write, True if it was stored as given

        Raises:
            ValueError: If the name or text cannot be stored as given, the object is left unchanged.
        """
        self._check_text(name, name, "name")
        if len(name) > self.NAME_MAX_LENGTH:
            raise ValueError(f"UDA name '{name}' is {len(name)} characters long, Tekla keeps only the first {self.NAME_MAX_LENGTH} and would merge it with other long names")
        if isinstance(value, str):
            self._check_text(name, value, "text")

        had_previous, previous = self._get(name, type(value)())
        if not self._set(name, value):
            return False

        is_ok, stored = self._get(name, type(value)())
        # Tekla unsets a UDA written as an empty string, so it cannot be read back
        if not is_ok and value == "":
            return True
        problem = None if is_ok else f"UDA '{name}' could not be read back after it was set"
        problem = problem or self._mismatch(name, value, stored)
        if problem:
            outcome = "the previous value was restored" if self._undo(name, value, had_previous, previous) else "the previous value could not be restored"
            raise ValueError(f"{problem}, {outcome}")
        return True

    def _undo(self, name: str, value: UdaValue, had_previous: bool, previous: UdaValue) -> bool:
        """
        Put a UDA back as it was before the write and check that it worked.

        A UDA that did not exist is set to its unset value, which Tekla removes.

        Args:
            name: UDA name
            value: Value that was written
            had_previous: Whether the UDA held a value of this type before
            previous: The value it held

        Returns:
            True if the UDA is back to its previous state
        """
        self._set(name, previous if had_previous else self.empty(value))  # type: ignore[arg-type]
        is_ok, current = self._get(name, type(value)())
        if had_previous:
            return is_ok and self._mismatch(name, previous, current) is None
        return not is_ok

    def _check_text(self, name: str, text: str, what: str) -> None:
        """
        Check that every character of the text exists in the code page.

        Args:
            name: UDA name, for the message
            text: UDA name or text value
            what: 'name' or 'text', for the message

        Raises:
            ValueError: If a character would be replaced by Tekla.
        """
        bad = sorted({char for char in text if not self._encodes(char)})
        if bad:
            raise ValueError(f"UDA '{name}' has a {what} with characters Tekla cannot store in the {self._encoding} code page: {''.join(bad)}")

    def _encodes(self, char: str) -> bool:
        """
        Check whether a character exists in the code page.

        Args:
            char: Single character

        Returns:
            True if it can be stored, always True when the text check is off
        """
        if not self._encoding:
            return True
        try:
            char.encode(self._encoding)
        except UnicodeEncodeError:
            return False
        return True

    @staticmethod
    def _mismatch(name: str, written: UdaValue, stored: UdaValue) -> str | None:
        """
        Describe how a stored value differs from the written one.

        Args:
            name: UDA name
            written: Value passed to Tekla
            stored: Value read back from Tekla

        Returns:
            The difference, or None when the values match
        """
        if isinstance(written, float) and isinstance(stored, (int, float)):
            if math.isclose(written, stored, rel_tol=1e-9, abs_tol=1e-9):
                return None
        elif written == stored:
            return None
        if isinstance(written, str) and isinstance(stored, str) and len(stored) < len(written):
            return f"UDA '{name}' was stored as {len(stored)} of {len(written)} characters, Tekla cuts text at a fixed length"
        return f"UDA '{name}' was stored as {stored!r} instead of {written!r}"
