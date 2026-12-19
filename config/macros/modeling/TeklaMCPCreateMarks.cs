#pragma warning disable 1633 // Unrecognized #pragma directive
#pragma reference "Tekla.Macros.Wpf.Runtime"
#pragma reference "Tekla.Macros.Runtime"
#pragma warning restore 1633 // Unrecognized #pragma directive

using System;
using System.IO;

namespace UserMacros {
    public sealed class Macro {
        [Tekla.Macros.Runtime.MacroEntryPointAttribute()]
        public static void Run(Tekla.Macros.Runtime.IMacroRuntime runtime) {
            Tekla.Macros.Wpf.Runtime.IWpfMacroHost wpf = runtime.Get<Tekla.Macros.Wpf.Runtime.IWpfMacroHost>();

            // The caller reads this file once the macro has finished: "OK" or "ERROR: <reason>"
            string resultPath = @".\TeklaMCPData\create_marks.result";
            try {
                // Adds marks to the parts, reinforcement and bolts selected in the drawing with the view's mark
                // settings. The caller reads the new marks back and loads the mark properties onto them
                wpf.InvokeCommand("CommandRepository", "Annotations.AddPartMarksForSelected");
                File.WriteAllText(resultPath, "OK");
            } catch (Exception e) {
                // Report instead of letting Tekla show a modal error that blocks later macros
                File.WriteAllText(resultPath, "ERROR: " + e.GetType().Name + ": " + e.Message);
            }
        }
    }
}
