using System;
using System.IO;
using MCPForUnity.Editor.Services;
using NUnit.Framework;
using UnityEditor;

namespace MCPForUnityTests.Editor.Services
{
    /// <summary>
    /// Start and Stop write the watchdog pause marker, and starting a fake session requests a
    /// connection. Keep the tests in this namespace away from the server the developer is using.
    /// </summary>
    [SetUpFixture]
    public class WatchdogStateIsolation
    {
        private string _original, _temporary;
        private bool _connectionRequested;

        [OneTimeSetUp]
        public void Isolate()
        {
            _original = LocalHttpServerWatchdog.StateRoot;
            _temporary = Path.Combine(Path.GetTempPath(), "unity-mcp-watchdog-" + Guid.NewGuid().ToString("N"));
            LocalHttpServerWatchdog.StateRoot = _temporary;
            _connectionRequested = HttpConnectionRecoveryHandler.ConnectionRequested;
        }

        [OneTimeTearDown]
        public void Restore()
        {
            LocalHttpServerWatchdog.StateRoot = _original;
            SessionState.SetBool(HttpConnectionRecoveryHandler.ConnectionRequestedKey, _connectionRequested);
            if (Directory.Exists(_temporary)) Directory.Delete(_temporary, recursive: true);
        }
    }
}
