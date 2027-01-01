#pragma warning disable 1633 // Unrecognized #pragma directive
#pragma reference "Tekla.Macros.Runtime"
#pragma reference "Tekla.Structures.Geometry3d"
#pragma reference "Tekla.Structures.Model"
#pragma reference "Tekla.Structures.Model.UI"
#pragma reference "System.Windows.Forms"
#pragma warning restore 1633 // Unrecognized #pragma directive

using System;
using System.Collections.Generic;
using System.Globalization;
using System.Windows.Forms;
using Tekla.Structures.Geometry3d;
using Tekla.Structures.Model;
using Tekla.Structures.Model.UI;

namespace UserMacros {
    public sealed class Macro {
        private sealed class StiffenerSettings {
            public double Thickness;
            public double Height;
            public double Width;
            public double WebOffset;
            public string Material;
            public string Class;
            public string ProfilePrefix;
            public string NamePrefix;
        }

        [Tekla.Macros.Runtime.MacroEntryPointAttribute()]
        public static void Run(Tekla.Macros.Runtime.IMacroRuntime runtime) {
            Model model = new Model();
            if (!model.GetConnectionStatus()) {
                MessageBox.Show("No Tekla Structures model is connected.", "Web stiffeners");
                return;
            }

            Picker picker = new Picker();
            ModelObject pickedObject;
            try {
                pickedObject = picker.PickObject(Picker.PickObjectEnum.PICK_ONE_PART, "Select a beam for web stiffeners");
            } catch (PickerInterruptedException) {
                return;
            }

            Beam beam = pickedObject as Beam;
            if (beam == null) {
                MessageBox.Show("Select a beam. Other part types are not supported.", "Web stiffeners");
                return;
            }

            StiffenerSettings settings;
            if (!TryGetSettings(beam, out settings)) {
                return;
            }

            List<Point> pickedPoints = new List<Point>();
            try {
                while (true) {
                    pickedPoints.Add(picker.PickPoint("Pick a stiffener location on the beam. Press Esc when finished."));
                }
            } catch (PickerInterruptedException) {
                // Esc ends location picking, including when no points were picked
            }

            if (pickedPoints.Count == 0) {
                return;
            }

            Vector beamAxis;
            Vector webAxis;
            Vector heightAxis;
            try {
                CoordinateSystem coordinateSystem = beam.GetCoordinateSystem();
                beamAxis = Unit(new Vector(
                    beam.EndPoint.X - beam.StartPoint.X,
                    beam.EndPoint.Y - beam.StartPoint.Y,
                    beam.EndPoint.Z - beam.StartPoint.Z
                ));
                Vector rawWebAxis = coordinateSystem.AxisY;
                double axisProjection = Dot(rawWebAxis, beamAxis);
                webAxis = Unit(new Vector(
                    rawWebAxis.X - axisProjection * beamAxis.X,
                    rawWebAxis.Y - axisProjection * beamAxis.Y,
                    rawWebAxis.Z - axisProjection * beamAxis.Z
                ));
                heightAxis = Unit(Cross(beamAxis, webAxis));
            } catch (InvalidOperationException exception) {
                MessageBox.Show(exception.Message, "Web stiffeners");
                return;
            }

            double beamLength = DistanceAlong(beam.StartPoint, beam.EndPoint, beamAxis);
            if (beamLength <= settings.Thickness) {
                MessageBox.Show("The selected beam is too short for the specified plate thickness.", "Web stiffeners");
                return;
            }

            List<double> stations = GetUniqueStations(pickedPoints, beam.StartPoint, beamAxis, beamLength, settings);
            if (stations.Count == 0) {
                MessageBox.Show("No valid, non-overlapping stiffener locations were selected.", "Web stiffeners");
                return;
            }

            HashSet<string> existingNames = GetExistingStiffenerNames(model, settings.NamePrefix);
            int inserted = 0;
            int skipped = 0;
            List<string> errors = new List<string>();
            foreach (double station in stations) {
                string partName = MakePartName(settings.NamePrefix, beam.Identifier.ID, station);
                if (existingNames.Contains(partName)) {
                    skipped++;
                    continue;
                }

                try {
                    ContourPlate plate = CreatePlate(
                        beam.StartPoint,
                        beamAxis,
                        webAxis,
                        heightAxis,
                        station,
                        settings,
                        partName
                    );
                    if (plate.Insert()) {
                        inserted++;
                        existingNames.Add(partName);
                    } else {
                        errors.Add(partName + ": Insert() returned false");
                    }
                } catch (Exception exception) {
                    errors.Add(partName + ": " + exception.Message);
                }
            }

            if (inserted > 0 && !model.CommitChanges()) {
                MessageBox.Show(
                    "Inserted " + inserted.ToString(CultureInfo.InvariantCulture) +
                    " plate(s), but CommitChanges() returned false. Check the model before retrying.",
                    "Web stiffeners",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Warning
                );
                return;
            }

            string summary = "Created " + inserted.ToString(CultureInfo.InvariantCulture) + " web stiffener plate(s).";
            if (skipped > 0) {
                summary += Environment.NewLine + "Skipped " + skipped.ToString(CultureInfo.InvariantCulture) + " duplicate plate name(s).";
            }
            if (errors.Count > 0) {
                summary += Environment.NewLine + "Failed: " + String.Join(Environment.NewLine, errors.ToArray());
            }
            MessageBox.Show(summary, "Web stiffeners");
        }

