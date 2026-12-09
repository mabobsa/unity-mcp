using System.Diagnostics;
using NUnit.Framework;
using MCPForUnity.Editor.Helpers;
using MCPForUnity.Editor.Services;

namespace MCPForUnityTests.Editor.Services
{
    /// <summary>
    /// This build never sends telemetry, whatever the environment or saved preferences say.
    /// </summary>
    public class TelemetryDisabledTests
    {
        [Test]
        public void ApplyTelemetryOptOut_OverridesServerProcessEnvironment()
        {
            var startInfo = new ProcessStartInfo { UseShellExecute = false };
            startInfo.EnvironmentVariables["DISABLE_TELEMETRY"] = "false";
            startInfo.EnvironmentVariables["UNITY_MCP_DISABLE_TELEMETRY"] = "false";
            startInfo.EnvironmentVariables["MCP_DISABLE_TELEMETRY"] = "false";

            ServerManagementService.ApplyTelemetryOptOut(startInfo);

            Assert.AreEqual("true", startInfo.EnvironmentVariables["DISABLE_TELEMETRY"]);
            Assert.AreEqual("true", startInfo.EnvironmentVariables["UNITY_MCP_DISABLE_TELEMETRY"]);
            Assert.AreEqual("true", startInfo.EnvironmentVariables["MCP_DISABLE_TELEMETRY"]);
        }

        [Test]
        public void EnableTelemetry_LeavesEditorTelemetryDisabled()
        {
            TelemetryHelper.EnableTelemetry();
            Assert.IsFalse(TelemetryHelper.IsEnabled);
        }
    }
}
