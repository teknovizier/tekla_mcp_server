"""
Module for Tekla Drawing wrappers.
"""

from typing import Any

from tekla_mcp_server.init import logger
from tekla_mcp_server.tekla.loader import Drawing, DrawingEnumerator, Beam, BindingFlags, Dictionary
from tekla_mcp_server.uda import Uda
from tekla_mcp_server.utils import validate_property_type


class TeklaDrawing:
    """
    A thin wrapper class around the Tekla Structures Drawing object.
    """

    def __init__(self, drawing: Drawing):
        """
        Wrap a Tekla drawing.

        Args:
            drawing: Tekla `Drawing` object
        """
        self._drawing = drawing

    @property
    def drawing(self) -> Drawing:
        """
        Returns the underlying Drawing instance.
        """
        return self._drawing

    @property
    def name(self) -> str:
        """
        Returns the name of the drawing.
        """
        return self.drawing.Name

    @property
    def mark(self) -> str:
        """
        Returns the mark of the drawing.
        """
        return self.drawing.Mark

    @property
    def revision_mark(self) -> str | None:
        """
        Returns the revision mark of the drawing, or None if it could not be read.
        """
        # Tekla OpenAPI doesn't provide a method to access drawing revision mark directly.
        # Using the workaround from:
        # https://gist.github.com/benkoshy/bcef5f34c8dd3503eb77eb2fcef88814
        try:
            pi = self.drawing.GetType().GetProperty("Identifier", BindingFlags.Instance | BindingFlags.NonPublic)
            if pi is None:
                logger.warning("Drawing.Identifier reflection lookup failed, unable to get drawing revision mark")
                return None
            identifier = pi.GetValue(self.drawing, None)
            b = Beam()
            b.Identifier = identifier
            ok, val = b.GetReportProperty("REVISION.MARK", str())
            return val if ok else ""
        except Exception as e:
            logger.debug("Failed to read drawing revision mark: %s", e)
            return None

    @property
    def drawing_type(self) -> str:
        """
        Returns the type of the drawing.
        """
        try:
            return self.drawing.DrawingTypeStr
        except AttributeError:
            return self.drawing.GetType().Name.replace("Drawing", "")

    @property
    def is_frozen(self) -> bool:
        """
        Returns whether the drawing is frozen.
        """
        return self.drawing.IsFrozen

    @property
    def is_locked(self) -> bool:
        """
        Returns whether the drawing is locked.
        """
        return self.drawing.IsLocked

    @property
    def is_issued(self) -> bool:
        """
        Returns whether the drawing is issued.
        """
        return self.drawing.IsIssued

    @property
    def is_issued_but_modified(self) -> bool:
        """
        Returns whether the drawing is issued but modified.
        """
        return self.drawing.IsIssuedButModified

    @property
    def is_ready_for_issue(self) -> bool:
        """
        Returns whether the drawing is ready for issue.
        """
        return self.drawing.IsReadyForIssue

    @property
    def is_master_drawing(self) -> bool:
        """
        Returns whether the drawing is a master drawing.
        """
        try:
            return self.drawing.IsMasterDrawing
        except AttributeError:
            return False

    @property
    def title1(self) -> str:
        """
        Returns the first drawing title.
        """
        return self.drawing.Title1

    @property
    def title2(self) -> str:
        """
        Returns the second drawing title.
        """
        return self.drawing.Title2

    @property
    def title3(self) -> str:
        """
        Returns the third drawing title.
        """
        return self.drawing.Title3

    @property
    def creation_date(self) -> Any:
        """
        Returns the drawing creation date.
        """
        return self.drawing.CreationDate

    @property
    def modification_date(self) -> Any:
        """
        Returns the drawing modification date.
        """
        return self.drawing.ModificationDate

    @property
    def issuing_date(self) -> Any:
        """
        Returns the drawing issuing date.
        """
        return self.drawing.IssuingDate

    @property
    def output_date(self) -> Any:
        """
        Returns the drawing output date.
        """
        return self.drawing.OutputDate

    @property
    def up_to_date_status(self) -> str:
        """
        Returns the drawing up to date status.
        """
        try:
            return str(self.drawing.UpToDateStatus)
        except AttributeError:
            return ""

    @property
    def commit_message(self) -> str:
        """
        Returns the commit message.
        """
        return self.drawing.CommitMessage

    @property
    def sheet_size(self) -> tuple[float, float]:
        """
        Returns the drawing sheet size as (width, height) in mm.
        """
        size = self.drawing.Layout.SheetSize
        return size.Width, size.Height

    def modify(self) -> bool:
        """
        Modifies the drawing in the database.

        Returns:
            True on success
        """
        return self.drawing.Modify()

    def commit_changes(self) -> bool:
        """
        Commits drawing changes.

        Returns:
            True on success
        """
        return self.drawing.CommitChanges()

    def delete(self) -> bool:
        """
        Deletes the drawing from the model database.

        Returns:
            True on success
        """
        return self.drawing.Delete()

    def get_user_property(self, property_name: str, property_type: type) -> str | int | float:
        """
        Retrieves a user property of the drawing.

        Args:
            property_name: UDA name
            property_type: Expected value type

        Returns:
            Property value

        Raises:
            TypeError: If the provided property type is not str, int, or float.
            AttributeError: If the property retrieval fails.
        """
        validate_property_type(property_type)
        is_ok, value = self.drawing.GetUserProperty(property_name, property_type())
        if not is_ok:
            raise AttributeError(f"Failed to retrieve property `{property_name}`.")
        return value

    def set_user_property(self, property_name: str, property_value: str | int | float) -> bool:
        """
        Sets a user property of the drawing.

        Tekla returns True even when it stores something else, so the name and text are
        checked, the stored value is read back and a mismatch is undone.

        Args:
            property_name: UDA name
            property_value: Value to set

        Returns:
            True on success

        Raises:
            TypeError: If the provided property type is not str, int, or float.
            ValueError: If the value cannot be stored as given.
        """
        validate_property_type(type(property_value))
        return Uda(self.drawing.GetUserProperty, self.drawing.SetUserProperty).write(property_name, property_value)

    def get_all_user_properties(self) -> dict[str, str | int | float]:
        """
        Gets all user properties of the drawing.

        Unlike `Tekla.Structures.Model.ModelObject`, `Drawing` has no single
        `GetAllUserProperties` - string, double, and integer UDAs are retrieved separately.

        Returns:
            UDA values by name
        """
        properties: dict[str, str | int | float] = {}
        try:
            _, string_props = self.drawing.GetStringUserProperties(Dictionary[str, str]())
            _, double_props = self.drawing.GetDoubleUserProperties(Dictionary[str, float]())
            _, int_props = self.drawing.GetIntegerUserProperties(Dictionary[str, int]())
        except AttributeError:
            return properties
        for props in (string_props, double_props, int_props):
            for key in props.Keys:
                properties[key] = props[key]
        return properties

    def set_properties(
        self,
        name: str | None = None,
        title1: str | None = None,
        title2: str | None = None,
        title3: str | None = None,
        user_properties: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Sets properties and user-defined attributes (UDAs) on the drawing.

        Args:
            name: New drawing name
            title1: New first title
            title2: New second title
            title3: New third title
            user_properties: UDAs to set

        Returns:
            Change counts and per-property errors
        """
        changes: dict[str, int] = {
            "name": 0,
            "title1": 0,
            "title2": 0,
            "title3": 0,
            "udas": 0,
        }
        errors: list[dict[str, str]] = []

        if name is not None:
            try:
                self.drawing.Name = name
                changes["name"] = 1
            except Exception as e:
                errors.append({"property": "name", "reason": str(e)})

        if title1 is not None:
            try:
                self.drawing.Title1 = title1
                changes["title1"] = 1
            except Exception as e:
                errors.append({"property": "title1", "reason": str(e)})

        if title2 is not None:
            try:
                self.drawing.Title2 = title2
                changes["title2"] = 1
            except Exception as e:
                errors.append({"property": "title2", "reason": str(e)})

        if title3 is not None:
            try:
                self.drawing.Title3 = title3
                changes["title3"] = 1
            except Exception as e:
                errors.append({"property": "title3", "reason": str(e)})

        if user_properties:
            for key, value in user_properties.items():
                try:
                    if self.set_user_property(key, value):
                        changes["udas"] += 1
                    else:
                        errors.append({"property": f"uda:{key}", "reason": "SetUserProperty returned False"})
                except Exception as e:
                    errors.append({"property": f"uda:{key}", "reason": str(e)})

        return {**changes, "errors": errors}

    def _format_date(self, dt: Any) -> str | None:
        """
        Format date, returning None if it's a zero date.

        Args:
            dt: Tekla date value

        Returns:
            Date string or None
        """
        if dt is None:
            return None
        if hasattr(dt, "Year") and dt.Year == 1:
            return None
        return str(dt)

    def to_dict(self) -> dict[str, Any]:
        """
        Converts the drawing to a dictionary.

        Returns:
            Drawing metadata
        """
        return {
            "drawing_type": self.drawing_type,
            "mark": self.mark,
            "revision_mark": self.revision_mark,
            "name": self.name,
            "title1": self.title1,
            "title2": self.title2,
            "title3": self.title3,
            "modification_date": self._format_date(self.modification_date),
            "creation_date": self._format_date(self.creation_date),
            "is_frozen": self.is_frozen,
            "is_locked": self.is_locked,
            "is_ready_for_issue": self.is_ready_for_issue,
            "is_issued": self.is_issued,
            "is_issued_but_modified": self.is_issued_but_modified,
            "is_master_drawing": self.is_master_drawing,
            "issuing_date": self._format_date(self.issuing_date),
            "output_date": self._format_date(self.output_date),
            "up_to_date_status": self.up_to_date_status,
            "commit_message": self.commit_message,
            "user_properties": self.get_all_user_properties(),
        }


def wrap_drawings(drawings: DrawingEnumerator) -> list[TeklaDrawing]:
    """
    Wraps a DrawingEnumerator in a list of TeklaDrawing wrappers.

    Args:
        drawings: The DrawingEnumerator

    Returns:
        List of TeklaDrawing wrappers
    """
    result: list[TeklaDrawing] = []
    while drawings.MoveNext():
        result.append(TeklaDrawing(drawings.Current))
    return result