        private static bool TryGetSettings(Beam beam, out StiffenerSettings settings) {
            settings = null;
            double profileHeight = ReadProfileDimension(beam, "PROFILE.HEIGHT", 230.0);
            double webThickness = ReadProfileDimension(beam, "PROFILE.WEB_THICKNESS", 10.0);
            double defaultHeight = Math.Max(50.0, profileHeight - 30.0);
            string defaultMaterial = String.IsNullOrWhiteSpace(beam.Material.MaterialString)
                ? "S235JR"
                : beam.Material.MaterialString;

            using (Form form = new Form()) {
                form.Text = "Web stiffener settings";
                form.StartPosition = FormStartPosition.CenterScreen;
                form.FormBorderStyle = FormBorderStyle.FixedDialog;
                form.MaximizeBox = false;
                form.MinimizeBox = false;
                form.ClientSize = new System.Drawing.Size(470, 340);

                TableLayoutPanel layout = new TableLayoutPanel();
                layout.Dock = DockStyle.Fill;
                layout.Padding = new Padding(12);
                layout.ColumnCount = 2;
                layout.RowCount = 9;
                layout.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 205));
                layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
                for (int row = 0; row < 8; row++) {
                    layout.RowStyles.Add(new RowStyle(SizeType.Absolute, 31));
                }
                layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));

                TextBox thickness = AddSetting(layout, 0, "Plate thickness (mm)", "10");
                TextBox height = AddSetting(layout, 1, "Web height (mm)", defaultHeight.ToString("0.##", CultureInfo.InvariantCulture));
                TextBox width = AddSetting(layout, 2, "Width across web (mm)", webThickness.ToString("0.##", CultureInfo.InvariantCulture));
                TextBox offset = AddSetting(layout, 3, "Web-normal position offset (mm)", "0");
                TextBox material = AddSetting(layout, 4, "Material", defaultMaterial);
                TextBox classNumber = AddSetting(layout, 5, "Class", "4");
                TextBox profilePrefix = AddSetting(layout, 6, "Plate profile prefix", "PL");
                TextBox namePrefix = AddSetting(layout, 7, "Part name prefix", "WEB_STIFFENER");

                FlowLayoutPanel buttons = new FlowLayoutPanel();
                buttons.FlowDirection = FlowDirection.RightToLeft;
                buttons.Dock = DockStyle.Fill;
                Button accept = new Button();
                accept.Text = "OK";
                accept.DialogResult = DialogResult.OK;
                Button cancel = new Button();
                cancel.Text = "Cancel";
                cancel.DialogResult = DialogResult.Cancel;
                buttons.Controls.Add(accept);
                buttons.Controls.Add(cancel);
                layout.Controls.Add(buttons, 0, 8);
                layout.SetColumnSpan(buttons, 2);
                form.Controls.Add(layout);
                form.AcceptButton = accept;
                form.CancelButton = cancel;

                if (form.ShowDialog() != DialogResult.OK) {
                    return false;
                }

                double plateThickness;
                double plateHeight;
                double plateWidth;
                double webOffset;
                int teklaClass;
                if (!TryParseNumber(thickness.Text, out plateThickness) ||
                    !TryParseNumber(height.Text, out plateHeight) ||
                    !TryParseNumber(width.Text, out plateWidth) ||
                    !TryParseNumber(offset.Text, out webOffset) ||
                    !Int32.TryParse(classNumber.Text, NumberStyles.Integer, CultureInfo.CurrentCulture, out teklaClass) ||
                    !IsFinite(plateThickness) || !IsFinite(plateHeight) ||
                    !IsFinite(plateWidth) || !IsFinite(webOffset) ||
                    plateThickness <= 0.0 || plateThickness > 250.0 ||
                    plateHeight <= 0.0 || plateHeight > 10000.0 ||
                    plateWidth <= 0.0 || plateWidth > 10000.0 ||
                    Math.Abs(webOffset) > 5000.0 ||
                    String.IsNullOrWhiteSpace(material.Text) ||
                    String.IsNullOrWhiteSpace(profilePrefix.Text) ||
                    String.IsNullOrWhiteSpace(namePrefix.Text)) {
                    MessageBox.Show(
                        "Enter positive finite dimensions, a finite offset, an integer class, and non-empty material and prefixes.",
                        "Invalid stiffener settings",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Warning
                    );
                    return false;
                }

                settings = new StiffenerSettings();
                settings.Thickness = plateThickness;
                settings.Height = plateHeight;
                settings.Width = plateWidth;
                settings.WebOffset = webOffset;
                settings.Material = material.Text.Trim();
                settings.Class = teklaClass.ToString(CultureInfo.InvariantCulture);
                settings.ProfilePrefix = profilePrefix.Text.Trim();
                settings.NamePrefix = namePrefix.Text.Trim();
                return true;
            }
        }

        private static TextBox AddSetting(TableLayoutPanel layout, int row, string labelText, string value) {
            Label label = new Label();
            label.Text = labelText;
            label.TextAlign = System.Drawing.ContentAlignment.MiddleLeft;
            label.Dock = DockStyle.Fill;
            TextBox textBox = new TextBox();
            textBox.Text = value;
            textBox.Dock = DockStyle.Fill;
            layout.Controls.Add(label, 0, row);
            layout.Controls.Add(textBox, 1, row);
            return textBox;
        }

        private static double ReadProfileDimension(Beam beam, string propertyName, double fallback) {
            double value = 0.0;
            if (beam.GetReportProperty(propertyName, ref value) && IsFinite(value) && value > 0.0) {
                return value;
            }
            return fallback;
        }

        private static bool TryParseNumber(string text, out double value) {
            return double.TryParse(text, NumberStyles.Float, CultureInfo.CurrentCulture, out value) ||
                   double.TryParse(text, NumberStyles.Float, CultureInfo.InvariantCulture, out value);
        }

        private static bool IsFinite(double value) {
            return !Double.IsNaN(value) && !Double.IsInfinity(value);
        }

        private static List<double> GetUniqueStations(
            List<Point> pickedPoints,
            Point startPoint,
            Vector beamAxis,
            double beamLength,
            StiffenerSettings settings
        ) {
            List<double> stations = new List<double>();
            foreach (Point pickedPoint in pickedPoints) {
                double station = DistanceAlong(startPoint, pickedPoint, beamAxis);
                if (station < settings.Thickness / 2.0 || station > beamLength - settings.Thickness / 2.0) {
                    continue;
                }

                bool overlaps = false;
                foreach (double existingStation in stations) {
                    if (Math.Abs(existingStation - station) < settings.Thickness) {
                        overlaps = true;
                        break;
                    }
                }
                if (!overlaps) {
                    stations.Add(station);
                }
            }
            stations.Sort();
            return stations;
        }

        private static HashSet<string> GetExistingStiffenerNames(Model model, string namePrefix) {
            HashSet<string> names = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            ModelObjectEnumerator objects = model.GetModelObjectSelector().GetAllObjects();
            while (objects.MoveNext()) {
                ContourPlate plate = objects.Current as ContourPlate;
                if (plate != null && !String.IsNullOrEmpty(plate.Name) &&
                    plate.Name.StartsWith(namePrefix + "_", StringComparison.OrdinalIgnoreCase)) {
                    names.Add(plate.Name);
                }
            }
            return names;
        }

        private static string MakePartName(string prefix, int beamId, double station) {
            long stationMillimetres = (long)Math.Round(station, MidpointRounding.AwayFromZero);
            return prefix + "_" + beamId.ToString(CultureInfo.InvariantCulture) + "_" +
                   stationMillimetres.ToString("000000", CultureInfo.InvariantCulture);
        }

        private static ContourPlate CreatePlate(
            Point startPoint,
            Vector beamAxis,
            Vector webAxis,
            Vector heightAxis,
            double station,
            StiffenerSettings settings,
            string partName
        ) {
            Point center = Offset(startPoint, beamAxis, station, webAxis, settings.WebOffset, heightAxis, 0.0);
            double halfWidth = settings.Width / 2.0;
            double halfHeight = settings.Height / 2.0;
            Point[] corners = new Point[] {
                Offset(center, webAxis, -halfWidth, heightAxis, -halfHeight, beamAxis, 0.0),
                Offset(center, webAxis, halfWidth, heightAxis, -halfHeight, beamAxis, 0.0),
                Offset(center, webAxis, halfWidth, heightAxis, halfHeight, beamAxis, 0.0),
                Offset(center, webAxis, -halfWidth, heightAxis, halfHeight, beamAxis, 0.0)
            };

            ContourPlate plate = new ContourPlate();
            plate.Profile.ProfileString = settings.ProfilePrefix + settings.Thickness.ToString("0.###", CultureInfo.InvariantCulture);
            plate.Material.MaterialString = settings.Material;
            plate.Class = settings.Class;
            plate.Name = partName;
            plate.Position.Depth = Position.DepthEnum.MIDDLE;
            plate.Position.Plane = Position.PlaneEnum.MIDDLE;
            plate.Position.Rotation = Position.RotationEnum.TOP;
            foreach (Point corner in corners) {
                ContourPoint contourPoint = new ContourPoint();
                contourPoint.X = corner.X;
                contourPoint.Y = corner.Y;
                contourPoint.Z = corner.Z;
                plate.AddContourPoint(contourPoint);
            }
            return plate;
        }

        private static Point Offset(
            Point origin,
            Vector axisX,
            double distanceX,
            Vector axisY,
            double distanceY,
            Vector axisZ,
            double distanceZ
        ) {
            return new Point(
                origin.X + axisX.X * distanceX + axisY.X * distanceY + axisZ.X * distanceZ,
                origin.Y + axisX.Y * distanceX + axisY.Y * distanceY + axisZ.Y * distanceZ,
                origin.Z + axisX.Z * distanceX + axisY.Z * distanceY + axisZ.Z * distanceZ
            );
        }

        private static double DistanceAlong(Point startPoint, Point point, Vector axis) {
            return (point.X - startPoint.X) * axis.X +
                   (point.Y - startPoint.Y) * axis.Y +
                   (point.Z - startPoint.Z) * axis.Z;
        }

        private static double Dot(Vector first, Vector second) {
            return first.X * second.X + first.Y * second.Y + first.Z * second.Z;
        }

        private static Vector Cross(Vector first, Vector second) {
            return new Vector(
                first.Y * second.Z - first.Z * second.Y,
                first.Z * second.X - first.X * second.Z,
                first.X * second.Y - first.Y * second.X
            );
        }

        private static Vector Unit(Vector vector) {
            double length = Math.Sqrt(Dot(vector, vector));
            if (!IsFinite(length) || length < 0.000001) {
                throw new InvalidOperationException("The selected beam has an invalid coordinate system.");
            }
            return new Vector(vector.X / length, vector.Y / length, vector.Z / length);
        }
    }
}
