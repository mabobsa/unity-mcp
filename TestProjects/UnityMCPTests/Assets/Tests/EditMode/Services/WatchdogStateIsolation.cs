using System;
using System.IO;
using MCPForUnity.Editor.Services;
using NUnit.Framework;

namespace MCPForUnityTests.Editor.Services
{
    /// <summary>
    /// Start and Stop write the watchdog pause marker. Keep the tests in this namespace away from
    /// the marker of a server the developer is using.
    /// </summary>
    [SetUpFixture]
    public class WatchdogStateIsolation
    {
        private string _original, _temporary;

        [OneTimeSetUp]
        public void Isolate()
        {
            _original = LocalHttpServerWatchdog.StateRoot;
            _temporary = Path.Combine(Path.GetTempPath(), "unity-mcp-watchdog-" + Guid.NewGuid().ToString("N"));
            LocalHttpServerWatchdog.StateRoot = _temporary;
        }

        [OneTimeTearDown]
        public void Restore()
        {
            LocalHttpServerWatchdog.StateRoot = _original;
            if (Directory.Exists(_temporary)) Directory.Delete(_temporary, recursive: true);
        }
    }
}
