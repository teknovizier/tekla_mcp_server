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
            string resultPath = @".\TeklaMCPData\number_modified.result";
            try {
                wpf.InvokeCommand("CommandRepository", "Numbering.NumberModifiedObjects");
                wpf.View("NumberingPreviewFeature.UI.NumberingPreviewView", "(False, False)").Find("AID_NP_AssignNumbers").As.Button.Invoke();
                File.WriteAllText(resultPath, "OK");
            } catch (Exception e) {
                // Report instead of letting Tekla show a modal error that blocks later macros
                File.WriteAllText(resultPath, "ERROR: " + e.GetType().Name + ": " + e.Message);
            }
        }
    }
}
