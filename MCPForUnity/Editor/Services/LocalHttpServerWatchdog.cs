using System;
using System.IO;
using MCPForUnity.Editor.Helpers;

namespace MCPForUnity.Editor.Services
{
    internal static class LocalHttpServerWatchdog
    {
        // Replaced by tests so that stopping a fixture server never pauses a real one.
        internal static string StateRoot = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".unity-mcp", "watchdog");

        internal static string GetStateDirectory(int port) => Path.Combine(StateRoot, $"http-{port}");

        internal static bool IsPaused(int port) => File.Exists(Path.Combine(GetStateDirectory(port), "paused"));

        internal static bool IsRunning(int port)
        {
            string path = Path.Combine(GetStateDirectory(port), "watchdog.lock");
            if (!File.Exists(path)) return false;
            try
            {
                using (File.Open(path, FileMode.Open, FileAccess.ReadWrite, FileShare.None)) { }
                return false;
            }
            catch (IOException) { return true; }
            catch (UnauthorizedAccessException) { return false; }
        }

        internal static bool TryPauseRunning(int port)
        {
            if (!IsRunning(port)) return false;
            SetPaused(port, true);
            return IsPaused(port);
        }

        internal static void SetPaused(int port, bool paused)
        {
            string directory = GetStateDirectory(port);
            string path = Path.Combine(directory, "paused");
            try
            {
                if (paused)
                {
                    Directory.CreateDirectory(directory);
                    File.WriteAllText(path, DateTime.UtcNow.ToString("O"));
                }
                else if (File.Exists(path)) File.Delete(path);
            }
            catch (Exception ex)
            {
                McpLog.Warn($"Cannot update HTTP watchdog pause state: {ex.Message}");
            }
        }
    }
}
